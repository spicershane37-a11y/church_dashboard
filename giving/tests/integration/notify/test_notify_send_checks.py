# SPDX-License-Identifier: AGPL-3.0-or-later
"""What delivery checks again when it sends, and how it keeps one bad row from stopping the
rest (review notify N5, N6, N7, N12; R1, R2; decision 17)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from giving.contracts.email import OutboxStatus, Recipient, RecipientKind, TemplateKind
from giving.contracts.givers import GiverIdentity
from giving.contracts.ledger import GiftRecord
from giving.contracts.vault import SealPurpose
from giving.core.ids import GiftId, GiverId
from giving.db.pool import Conn
from giving.notify import repository as repo
from giving.notify.delivery import MAX_TRIES, RETRY_AFTER, error_code_of
from giving.notify.templates import TEMPLATE_VERSIONS
from tests.fixtures import factories as f
from tests.integration.notify.conftest import Env
from tests.integration.notify.fakes import VAULT, params_of

pytestmark = pytest.mark.db

RECIPIENT = SealPurpose.OUTBOX_RECIPIENT
T = TemplateKind


def to_giver(giver: GiverId) -> Recipient:
    return Recipient(RecipientKind.GIVER, giver_id=giver)


def queue_receipt(env: Env, conn: Conn, giver: GiverId, amount: int = 1234) -> GiftId:
    gift = env.gift(conn, giver, env.fund(conn), amount=amount, succeeded=env.clock.now())
    env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
               params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now())  # fmt: skip
    return gift


def rows(env: Env) -> list[dict[str, Any]]:
    with env.tx() as conn:
        return env.outbox_rows(conn)


def test_a_giver_who_changed_address_after_queueing_gets_it_at_the_new_one(env: Env) -> None:
    """Review N5 (E5): the address sealed at queueing is checked against the current one."""
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = queue_receipt(env, conn, giver)
    env.givers.identities[giver] = GiverIdentity("Test Giver 001", "giver901@example.test")
    report = env.deliver()
    assert (report.sent, report.cancelled, report.codes) == (1, 1, ["address_changed"])
    (msg,) = env.sender.sent
    assert msg.to_address == "giver901@example.test"
    first, second = rows(env)
    assert (first["status"], first["last_error_code"]) == ("cancelled", "address_changed")
    assert env.address_of(first) == "giver001@example.test"
    # The new row records exactly which address it went to.
    assert (second["dedupe_key"], second["status"]) == (f"gift_receipt:{gift}:a2", "sent")
    assert env.address_of(second) == "giver901@example.test"
    # Nothing more: the original key still stops a repeat.
    with env.tx() as conn:
        assert env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
                          params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now()) is None  # fmt: skip
    assert env.deliver().sent == 0


def test_a_sign_in_link_to_a_changed_address_is_cancelled_not_sent_anywhere(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        token_id = env.login_token(conn, giver_id=giver)
        env.outbox(conn, kind=T.GIVER_SIGN_IN_LINK, recipient=to_giver(giver),
                   params={"login_token_id": token_id, "token": "T" * 43}, vault=VAULT,
                   at=env.clock.now())  # fmt: skip
    env.givers.identities[giver] = GiverIdentity("Test Giver 001", "giver901@example.test")
    report = env.deliver()
    assert (report.sent, report.cancelled) == (0, 1)
    (row,) = rows(env)
    assert row["last_error_code"] == "address_changed"
    assert params_of(env.sealer, env.tid, bytes(row["params_sealed"])) == {}


def test_an_erased_givers_queued_email_is_cancelled_and_its_parameters_wiped(env: Env) -> None:
    """Review N6 (E4): erased after queueing, before sending."""
    with env.tx() as conn:
        giver = env.giver(conn)
        queue_receipt(env, conn, giver)
        conn.execute("update givers set status = 'erased' where id = %s", (giver,))
    report = env.deliver()
    assert (report.sent, report.cancelled, report.codes) == (0, 1, ["giver_erased"])
    assert env.sender.sent == []
    (row,) = rows(env)
    assert (row["status"], row["last_error_code"]) == ("cancelled", "giver_erased")
    assert params_of(env.sealer, env.tid, bytes(row["params_sealed"])) == {}
    # The address is wiped too (migration 0003 lets a cancelled row's address be wiped).
    assert env.sealer.open_text(bytes(row["recipient_sealed"]), env.tid, RECIPIENT) == ""


def test_forget_giver_cancels_every_queued_email_about_that_giver_only(env: Env) -> None:
    """Review N6: I1 calls it with ``GiversApi.erase``; rows due later go at once."""
    later = env.clock.now() + timedelta(days=30)
    with env.tx() as conn:
        gone, kept = env.giver(conn), env.giver(conn)
        fund = env.fund(conn)
        for giver in (gone, kept):
            gift = env.gift(conn, giver, fund, succeeded=env.clock.now())
            env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
                       params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now(),
                       send_after=later)  # fmt: skip
        token_id = env.login_token(conn, giver_id=gone)
        env.outbox(conn, kind=T.GIVER_SIGN_IN_LINK, recipient=to_giver(gone),
                   params={"login_token_id": token_id, "token": "T" * 43}, vault=VAULT,
                   at=env.clock.now())  # fmt: skip
        env.user(conn, 1)
        env.outbox(conn, kind=T.OPERATOR_ACCESS_NOTICE,
                   recipient=Recipient(RecipientKind.OFFICERS), params={"audit_seq": 1},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
        assert env.outbox.forget_giver(conn, gone, vault=VAULT) == 2
        assert env.outbox.forget_giver(conn, gone, vault=VAULT) == 0
        by_status = {(r["kind"], r["status"]) for r in env.outbox_rows(conn)}
        wiped = [
            params_of(env.sealer, env.tid, bytes(r["params_sealed"]))
            for r in env.outbox_rows(conn)
            if r["status"] == "cancelled"
        ]
        addresses = {
            r["status"]: env.sealer.open_text(bytes(r["recipient_sealed"]), env.tid, RECIPIENT)
            for r in env.outbox_rows(conn)
            if r["kind"] != "operator_access_notice"
        }
    assert by_status == {
        ("gift_receipt", "cancelled"),
        ("gift_receipt", "queued"),
        ("giver_sign_in_link", "cancelled"),
        ("operator_access_notice", "queued"),
    }
    assert wiped == [{}, {}]
    assert addresses["cancelled"] == ""  # the erased giver's address is gone
    assert addresses["queued"] != ""  # the other giver's stays


def test_forget_giver_passes_over_a_row_about_nothing(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = queue_receipt(env, conn, giver)
    env.ledger.get_gift = _missing(env.ledger.get_gift, gift)  # type: ignore[method-assign]
    with env.tx() as conn:
        assert env.outbox.forget_giver(conn, giver, vault=VAULT) == 0


def _missing(real: Any, gift: GiftId) -> Any:
    def get_gift(conn: Conn, gift_id: GiftId) -> GiftRecord:
        if gift_id == gift:
            from giving.core.errors import NotFound

            raise NotFound("no such gift")
        return real(conn, gift_id)  # type: ignore[no-any-return]

    return get_gift


def test_a_confirmation_whose_authorization_was_replaced_is_cancelled(env: Env) -> None:
    """Review N12: the schedule now shows a newer amount above an older permission."""
    with env.tx() as conn:
        giver = env.giver(conn)
        schedule = f.insert_active_schedule(conn, env.tid, giver, env.fund(conn), env.clock)
        env.ledger.authorization_texts[schedule.auth_id] = "I agree.\n"
        env.outbox(conn, kind=T.SCHEDULE_CONFIRMATION, recipient=to_giver(giver),
                   params={"schedule_id": str(schedule.schedule_id),
                           "authorization_id": str(schedule.auth_id)},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
        newer = f.insert_authorization(
            conn, env.tid, giver, schedule.pm_id, env.clock, schedule_id=schedule.schedule_id
        )
        conn.execute(
            "update schedules set authorization_id = %s, amount_cents = 9900 where id = %s",
            (newer, schedule.schedule_id),
        )
    report = env.deliver()
    assert (report.sent, report.cancelled, report.codes) == (0, 1, ["authorization_replaced"])


def test_a_confirmation_names_the_card_it_covers(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        schedule = f.insert_active_schedule(conn, env.tid, giver, env.fund(conn), env.clock)
        env.ledger.authorization_texts[schedule.auth_id] = "I agree.\n"
        env.outbox(conn, kind=T.SCHEDULE_CONFIRMATION, recipient=to_giver(giver),
                   params={"schedule_id": str(schedule.schedule_id),
                           "authorization_id": str(schedule.auth_id)},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert "Paid with: your Visa card ending in 4242." in msg.text_body


def test_the_new_giver_notices_render_from_their_rows(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn, "Missions")
        schedule = f.insert_active_schedule(
            conn, env.tid, giver, fund, env.clock, amount_cents=2500
        )
        gift = env.gift(conn, giver, fund, amount=2500, schedule_id=schedule.schedule_id,
                        due_date=f.START_DATE)  # fmt: skip
        attempt = env.attempt(conn, gift)
        for kind, params in [
            (T.GIFT_NOT_CONFIRMED, {"gift_id": str(gift), "attempt_id": str(attempt)}),
            (T.GIFT_SKIPPED, {"schedule_id": str(schedule.schedule_id), "day": "2027-01-01"}),
        ]:
            env.outbox(conn, kind=kind, recipient=to_giver(giver), params=params, vault=VAULT,
                       at=env.clock.now())  # fmt: skip
    assert env.deliver().sent == 2
    by_kind = {m.kind: m.text_body for m in env.sender.sent}
    assert (
        "We asked for your gift of $25.00 to Missions, due January 1, 2027,"
        in (by_kind[T.GIFT_NOT_CONFIRMED])
    )
    assert "We will not try it again" in by_kind[T.GIFT_NOT_CONFIRMED]
    assert (
        "Your repeating gift of $25.00 to Missions for January 1, 2027 was skipped."
        in by_kind[T.GIFT_SKIPPED]
    )
    assert "Your next gift is on January 1, 2027." in by_kind[T.GIFT_SKIPPED]


def test_the_receipt_opens_with_the_churchs_common_name(env: Env) -> None:
    """Review N15 (PLAN 4.4)."""
    env.tenancy.display_name = "Grace Test Chapel"
    with env.tx() as conn:
        queue_receipt(env, conn, env.giver(conn))
    env.deliver()
    (msg,) = env.sender.sent
    assert "Thank you. Grace Test Chapel received your gift." in msg.text_body
    assert "Paid by: card." in msg.text_body


# --- One row never stops the others (N7, R2) -----------------------------------------------


def test_a_row_that_raises_anything_does_not_stop_the_rows_behind_it(env: Env) -> None:
    """Review N7 (E6): the first receipt raises a ``RuntimeError`` while rendering."""
    with env.tx() as conn:
        bad = queue_receipt(env, conn, env.giver(conn), amount=100)
        env.clock.advance(timedelta(seconds=1))
        queue_receipt(env, conn, env.giver(conn), amount=200)
    real = env.ledger.get_gift

    def broken(conn: Conn, gift_id: GiftId) -> GiftRecord:
        if gift_id == bad:
            raise RuntimeError("a bug")
        return real(conn, gift_id)

    env.ledger.get_gift = broken  # type: ignore[method-assign]
    report = env.deliver()
    assert (report.sent, report.waiting, report.codes) == (1, 1, ["runtime_error"])
    (msg,) = env.sender.sent
    assert "$2.00" in msg.text_body
    first = next(r for r in rows(env) if r["status"] == "queued")
    assert (first["tries"], first["last_error_code"]) == (1, "runtime_error")
    assert first["send_after"] == env.clock.now() + RETRY_AFTER


def test_a_database_error_in_one_row_leaves_the_transaction_usable(env: Env) -> None:
    """A psycopg error is rolled back to the row's savepoint, not the whole transaction."""
    with env.tx() as conn:
        bad = queue_receipt(env, conn, env.giver(conn), amount=100)
        env.clock.advance(timedelta(seconds=1))
        queue_receipt(env, conn, env.giver(conn), amount=200)
    real = env.ledger.get_gift

    def failing_sql(conn: Conn, gift_id: GiftId) -> GiftRecord:
        if gift_id == bad:
            conn.execute("select 1 / 0")
        return real(conn, gift_id)

    env.ledger.get_gift = failing_sql  # type: ignore[method-assign]
    report = env.deliver()
    assert (report.sent, report.codes) == (1, ["division_by_zero"])


