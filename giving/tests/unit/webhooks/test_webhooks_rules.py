# SPDX-License-Identifier: AGPL-3.0-or-later
"""P07's pure rules: what each payment state means, which replies go with which outcomes,
which events fit our table, and which modes match."""

from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.email import TemplateKind, dedupe_key_for
from giving.contracts.ledger import AttemptStatus, GiftRecord, GiftStatus
from giving.contracts.provider import (
    BoundProvider,
    FailureCode,
    MethodKind,
    PaymentState,
    PaymentStatus,
    ProviderEvent,
    ProviderObject,
    ProviderObjectKind,
)
from giving.contracts.reasons import UnmatchedReason
from giving.contracts.states import ProcessorName, ProviderEventOutcome, ProviderMode
from giving.core.errors import Conflict, InvalidInput
from giving.core.ids import GiftId, ProviderAccountId, ProviderEventRowId
from giving.core.money import Cents
from giving.webhooks import EventApplier, repository
from giving.webhooks.apply import NeedsFetch, _cannot_take, _facts, _target_for
from giving.webhooks.service import alert_subject, mode_matches, reply_for

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _payment(status: PaymentStatus, **more: Any) -> PaymentState:
    fields: dict[str, Any] = {
        "payment_ref": "pi_FAKE000001",
        "status": status,
        "amount_cents": Cents(5000),
        "reference": None,
        "attempt_reference": None,
        "customer_ref": None,
        "payment_method_ref": None,
        "method_kind": MethodKind.CARD,
        "created_at": NOW,
    }
    fields.update(more)
    return PaymentState(**fields)


@pytest.mark.parametrize(
    ("status", "gift", "attempt", "code"),
    [
        (PaymentStatus.SUCCEEDED, GiftStatus.SUCCEEDED, AttemptStatus.SUCCEEDED, None),
        (PaymentStatus.PROCESSING, GiftStatus.PROCESSING, AttemptStatus.PROCESSING, None),
        (PaymentStatus.FAILED, GiftStatus.FAILED, AttemptStatus.FAILED, FailureCode.OTHER),
        (
            PaymentStatus.REQUIRES_ACTION,
            GiftStatus.FAILED,
            AttemptStatus.REQUIRES_ACTION,
            FailureCode.AUTHENTICATION_REQUIRED,
        ),
    ],
)
def test_each_payment_state_has_one_meaning(
    status: PaymentStatus, gift: GiftStatus, attempt: AttemptStatus, code: FailureCode | None
) -> None:
    target = _target_for(_payment(status))
    assert target is not None
    assert (target.gift_status, target.outcome.status, target.outcome.failure_code) == (
        gift,
        attempt,
        code,
    )
    assert target.outcome.payment_ref == "pi_FAKE000001"


def test_a_failure_keeps_the_processors_own_code() -> None:
    target = _target_for(
        _payment(
            PaymentStatus.FAILED, failure_code=FailureCode.ACCOUNT_CLOSED, processor_code="R02"
        )
    )
    assert target is not None
    assert (target.outcome.failure_code, target.outcome.processor_code) == (
        FailureCode.ACCOUNT_CLOSED,
        "R02",
    )


def test_a_cancelled_payment_means_nothing_for_the_gift() -> None:
    assert _target_for(_payment(PaymentStatus.CANCELED)) is None


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (ProviderEventOutcome.APPLIED, 200),
        (ProviderEventOutcome.IGNORED, 200),
        (ProviderEventOutcome.SKIPPED, 200),
        (ProviderEventOutcome.FAILED, 200),
        (ProviderEventOutcome.RETRY_LATER, 503),
        (ProviderEventOutcome.RECEIVED, 503),
    ],
)
def test_only_an_event_we_are_not_finished_with_is_sent_again(
    outcome: ProviderEventOutcome, code: int
) -> None:
    assert reply_for(outcome).status_code == code
    assert reply_for(outcome).outcome is outcome


def _event(livemode: bool = False, **more: Any) -> ProviderEvent:
    fields: dict[str, Any] = {
        "event_id": "evt_FAKE000001",
        "type": "payment_intent.succeeded",
        "object_kind": ProviderObjectKind.PAYMENT,
        "object_ref": "pi_FAKE000001",
        "livemode": livemode,
        "created_at": NOW,
    }
    fields.update(more)
    return ProviderEvent(**fields)


