# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log screen shows an entry only as its viewer's decision allows: without the right to
see giver ids, no giver's id (as actor, as subject, as something of theirs, or in the data)
reaches the screen."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from giving.audit import AuditRow, entry_for
from giving.audit.log import HIDDEN
from giving.contracts.authz import Action, Decision, DenyReason, Effect, Field
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from tests.fixtures.strict import allowed_decision

CHURCH = TenantId(uuid.UUID("00000000-0000-4000-8000-000000000001"))
GIVER = "00000000-0000-4000-8000-0000000000a1"
BLIND = allowed_decision(
    Action.VIEW_AUDIT_LOG, redact=frozenset({Field.GIVER_ID, Field.GIVER_NAME})
)
SEES_IDS = allowed_decision(Action.VIEW_AUDIT_LOG, redact=frozenset({Field.GIVER_NAME}))


def row(**change: object) -> AuditRow:
    values: dict[str, object] = {
        "tenant_id": CHURCH,
        "seq": 1,
        "occurred_at": datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        "actor_kind": "user",
        "actor_id": "00000000-0000-4000-8000-0000000000b1",
        "action": "look_up_giver",
        "subject_kind": "giver",
        "subject_id": GIVER,
        "reason_code": "other",
        "reason_sealed": b"\x01" * 33,
        "data": "{}",
        "prev_hash": bytes(32),
        "hash": bytes(32),
    }
    values.update(change)
    return AuditRow(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kind", ["giver", "giver_record", "gift", "schedule", "statement", "payment_method"]
)
def test_a_givers_things_are_hidden_from_someone_who_may_not_see_giver_ids(kind: str) -> None:
    entry = entry_for(row(subject_kind=kind), BLIND)
    assert entry.subject_id == HIDDEN
    assert entry.has_note
    assert entry.reason_code == "other"
    assert entry_for(row(subject_kind=kind), SEES_IDS).subject_id == GIVER


def test_a_giver_as_the_actor_is_hidden_too() -> None:
    entry = entry_for(row(actor_kind="giver", actor_id=GIVER, subject_kind="fund"), BLIND)
    assert entry.actor_id == HIDDEN
    assert entry.subject_id == GIVER  # a fund id is not a giver's: shown


@pytest.mark.parametrize("key", ["giver_id", "gift_id", "statement_id"])
def test_data_that_leads_to_a_giver_is_withheld(key: str) -> None:
    data = f'{{"{key}":"x-1","year":2026}}'
    assert entry_for(row(subject_kind="fund", data=data), BLIND).data == "{}"
    assert entry_for(row(subject_kind="fund", data=data), SEES_IDS).data == data
    plain = '{"year":2026}'
    assert entry_for(row(subject_kind="fund", data=plain), BLIND).data == plain


def test_no_entry_is_shown_under_a_denial() -> None:
    denied = Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED)
    with pytest.raises(InvalidInput):
        entry_for(row(), denied)


@pytest.mark.parametrize(
    ("subject_id", "blind"),
    [
        (f"reason_required:giver_record:{GIVER}", "reason_required:giver_record:hidden"),
        (f"not_permitted:statement:{GIVER}", "not_permitted:statement:hidden"),
        ("not_permitted:fund:f-1", "not_permitted:fund:f-1"),
        ("not_permitted:totals:2026", "not_permitted:totals:2026"),
    ],
)
def test_a_refusal_shows_why_but_not_whose_record_it_was(subject_id: str, blind: str) -> None:
    """Review F14's refusal entries: the deny reason and the kind of thing stay visible; a
    giver's id in them is withheld like any other."""
    denied = row(subject_kind="denied", subject_id=subject_id)
    assert entry_for(denied, BLIND).subject_id == blind
    assert entry_for(denied, SEES_IDS).subject_id == subject_id
