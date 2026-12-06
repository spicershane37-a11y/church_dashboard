# SPDX-License-Identifier: AGPL-3.0-or-later
"""Statements after the review (decision 11; review notify N1-N4, N10, N14; contract-gaps
77, 78; removals M2 and M16)."""

from __future__ import annotations

import threading
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from giving.contracts.audit import canonical_json
from giving.contracts.email import RecipientKind, TemplateKind
from giving.contracts.ledger import StatementLine
from giving.contracts.provider import MethodKind
from giving.contracts.settings import ChurchProfile
from giving.contracts.vault import SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId
from giving.db.pool import Conn
from giving.notify import YearReport, iso_week, queue_weekly_digest
from giving.notify import repository as repo
from giving.notify.delivery import MAX_TRIES
from tests.fixtures import factories as f
from tests.fixtures.strict import StrictAudit
from tests.integration.notify.conftest import Env
from tests.integration.notify.fakes import VAULT, at_local

pytestmark = pytest.mark.db

T = TemplateKind
JAN_2027 = datetime(2027, 1, 10, 15, 0, tzinfo=UTC)


def run_year(env: Env, conn: Conn, year: int = 2026, **kwargs: Any) -> YearReport:
    return env.statements.run_year(conn, year, vault=VAULT, at=env.clock.now(), **kwargs)


def versions(env: Env, giver: GiverId, year: int = 2026) -> list[repo.StatementRecord]:
    with env.tx() as conn:
        return repo.statement_versions(conn, giver, year)


def text_of(env: Env, statement: repo.StatementRecord) -> str:
    return env.sealer.open_text(
        statement.content_sealed, env.tid, SealPurpose.STATEMENT_CONTENT, statement.id
    )


def emails(env: Env) -> list[tuple[str, str]]:
    with env.tx() as conn:
        return [(r["dedupe_key"], r["status"]) for r in env.outbox_rows(conn)]


def two_gifts(env: Env) -> tuple[GiverId, Any]:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn)
        first = env.gift(conn, giver, fund, amount=2000, succeeded=env.clock.now())
        env.gift(conn, giver, fund, amount=3000, succeeded=env.clock.now())
    return giver, first


# --- N1, M16: a refund while the statement is queued -----------------------------------------


def test_a_refund_while_the_statement_is_queued_is_corrected_before_it_goes(env: Env) -> None:
    """Review N1 (E2): issued with ``send_after`` for the steward's dry run, refunded the
    next day. The re-issue makes version 2 and cancels version 1's email; only $30.00 goes."""
    giver, first = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        assert run_year(env, conn, send_after=env.clock.now() + timedelta(days=7)).queued == 1
    env.clock.advance(timedelta(days=1))
    with env.tx() as conn:
        env.adjust(conn, first, "refund", -2000, env.clock.now())
        assert env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now()) == [
            2026
        ]
    v1, v2 = versions(env, giver)
    assert (v1.total_cents, v2.total_cents) == (5000, 3000)
    assert emails(env) == [
        (f"year_end_statement:{v1.id}", "cancelled"),
        (f"year_end_statement:{v2.id}", "queued"),
    ]
    env.clock.advance(timedelta(days=7))
    env.deliver()
    (msg,) = env.sender.sent
    assert msg.kind is T.YEAR_END_STATEMENT  # nothing had gone out: not a correction
    assert "Total: $30.00 (1 gift)." in msg.text_body
    with env.tx() as conn:  # a second re-issue with nothing new makes nothing
        assert env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now()) == []


# --- N2: not before the year has settled; late gifts re-issue ------------------------------


def test_statements_wait_while_a_gift_of_the_year_has_not_settled(env: Env) -> None:
    """Review N2 (E3): a bank gift begun December 30 is still processing on January 1."""
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn)
        env.gift(conn, giver, fund, amount=1000, succeeded=env.clock.now())
        pending = env.gift(conn, giver, fund, amount=2222)
        f.move_gift(conn, pending, "processing", env.clock, reason="processor_accepted")
    env.clock.set(datetime(2027, 1, 1, 5, 5, tzinfo=UTC))
    with env.tx() as conn, pytest.raises(Conflict, match="not settled"):
        run_year(env, conn)
    with env.tx() as conn:
        assert repo.statements_for_giver(conn, giver) == []
        f.move_gift(conn, pending, "failed", env.clock, reason="payment_failed")
        assert run_year(env, conn).queued == 1