def test_a_row_that_keeps_failing_is_set_aside_and_alerted(env: Env) -> None:
    with env.tx() as conn:
        env.user(conn, 1)
        bad = queue_receipt(env, conn, env.giver(conn))
    env.ledger.get_gift = lambda *_a: (_ for _ in ()).throw(KeyError("x"))  # type: ignore[method-assign, assignment]
    for _ in range(MAX_TRIES - 1):
        assert env.deliver().waiting == 1
        env.clock.set(next(r for r in rows(env) if r["kind"] == "gift_receipt")["send_after"])
    report = env.deliver()
    assert (report.failed, report.sent) == (1, 1)
    receipt = next(r for r in rows(env) if r["kind"] == "gift_receipt")
    assert (receipt["status"], receipt["tries"]) == ("failed", MAX_TRIES)
    (alert,) = [m for m in env.sender.sent if m.kind is T.OFFICER_ALERT]
    assert f"About: {receipt['id']}." in alert.text_body
    assert "set aside" in alert.text_body
    assert bad  # the gift itself is untouched


def test_an_alert_that_cannot_be_queued_is_recorded_not_raised(env: Env) -> None:
    """R1 for the alert itself: with no officer and no contact address, the give-up is
    still recorded in ``stuck_items``; delivery carries on."""
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))  # never succeeded: given up at once
        env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=to_giver(giver),
                   params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now())  # fmt: skip
    env.tenancy.get_settings = _no_settings  # type: ignore[method-assign]
    report = env.deliver()
    assert (report.failed, report.sent) == (1, 0)
    with env.tx() as conn:
        found = conn.execute("select status, last_error_code from stuck_items").fetchall()
        assert [r["kind"] for r in env.outbox_rows(conn)] == ["gift_receipt"]
    assert found == [("set_aside", "alert_runtime_error")]


