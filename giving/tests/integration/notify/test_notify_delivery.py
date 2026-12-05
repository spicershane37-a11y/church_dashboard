# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sending: each email once, rendered from the current rows, tokens wiped, failures kept."""

from __future__ import annotations

import io
import json
import threading
from dataclasses import replace
from datetime import date, timedelta
from typing import Any
from uuid import uuid4

import pytest

from giving.contracts.email import (
    OutboxStatus,
    OutgoingEmail,
    Recipient,
    RecipientKind,
    TemplateKind,
)
from giving.contracts.settings import ChurchProfile
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.contracts.vault import SealPurpose
from giving.core.errors import GivingError
from giving.core.ids import OutboxEmailId, TenantId
from giving.notify import ConsoleSender, Delivery, DeliveryReport
from giving.notify import repository as repo
from giving.notify.delivery import MAX_TRIES, RETRY_AFTER, WAIT_FOR_PROFILE, mask_address
from giving.notify.templates import DRAFT_LINE, SUBJECT_PREFIX, TEMPLATE_VERSIONS
from tests.fixtures import factories as f
from tests.integration.notify.conftest import Env
from tests.integration.notify.fakes import VAULT, params_of

pytestmark = pytest.mark.db

T = TemplateKind
TOKEN = "TOKENtokenTOKENtokenTOKENtokenTOKENtoken123"


def to_giver(giver: object) -> Recipient:
    return Recipient(RecipientKind.GIVER, giver_id=giver)  # type: ignore[arg-type]


def queue_receipt(env: Env, *, succeeded: bool = True) -> tuple[Any, Any]:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn), amount=12345,
                        succeeded=env.clock.now() if succeeded else None)  # fmt: skip
        env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
                   params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now())  # fmt: skip
    return giver, gift


def only_row(env: Env) -> dict[str, Any]:
    """The one email that is not an officer alert (a given-up email raises one, R1)."""
    with env.tx() as conn:
        (row,) = [r for r in env.outbox_rows(conn) if r["kind"] != "officer_alert"]
    return row


def alerts(env: Env) -> list[dict[str, Any]]:
    """The officer alerts queued, with their parameters opened."""
    with env.tx() as conn:
        rows = [r for r in env.outbox_rows(conn) if r["kind"] == "officer_alert"]
    return [
        {**r, "params": params_of(env.sealer, env.tid, bytes(r["params_sealed"]))} for r in rows
    ]


def test_a_receipt_is_sent_once_from_the_current_rows(env: Env) -> None:
    with env.tx() as conn:
        env.fund(conn, "Building Fund")  # listed before the gift's own fund
    _giver, gift = queue_receipt(env)
    report = env.deliver()
    assert (report.sent, report.failed, report.waiting) == (1, 0, 0)
    (msg,) = env.sender.sent
    assert msg.to_address == "giver001@example.test"
    assert msg.kind is T.GIFT_RECEIPT
    assert msg.dedupe_key == f"gift_receipt:{gift}"
    assert msg.subject.startswith(SUBJECT_PREFIX)
    assert msg.text_body.startswith(DRAFT_LINE)
    assert "Amount: $123.45. Fund: General Fund. Paid by: card." in msg.text_body
    assert "Date: December 1, 2026." in msg.text_body
    assert f"/c/test/{env.tid}/manage" in msg.text_body
    row = only_row(env)
    assert row["status"] == "sent"
    assert row["sent_at"] == env.clock.now()
    assert row["tries"] == 1
    # Run again, and again later: nothing more is sent.
    assert env.deliver().sent == 0
    env.clock.advance(timedelta(days=3))
    assert env.deliver().sent == 0
    assert len(env.sender.sent) == 1


def test_an_email_waits_for_its_time(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn), succeeded=env.clock.now())
        env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
                   params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now(),
                   send_after=env.clock.now() + timedelta(hours=2))  # fmt: skip
    assert env.deliver().sent == 0
    env.clock.advance(timedelta(hours=2))
    assert env.deliver().sent == 1


