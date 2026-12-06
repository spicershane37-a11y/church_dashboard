# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settling a gift whose outcome was never confirmed, on the real stack with the Fake
processor (build-notes/screens.md item 2): the officer only asks; what the processor says is
recorded exactly; nothing is ever charged; nothing changes when it cannot answer; no
transaction is open while it is asked; the list shows no giver and no amount."""

from __future__ import annotations

import html
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from giving.contracts.authz import Role
from giving.contracts.fake_provider import ChargeScript, Fault, Scenario
from giving.contracts.ledger import AttemptOutcome, AttemptStatus, GiftStatus
from giving.contracts.provider import FailureCode, PaymentStatus
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.contracts.reasons import GiftEventReason
from giving.core.ids import AttemptId, parse_id
from giving.web import wording
from tests.fixtures.factories import giver_email, giver_name
from tests.fixtures.pool import CheckedOut
from tests.web.support import Site
from tests.web.test_manage_pages import monthly_gift

pytestmark = pytest.mark.db


def _due(site: Site, *scripts: ChargeScript) -> str:
    """Giver 1's monthly gift falls due a month later and is charged by the daily run with
    ``scripts``; returns the attempt id of that charge."""
    schedule_id = monthly_gift(site, 1)
    ((due,),) = site.rows("select next_due_date from schedules where id = %s", schedule_id)
    site.stack.clock.set(datetime(due.year, due.month, due.day, 17, tzinfo=UTC))
    site.fake().script_charges(*scripts)
    site.stack.scheduler.run(site.church.tenant_id, run_date=due)
    ((attempt,),) = site.rows(
        "select a.id::text from gift_attempts a join gifts g on g.id = a.gift_id"
        " where g.schedule_id = %s and g.due_date = %s",
        schedule_id,
        due,
    )
    return str(attempt)


def _officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def _state(site: Site, attempt: str) -> tuple[str, str]:
    ((a, g),) = site.rows(
        "select a.status, g.status from gift_attempts a join gifts g on g.id = a.gift_id"
        " where a.id = %s",
        attempt,
    )
    return str(a), str(g)


class _Page:
    def __init__(self, response: Any) -> None:
        self.status_code = response.status_code
        self.text = html.unescape(response.text)


def _ask(site: Site, attempt: str) -> _Page:
    return _Page(site.post(f"{site.base}/church/settle/{attempt}"))


def _outcomes(site: Site) -> list[str]:
    return [
        str(r[0])
        for r in site.rows(
            "select data::jsonb ->> 'outcome' from audit_log where action = 'settle_unknown'"
            " order by seq"
        )
    ]


def _payment(site: Site, attempt: str) -> Any:
    """The Fake's own record of the attempt's payment (to play the processor's part)."""
    fake = site.fake()
    (payment,) = [p for p in fake._payments.values() if p.attempt_reference == attempt]
    return payment


# --- Unknown -------------------------------------------------------------------------------


def test_a_charge_that_was_taken_is_recorded_once_and_never_charged_again(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    assert _state(site, attempt) == ("unknown", "unknown")
    _officer(site)
    page = site.client.get(f"{site.base}/church/settle")
    assert page.status_code == 200
    assert attempt in page.text
    # Blind giving: no name, no address, no amount, no fund on the list.
    for hidden in (giver_name(1), giver_email(1), "$50", "50.00", "General Fund"):
        assert hidden not in page.text
    charges = site.fake().calls.count("charge_saved")
    answer = _ask(site, attempt)
    assert answer.status_code == 200
    assert wording.SETTLE_OUTCOME["taken"] in answer.text
    assert _state(site, attempt) == ("succeeded", "succeeded")
    assert site.fake().calls.count("charge_saved") == charges  # nothing charged
    assert site.rows(
        "select reason_code from gift_events e join gift_attempts a on a.gift_id = e.gift_id"
        " where a.id = %s order by e.seq desc limit 1",
        attempt,
    ) == [("person_decided",)]
    ((receipts,),) = site.rows("select count(*) from outbox_emails where kind = 'gift_receipt'")
    assert receipts == 2  # the first gift's and this one's
    # Asked again: already settled, nothing more recorded.
    assert wording.SETTLE_OUTCOME["already_settled"] in _ask(site, attempt).text
    assert _outcomes(site) == ["taken", "already_settled"]
    assert "No gift is waiting on a person." in site.client.get(f"{site.base}/church/settle").text


def test_a_charge_the_processor_never_saw_changes_nothing(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_NO_CHARGE))
    _officer(site)
    assert wording.SETTLE_OUTCOME["not_found"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("unknown", "unknown")
    assert _outcomes(site) == ["not_found"]


def test_when_the_processor_cannot_answer_nothing_changes(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    site.fake().inject(Fault.LOOKUP_CANNOT_TELL)
    assert wording.SETTLE_OUTCOME["no_answer"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("unknown", "unknown")
    site.fake().inject(Fault.KEY_REVOKED)
    assert wording.SETTLE_OUTCOME["no_answer"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("unknown", "unknown")


def test_a_payment_that_is_not_this_gift_changes_nothing(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    _payment(site, attempt).amount = 4900
    assert wording.SETTLE_OUTCOME["does_not_match"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("unknown", "unknown")


def test_a_payment_not_final_yet_changes_nothing(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    _payment(site, attempt).status = PaymentStatus.PROCESSING
    assert wording.SETTLE_OUTCOME["still_open"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("unknown", "unknown")


def test_a_canceled_payment_closes_the_gift_failed_and_tells_the_giver(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    _payment(site, attempt).status = PaymentStatus.CANCELED
    assert wording.SETTLE_OUTCOME["not_taken"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("failed", "failed")
    assert site.rows(
        "select g.next_attempt_on from gifts g join gift_attempts a on a.gift_id = g.id"
        " where a.id = %s",
        attempt,
    ) == [(None,)]  # never retried on its own (decision 2)
    ((told,),) = site.rows("select count(*) from outbox_emails where kind = 'gift_not_confirmed'")
    assert told == 1


def test_settled_meanwhile_is_not_recorded_twice(site: Site, monkeypatch: Any) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    fake = site.fake()
    real = fake.find_payment_for_attempt

    def meanwhile(*args: Any, **kwargs: Any) -> Any:
        answer = real(*args, **kwargs)
        with site.tx() as conn:  # another officer, or the resolver, got there first
            site.stack.ledger.settle_unknown(
                conn, AttemptId(parse_id(attempt)),
                outcome=AttemptOutcome(AttemptStatus.NOT_SENT), payment=None,
                by=site.church.officer, at=site.now(), zone="America/New_York",
            )  # fmt: skip
        return answer

    monkeypatch.setattr(fake, "find_payment_for_attempt", meanwhile)
    assert wording.SETTLE_OUTCOME["already_settled"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("not_sent", "failed")


def test_no_transaction_is_open_while_the_processor_is_asked(site: Site, monkeypatch: Any) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    _officer(site)
    fake = site.fake()
    real = fake.find_payment_for_attempt
    held: list[int] = []
    # Counted exactly at getconn/putconn (tests/fixtures/pool.py): no waiting for the pool's
    # worker thread, and a connection still held is never missed.
    out = CheckedOut(site.stack.pool, monkeypatch)

    def counting(*args: Any, **kwargs: Any) -> Any:
        held.append(out.count)
        return real(*args, **kwargs)

    monkeypatch.setattr(fake, "find_payment_for_attempt", counting)
    _ask(site, attempt)
    assert held == [0]
    assert out.count == 0


# --- Held ----------------------------------------------------------------------------------


def _held(site: Site) -> str:
    site.fake().inject(Fault.CANCEL_FAILS)
    attempt = _due(
        site, ChargeScript(Scenario.DECLINE, failure_code=FailureCode.INSUFFICIENT_FUNDS)
    )
    assert _state(site, attempt) == ("requires_action", "failed")
    return attempt


def test_a_held_payment_that_took_the_money_after_all_is_recorded(site: Site) -> None:
    attempt = _held(site)
    _officer(site)
    assert attempt in site.client.get(f"{site.base}/church/settle").text
    site.fake().confirm_later(_payment(site, attempt).ref)
    assert wording.SETTLE_OUTCOME["taken"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("succeeded", "succeeded")
    assert site.rows("select status from stuck_items where subject_id = %s", attempt) == [
        ("resolved",)
    ]


def test_a_held_payment_canceled_in_the_processors_site_is_closed(site: Site) -> None:
    attempt = _held(site)
    _officer(site)
    assert wording.SETTLE_OUTCOME["still_open"] in _ask(site, attempt).text  # failed, not final
    assert _state(site, attempt) == ("requires_action", "failed")
    site.fake().cancel_payment(_payment(site, attempt).ref)
    assert wording.SETTLE_OUTCOME["not_taken"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("failed", "failed")
    assert "No gift is waiting on a person." in site.client.get(f"{site.base}/church/settle").text


# --- Who may ---------------------------------------------------------------------------------


def test_officers_only_with_a_fresh_code(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    assert site.client.get(f"{site.base}/church/settle").status_code == 404
    assert _ask(site, attempt).status_code == 404
    site.sign_in_officer()
    site.later(timedelta(minutes=30))  # the code from signing in is no longer fresh
    answer = site.client.get(f"{site.base}/church/settle")
    assert answer.status_code == 303
    assert "/church/step-up" in answer.headers["location"]
    bookkeeper = site.person(62, Role.BOOKKEEPER)
    assert bookkeeper.client.get(f"{site.base}/church/settle").status_code == 403
    assert _ask(bookkeeper, attempt).status_code == 403
    assert _state(site, attempt) == ("unknown", "unknown")
    assert _outcomes(site) == []


def test_an_item_that_is_not_one_is_not_found(site: Site) -> None:
    _officer(site)
    assert _ask(site, "nonsense").status_code == 404
    assert _ask(site, "00000000-0000-4000-8000-000000000000").status_code == 404


def test_a_succeeded_gift_is_not_an_item(site: Site) -> None:
    site.paid_gift(1)
    _officer(site)
    ((attempt,),) = site.rows("select id::text from gift_attempts")
    assert wording.SETTLE_OUTCOME["already_settled"] in _ask(site, attempt).text
    assert _outcomes(site) == ["already_settled"]


def test_asking_is_limited_per_officer(site: Site) -> None:
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_NO_CHARGE))
    _officer(site)
    limit = RATE_LIMITS[LimitPurpose.SETTLE_CHECK_PER_USER].max_hits
    for _ in range(limit):
        assert _ask(site, attempt).status_code == 200
    assert _ask(site, attempt).status_code == 429
    assert site.fake().calls.count("find_payment_for_attempt") == limit


def test_a_set_aside_item_that_is_not_held_is_not_listed(site: Site) -> None:
    from giving.contracts.stuck import StuckKind
    from giving.db.stuck import stuck_items

    site.paid_gift(1)
    ((done,),) = site.rows("select id::text from gift_attempts")
    with site.tx() as conn:
        for subject in (done, "00000000-0000-4000-8000-000000000001", "not-an-id"):
            stuck_items.set_aside_now(
                conn, kind=StuckKind.HELD_ATTEMPT, subject_id=subject,
                error_code="cancel_not_confirmed", at=site.now(),
            )  # fmt: skip
    _officer(site)
    page = site.client.get(f"{site.base}/church/settle")
    assert "No gift is waiting on a person." in page.text


@pytest.mark.parametrize("refused_at", [1, 2])
def test_the_officers_decision_is_asked_before_and_again_when_recording(
    site: Site, refused_at: int
) -> None:
    """``Scheduler.settle`` asks the caller's check before it asks the processor, and again
    in the transaction that records the answer (the officer's role may have been removed
    meanwhile): a refusal at either changes nothing."""
    from giving.core.errors import PermissionDenied

    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    asked = site.fake().calls.count("find_payment_for_attempt")
    calls: list[int] = []

    def check(conn: Any, gift_id: Any) -> None:
        calls.append(1)
        if len(calls) == refused_at:
            raise PermissionDenied("not_permitted")

    with pytest.raises(PermissionDenied):
        site.stack.scheduler.settle(
            site.church.tenant_id, AttemptId(parse_id(attempt)),
            actor=site.church.officer_principal(), check=check, audit=site.stack.audit,
        )  # fmt: skip
    assert _state(site, attempt) == ("unknown", "unknown")
    assert _outcomes(site) == []
    expected = 0 if refused_at == 1 else 1
    assert site.fake().calls.count("find_payment_for_attempt") == asked + expected


# --- Charges closed "outcome never confirmed" (fix-round-2 C2) --------------------------------


def _never_confirmed(site: Site) -> str:
    """A charge that did take the money, closed as the resolver closes one it could not
    find in the window (decision 2): attempt not_sent, gift failed, no retry."""
    attempt = _due(site, ChargeScript(Scenario.TIMEOUT_AFTER_CHARGE))
    with site.tx() as conn:
        found = site.stack.ledger.get_attempt(conn, AttemptId(parse_id(attempt)))
        site.stack.ledger.finish_attempt(
            conn, found.id, AttemptOutcome(AttemptStatus.NOT_SENT), at=site.now(),
            expect=AttemptStatus.UNKNOWN,
        )  # fmt: skip
        site.stack.ledger.move_gift(
            conn, found.gift_id, GiftStatus.FAILED,
            reason=GiftEventReason.OUTCOME_NEVER_CONFIRMED, at=site.now(),
            zone="America/New_York", attempt_id=found.id,
        )  # fmt: skip
    assert _state(site, attempt) == ("not_sent", "failed")
    return attempt


def _late_alerts(site: Site) -> int:
    ((n,),) = site.rows(
        "select count(*) from outbox_emails where dedupe_key like 'officer_alert:late_money%%'"
    )
    return int(n)


def test_a_charge_never_confirmed_whose_money_shows_taken_is_recorded(site: Site) -> None:
    attempt = _never_confirmed(site)
    _officer(site)
    listed = site.client.get(f"{site.base}/church/settle").text
    assert attempt in listed
    assert html.escape(wording.SETTLE_KIND["never_confirmed"]) in listed
    assert wording.SETTLE_OUTCOME["taken"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("succeeded", "succeeded")
    assert _late_alerts(site) == 1
    assert _outcomes(site) == ["taken"]
    assert attempt not in site.client.get(f"{site.base}/church/settle").text
    # Asked again: settled, nothing more recorded or sent.
    assert wording.SETTLE_OUTCOME["already_settled"] in _ask(site, attempt).text
    assert _late_alerts(site) == 1


def test_a_charge_never_confirmed_whose_payment_was_canceled_changes_nothing(
    site: Site, monkeypatch: Any
) -> None:
    attempt = _never_confirmed(site)
    _officer(site)
    fake = site.fake()
    real = fake.find_payment_for_attempt

    def canceled(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        return replace(found, payment=replace(found.payment, status=PaymentStatus.CANCELED))

    monkeypatch.setattr(fake, "find_payment_for_attempt", canceled)
    assert wording.SETTLE_OUTCOME["not_taken"] in _ask(site, attempt).text
    assert _state(site, attempt) == ("not_sent", "failed")  # closed already: nothing written
    assert _late_alerts(site) == 0


def test_a_charge_never_confirmed_is_offered_for_120_days(site: Site) -> None:
    attempt = _never_confirmed(site)
    site.later(timedelta(days=121))
    _officer(site)
    assert attempt not in site.client.get(f"{site.base}/church/settle").text
