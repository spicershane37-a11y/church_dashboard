# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sign-in request queue (decision 22): one worker per church, each request in its own
savepoint, a request that keeps failing set aside and alerted without blocking the rest
(R1, R2), a stale request dropped unanswered."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.auth.service import QUEUE_BATCH, error_code
from giving.contracts.auth import SIGN_IN_REQUEST_LIFETIME
from giving.contracts.scheduler import ADVISORY_TRY_LOCK, ADVISORY_UNLOCK, LockName, lock_text
from giving.contracts.states import SubjectKind
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.contracts.vault import IndexPurpose
from giving.core.errors import InvalidInput
from giving.db.tx import tenant_tx
from giving.vault import SealedValueDoesNotOpen, blind_index
from tests.auth.conftest import Kit
from tests.fixtures.factories import Church, fake_sealed, user_email


def _statuses(kit: Kit, church: Church) -> list[str]:
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        rows = conn.execute(
            "select status from sign_in_requests order by requested_at, id"
        ).fetchall()
    return [str(r[0]) for r in rows]


def test_a_stale_request_is_dropped_and_never_acted_on(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.ask(church, email, SubjectKind.GIVER)
    assert kit.process(church, at=kit.now() + SIGN_IN_REQUEST_LIFETIME) == 1
    assert kit.sent == []
    assert _statuses(kit, church) == ["processed"]
    assert kit.process(church) == 0  # nothing queued is left


def test_a_request_from_the_future_waits(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.ask(church, email, SubjectKind.GIVER)
    assert kit.process(church, at=kit.now() - timedelta(seconds=1)) == 0
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from stuck_items").fetchone() == (0,)
    assert kit.process(church) == 1


def _unopenable_user(kit: Kit, church: Church) -> str:
    """A user the outbox cannot address (their sealed identity does not open): every link
    request for them fails in P11, as a damaged row would."""
    email = user_email(9700)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        bidx = blind_index(
            email,
            tenant_id=church.tenant_id,
            purpose=IndexPurpose.USER_EMAIL,
            vault=kit.vault,
            conn=conn,
        )
        conn.execute(
            "insert into users (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
            " status, created_at, updated_at) values (%s, %s, 1, %s, 'invited', %s, %s)",
            (church.tenant_id, bidx, fake_sealed(), kit.now(), kit.now()),
        )
    return email


def test_a_request_that_keeps_failing_is_set_aside_and_alerted_and_never_blocks(
    kit: Kit,
) -> None:
    """R1, R2: the damaged request fails on every run and is set aside after its tries,
    with one officer alert; the request behind it is answered on the first run."""
    church = kit.church()
    officer = kit.signed_in_user(church)
    broken = _unopenable_user(kit, church)
    _, giver = kit.add_giver(church)
    kit.clock.advance(timedelta(seconds=1))
    kit.ask(church, broken, SubjectKind.USER)
    kit.clock.advance(timedelta(seconds=1))
    kit.ask(church, giver, SubjectKind.GIVER)

    assert kit.process(church) == 1
    assert [s.address for s in kit.sent[-1:]] == [giver]
    for _ in range(SET_ASIDE_AFTER_TRIES - 1):
        assert kit.process(church) == 0
    assert _statuses(kit, church)[-2:] == ["set_aside", "processed"]
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        stuck = conn.execute(
            "select kind, status, tries, last_error_code from stuck_items"
        ).fetchall()
        request_id = conn.execute(
            "select id from sign_in_requests where status = 'set_aside'"
        ).fetchone()
        tokens = conn.execute("select count(*) from login_tokens where user_id is not null")
        assert tokens.fetchone() == (1,)  # the officer's own sign-in only: no half-made link
    assert request_id is not None
    assert stuck == [
        ("sign_in_request", "set_aside", SET_ASIDE_AFTER_TRIES, "sealed_value_does_not_open")
    ]
    day = kit.now().date().isoformat()
    assert kit.alerts(church) == [
        f"officer_alert:item_set_aside:{request_id[0]}:{day}:{officer.user_id}"
    ]
    assert kit.process(church) == 0  # never tried again
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute("select tries from stuck_items").fetchone() == (SET_ASIDE_AFTER_TRIES,)


def test_one_worker_at_a_time_and_the_lock_is_released_by_the_worker(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.ask(church, email, SubjectKind.GIVER)
    key = lock_text(LockName.SIGN_IN_QUEUE, church.tenant_id)
    with kit.pool.connection() as other:
        assert other.execute(ADVISORY_TRY_LOCK, (key,)).fetchone() == (True,)
        try:
            assert kit.process(church) == 0
            assert _statuses(kit, church) == ["queued"]
        finally:
            other.execute(ADVISORY_UNLOCK, (key,))
            other.commit()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.process_sign_in_requests(conn, vault=kit.vault, at=kit.now()) == 1
        # Released at once, while this transaction is still open (never left to the pool).
        with kit.pool.connection() as other:
            assert other.execute(ADVISORY_TRY_LOCK, (key,)).fetchone() == (True,)
            other.execute(ADVISORY_UNLOCK, (key,))
            other.commit()


def test_one_run_handles_a_batch_and_the_next_run_the_rest(kit: Kit) -> None:
    church = kit.church()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        for n in range(QUEUE_BATCH + 3):
            conn.execute(
                "insert into sign_in_requests (tenant_id, kind, email_bidx,"
                " email_bidx_key_version, requested_at) values (%s, 'giver', %s, 1, %s)",
                (church.tenant_id, n.to_bytes(32, "big"), kit.now()),
            )
    assert kit.process(church) == QUEUE_BATCH
    assert kit.process(church) == 3


def test_the_queue_needs_a_churchs_transaction(kit: Kit) -> None:
    with kit.pool.connection() as conn, conn.transaction(), pytest.raises(InvalidInput):
        kit.auth.process_sign_in_requests(conn, vault=kit.vault, at=kit.now())


class HTTP503Error(Exception):
    pass


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (SealedValueDoesNotOpen("x"), "sealed_value_does_not_open"),
        (ValueError(), "value_error"),
        (HTTP503Error(), "h_t_t_p503_error"),
    ],
)
def test_an_error_code_is_lower_case_words(exc: Exception, code: str) -> None:
    assert error_code(exc) == code


def test_an_error_code_is_never_empty() -> None:
    weird = type("_", (Exception,), {})
    assert error_code(weird()) == "error"