@pytest.mark.parametrize("account_mode", list(ProviderMode))
@pytest.mark.parametrize("livemode", [True, False])
def test_mode_must_match_the_account(account_mode: ProviderMode, livemode: bool) -> None:
    assert mode_matches(account_mode, _event(livemode)) is (
        livemode == (account_mode is ProviderMode.LIVE)
    )
    assert mode_matches(None, _event(livemode)) is False  # no such account


@pytest.mark.parametrize(
    ("event_id", "fits"),
    [
        ("evt_1NqT2c2eZvKYlo2C0XjWBqzp", True),
        ("e" * 64, True),
        ("e" * 65, False),
        ("evt with space", False),
        ("evt:colon", False),
    ],
)
def test_an_alert_names_the_event_or_our_row_when_the_id_would_not_fit(
    event_id: str, fits: bool
) -> None:
    """An alert must never be what fails (R1): its subject must fit the outbox's
    de-duplication key, checked here against the contract's own function."""
    row = ProviderEventRowId(uuid.uuid4())
    subject = alert_subject(event_id, row)
    assert subject == (event_id if fits else str(row))
    dedupe_key_for(
        TemplateKind.OFFICER_ALERT, {"alert": "event_failed", "subject_id": subject, "day": "d"}
    )
    if not fits:
        with pytest.raises(InvalidInput):
            dedupe_key_for(
                TemplateKind.OFFICER_ALERT,
                {"alert": "event_failed", "subject_id": event_id, "day": "d"},
            )


def _gift(**more: Any) -> GiftRecord:
    fields: dict[str, Any] = {
        "id": GiftId(uuid.uuid4()), "giver_id": uuid.uuid4(), "fund_id": uuid.uuid4(),
        "schedule_id": None, "due_date": None, "provider_account_id": uuid.uuid4(),
        "amount_cents": Cents(5000), "fee_cover_cents": Cents(0), "total_cents": Cents(5000),
        "method_kind": MethodKind.CARD, "payment_method_id": None, "status": GiftStatus.PENDING,
        "checkout_ref": None, "payment_ref": None, "next_attempt_on": None,
        "effective_date": None, "created_at": NOW,
    }  # fmt: skip
    fields.update(more)
    return GiftRecord(**fields)


@pytest.mark.parametrize(
    ("gift", "payment", "reason"),
    [
        pytest.param({}, {}, None, id="fits"),
        pytest.param({"status": GiftStatus.CANCELLED}, {}, UnmatchedReason.GIFT_CANCELLED,
                     id="cancelled"),
        pytest.param({"payment_ref": "pi_FAKE000009", "status": GiftStatus.FAILED}, {},
                     UnmatchedReason.DUPLICATE_PAYMENT, id="another-payment-any-status"),
        pytest.param({"payment_ref": "pi_FAKE000001"}, {}, None, id="its-own-payment"),
        pytest.param({"method_kind": MethodKind.BANK}, {}, UnmatchedReason.METHOD_KIND_DIFFERS,
                     id="another-kind"),
        pytest.param({"method_kind": None}, {}, None, id="kind-not-yet-known"),
        pytest.param({}, {"method_kind": None}, None, id="payment-kind-unknown"),
        pytest.param({}, {"amount_cents": Cents(4999)}, UnmatchedReason.AMOUNT_DIFFERS,
                     id="another-amount"),
    ],
)  # fmt: skip
def test_one_rule_says_which_payment_a_gift_cannot_take(
    gift: dict[str, Any], payment: dict[str, Any], reason: UnmatchedReason | None
) -> None:
    """Contract-gaps 16, decisions 5 and 6: the same rule for every gift, however found."""
    assert _cannot_take(_gift(**gift), _payment(PaymentStatus.SUCCEEDED, **payment)) is reason


def test_a_succeeded_payment_without_its_time_is_refused_not_guessed() -> None:
    """Decision 1: the processor's time of taking the money, never a stand-in."""
    with pytest.raises(InvalidInput, match="when the money was taken"):
        _facts(_payment(PaymentStatus.SUCCEEDED), _gift())
    facts = _facts(_payment(PaymentStatus.SUCCEEDED, succeeded_at=NOW + timedelta(1)), _gift())
    assert facts is not None
    assert facts.succeeded_at == NOW + timedelta(1)
    assert _facts(_payment(PaymentStatus.SUCCEEDED, method_kind=None), _gift(method_kind=None)) is (
        None
    )


def _applier() -> EventApplier:
    return EventApplier(
        ledger=None,  # type: ignore[arg-type]
        checkout=None,  # type: ignore[arg-type]
        givers=None,  # type: ignore[arg-type]
        reconcile=None,  # type: ignore[arg-type]
        tenancy=None,  # type: ignore[arg-type]
        enqueue_email=None,  # type: ignore[arg-type]
        vault=None,  # type: ignore[arg-type]
        scheduler=None,  # type: ignore[arg-type]
    )