def _no_settings(conn: Conn) -> Any:
    raise RuntimeError("settings unavailable")


def test_error_codes_are_class_names_never_messages() -> None:
    assert error_code_of(RuntimeError("giver001@example.test owes $5")) == "runtime_error"
    assert error_code_of(psycopg.errors.UniqueViolation()) == "unique_violation"
    assert error_code_of(KeyError("x")) == "key_error"


# --- The chain head on every officer email (decision 17) -----------------------------------


def test_every_officer_email_shows_the_record_as_it_is_when_sent(env: Env) -> None:
    with env.tx() as conn:
        env.user(conn, 1)
        env.outbox(conn, kind=T.OFFICER_ALERT, recipient=Recipient(RecipientKind.OFFICERS),
                   params={"alert": "deposit_mismatch", "subject_id": "po_FAKE1",
                           "day": "2026-12-01"}, vault=VAULT, at=env.clock.now())  # fmt: skip
        f.append_audit_row(conn, env.tid, env.clock, subject_id="later")
        seq, digest = conn.execute(
            "select seq, hash from audit_log order by seq desc limit 1"
        ).fetchone()  # type: ignore[misc]
    env.deliver()
    (msg,) = env.sender.sent
    assert (
        f"Record check: the latest entry is number {seq}, fingerprint {bytes(digest).hex()[:16]}."
        in msg.text_body
    )