def test_a_gift_that_succeeds_into_an_issued_year_re_issues_it(env: Env) -> None:
    """Review N2, contract-gaps 78: the daily ``reissue_all`` finds a gift that succeeded
    into 2026 after the statements went out, for a giver who had one and one who had none."""
    with env.tx() as conn:
        had, had_none = env.giver(conn), env.giver(conn)
        fund = env.fund(conn)
        env.gift(conn, had, fund, amount=1000, succeeded=env.clock.now())
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    env.deliver()
    with env.tx() as conn:
        ny = env.tenancy.time_zone
        for giver in (had, had_none):
            env.gift(conn, giver, fund, amount=2222, method=MethodKind.BANK,
                     initiated=at_local(date(2026, 12, 30), 10, 0, ny),
                     succeeded=at_local(date(2027, 1, 12), 10, 0, ny))  # fmt: skip
        (report,) = env.statements.reissue_all(conn, vault=VAULT, at=env.clock.now())
        assert (report.year, report.created, report.queued) == (2026, 2, 2)
        again = env.statements.reissue_all(conn, vault=VAULT, at=env.clock.now())
        assert [(r.created, r.queued, r.unchanged) for r in again] == [(0, 0, 2)]
    env.deliver()
    kinds = {m.to_address: m.kind for m in env.sender.sent[1:]}
    assert kinds == {
        "giver001@example.test": T.CORRECTED_STATEMENT,
        "giver002@example.test": T.YEAR_END_STATEMENT,
    }
    corrected = versions(env, had)[-1]
    assert "Total: $32.22 (2 gifts)." in text_of(env, corrected)
    assert "A gift was added, refunded or returned" in text_of(env, corrected)


# --- M2: the year is the church's -----------------------------------------------------------


def test_the_year_ends_in_the_churchs_zone_not_utc(env: Env) -> None:
    """Removal M2: at 11 p.m. on December 31 in New York it is already 2027 in UTC."""
    with env.tx() as conn:
        env.gift(conn, env.giver(conn), env.fund(conn), succeeded=env.clock.now())
    env.clock.set(at_local(date(2026, 12, 31), 23, 0, env.tenancy.time_zone))
    assert env.clock.now().astimezone(UTC).year == 2027
    with env.tx() as conn, pytest.raises(Conflict, match="ended"):
        run_year(env, conn)
    env.clock.advance(timedelta(hours=1))
    with env.tx() as conn:
        assert run_year(env, conn).queued == 1


# --- N3: a re-make and a delivery take turns ------------------------------------------------


def test_a_re_make_and_a_delivery_of_the_same_year_never_send_two_statements(env: Env) -> None:
    """Review N3 (E9). The worker has claimed version 1's email and waits for the (giver,
    year) lock, which the re-make holds; once the re-make commits, the worker reads the
    versions again, cancels version 1 and sends only version 2."""
    giver, first = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    results: list[Any] = []
    with env.tx() as conn:
        repo.lock_statement(conn, env.tid, giver, 2026)
        worker = threading.Thread(target=lambda: results.append(env.deliver()))
        worker.start()
        _wait_for_lock_waiter(env)
        env.adjust(conn, first, "refund", -500, env.clock.now())
        assert env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now()) == [
            2026
        ]
    worker.join(10)
    (report,) = results
    assert (report.sent, report.cancelled, report.codes) == (1, 1, ["statement_superseded"])
    (msg,) = env.sender.sent
    assert "Total: $45.00 (2 gifts)." in msg.text_body
    v1, v2 = versions(env, giver)
    assert (v1.sent_at, v2.sent_at is not None) == (None, True)


