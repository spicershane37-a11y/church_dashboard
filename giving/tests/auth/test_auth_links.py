# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single-use sign-in links (S12; BUILD.md P09; decision 22): asked for through a queue that
does the same work whether or not the email is known, hashed at rest, short-lived, bound to
purpose and church, single use, rate-limited, and not used up by opening the page."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from giving.auth.tokens import token_hash, token_mac
from giving.contracts.auth import GIVER_SESSION_LIFETIME, LOGIN_LINK_LIFETIME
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


def _requests(kit: Kit, church_id: object) -> list[tuple[str, str]]:
    with tenant_tx(kit.pool, church_id) as conn:  # type: ignore[arg-type]
        rows = conn.execute("select kind, status from sign_in_requests").fetchall()
    return [(str(r[0]), str(r[1])) for r in rows]


def test_a_known_giver_gets_one_link_and_its_token_is_stored_only_hashed(kit: Kit) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)

    assert len(kit.sent) == 1
    sent = kit.sent[0]
    assert sent.kind == "giver_sign_in_link"
    assert sent.address == email  # P11 sealed the giver's own address
    assert sent.tenant_id == church.tenant_id
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select id::text, token_hash, purpose, giver_id, user_id, created_at, expires_at,"
            " used_at from login_tokens"
        ).fetchone()
    assert row is not None
    assert sent.login_token_id == row[0]
    assert bytes(row[1]) == token_mac(kit.vault, sent.token)
    assert bytes(row[1]) != token_hash(sent.token)  # CONFIRM N3: keyed, never a bare hash
    assert sent.token.encode() not in b"".join(
        v if isinstance(v, bytes) else str(v).encode() for v in row
    )
    assert row[2] == "giver_sign_in"
    assert row[3] == giver_id
    assert row[4] is None
    assert row[6] - row[5] == LOGIN_LINK_LIFETIME
    assert row[7] is None
    assert _requests(kit, church.tenant_id) == [("giver", "processed")]


def test_asking_writes_one_request_and_nothing_else_known_or_not(kit: Kit) -> None:
    """Decision 22: ``request_link`` looks nobody up and makes no link; the queue does."""
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.ask(church, email, SubjectKind.GIVER)
    kit.ask(church, "giver9999@example.test", SubjectKind.GIVER)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from login_tokens").fetchone() == (0,)
        assert conn.execute("select count(*) from outbox_emails").fetchone() == (0,)
        rows = conn.execute(
            "select kind, status, length(email_bidx), email_bidx_key_version from sign_in_requests"
        ).fetchall()
    assert sorted(rows) == [("giver", "queued", 32, 1)] * 2
    assert kit.process(church) == 2
    assert len(kit.sent) == 1
    assert _requests(kit, church.tenant_id) == [("giver", "processed")] * 2


class _Recorder:
    """A connection that records every statement it runs (the text, not the values)."""

    def __init__(self, conn: object) -> None:
        self._conn = conn
        self.statements: list[str] = []

    def execute(self, query: object, params: object = None) -> object:
        self.statements.append(str(query))
        return self._conn.execute(query, params)  # type: ignore[attr-defined]

    def __getattr__(self, name: str) -> object:
        return getattr(self._conn, name)


@pytest.mark.parametrize("kind", [SubjectKind.GIVER, SubjectKind.USER])
def test_a_known_and_an_unknown_email_run_exactly_the_same_statements(
    kit: Kit, kind: SubjectKind
) -> None:
    """Review auth H2: the request does the same work either way, so its timing cannot tell
    an outsider whether the address is known."""
    church = kit.church()
    if kind is SubjectKind.GIVER:
        _, known = kit.add_giver(church)
    else:
        _, known = kit.invite(church)
    runs = []
    for email in (known, "nobody9999@example.test"):
        with tenant_tx(kit.pool, church.tenant_id) as conn:
            recorder = _Recorder(conn)
            kit.auth.request_link(
                recorder,  # type: ignore[arg-type]
                email=email,
                kind=kind,
                client_address="192.0.2.8",
                vault=kit.vault,
                at=kit.now(),
            )
            runs.append(recorder.statements)
    assert runs[0] == runs[1]
    assert any("insert into sign_in_requests" in s for s in runs[0])
    assert not any("givers" in s or "from users" in s for s in runs[0])


