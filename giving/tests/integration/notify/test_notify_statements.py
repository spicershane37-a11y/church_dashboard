# SPDX-License-Identifier: AGPL-3.0-or-later
"""Year-end statements: the set in PLAN 6.7, totals against the ledger, corrected versions,
nothing sent twice, a sealed copy of exactly what went out."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from giving.contracts.authz import (
    Action,
    Decision,
    DenyReason,
    Effect,
    Field,
    Resource,
    ResourceKind,
)
from giving.contracts.email import OutboxStatus, Recipient, RecipientKind, TemplateKind
from giving.contracts.givers import GiverIdentity
from giving.contracts.ledger import StatementLine
from giving.contracts.provider import MethodKind
from giving.contracts.settings import ChurchProfile
from giving.contracts.vault import SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import FundId, GiftId, GiverId, StatementId
from giving.core.money import Cents
from giving.db.pool import Conn
from giving.db.tx import service_tx
from giving.notify import YearReport, queue_monthly_summary
from giving.notify import repository as repo
from giving.notify.templates import REQUIRED_SENTENCE
from tests.fixtures import factories as f
from tests.fixtures.factories import append_audit_row
from tests.fixtures.strict import allowed_decision
from tests.integration.notify.conftest import Env, build_env
from tests.integration.notify.fakes import VAULT, at_local

pytestmark = pytest.mark.db

JAN_2027 = datetime(2027, 1, 10, 15, 0, tzinfo=UTC)


def issue(env: Env, conn: Conn, year: int = 2026) -> YearReport:
    """The year's run with its full report (``issue_year`` returns only how many queued)."""
    return env.statements.run_year(conn, year, vault=VAULT, at=env.clock.now())


def reissue(env: Env, conn: Conn, giver: GiverId) -> list[int]:
    return env.statements.reissue_for_giver(conn, giver, vault=VAULT, at=env.clock.now())


def may_open(env: Env, statement_id: StatementId, **kwargs: Any) -> Decision:
    """An allowing decision bound to this statement (what I1 gets from ``authz.decide``)."""
    with env.tx() as conn:
        giver = repo.get_statement(conn, statement_id).giver_id
    resource = Resource(ResourceKind.STATEMENT, env.tid, owner_giver_id=giver,
                        ref=str(statement_id))  # fmt: skip
    return allowed_decision(Action.RESEND_STATEMENT, resource=resource, **kwargs)


def ledger_total(conn: Conn, year: int, giver_id: GiverId | None = None) -> int:
    """The year's giving by straight SQL over gifts and adjustments: the independent answer."""
    row = conn.execute(
        "select coalesce(sum(net), 0) from (select g.giver_id,"
        " g.total_cents + coalesce(sum(a.amount_cents), 0) as net"
        " from gifts g left join adjustments a on a.gift_id = g.id"
        " where g.status = 'succeeded' and extract(year from g.effective_date) = %s"
        " group by g.id) per_gift where %s::uuid is null or giver_id = %s::uuid",
        (year, giver_id, giver_id),
    ).fetchone()
    assert row is not None
    return int(row[0])


def latest(conn: Conn, giver_id: GiverId, year: int = 2026) -> repo.StatementRecord:
    return repo.statement_versions(conn, giver_id, year)[-1]


def content_of(env: Env, statement: repo.StatementRecord) -> str:
    return env.sealer.open_text(
        statement.content_sealed, env.tid, SealPurpose.STATEMENT_CONTENT, statement.id
    )


def amounts_in(text: str) -> list[str]:
    return re.findall(r"^[A-Z][a-z]+ \d{1,2}, \d{4}\. (\$[\d,]+\.\d\d)\. ", text, re.MULTILINE)


@pytest.fixture
def year_end(env: Env) -> Env:
    """A church in New York at the end of 2026 with the PLAN 6.7 givers."""
    return env