def test_a_re_make_waits_while_a_sender_holds_the_year(env: Env) -> None:
    """Review N3, the other way round: while a worker is sending version 1 (it holds the
    (giver, year) lock), a re-make waits, and then sees version 1 as sent, so the new
    version is marked a correction."""
    giver, first = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
        env.adjust(conn, first, "refund", -500, env.clock.now())
    made: list[list[int]] = []

    def re_make() -> None:
        with env.tx() as conn:
            made.append(
                env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now())
            )

    with env.tx() as sender:
        repo.lock_statement(sender, env.tid, giver, 2026)
        worker = threading.Thread(target=re_make)
        worker.start()
        _wait_for_lock_waiter(env)
        assert made == []  # still waiting for the sender
        (v1,) = repo.statement_versions(sender, giver, 2026)
        repo.mark_statement_sent(sender, v1.id, at=env.clock.now(), delivery="print",
                                 outbox_id=None)  # fmt: skip
    worker.join(10)
    assert made == [[2026]]
    _, v2 = versions(env, giver)
    assert "Corrected giving statement for 2026" in text_of(env, v2)


def _wait_for_lock_waiter(env: Env) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        with env.pool.connection() as conn:
            waiting = conn.execute(
                "select count(*) from pg_locks where locktype = 'advisory' and not granted"
            ).fetchone()
        if waiting and waiting[0]:
            return
        time.sleep(0.02)
    raise AssertionError("the worker never waited for the statement lock")


def test_a_print_and_an_email_never_both_go_out(env: Env, monkeypatch: Any) -> None:
    """Review N10: if marking the version sent finds it already gone out, the email is
    cancelled, not sent."""
    giver, _ = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    monkeypatch.setattr(repo, "mark_statement_sent", lambda *_a, **_k: False)
    report = env.deliver()
    assert (report.sent, report.cancelled, report.codes) == (0, 1, ["statement_already_sent"])
    assert env.sender.sent == []
    assert versions(env, giver)[0].sent_at is None


# --- N4: never abandoned -------------------------------------------------------------------


def test_a_statement_email_given_up_is_alerted_and_queued_again(env: Env) -> None:
    """Review N4 (E10): five sender failures, then the officers are told and the next run
    queues it again under ``:t2``; it goes out once."""
    giver, _ = two_gifts(env)
    with env.tx() as conn:
        env.user(conn, 1)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    env.sender.fail_next = MAX_TRIES
    for _ in range(MAX_TRIES):
        env.deliver()
        env.clock.advance(timedelta(hours=3))
    (statement,) = versions(env, giver)
    assert statement.sent_at is None
    (alert,) = [m for m in env.sender.sent if m.kind is T.OFFICER_ALERT]
    assert "A statement was not sent" in alert.subject
    assert f"About: {statement.id}." in alert.text_body
    with env.tx() as conn:
        assert run_year(env, conn).queued == 1
        assert run_year(env, conn).queued == 0  # queued once
    env.deliver()
    sent = [m for m in env.sender.sent if m.kind is T.YEAR_END_STATEMENT]
    assert [m.dedupe_key for m in sent] == [f"year_end_statement:{statement.id}:t2"]
    assert versions(env, giver)[0].sent_at is not None
    with env.tx() as conn:
        assert run_year(env, conn).queued == 0


# --- N14: one giver never stops the others --------------------------------------------------


def broken_lines_for(env: Env, bad: GiverId) -> None:
    real = env.ledger.statement_lines

    def lines(conn: Conn, giver_id: GiverId, year: int) -> list[StatementLine]:
        if giver_id == bad:
            raise InvalidInput("a damaged ledger line")
        return real(conn, giver_id, year)

    env.ledger.statement_lines = lines  # type: ignore[method-assign]