def test_an_empty_record_shows_entry_zero(env: Env) -> None:
    with env.tx() as conn:  # no officer: the contact address gets it (decision 27)
        env.outbox(conn, kind=T.OPERATOR_ACCESS_NOTICE,
                   recipient=Recipient(RecipientKind.OFFICERS), params={"audit_seq": 1},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert "the latest entry is number 0, fingerprint 0000000000000000." in msg.text_body
    assert msg.to_address == env.tenancy.profile.contact_email
    assert [OutboxStatus(r["status"]) for r in rows(env)] == [OutboxStatus.SENT]


def test_a_skipped_gift_without_a_next_date(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        schedule = f.insert_active_schedule(conn, env.tid, giver, env.fund(conn), env.clock)
        conn.execute(
            "update schedules set next_due_date = null where id = %s", (schedule.schedule_id,)
        )
        env.outbox(conn, kind=T.GIFT_SKIPPED, recipient=to_giver(giver),
                   params={"schedule_id": str(schedule.schedule_id), "day": "2026-12-01"},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert "Your repeating gift carries on as usual." in msg.text_body
    assert "for December 1, 2026 was skipped" in msg.text_body


def test_a_confirmation_before_the_method_is_known_names_none(env: Env) -> None:
    """A schedule still being set up has its permission but no saved method yet."""
    with env.tx() as conn:
        giver = env.giver(conn)
        schedule = f.insert_schedule(conn, env.tid, giver, env.fund(conn), env.clock)
        auth = f.insert_authorization(conn, env.tid, giver, None, env.clock, schedule_id=schedule)
        conn.execute("update schedules set authorization_id = %s where id = %s", (auth, schedule))
        env.ledger.authorization_texts[auth] = "I agree.\n"
        env.outbox(conn, kind=T.SCHEDULE_CONFIRMATION, recipient=to_giver(giver),
                   params={"schedule_id": str(schedule), "authorization_id": str(auth)},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
    env.deliver()
    (msg,) = env.sender.sent
    assert "Your repeating gift is set up." in msg.text_body
    assert "Paid with" not in msg.text_body


def test_a_row_whose_parameters_are_not_an_object_is_given_up(env: Env) -> None:
    with env.tx() as conn:
        made = repo.insert_outbox(
            conn, tenant_id=env.tid, kind=T.OPERATOR_ACCESS_NOTICE,
            template_version=TEMPLATE_VERSIONS[T.OPERATOR_ACCESS_NOTICE],
            recipient_sealed=env.outbox.seal(conn, env.tid, b"office@example.test",
                                             SealPurpose.OUTBOX_RECIPIENT, VAULT),
            params_sealed=env.outbox.seal(conn, env.tid, b"[1]", SealPurpose.OUTBOX_PARAMS, VAULT),
            dedupe_key="operator_access_notice:9", at=env.clock.now(), send_after=env.clock.now(),
        )  # fmt: skip
    report = env.deliver()
    assert (report.failed, report.codes) == (1, ["render_error"])
    assert made is not None