def test_the_plan_statement_set(year_end: Env) -> None:
    env = year_end
    ny = env.tenancy.time_zone
    with env.tx() as conn:
        general, missions = env.fund(conn), env.fund(conn, "Missions")
        late, bank, refunded, returned, weekly = (env.giver(conn) for _ in range(5))
        # 1. A card gift at 11:50 p.m. on December 31 (church time): 2026, not 2027.
        env.gift(
            conn, late, general, amount=1111, succeeded=at_local(date(2026, 12, 31), 23, 50, ny)
        )
        # 2. A bank gift started December 30, taken January 5: counts on the day it began.
        env.gift(conn, bank, general, amount=2222, method=MethodKind.BANK,
                 initiated=at_local(date(2026, 12, 30), 10, 0, ny),
                 succeeded=at_local(date(2027, 1, 5), 10, 0, ny))  # fmt: skip
        # 3. A gift that will be refunded in the next year.
        to_refund = env.gift(conn, refunded, missions, amount=3333,
                             succeeded=at_local(date(2026, 6, 1), 12, 0, ny))  # fmt: skip
        env.gift(
            conn, refunded, general, amount=4444, succeeded=at_local(date(2026, 7, 1), 12, 0, ny)
        )
        # 4. A bank gift that came back: left off.
        gone = env.gift(conn, returned, general, amount=5555, method=MethodKind.BANK,
                        succeeded=at_local(date(2026, 3, 2), 12, 0, ny))  # fmt: skip
        env.adjust(conn, gone, "return", -5555, at_local(date(2026, 3, 9), 12, 0, ny))
        env.gift(
            conn, returned, general, amount=600, succeeded=at_local(date(2026, 4, 2), 12, 0, ny)
        )
        # 5. 104 weekly gifts, 2025 and 2026.
        first_sunday = date(2025, 1, 5)
        for week in range(104):
            sunday = first_sunday + timedelta(weeks=week)
            env.gift(conn, weekly, general if week % 2 else missions, amount=1000 + week,
                     succeeded=at_local(sunday, 9, 30, ny))  # fmt: skip
        # Too early: the year has not ended in the church's time zone.
        with pytest.raises(Conflict):
            issue(env, conn)
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        report_2026 = issue(env, conn, 2026)
        report_2025 = issue(env, conn, 2025)
        for year, report in ((2026, report_2026), (2025, report_2025)):
            # All statements for a year add up to the year's giving.
            assert report.total_cents == ledger_total(conn, year)
        assert (report_2026.created, report_2026.queued) == (5, 5)
        assert (report_2025.created, report_2025.queued) == (1, 1)
        # Every statement total equals that giver's gifts in the ledger, line by line.
        for giver in (late, bank, refunded, returned, weekly):
            statement = latest(conn, giver)
            assert statement.total_cents == ledger_total(conn, 2026, giver)
            text = content_of(env, statement)
            assert REQUIRED_SENTENCE in text
            assert hashlib.sha256(text.encode()).digest() == statement.content_sha256
            listed = sum(
                int(a.replace("$", "").replace(",", "").replace(".", "")) for a in amounts_in(text)
            )
            assert listed == statement.total_cents
        assert "December 31, 2026. $11.11. General Fund." in content_of(env, latest(conn, late))
        assert not repo.statement_versions(conn, late, 2027)
        assert "December 30, 2026. $22.22. General Fund." in content_of(env, latest(conn, bank))
        returned_text = content_of(env, latest(conn, returned))
        assert "$55.55" not in returned_text
        assert "Total: $6.00 (1 gift)." in returned_text
        weekly_2026 = content_of(env, latest(conn, weekly))
        weekly_2025 = content_of(env, latest(conn, weekly, 2025))
        assert len(amounts_in(weekly_2025)) + len(amounts_in(weekly_2026)) == 104
        assert len(amounts_in(weekly_2025)) == 52
    # Send them all; each once.
    assert env.deliver().sent == 6
    assert env.deliver().sent == 0
    by_address = {m.to_address: m for m in env.sender.sent if "2026" in m.subject}
    assert by_address["giver003@example.test"].kind is TemplateKind.YEAR_END_STATEMENT
    # 3 (continued). The refund arrives in March 2027: a corrected 2026 statement follows.
    env.clock.set(datetime(2027, 3, 3, 15, 0, tzinfo=UTC))
    with env.tx() as conn:
        first = latest(conn, refunded)
        assert first.sent_at is not None
        assert first.delivery == "email"
        assert reissue(env, conn, refunded) == []
        env.adjust(conn, to_refund, "refund", -3333, env.clock.now())
        assert reissue(env, conn, refunded) == [2026]
        corrected = latest(conn, refunded)
        assert corrected.version == 2
        assert corrected.total_cents == ledger_total(conn, 2026, refunded) == 4444
        text = content_of(env, corrected)
        assert "Corrected giving statement for 2026" in text
        assert "$33.33" not in text
        # Running the year again changes nothing more.
        again = issue(env, conn)
        assert (again.created, again.queued, again.unchanged) == (0, 0, 5)
        assert again.total_cents == ledger_total(conn, 2026)
    env.deliver()
    (correction,) = [m for m in env.sender.sent if m.kind is TemplateKind.CORRECTED_STATEMENT]
    assert correction.to_address == "giver003@example.test"
    assert correction.subject.startswith("[DRAFT] Corrected: your 2026 giving statement")
    with env.tx() as conn:
        assert correction.text_body == content_of(env, latest(conn, refunded))
        assert latest(conn, refunded).sent_at == env.clock.now()