@pytest.mark.parametrize("in_turns", [False, True])
def test_one_givers_failure_does_not_stop_the_year(env: Env, in_turns: bool) -> None:
    with env.tx() as conn:
        env.user(conn, 1)
        fund = env.fund(conn)
        givers = [env.giver(conn) for _ in range(3)]
        for giver in givers:
            env.gift(conn, giver, fund, succeeded=env.clock.now())
    broken_lines_for(env, givers[1])
    env.clock.set(JAN_2027)
    if in_turns:
        report = env.statements.issue_year_in_turns(
            env.pool, env.tid, 2026, vault=VAULT, at=env.clock.now()
        )
    else:
        with env.tx() as conn:
            report = run_year(env, conn)
    assert (report.created, report.queued, report.failed) == (2, 2, [givers[1]])
    with env.tx() as conn:
        found = conn.execute(
            "select kind, subject_id, tries, last_error_code from stuck_items"
        ).fetchall()
        alert = [r for r in env.outbox_rows(conn) if r["kind"] == "officer_alert"]
    assert found == [("statement", f"{givers[1]}:2026", 1, "invalid_input")]
    assert len(alert) == 1
    assert str(givers[1]) in alert[0]["dedupe_key"]
    # Mended: the next run makes it and clears the stuck item.
    env.ledger.statement_lines = type(env.ledger).statement_lines.__get__(env.ledger)  # type: ignore[method-assign]
    with env.tx() as conn:
        again = run_year(env, conn)
        assert (again.created, again.queued, again.failed) == (1, 1, [])
        (status,) = conn.execute("select status from stuck_items").fetchone()  # type: ignore[misc]
    assert status == "resolved"


def test_a_failure_whose_alert_also_fails_is_still_recorded(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        env.gift(conn, giver, env.fund(conn), succeeded=env.clock.now())
    broken_lines_for(env, giver)
    env.clock.set(JAN_2027)
    env.statements._outbox = _RefusingOutbox()  # type: ignore[assignment]
    with env.tx() as conn:
        assert run_year(env, conn).failed == [giver]
        found = sorted(r[0] for r in conn.execute("select subject_id from stuck_items"))
    assert found == [f"{giver}:2026", f"{giver}:2026:alert"]


class _RefusingOutbox:
    def __call__(self, *_a: Any, **_k: Any) -> Any:
        raise PermissionDenied("no alert today")


def test_the_year_is_checked_before_any_giver_is_visited_in_turns(env: Env) -> None:
    with pytest.raises(Conflict):
        env.statements.issue_year_in_turns(env.pool, env.tid, 2026, vault=VAULT, at=env.clock.now())


def test_issue_year_returns_how_many_were_queued(env: Env) -> None:
    two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        assert env.statements.issue_year(conn, 2026, vault=VAULT, at=env.clock.now()) == 1
        assert env.statements.issue_year(conn, 2026, vault=VAULT, at=env.clock.now()) == 0


# --- Resending (contract-gaps 77) -----------------------------------------------------------


def resend_entry(
    env: Env, conn: Conn, statement_id: object, *, action: str = "resend_statement"
) -> int:
    """The steward's entry, as I1 writes it through the audit writer (``append_audit``)."""
    data = canonical_json({"statement_id": str(statement_id), "year": 2026})
    row = conn.execute(
        "select seq from append_audit(%s, %s, 'user', %s, %s, 'statement', %s,"
        " 'resend_statement', null, %s)",
        (env.tid, env.clock.now(), str(uuid4()), action, str(statement_id), data),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_a_steward_resends_the_latest_version_once_per_recorded_request(env: Env) -> None:
    giver, first = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    env.deliver()
    with env.tx() as conn:
        (v1,) = repo.statement_versions(conn, giver, 2026)
        env.adjust(conn, first, "refund", -2000, env.clock.now())
        env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now())
    env.deliver()  # the corrected version's own email
    with env.tx() as conn:
        seq = resend_entry(env, conn, v1.id)
        made = env.statements.resend_statement(
            conn, str(v1.id), audit_seq=seq, vault=VAULT, at=env.clock.now()
        )
        assert made is not None
        again = env.statements.resend_statement(
            conn, str(v1.id), audit_seq=seq, vault=VAULT, at=env.clock.now()
        )
        assert again is None
    env.deliver()
    copies = [m for m in env.sender.sent if m.kind is T.STATEMENT_RESEND]
    corrected = [m for m in env.sender.sent if m.kind is T.CORRECTED_STATEMENT]
    (copy,) = copies
    assert copy.subject.startswith("[DRAFT] A copy of your 2026 giving statement")
    assert "Total: $30.00 (1 gift)." in copy.text_body  # the latest version
    (correction,) = corrected  # its own email went first; the copy is the steward's extra
    assert correction.text_body == copy.text_body
    _, v2 = versions(env, giver)
    assert v2.sent_at is not None


def test_a_resend_needs_its_own_entry_in_the_record(env: Env) -> None:
    giver, _ = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
        (v1,) = repo.statement_versions(conn, giver, 2026)
        other = resend_entry(env, conn, v1.id, action="look_up_giver")
        with pytest.raises(PermissionDenied):
            env.statements.resend_statement(conn, str(v1.id), audit_seq=other, vault=VAULT,
                                            at=env.clock.now())  # fmt: skip
        with pytest.raises(NotFound):
            env.statements.resend_statement(conn, str(v1.id), audit_seq=99_999, vault=VAULT,
                                            at=env.clock.now())  # fmt: skip


def test_a_resend_of_a_version_not_yet_sent_marks_it_sent(env: Env) -> None:
    giver, _ = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn, send_after=env.clock.now() + timedelta(days=7))
        (v1,) = repo.statement_versions(conn, giver, 2026)
        seq = resend_entry(env, conn, v1.id)
        env.statements.resend_statement(conn, str(v1.id), audit_seq=seq, vault=VAULT,
                                        at=env.clock.now())  # fmt: skip
    env.deliver()
    assert [m.kind for m in env.sender.sent] == [T.STATEMENT_RESEND]
    env.clock.advance(timedelta(days=8))
    report = env.deliver()
    assert (report.sent, report.codes) == (0, ["statement_already_sent"])