def test_no_receipt_is_rendered_before_the_church_profile_is_complete(env: Env) -> None:
    complete = env.tenancy.profile
    env.tenancy.profile = ChurchProfile(legal_name="Test Church 001")
    queue_receipt(env)
    report = env.deliver()
    assert (report.sent, report.waiting, report.codes) == (0, 1, ["profile_incomplete"])
    row = only_row(env)
    assert row["status"] == "queued"
    assert row["tries"] == 0
    assert row["last_error_code"] == "profile_incomplete"
    assert row["send_after"] == env.clock.now() + WAIT_FOR_PROFILE
    assert env.sender.sent == []
    env.tenancy.profile = complete
    assert env.deliver().sent == 0  # not due again yet
    env.clock.advance(WAIT_FOR_PROFILE)
    assert env.deliver().sent == 1


def test_a_receipt_for_a_gift_that_has_not_succeeded_is_given_up_and_alerted(env: Env) -> None:
    """Review M7: the gift carries a date (a bank gift dated by its start while it is still
    processing), so only the status check stops the receipt. R1: the officers are told."""
    _, gift = queue_receipt(env, succeeded=False)
    with env.tx() as conn:
        f.move_gift(conn, gift, "processing", env.clock, reason="processor_accepted")
        conn.execute(
            "update gifts set method_kind = 'bank', effective_date = %s where id = %s",
            (date(2026, 12, 1), gift),
        )
    report = env.deliver()
    assert (report.failed, report.codes) == (1, ["gift_not_succeeded"])
    row = only_row(env)
    assert row["status"] == "failed"
    assert row["sent_at"] is None
    (alert,) = alerts(env)
    assert alert["params"] == {"alert": "item_set_aside", "subject_id": str(row["id"]),
                               "day": "2026-12-01"}  # fmt: skip
    # No officer: the church's contact address gets it (decision 27), and it was sent.
    assert alert["dedupe_key"].endswith(":contact")
    (msg,) = env.sender.sent
    assert msg.kind is T.OFFICER_ALERT
    assert msg.to_address == env.tenancy.profile.contact_email
    assert "Thank you" not in msg.text_body


@pytest.mark.parametrize("error", [GivingError, OSError, RuntimeError, KeyError])
def test_a_sender_that_fails_is_tried_again_then_given_up_and_alerted(
    env: Env, error: type[Exception]
) -> None:
    """Any exception from the sender counts (review N7), each try is recorded in
    ``stuck_items``, and the officers are told once the email is given up (R1)."""
    with env.tx() as conn:
        env.user(conn, 1)
    queue_receipt(env)
    env.sender.fail_next = MAX_TRIES
    env.sender.fail_with = error
    for tries in range(1, MAX_TRIES):
        report = env.deliver()
        assert report.waiting == 1
        row = only_row(env)
        assert (row["status"], row["tries"], row["last_error_code"]) == (
            "queued",
            tries,
            "send_failed",
        )
        assert row["send_after"] == env.clock.now() + RETRY_AFTER * 2 ** (tries - 1)
        assert stuck(env, row["id"]) == (tries, "failing")
        env.clock.set(row["send_after"])
    report = env.deliver()
    assert report.failed == 1
    row = only_row(env)
    assert (row["status"], row["tries"]) == ("failed", MAX_TRIES)
    assert stuck(env, row["id"]) == (MAX_TRIES, "set_aside")
    (alert,) = alerts(env)
    assert alert["params"]["alert"] == "item_set_aside"
    assert alert["params"]["subject_id"] == str(row["id"])
    assert alert["dedupe_key"].endswith(str(alert_officer(env)))
    assert [m.kind for m in env.sender.sent] == [T.OFFICER_ALERT]
    env.clock.advance(timedelta(days=1))
    assert env.deliver().sent == 0
    assert [m.kind for m in env.sender.sent] == [T.OFFICER_ALERT]