def test_a_badly_shaped_email_is_refused_the_same_way_whether_or_not_anyone_has_it(
    kit: Kit,
) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    for text in (email + "\n@@", "not-an-email"):
        with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
            kit.auth.request_link(
                conn, email=text, kind=SubjectKind.GIVER, client_address="192.0.2.1",
                vault=kit.vault, at=kit.now(),
            )  # fmt: skip
    assert _requests(kit, church.tenant_id) == []


@settings(max_examples=15, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(local=st.from_regex(r"[a-z0-9.]{1,20}", fullmatch=True))
def test_an_unknown_email_never_raises_and_never_sends(kit: Kit, local: str) -> None:
    church = kit.church()
    before = len(kit.sent)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        result = kit.auth.request_link(  # type: ignore[func-returns-value]
            conn,
            email=f"{local}@example.test",
            kind=SubjectKind.GIVER,
            client_address="192.0.2.1",
            vault=kit.vault,
            at=kit.now(),
        )
    assert result is None
    assert kit.process(church) == 1
    assert len(kit.sent) == before


def test_the_address_is_matched_whatever_its_case(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, "  " + email.upper())
    assert [s.address for s in kit.sent] == [email]


def test_a_link_gives_a_giver_session_once(kit: Kit) -> None:
    church = kit.church()
    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.last_token()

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
    # Two givers: a second link for the same person retires the first (the next test).
    _, email = kit.add_giver(church)
    _, other = kit.add_giver(church)
    kit.request_giver_link(church, email)
    first = kit.last_token()
    kit.request_giver_link(church, other)
    second = kit.last_token()

    kit.clock.advance(LOGIN_LINK_LIFETIME - timedelta(seconds=1))
    kit.redeem(church, first)  # one second before it expires: still good
    kit.clock.advance(timedelta(seconds=1))
    with pytest.raises(NotFound):
        kit.redeem(church, second)  # exactly at its expiry: gone


def test_a_new_link_retires_the_older_unused_ones(kit: Kit) -> None:
    """Review R3 F9 (hardening fix A item 9): only the newest link of one person signs in, so
    an older email left in an inbox is worth nothing; a church user's links likewise."""
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    old = kit.last_token()
    kit.clock.advance(timedelta(seconds=5))
    kit.request_giver_link(church, email)
    new = kit.last_token()
    with pytest.raises(NotFound):
        kit.redeem(church, old)
    assert kit.redeem(church, new).subject_kind is SubjectKind.GIVER
    _, user_email_address = kit.invite(church)
    kit.request_user_link(church, user_email_address)
    old = kit.last_token()
    kit.request_user_link(church, user_email_address)
    with pytest.raises(NotFound):
        kit.redeem(church, old, expect=SubjectKind.USER)
    assert kit.redeem(church, kit.last_token(), expect=SubjectKind.USER) is not None


def test_a_link_is_not_usable_before_it_was_made(kit: Kit) -> None:
    """Review auth R2: ``created_at <= at``. A request handled with a clock behind the link's
    own time (another server, a clock step) does not use it."""
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.last_token()
    with pytest.raises(NotFound):
        kit.redeem(church, token, at=kit.now() - timedelta(seconds=1))
    kit.redeem(church, token)


def test_a_link_is_good_only_for_its_own_purpose(kit: Kit) -> None:
    """Review auth L3: a user's link submitted on the giver page (or the reverse) is not
    found, and is not used up by the wrong page."""
    church = kit.church()
    _, user_email_address = kit.invite(church)
    _, giver_email_address = kit.add_giver(church)
    kit.request_user_link(church, user_email_address)
    user_token = kit.last_token()
    kit.request_giver_link(church, giver_email_address)
    giver_token = kit.last_token()
    with pytest.raises(NotFound):
        kit.redeem(church, user_token, expect=SubjectKind.GIVER)
    with pytest.raises(NotFound):
        kit.redeem(church, giver_token, expect=SubjectKind.USER)
    assert kit.redeem(church, user_token, expect=SubjectKind.USER).subject_kind is SubjectKind.USER
    assert kit.redeem(church, giver_token).subject_kind is SubjectKind.GIVER


def test_a_link_for_one_church_fails_at_another(kit: Kit) -> None:
    """Row-level security and the explicit church filter both hold this; removing the filter
    alone leaves it passing (review auth R1: defence in depth, the row-security tests in
    ``tests/tenancy`` prove the other half)."""
    church_a, church_b = kit.church(), kit.church()
    _, email = kit.add_giver(church_a)
    kit.request_giver_link(church_a, email)
    token = kit.last_token()

    with pytest.raises(NotFound):
        kit.redeem(church_b, token)
    kit.redeem(church_a, token)  # and the failed try at B did not use it up


def test_opening_the_links_page_does_not_use_it(kit: Kit) -> None:
    """Opening the page (I1's GET, or a mail scanner following the link) calls nothing that
    consumes it: only ``redeem_link``, on submit, does. Looking the token up anywhere else
    finds nothing and changes nothing. (That the GET handler calls none of these is I1's to
    test: review auth L8.)"""
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.last_token()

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


@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(token=st.text(max_size=60))
def test_any_text_as_a_token_is_not_found_and_nothing_else(kit: Kit, token: str) -> None:
    with tenant_tx(kit.pool, kit.church().tenant_id) as conn, pytest.raises(NotFound):
        kit.auth.redeem_link(conn, token=token, expect=SubjectKind.GIVER, at=kit.now())


def test_two_people_submitting_the_same_link_at_once_get_one_session(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.last_token()
    outcome: list[object] = []

    def second() -> None:
        try:
            outcome.append(kit.redeem(church, token))
        except NotFound as exc:
            outcome.append(exc)

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.redeem_link(conn, token=token, expect=SubjectKind.GIVER, at=kit.now())
        thread = threading.Thread(target=second)
        thread.start()
        wait_until_blocked(kit)
    thread.join(timeout=10)
    assert len(outcome) == 1
    assert isinstance(outcome[0], NotFound)
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute("select count(*) from sessions").fetchone() == (1,)


def wait_until_blocked(kit: Kit) -> None:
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
    assert kit.sent == []

    giver_id, email = kit.add_giver(church)
    kit.request_giver_link(church, email)
    token = kit.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.stack.givers.erase(conn, giver_id, vault=kit.vault, at=kit.now())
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
    assert len(kit.sent) == per_email  # the rest were counted, not queued
    assert len(_requests(kit, church.tenant_id)) == per_email

    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    others = [kit.add_giver(church)[1] for _ in range(per_address + 1)]
    sent_before = len(kit.sent)
    for other in others:
        kit.request_giver_link(church, other, address="198.51.100.9")
    assert len(kit.sent) - sent_before == per_address

    # Next window: allowed again.
    kit.clock.advance(RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].window)
    kit.request_giver_link(church, email)
    assert len(kit.sent) - sent_before == per_address + 1


def test_the_per_email_limit_counts_every_spelling_of_one_address(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    per_email = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    for n in range(per_email):
        kit.ask(church, email.upper() if n % 2 else email, SubjectKind.GIVER)
    kit.ask(church, email.title(), SubjectKind.GIVER)
    assert len(_requests(kit, church.tenant_id)) == per_email


def test_the_per_address_limit_is_counted_even_when_the_email_limit_is_full(kit: Kit) -> None:
    """Review auth R10: both limits are always counted. Here one address spends its hits
    on an email already at its limit; those still count against the address."""
    church = kit.church()
    _, email = kit.add_giver(church)
    per_email = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    address = "203.0.113.77"
    for _ in range(per_address - 1):  # per_email allowed, the rest refused by the email limit
        kit.ask(church, email, SubjectKind.GIVER, address=address)
    kit.ask(church, giver_email(9100), SubjectKind.GIVER, address=address)  # the last hit
    kit.ask(church, giver_email(9101), SubjectKind.GIVER, address=address)  # over: refused
    assert len(_requests(kit, church.tenant_id)) == per_email + 1


def test_the_per_address_limit_also_holds_for_unknown_emails(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.add_giver(church)
    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    for n in range(per_address):
        kit.request_giver_link(church, giver_email(9000 + n), address="203.0.113.5")
    kit.request_giver_link(church, email, address="203.0.113.5")
    assert kit.sent == []


def test_ipv6_addresses_are_limited_by_their_64(kit: Kit) -> None:
    """Review auth L2: one host cannot escape the per-address limit by changing the last
    64 bits of its address; an address already given as its /64 counts the same bucket."""
    church = kit.church()
    per_address = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_ADDRESS].max_hits
    for n in range(per_address - 1):
        kit.ask(church, giver_email(9200 + n), SubjectKind.GIVER, address=f"2001:db8:1:2::{n:x}")
    kit.ask(church, giver_email(9300), SubjectKind.GIVER, address="2001:db8:1:2::/64")
    kit.ask(church, giver_email(9301), SubjectKind.GIVER, address="2001:db8:1:2:ffff::1")
    kit.ask(church, giver_email(9302), SubjectKind.GIVER, address="2001:db8:1:3::1")  # another
    assert len(_requests(kit, church.tenant_id)) == per_address + 1


@pytest.mark.parametrize("address", ["not-an-address", "2001:db8::/48", "192.0.2.0/24", ""])
def test_a_client_address_that_is_not_one_is_refused(kit: Kit, address: str) -> None:
    church = kit.church()
    with tenant_tx(kit.pool, church.tenant_id) as conn, pytest.raises(InvalidInput):
        kit.auth.request_link(
            conn, email="giver9400@example.test", kind=SubjectKind.GIVER,
            client_address=address, vault=kit.vault, at=kit.now(),
        )  # fmt: skip


def test_user_links_answer_the_same_for_unknown_emails_and_are_limited(kit: Kit) -> None:
    church = kit.church()
    user_id, email = kit.invite(church)
    kit.request_user_link(church, "officer9999@example.test")  # nobody
    assert kit.sent == []
    assert _bucket_hits(kit, church.tenant_id) == [1, 1]
    per_email = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL].max_hits
    for n in range(per_email + 1):
        kit.request_user_link(church, email, address=f"192.0.2.{n + 50}")
    assert len(kit.sent) == per_email
    assert {s.address for s in kit.sent} == {email}
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        owners = {r[0] for r in conn.execute("select user_id from login_tokens").fetchall()}
    assert owners == {user_id}


def test_a_giver_request_never_finds_a_user_and_the_reverse(kit: Kit) -> None:
    church = kit.church()
    _, email = kit.invite(church)
    kit.request_giver_link(church, email)
    assert kit.sent == []


def test_a_link_across_churches_is_limited_per_email(kit: Kit) -> None:
    """Review auth L5: one address cannot be sent links by every church at once. I1 counts
    this in a ``service_tx`` before ``request_link``."""
    limit = RATE_LIMITS[LimitPurpose.SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES]
    email = giver_email(9500)
    answers = []
    for n in range(limit.max_hits + 1):
        with service_tx(kit.pool) as conn:
            spelled = email.upper() if n % 2 else email
            answers.append(
                kit.auth.link_allowed_across_churches(
                    conn, email=spelled, vault=kit.vault, at=kit.now()
                )
            )
    assert answers == [True] * limit.max_hits + [False]
    with tenant_tx(kit.pool, kit.church().tenant_id) as conn, pytest.raises(InvalidInput):
        kit.auth.link_allowed_across_churches(conn, email=email, vault=kit.vault, at=kit.now())


def test_sign_in_needs_a_churchs_transaction(kit: Kit) -> None:
    with service_tx(kit.pool) as conn, pytest.raises(InvalidInput):
        kit.auth.request_link(
            conn,
            email="giver001@example.test",
            kind=SubjectKind.GIVER,
            client_address="192.0.2.1",
            vault=kit.vault,
            at=kit.now(),
        )
