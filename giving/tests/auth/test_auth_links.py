# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single-use sign-in links (S12; BUILD.md P09): hashed at rest, short-lived, bound to
purpose and church, single use, the same answer for a known and an unknown email,
rate-limited, and not used up by opening the page."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.auth.tokens import token_hash
from giving.contracts.auth import GIVER_SESSION_LIFETIME, LOGIN_LINK_LIFETIME
from giving.contracts.email import RecipientKind, TemplateKind
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.states import SubjectKind
from giving.core.errors import InvalidInput, NotFound
from giving.db.tx import service_tx, tenant_tx
from tests.auth.conftest import Kit
from tests.fixtures.factories import giver_email


def _bucket_hits(kit: Kit, church_id: object) -> list[int]:
    with tenant_tx(kit.pool, church_id) as conn:  # type: ignore[arg-type]
        rows = conn.execute("select hits from rate_buckets order by hits").fetchall()
    return [int(r[0]) for r in rows]


def test_a_known_giver_gets_one_link_and_its_token_is_stored_only_hashed(kit: Kit) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)

    assert len(kit.outbox.queued) == 1
    sent = kit.outbox.queued[0]
    assert sent.kind is TemplateKind.GIVER_SIGN_IN_LINK
    assert sent.recipient.kind is RecipientKind.GIVER
    assert sent.recipient.giver_id == giver_id
    assert sent.tenant_id == church.tenant_id
    token = kit.outbox.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select id::text, token_hash, purpose, giver_id, user_id, created_at, expires_at,"
            " used_at from login_tokens"
        ).fetchone()
    assert row is not None
    assert sent.params["login_token_id"] == row[0]
    assert bytes(row[1]) == token_hash(token)
    assert token.encode() not in b"".join(
        v if isinstance(v, bytes) else str(v).encode() for v in row
    )
    assert row[2] == "giver_sign_in"
    assert row[3] == giver_id
    assert row[4] is None
    assert row[6] - row[5] == LOGIN_LINK_LIFETIME
    assert row[7] is None


def test_the_answer_is_the_same_for_a_known_and_an_unknown_email(kit: Kit) -> None:
    known_church, unknown_church = kit.church(), kit.church()
    _, email = kit.add_giver(known_church)
    kit.add_giver(unknown_church)  # a giver, but not this one

    results = []
    with tenant_tx(kit.pool, known_church.tenant_id) as conn:
        results.append(
            kit.auth.request_giver_link(
                conn, email=email, client_address="192.0.2.7", vault=kit.vault, at=kit.now()
            )
        )
    with tenant_tx(kit.pool, unknown_church.tenant_id) as conn:
        results.append(
            kit.auth.request_giver_link(
                conn, email=email, client_address="192.0.2.7", vault=kit.vault, at=kit.now()
            )
        )
    assert results == [None, None]
    # Both looked the email up and counted the same rate-limit hits.
    assert kit.givers.lookups == 2
    assert _bucket_hits(kit, known_church.tenant_id) == _bucket_hits(kit, unknown_church.tenant_id)
    assert _bucket_hits(kit, known_church.tenant_id) == [1, 1]
    # Only the known giver was sent anything.
    assert [q.tenant_id for q in kit.outbox.queued] == [known_church.tenant_id]


def test_a_badly_shaped_email_is_refused_the_same_way_whether_or_not_anyone_has_it(
    kit: Kit,
) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    for text in (email + "\n", "not-an-email"):
        with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
            kit.auth.request_giver_link(
                conn, email=text + "@@", client_address="192.0.2.1", vault=kit.vault, at=kit.now()
            )
    assert kit.outbox.queued == []


@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(local=st.from_regex(r"[a-z0-9.]{1,20}", fullmatch=True))
def test_an_unknown_email_never_raises_and_never_sends(kit: Kit, local: str) -> None:
    church = kit.church()
    before = len(kit.outbox.queued)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        result = kit.auth.request_giver_link(
            conn,
            email=f"{local}@example.test",
            client_address="192.0.2.1",
            vault=kit.vault,
            at=kit.now(),
        )
    assert result is None
    assert len(kit.outbox.queued) == before


def test_a_link_gives_a_giver_session_once(kit: Kit) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.outbox.last_token()

    session = kit.redeem(church, token)
    assert session.subject_kind is SubjectKind.GIVER
    assert session.expires_at == kit.now() + GIVER_SESSION_LIFETIME
    principal = kit.principal(church, session.token)
    assert principal is not None
    assert principal.giver_id == giver_id

    with pytest.raises(NotFound):
        kit.redeem(church, token)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute("select used_at from login_tokens").fetchone()
    assert row is not None
    assert row[0] == kit.now()