def _bound() -> BoundProvider:
    return BoundProvider(
        account_id=ProviderAccountId(uuid.uuid4()),
        processor=ProcessorName.FAKE,
        mode=ProviderMode.TEST,
        provider=None,  # type: ignore[arg-type]
    )


def test_an_object_we_never_act_on_that_reaches_the_applier_changes_nothing() -> None:
    event = _event(type="payout.paid", object_kind=ProviderObjectKind.PAYOUT, object_ref="po_1")
    obj = ProviderObject(kind=ProviderObjectKind.OTHER, ref="po_1")
    other = replace(event, object_kind=ProviderObjectKind.OTHER)
    outcome = _applier().apply(
        None,  # type: ignore[arg-type]
        _bound(),
        other,
        fetched={("event", "po_1"): obj},
        subject="evt_FAKE000001",
        now=NOW,
    )
    assert outcome is ProviderEventOutcome.IGNORED


def test_the_applier_asks_for_what_it_has_not_been_given() -> None:
    with pytest.raises(NeedsFetch) as asked:
        _applier().apply(
            None,  # type: ignore[arg-type]
            _bound(),
            _event(),
            fetched={},
            subject="evt_FAKE000001",
            now=NOW,
        )
    assert asked.value.key == ("event", "pi_FAKE000001")


def test_an_object_of_another_kind_than_asked_for_is_refused() -> None:
    with pytest.raises(Conflict, match="another kind"):
        _applier().apply(
            None,  # type: ignore[arg-type]
            _bound(),
            _event(),
            fetched={("event", "pi_FAKE000001"): _payment(PaymentStatus.SUCCEEDED)},
            subject="evt_FAKE000001",
            now=NOW,
        )


_DB_TYPE = re.compile(r"^[a-z0-9_.]{1,200}$")  # provider_events.type CHECK, copied


@given(
    type_=st.text(min_size=1, max_size=220).filter(lambda t: t == t.strip()),
    event_len=st.integers(min_value=1, max_value=260),
    object_len=st.integers(min_value=1, max_value=260),
)
def test_storable_agrees_with_the_tables_checks(
    type_: str, event_len: int, object_len: int
) -> None:
    event = _event(type=type_, event_id="e" * event_len, object_ref="o" * object_len)
    expected = bool(_DB_TYPE.match(type_)) and event_len <= 200 and object_len <= 200
    assert repository.storable(event) is expected


@pytest.mark.parametrize("grace", [timedelta(0), timedelta(seconds=-1)])
def test_the_not_ready_grace_must_be_above_zero(grace: timedelta) -> None:
    with pytest.raises(ValueError, match="above zero"):
        EventApplier(
            ledger=None,  # type: ignore[arg-type]
            checkout=None,  # type: ignore[arg-type]
            givers=None,  # type: ignore[arg-type]
            reconcile=None,  # type: ignore[arg-type]
            tenancy=None,  # type: ignore[arg-type]
            enqueue_email=None,  # type: ignore[arg-type]
            vault=None,  # type: ignore[arg-type]
            scheduler=None,  # type: ignore[arg-type]
            not_ready_grace=grace,
        )


def test_the_package_writes_only_its_own_tables() -> None:
    """P07 writes only ``provider_events`` and the two catch-up columns (one writer per
    table, docs/dev/package-contracts.md); its SQL lives only in ``repository``."""
    from pathlib import Path

    import giving.webhooks as pkg

    root = Path(pkg.__file__).parent
    writes = re.compile(r"\b(insert\s+into|update|delete\s+from)\s+([a-z_]+)", re.IGNORECASE)
    found: dict[str, set[str]] = {}
    for path in root.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        tables = {m.group(2).lower() for m in writes.finditer(text)}
        tables = {t for t in tables if "_" in t or t in {"gifts", "payouts", "funds", "givers"}}
        if tables:
            found[path.name] = tables
    assert found == {"repository.py": {"provider_events", "provider_accounts"}}
    repo = (root / "repository.py").read_text(encoding="utf-8")
    # Of provider_accounts, only the two catch-up columns (P04 owns the rest).
    assert '"update provider_accounts set events_cursor = %s,"' in repo
    assert '" events_caught_up_at = coalesce(%s, events_caught_up_at) where id = %s"' in repo
    assert repo.count("provider_accounts set") == 1