def test_a_statement_for_giver_x_holds_only_xs_gifts(env: Env) -> None:
    ny = env.tenancy.time_zone
    with env.tx() as conn:
        fund = env.fund(conn)
        x, y = env.giver(conn), env.giver(conn)
        for i in range(3):
            env.gift(
                conn, x, fund, amount=700 + i, succeeded=at_local(date(2026, 5, 1 + i), 9, 0, ny)
            )
            env.gift(
                conn, y, fund, amount=900 + i, succeeded=at_local(date(2026, 5, 1 + i), 9, 0, ny)
            )
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        issue(env, conn)
        text = content_of(env, latest(conn, x))
    assert "For: Test Giver 001" in text
    assert "Test Giver 002" not in text
    assert amounts_in(text) == ["$7.00", "$7.01", "$7.02"]
    assert "$9.0" not in text


def test_a_changed_email_gets_the_statement_at_the_new_address(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        env.gift(conn, giver, env.fund(conn), succeeded=env.clock.now())
    env.givers.identities[giver] = GiverIdentity("Test Giver 001", "giver901@example.test")
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        issue(env, conn)
    env.deliver()
    (msg,) = env.sender.sent
    assert msg.to_address == "giver901@example.test"


def test_a_version_replaced_before_it_went_out_is_never_sent(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn)
        gift = env.gift(conn, giver, fund, amount=2000, succeeded=env.clock.now())
        env.gift(conn, giver, fund, amount=3000, succeeded=env.clock.now())
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        issue(env, conn)
        env.adjust(conn, gift, "refund", -500, env.clock.now())
        report = issue(env, conn)
        assert (report.created, report.queued) == (1, 1)
        versions = repo.statement_versions(conn, giver, 2026)
        assert [v.version for v in versions] == [1, 2]
    with env.tx() as conn, pytest.raises(Conflict):
        env.statements.mark_printed(conn, versions[0].id, at=env.clock.now())
    # The first version's email was cancelled when the second was made (decision 11).
    assert sorted(statement_emails(env), key=str) == sorted(
        [
            (f"year_end_statement:{versions[0].id}", "cancelled", "statement_superseded"),
            (f"year_end_statement:{versions[1].id}", "queued", None),
        ],
        key=str,
    )
    report = env.deliver()
    assert (report.sent, report.cancelled) == (1, 0)
    (msg,) = env.sender.sent
    assert msg.kind is TemplateKind.YEAR_END_STATEMENT  # nothing had gone out: not "corrected"
    assert "Total: $45.00 (2 gifts)." in msg.text_body
    assert "Corrected" not in msg.text_body
    with env.tx() as conn:
        first, second = repo.statement_versions(conn, giver, 2026)
    assert first.sent_at is None
    assert second.sent_at is not None


def statement_emails(env: Env) -> list[tuple[str, str, str | None]]:
    with env.tx() as conn:
        return [
            (r["dedupe_key"], r["status"], r["last_error_code"])
            for r in env.outbox_rows(conn)
            if "statement" in r["kind"]
        ]


def test_a_version_replaced_while_its_email_is_being_sent_is_cancelled_by_the_sender(
    env: Env,
) -> None:
    """A worker holding the old version's row is skipped by the re-make (``skip locked``);
    the sender then re-reads the versions under the statement lock and cancels it."""
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn), amount=2000, succeeded=env.clock.now())
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        issue(env, conn)
    with env.pool.connection() as holder, holder.transaction():
        holder.execute("select set_config('app.tenant_id', %s, true)", (str(env.tid),))
        holder.execute("select set_config('app.scope', 'tenant', true)")
        holder.execute("select id from outbox_emails for update").fetchall()
        with env.tx() as conn:
            env.adjust(conn, gift, "refund", -500, env.clock.now())
            assert reissue(env, conn, giver) == [2026]
    keys = statement_emails(env)
    assert [status for _, status, _ in keys] == ["queued", "queued"]
    report = env.deliver()
    assert (report.sent, report.cancelled, report.codes) == (1, 1, ["statement_superseded"])
    (msg,) = env.sender.sent
    assert "Total: $15.00 (1 gift)." in msg.text_body