def test_an_expired_link_fails(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    first = kit.outbox.last_token()
    kit.request_giver_link(church, email)
    second = kit.outbox.last_token()

    kit.clock.advance(LOGIN_LINK_LIFETIME - timedelta(seconds=1))
    kit.redeem(church, first)  # one second before it expires: still good
    kit.clock.advance(timedelta(seconds=1))
    with pytest.raises(NotFound):
        kit.redeem(church, second)  # exactly at its expiry: gone


def test_a_link_for_one_church_fails_at_another(kit: Kit) -> None:
    church_a, church_b = kit.church(), kit.church()
    _, email = kit.add_giver(church_a)
    kit.request_giver_link(church_a, email)
    token = kit.outbox.last_token()

    with pytest.raises(NotFound):
        kit.redeem(church_b, token)
    kit.redeem(church_a, token)  # and the failed try at B did not use it up


def test_opening_the_links_page_does_not_use_it(kit: Kit) -> None:
    """Opening the page (I1's GET, or a mail scanner following the link) calls nothing that
    consumes it: only ``redeem_link``, on submit, does. Looking the token up anywhere else
    finds nothing and changes nothing."""
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.outbox.last_token()

    assert kit.principal(church, token) is None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert kit.auth.pending_user_for(conn, token, at=kit.now()) is None
        kit.auth.sign_out(conn, token, at=kit.now())
        assert conn.execute("select used_at from login_tokens").fetchone() == (None,)
    kit.redeem(church, token)


@pytest.mark.parametrize(
    "token", ["", "short", "x" * 43 + "y", "!" * 43, "a" * 42 + "\n", "a" * 43]
)
def test_a_malformed_or_unknown_token_is_not_found(kit: Kit, token: str) -> None:
    church = kit.church()
    with pytest.raises(NotFound):
        kit.redeem(church, token)


@settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(token=st.text(max_size=60))
def test_any_text_as_a_token_is_not_found_and_nothing_else(kit: Kit, token: str) -> None:
    with tenant_tx(kit.pool, kit.church().tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.redeem_link(conn, token=token, at=kit.now())


def test_two_people_submitting_the_same_link_at_once_get_one_session(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.outbox.last_token()
    outcome: list[object] = []

    def second() -> None:
        try:
            outcome.append(kit.redeem(church, token))
        except NotFound as exc:
            outcome.append(exc)

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.redeem_link(conn, token=token, at=kit.now())
        thread = threading.Thread(target=second)
        thread.start()
        _wait_until_blocked(kit)
    thread.join(timeout=10)
    assert len(outcome) == 1
    assert isinstance(outcome[0], NotFound)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from sessions").fetchone() == (1,)


def _wait_until_blocked(kit: Kit) -> None:
    """Wait until another connection of ours is waiting on a row lock."""
    for _ in range(500):
        with service_tx(kit.pool) as conn:
            row = conn.execute(
                "select count(*) from pg_stat_activity"
                " where usename = current_user and wait_event_type = 'Lock'"
            ).fetchone()
        if row is not None and row[0] > 0:
            return
        threading.Event().wait(0.01)
    pytest.fail("the second request never waited for the first")


def test_a_disabled_or_erased_giver_gets_no_link_and_an_old_link_stops_working(
    kit: Kit,
) -> None:
    church = kit.church()
    _, disabled_email = kit.add_giver(church, status="disabled")
    kit.request_giver_link(church, disabled_email)
    assert kit.outbox.queued == []

    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.outbox.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute("update givers set status = 'erased' where id = %s", (giver_id,))
    with pytest.raises(NotFound):
        kit.redeem(church, token)


def test_links_are_limited_per_email_and_per_address_and_the_answer_never_changes(
    kit: Kit,
) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    per_email = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    for n in range(per_email + 2):
        kit.request_giver_link(church, email, address=f"192.0.2.{n + 10}")
    assert len(kit.outbox.queued) == per_email  # the rest were counted, not sent

    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    others = [kit.add_giver(church)[1] for _ in range(per_address + 1)]
    sent_before = len(kit.outbox.queued)
    for other in others:
        kit.request_giver_link(church, other, address="198.51.100.9")
    assert len(kit.outbox.queued) - sent_before == per_address

    # Next window: allowed again.
    kit.clock.advance(RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].window)
    kit.request_giver_link(church, email)
    assert len(kit.outbox.queued) - sent_before == per_address + 1


def test_the_per_address_limit_also_holds_for_unknown_emails(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    for n in range(per_address):
        kit.request_giver_link(church, giver_email(9000 + n), address="203.0.113.5")
    kit.request_giver_link(church, email, address="203.0.113.5")
    assert kit.outbox.queued == []


def test_user_links_answer_the_same_for_unknown_emails_and_are_limited(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    kit.request_user_link(church, "officer9999@example.test")  # nobody
    assert kit.outbox.queued == []
    assert _bucket_hits(kit, church.tenant_id) == [1, 1]
    per_email = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    for n in range(per_email + 1):
        kit.request_user_link(church, email, address=f"192.0.2.{n + 50}")
    assert len(kit.outbox.queued) == per_email
    assert all(q.recipient.user_id == user_id for q in kit.outbox.queued)


def test_sign_in_needs_a_churchs_transaction(kit: Kit) -> None:
    with service_tx(kit.pool) as conn, pytest.raises(InvalidInput):
        kit.auth.request_giver_link(
            conn,
            email="giver001@example.test",
            client_address="192.0.2.1",
            vault=kit.vault,
            at=kit.now(),
        )