def stuck(env: Env, subject: object) -> tuple[int, str] | None:
    with env.tx() as conn:
        row = conn.execute(
            "select tries, status from stuck_items where subject_id = %s", (str(subject),)
        ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


def alert_officer(env: Env) -> object:
    with env.tx() as conn:
        (user,) = conn.execute("select id from users").fetchone()  # type: ignore[misc]
    return user


def test_a_sender_that_recovers_sends_once(env: Env) -> None:
    queue_receipt(env)
    env.sender.fail_next = 1
    env.deliver()
    env.clock.advance(RETRY_AFTER)
    assert env.deliver().sent == 1
    assert only_row(env)["tries"] == 2
    assert len(env.sender.sent) == 1


def queue_link(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        token_id = env.login_token(conn, giver_id=giver)
        env.outbox(conn, kind=T.GIVER_SIGN_IN_LINK, recipient=to_giver(giver),
                   params={"login_token_id": token_id, "token": TOKEN}, vault=VAULT,
                   at=env.clock.now())  # fmt: skip


def wiped(env: Env) -> bool:
    return params_of(env.sealer, env.tid, bytes(only_row(env)["params_sealed"])) == {}


def test_a_sign_in_links_token_is_wiped_once_sent(env: Env) -> None:
    queue_link(env)
    assert not wiped(env)
    env.deliver()
    (msg,) = env.sender.sent
    assert f"/sign-in/giver/{TOKEN}" in msg.text_body
    assert "It works once, for 15 minutes." in msg.text_body
    assert wiped(env)


def test_a_sign_in_link_past_its_lifetime_is_never_sent_and_its_token_is_wiped(env: Env) -> None:
    queue_link(env)
    env.clock.advance(timedelta(minutes=16))
    report = env.deliver()
    assert (report.cancelled, report.codes) == (1, ["link_expired"])
    assert only_row(env)["status"] == "cancelled"
    assert env.sender.sent == []
    assert wiped(env)


def test_a_sign_in_link_given_up_has_its_token_wiped(env: Env) -> None:
    queue_link(env)
    env.sender.fail_next = MAX_TRIES
    for _ in range(2):  # 5, then 10 minutes later: still queued, token still there
        assert env.deliver().waiting == 1
        assert not wiped(env)
        env.clock.set(only_row(env)["send_after"])
    env.clock.advance(timedelta(minutes=1))
    report = env.deliver()  # the next try falls after the link's 15 minutes
    assert report.cancelled == 1
    assert report.codes[-1] == "link_expired"
    assert env.sender.sent == []
    assert wiped(env)


def test_a_users_sign_in_link(env: Env) -> None:
    with env.tx() as conn:
        user = env.user(conn, 1, officer=False)
        token_id = env.login_token(conn, user_id=user)
        env.outbox(conn, kind=T.USER_SIGN_IN_LINK,
                   recipient=Recipient(RecipientKind.USER, user_id=user),
                   params={"login_token_id": token_id, "token": TOKEN}, vault=VAULT,
                   at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert msg.to_address == f.user_email(1)
    assert f"/sign-in/user/{TOKEN}" in msg.text_body
    assert "authenticator" in msg.text_body
    assert wiped(env)


def test_every_giver_notice_renders_from_its_rows(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn, "Missions")
        schedule = f.insert_active_schedule(
            conn, env.tid, giver, fund, env.clock, amount_cents=2500
        )
        env.ledger.authorization_texts[schedule.auth_id] = "I, Test Giver 001, agree.\n"
        gift = env.gift(conn, giver, fund, amount=2500, schedule_id=schedule.schedule_id,
                        due_date=f.START_DATE)  # fmt: skip
        attempt = env.attempt(conn, gift)
        conn.execute("update gift_attempts set status = 'failed', finished_at = %s,"
                     " failure_code = 'insufficient_funds' where id = %s",
                     (env.clock.now(), attempt))  # fmt: skip
        f.move_gift(conn, gift, "failed", env.clock, reason="payment_failed", attempt_id=attempt)
        conn.execute(
            "update gifts set next_attempt_on = %s where id = %s", (date(2027, 1, 4), gift)
        )
        sid, aid = str(schedule.schedule_id), str(schedule.auth_id)
        for kind, params in [
            (T.SCHEDULE_CONFIRMATION, {"schedule_id": sid, "authorization_id": aid}),
            (T.SCHEDULE_CHANGED, {"schedule_id": sid, "authorization_id": aid}),
            (T.GIFT_FAILED, {"gift_id": str(gift), "attempt_id": str(attempt),
                             "failure_code": "insufficient_funds"}),
            (T.PAYMENT_METHOD_BLOCKED, {"payment_method_id": str(schedule.pm_id),
                                        "failure_code": "expired_card"}),
            (T.SCHEDULE_CANCELLED, {"schedule_id": sid}),
        ]:  # fmt: skip
            env.outbox(conn, kind=kind, recipient=to_giver(giver), params=params, vault=VAULT,
                       at=env.clock.now())  # fmt: skip
            env.clock.advance(timedelta(seconds=1))
    assert env.deliver().sent == 5
    by_kind = {m.kind: m.text_body for m in env.sender.sent}
    confirmation = by_kind[T.SCHEDULE_CONFIRMATION]
    assert "Your repeating gift is set up." in confirmation
    assert "Amount: $25.00. Fund: Missions. How often: every month on the 1st." in confirmation
    assert "I, Test Giver 001, agree.\n----- End of your permission -----" in confirmation
    assert "Your repeating gift has changed." in by_kind[T.SCHEDULE_CHANGED]
    assert "Next gift: January 1, 2027." in by_kind[T.SCHEDULE_CHANGED]
    failed = by_kind[T.GIFT_FAILED]
    assert "Your gift of $25.00 to Missions, due January 1, 2027, did not go through." in failed
    assert "We will try again on January 4, 2027." in failed
    assert (
        "We can no longer use your Visa card ending in 4242." in by_kind[T.PAYMENT_METHOD_BLOCKED]
    )
    assert "Your repeating gift of $25.00 to Missions is stopped." in by_kind[T.SCHEDULE_CANCELLED]
    assert all(m.to_address == "giver001@example.test" for m in env.sender.sent)


def test_officer_emails_render_for_each_officer(env: Env) -> None:
    with env.tx() as conn:
        env.user(conn, 1)
        env.user(conn, 2)
        officers = Recipient(RecipientKind.OFFICERS)
        for kind, params in [
            (T.OFFICER_ALERT, {"alert": "unmatched_payment", "subject_id": "pi_FAKE000009",
                               "day": "2026-12-01"}),
            (T.AUDIT_MONTHLY_SUMMARY, {"month": "2026-11", "head_seq": 41, "head_hash": "ab" * 32}),
            (T.OPERATOR_ACCESS_NOTICE, {"audit_seq": 42}),
        ]:  # fmt: skip
            env.outbox(conn, kind=kind, recipient=officers, params=params, vault=VAULT,
                       at=env.clock.now())  # fmt: skip
    assert env.deliver().sent == 6
    texts = {(m.kind, m.to_address): m.text_body for m in env.sender.sent}
    assert len(texts) == 6
    alert = texts[(T.OFFICER_ALERT, f.user_email(1))]
    assert "belongs to no gift" in alert
    assert "About: pi_FAKE000009. Day: December 1, 2026." in alert
    summary = texts[(T.AUDIT_MONTHLY_SUMMARY, f.user_email(2))]
    assert "Latest entry number: 41." in summary
    assert "ab" * 32 in summary
    assert "Month: November 2026." in summary
    assert "entry number 42" in texts[(T.OPERATOR_ACCESS_NOTICE, f.user_email(1))]


def insert_raw(env: Env, kind: TemplateKind, params: dict[str, Any], *, version: str | None = None,
               address: str = "giver001@example.test") -> OutboxEmailId | None:  # fmt: skip
    """A row written the way ``Outbox`` writes it, but without its checks: what an old or
    damaged row would look like."""
    with env.tx() as conn:
        seal = env.sealer.seal
        return repo.insert_outbox(
            conn,
            tenant_id=env.tid,
            kind=kind,
            template_version=version or TEMPLATE_VERSIONS[kind],
            recipient_sealed=seal(address.encode(), tenant_id=env.tid,
                                  purpose=SealPurpose.OUTBOX_RECIPIENT, vault=VAULT,
                                  conn=conn).encode(),
            params_sealed=seal(json.dumps(params).encode(), tenant_id=env.tid,
                               purpose=SealPurpose.OUTBOX_PARAMS, vault=VAULT,
                               conn=conn).encode(),
            dedupe_key=f"{kind.value}:{uuid4()}",
            at=env.clock.now(),
            send_after=env.clock.now(),
        )  # fmt: skip


def test_a_row_queued_under_another_template_version_is_not_rendered(env: Env) -> None:
    _, gift = queue_receipt(env)
    insert_raw(env, T.GIFT_RECEIPT, {"gift_id": str(gift)}, version="draft-0")
    report = env.deliver()
    assert report.sent == 2  # the receipt, and the alert about the row given up
    assert report.failed == 1
    assert report.codes == ["unknown_template_version"]


def test_a_row_about_nothing_is_given_up_not_retried_for_ever(env: Env) -> None:
    queue_receipt(env)
    insert_raw(env, T.GIFT_RECEIPT, {"gift_id": str(uuid4())})
    report = env.deliver()
    assert (report.failed, report.codes, report.sent) == (1, ["render_error"], 2)


def test_an_officer_row_with_a_damaged_address_is_given_up_without_an_alert_loop(
    env: Env,
) -> None:
    """An email to officers that cannot go is not alerted by email (that would loop); it is
    set aside in ``stuck_items``, which the daily self-check reports (R1)."""
    made = insert_raw(env, T.OPERATOR_ACCESS_NOTICE, {"audit_seq": 1}, address="not an address")
    report = env.deliver()
    assert (report.failed, report.codes, report.sent) == (1, ["render_error"], 0)
    assert alerts(env) == []
    assert stuck(env, made) == (SET_ASIDE_AFTER_TRIES, "set_aside")


def test_a_gift_in_a_fund_the_ledger_does_not_list_is_given_up(env: Env) -> None:
    queue_receipt(env)
    env.ledger.list_funds = lambda *a, **k: []  # type: ignore[method-assign]
    report = env.deliver()
    assert report.codes == ["fund_missing"]
    assert report.failed == 1


def test_deliver_due_stops_at_its_limit(env: Env) -> None:
    for _ in range(3):
        queue_receipt(env)
    assert env.delivery.deliver_due(env.pool, env.tid, limit=2).sent == 2
    assert env.deliver().sent == 1


def test_two_workers_never_send_the_same_email(env: Env) -> None:
    queue_receipt(env)
    queue_receipt(env)
    held = threading.Event()
    release = threading.Event()
    first_report = DeliveryReport()

    def slow_worker() -> None:
        with env.tx() as conn:
            env.delivery.deliver_one(conn, first_report)
            held.set()
            release.wait(10)

    worker = threading.Thread(target=slow_worker)
    worker.start()
    assert held.wait(10)
    second: list[DeliveryReport] = []
    other = threading.Thread(target=lambda: second.append(env.deliver()))
    other.start()
    other.join(5)
    # The second worker finished while the first still held its row: it skipped that row
    # rather than waiting for it (or, worse, taking it).
    finished_while_held = not other.is_alive()
    release.set()
    worker.join(10)
    other.join(10)
    assert finished_while_held
    assert first_report.sent == 1
    assert second[0].sent == 1
    assert len(env.sender.sent) == 2
    assert len({m.outbox_id for m in env.sender.sent}) == 2
    assert env.deliver().sent == 0


def test_one_church_never_sends_another_churchs_email(env: Env) -> None:
    from tests.integration.notify.conftest import build_env

    queue_receipt(env)
    other = build_env(env.pool, env.clock)
    assert other.deliver().sent == 0
    assert env.deliver().sent == 1


def test_the_console_sender_writes_the_email_with_the_address_masked() -> None:
    stream = io.StringIO()
    msg = OutgoingEmail(
        outbox_id=OutboxEmailId(uuid4()),
        tenant_id=TenantId(uuid4()),
        kind=T.GIFT_RECEIPT,
        template_version="draft-1",
        dedupe_key="gift_receipt:x",
        to_address="giver001@example.test",
        subject="[DRAFT] Thank you",
        text_body="DRAFT\nbody\n",
    )
    ConsoleSender(stream).send(msg)
    out = stream.getvalue()
    assert "To: g***@example.test" in out
    assert "giver001@" not in out
    assert "Subject: [DRAFT] Thank you" in out
    assert "body" in out
    assert mask_address("x@y.test") == "x***@y.test"


def test_a_delivery_can_be_built_with_any_sender(env: Env) -> None:
    stream = io.StringIO()
    console = Delivery(replace(env.deps), ConsoleSender(stream), clock=env.clock, vault=VAULT)
    queue_receipt(env)
    assert console.deliver_due(env.pool, env.tid).sent == 1
    assert "Thank you." in stream.getvalue()
    assert env.statuses() == [OutboxStatus.SENT]