def test_a_statement_whose_gifts_were_all_refunded_before_sending_is_kept_not_sent(
    env: Env,
) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn), amount=2000, succeeded=env.clock.now())
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        issue(env, conn)
        env.adjust(conn, gift, "refund", -2000, env.clock.now())
        report = issue(env, conn)
        assert (report.created, report.queued, report.total_cents) == (1, 0, 0)
    report = env.deliver()
    assert (report.sent, report.cancelled) == (0, 0)
    assert [status for _, status, _ in statement_emails(env)] == ["cancelled"]


def test_givers_with_nothing_to_say_and_erased_givers_get_no_statement(env: Env) -> None:
    with env.tx() as conn:
        fund = env.fund(conn)
        nothing = env.giver(conn)
        env.gift(conn, nothing, fund)  # never succeeded
        erased = env.giver(conn)
        env.gift(conn, erased, fund, succeeded=env.clock.now())
        conn.execute("update givers set status = 'erased' where id = %s", (erased,))
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        report = issue(env, conn)
        assert report.statements == []
        assert env.statements.prepare(conn, erased, 2026, vault=VAULT, at=env.clock.now()) is None
        assert env.statements.prepare(conn, nothing, 2026, vault=VAULT, at=env.clock.now()) is None


def test_statements_need_the_church_profile(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        env.gift(conn, giver, env.fund(conn), succeeded=env.clock.now())
    env.tenancy.profile = ChurchProfile(legal_name="Test Church 001")
    env.clock.set(JAN_2027)
    with env.tx() as conn, pytest.raises(Conflict):
        issue(env, conn)


def test_the_ledger_lines_are_checked(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn)
    bad_lines = [
        [StatementLine(GiftId(uuid4()), date(2025, 12, 31), Cents(100), fund)],
        [StatementLine(GiftId(uuid4()), date(2026, 1, 1), Cents(0), fund)],
        [StatementLine(GiftId(uuid4()), date(2026, 1, 1), Cents(100), FundId(uuid4()))],
    ]
    for lines in bad_lines:
        env.ledger.statement_lines = lambda *_a, _l=lines: _l  # type: ignore[method-assign, misc]
        with env.tx() as conn, pytest.raises(InvalidInput):
            env.statements.prepare(conn, giver, 2026, vault=VAULT, at=env.clock.now())


def made_and_sent(env: Env) -> tuple[GiverId, StatementId]:
    with env.tx() as conn:
        giver = env.giver(conn)
        env.gift(conn, giver, env.fund(conn), succeeded=env.clock.now())
    env.clock.set(JAN_2027)
    with env.tx() as conn:
        (prepared,) = issue(env, conn).statements
    return giver, prepared.statement_id


def test_a_statement_is_printed_once_and_only_its_latest_version(env: Env) -> None:
    giver, statement_id = made_and_sent(env)
    with env.tx() as conn:
        env.statements.mark_printed(conn, statement_id, at=env.clock.now())
        printed = repo.get_statement(conn, statement_id)
        assert (printed.delivery, printed.sent_at) == ("print", env.clock.now())
        with pytest.raises(Conflict):
            env.statements.mark_printed(conn, statement_id, at=env.clock.now())
    # The queued email for it is now not wanted.
    report = env.deliver()
    assert (report.cancelled, report.codes) == (1, ["statement_already_sent"])
    with env.tx() as conn:
        env.gift(conn, giver, env.fund(conn), succeeded=datetime(2026, 6, 1, tzinfo=UTC))
        reissue(env, conn, giver)
        with pytest.raises(Conflict):
            env.statements.mark_printed(conn, statement_id, at=env.clock.now())


def test_printing_is_refused_from_a_transaction_of_no_one_church(env: Env) -> None:
    """Review N13: ``mark_printed`` works only in the statement's own church transaction."""
    _, statement_id = made_and_sent(env)
    with service_tx(env.pool) as conn, pytest.raises(NotFound):
        env.statements.mark_printed(conn, statement_id, at=env.clock.now())
    with env.tx() as conn:
        assert repo.get_statement(conn, statement_id).sent_at is None


def test_a_kept_statement_opens_only_with_a_decision_bound_to_it(env: Env) -> None:
    giver, statement_id = made_and_sent(env)
    env.deliver()
    (msg,) = env.sender.sent
    with env.tx() as conn:
        second = env.giver(conn)
        env.gift(conn, second, env.fund(conn), succeeded=datetime(2026, 6, 1, tzinfo=UTC))
        env.gift(conn, giver, env.fund(conn), succeeded=datetime(2025, 6, 1, tzinfo=UTC))
        issue(env, conn)
        issue(env, conn, 2025)
        another = latest(conn, second).id
        own_other_year = latest(conn, giver, 2025).id
    with env.tx() as conn:
        assert (
            env.statements.open_statement(
                conn, statement_id, decision=may_open(env, statement_id), vault=VAULT
            )
            == msg.text_body
        )
        for decision in (
            Decision(Effect.DENY, deny_reason=DenyReason.NOT_OWNER),
            may_open(env, statement_id, redact=frozenset({Field.INDIVIDUAL_AMOUNT})),
            may_open(env, statement_id, redact=frozenset({Field.GIVER_NAME})),
            may_open(env, another),  # made for another giver's statement (decision 14)
            may_open(env, own_other_year),  # the same giver, but another statement
            allowed_decision(tenant_id=env.tid),  # a giver record, not this statement
        ):
            with pytest.raises(PermissionDenied):
                env.statements.open_statement(conn, statement_id, decision=decision, vault=VAULT)


def test_a_statement_email_goes_only_to_its_own_giver(env: Env) -> None:
    _, statement_id = made_and_sent(env)
    with env.tx() as conn:
        other = env.giver(conn)
        with pytest.raises(PermissionDenied):
            env.outbox(conn, kind=TemplateKind.YEAR_END_STATEMENT,
                       recipient=Recipient(RecipientKind.GIVER, giver_id=other),
                       params={"statement_id": str(statement_id)}, vault=VAULT,
                       at=env.clock.now())  # fmt: skip


def test_another_church_cannot_see_or_open_a_statement(env: Env) -> None:
    _, statement_id = made_and_sent(env)
    other = build_env(env.pool, env.clock)
    with other.tx() as conn:
        with pytest.raises(NotFound):
            other.statements.open_statement(
                conn, statement_id, decision=may_open(env, statement_id), vault=VAULT
            )
        assert conn.execute("select count(*) from statements").fetchone() == (0,)


def test_the_monthly_summary_carries_the_chain_head(env: Env) -> None:
    with env.tx() as conn:
        env.user(conn, 1)  # its officer role is logged (role_grant, migration 0002)
        [(first,)] = conn.execute("select coalesce(max(seq), 0) from audit_log").fetchall()
        assert queue_monthly_summary(env.outbox, conn, "2026-10", vault=VAULT, at=env.clock.now())
        for n in range(3):
            append_audit_row(conn, env.tid, env.clock, subject_id=f"n{n}")
        seq, head = conn.execute(
            "select seq, hash from audit_log order by seq desc limit 1"
        ).fetchone()  # type: ignore[misc]
        assert queue_monthly_summary(env.outbox, conn, "2026-11", vault=VAULT, at=env.clock.now())
        assert (
            queue_monthly_summary(env.outbox, conn, "2026-11", vault=VAULT, at=env.clock.now())
            is None
        )
    env.deliver()
    october = next(m for m in env.sender.sent if "October" in m.subject)
    november = next(m for m in env.sender.sent if "November" in m.subject)
    assert f"Latest entry number: {first}." in october.text_body
    assert f"Latest entry number: {seq}." in november.text_body
    assert bytes(head).hex() in november.text_body
    assert env.statuses() == [OutboxStatus.SENT, OutboxStatus.SENT]


def test_the_statements_fixture_row_is_a_church_row(env: Env) -> None:
    """``populate_church`` writes a statement and an outbox row; notify reads them like its own."""
    populated = f.populate_church(env.pool, env.clock)
    other = build_env(env.pool, env.clock)
    other.church = populated.church
    with other.tx() as conn:
        (statement,) = repo.statements_for_giver(conn, populated.giver_id)
        assert statement.year == 2026
        assert statement.version == 1