# --- The weekly digest (decision 17) --------------------------------------------------------


def test_the_weekly_digest_sends_the_head_once_a_week_and_records_it(env: Env) -> None:
    audit = StrictAudit()
    with env.tx() as conn:
        env.user(conn, 1)
        env.user(conn, 2)
        seq, digest = conn.execute(
            "select seq, hash from audit_log order by seq desc limit 1"
        ).fetchone()  # type: ignore[misc]
        week = iso_week(date(2026, 12, 1))
        assert week == "2026-W49"
        made = queue_weekly_digest(env.outbox, conn, week, audit=audit, vault=VAULT,
                                   at=env.clock.now())  # fmt: skip
        assert made is not None
        assert queue_weekly_digest(env.outbox, conn, week, audit=audit, vault=VAULT,
                                   at=env.clock.now()) is None  # fmt: skip
    assert [(e.action, dict(e.data)) for e in audit.entries] == [
        ("audit.head_sent", {"head_seq": seq})
    ]
    assert env.deliver().sent == 3
    for msg in env.sender.sent:
        assert msg.kind is T.AUDIT_DIGEST
        assert f"Latest entry number: {seq}." in msg.text_body
        assert bytes(digest).hex() in msg.text_body
    # The officers and the contact address (CONFIRM N4: a copy outside the officers' hands).
    assert {m.to_address for m in env.sender.sent} == {
        f.user_email(1), f.user_email(2), env.tenancy.profile.contact_email
    }  # fmt: skip


def test_an_empty_record_gives_a_digest_of_zero(env: Env) -> None:
    with env.tx() as conn:
        queue_weekly_digest(env.outbox, conn, "2026-W49", audit=StrictAudit(), vault=VAULT,
                            at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert "Latest entry number: 0." in msg.text_body
    assert msg.to_address == env.tenancy.profile.contact_email  # no officer (decision 27)
    assert RecipientKind.OFFICERS.value == "officers"


def test_a_re_issue_waits_for_the_churchs_details(env: Env) -> None:
    giver, _ = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
    env.tenancy.profile = ChurchProfile(legal_name="Test Church 001")
    with env.tx() as conn, pytest.raises(Conflict, match="details"):
        env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now())


def test_an_erased_giver_is_never_re_issued(env: Env) -> None:
    giver, first = two_gifts(env)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        run_year(env, conn)
        env.adjust(conn, first, "refund", -2000, env.clock.now())
        conn.execute("update givers set status = 'erased' where id = %s", (giver,))
        assert env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now()) == []
        (report,) = env.statements.reissue_all(conn, vault=VAULT, at=env.clock.now())
        assert (report.created, report.queued, report.statements) == (0, 0, [])
    assert len(versions(env, giver)) == 1
