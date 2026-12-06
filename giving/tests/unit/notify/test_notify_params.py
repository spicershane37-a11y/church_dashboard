# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbox parameters are ids and codes of the right shape, nothing else (decision D27)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.email import TEMPLATE_PARAMS, TemplateKind, dedupe_key_for
from giving.contracts.states import SubjectKind
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from giving.notify import BaseUrlLinks
from giving.notify.outbox import RECIPIENT_FOR, SIGN_IN_KINDS, canonical_params, validate_params

T = TemplateKind
ID = str(uuid4())
TOKEN = "A" * 43

GOOD: dict[TemplateKind, dict[str, Any]] = {
    T.GIFT_RECEIPT: {"gift_id": ID},
    T.GIFT_FAILED: {"gift_id": ID, "attempt_id": ID, "failure_code": "expired_card"},
    T.SCHEDULE_CONFIRMATION: {"schedule_id": ID, "authorization_id": ID},
    T.SCHEDULE_CHANGED: {"schedule_id": ID, "authorization_id": ID},
    T.SCHEDULE_CANCELLED: {"schedule_id": ID},
    T.PAYMENT_METHOD_BLOCKED: {"payment_method_id": ID, "failure_code": "account_closed"},
    T.YEAR_END_STATEMENT: {"statement_id": ID},
    T.CORRECTED_STATEMENT: {"statement_id": ID},
    T.GIVER_SIGN_IN_LINK: {"login_token_id": ID, "token": TOKEN},
    T.USER_SIGN_IN_LINK: {"login_token_id": ID, "token": TOKEN},
    T.OFFICER_ALERT: {"alert": "rate_mismatch", "subject_id": "po_FAKE000001", "day": "2026-12-01"},
    T.AUDIT_MONTHLY_SUMMARY: {"month": "2026-11", "head_seq": 0, "head_hash": "0" * 64},
    T.OPERATOR_ACCESS_NOTICE: {"audit_seq": 1},
    T.GIFT_NOT_CONFIRMED: {"gift_id": ID, "attempt_id": ID},
    T.GIFT_SKIPPED: {"schedule_id": ID, "day": "2026-12-01"},
    T.STATEMENT_RESEND: {"statement_id": ID, "audit_seq": 3},
    T.AUDIT_DIGEST: {
        "week": "2026-W49",
        "head_seq": 0,
        "head_hash": "0" * 64,
        "sealed_count": 0,
        "manifest": "1:" + "0" * 16,
    },
    T.SCHEDULE_PAUSED: {"schedule_id": ID, "day": "2026-12-01"},
}


def test_every_kind_has_a_recipient_kind_and_good_parameters() -> None:
    assert set(RECIPIENT_FOR) == set(TemplateKind) == set(GOOD)
    assert {k for k, v in TEMPLATE_PARAMS.items() if "token" in v} == SIGN_IN_KINDS
    for kind, params in GOOD.items():
        validate_params(kind, params)
        assert dedupe_key_for(kind, params).startswith(kind.value + ":")


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        (T.GIFT_RECEIPT, {"gift_id": "giver001@example.test"}),
        (T.GIFT_RECEIPT, {"gift_id": 12}),
        (
            T.AUDIT_DIGEST,
            {"week": "2026-W54", "head_seq": 0, "head_hash": "0" * 64, "sealed_count": 0},
        ),
        (T.AUDIT_DIGEST, {"manifest": "1:not-a-fingerprint"}),
        (T.GIFT_RECEIPT, {"gift_id": ID, "note": "thanks"}),
        (T.GIFT_FAILED, {"failure_code": "Your card is bad"}),
        (T.OFFICER_ALERT, {"alert": "anything"}),
        (T.OFFICER_ALERT, {"subject_id": "a name with spaces"}),
        (T.OFFICER_ALERT, {"day": "December 1"}),
        (T.OFFICER_ALERT, {"day": "2026-02-30"}),
        (T.AUDIT_MONTHLY_SUMMARY, {"month": "2026-13"}),
        (T.AUDIT_MONTHLY_SUMMARY, {"head_seq": -1}),
        (T.AUDIT_MONTHLY_SUMMARY, {"head_seq": True}),
        (T.AUDIT_MONTHLY_SUMMARY, {"head_seq": "5"}),
        (T.AUDIT_MONTHLY_SUMMARY, {"head_hash": "AB" * 32}),
        (T.OPERATOR_ACCESS_NOTICE, {"audit_seq": 0}),
        (T.GIVER_SIGN_IN_LINK, {"token": "short"}),
        (T.GIVER_SIGN_IN_LINK, {"token": "has spaces " * 4}),
    ],
)
def test_parameters_that_are_not_ids_and_codes_are_refused(
    kind: TemplateKind, change: dict[str, Any]
) -> None:
    with pytest.raises(InvalidInput):
        validate_params(kind, {**GOOD[kind], **change})


def test_a_subject_with_a_colon_is_refused_before_it_can_break_the_callers_transaction() -> None:
    """Review N11: ``po:123`` passed the parameter check and then failed the de-duplication
    key's pattern inside the caller's transaction. Now refused by the same rule up front."""
    params = {**GOOD[T.OFFICER_ALERT], "subject_id": "po:123"}
    with pytest.raises(InvalidInput):
        validate_params(T.OFFICER_ALERT, params)
    for subject in ("po_FAKE000001", "x" * 64, "a.b-c_d"):
        good = {**GOOD[T.OFFICER_ALERT], "subject_id": subject}
        validate_params(T.OFFICER_ALERT, good)
        dedupe_key_for(T.OFFICER_ALERT, good)  # never refuses what validate_params accepted


def test_ids_are_written_in_their_one_spelling() -> None:
    """Review N8: an id in upper case is the same id, sealed and keyed in lower case."""
    upper = {"schedule_id": ID.upper(), "authorization_id": ID.upper()}
    validate_params(T.SCHEDULE_CONFIRMATION, upper)
    assert canonical_params(upper) == {"schedule_id": ID, "authorization_id": ID}
    assert canonical_params({"alert": "rate_mismatch", "head_seq": 3}) == {
        "alert": "rate_mismatch",
        "head_seq": 3,
    }


@given(st.text(min_size=1, max_size=80))
def test_no_free_text_passes_as_an_id(text: str) -> None:
    try:
        validate_params(T.GIFT_RECEIPT, {"gift_id": text})
    except InvalidInput:
        return
    assert len(text) == 36
    assert " " not in text
    assert "@" not in text


def test_links_from_a_base_address_and_the_churchs_slug() -> None:
    tenant = TenantId(uuid4())

    class Slugs:
        def slug_for(self, tenant_id: TenantId) -> str:
            assert tenant_id == tenant
            return "test-church-001"

    links = BaseUrlLinks("https://giving.example.test/", Slugs())
    base = "https://giving.example.test/c/test-church-001"
    assert links.manage_giving(tenant) == f"{base}/manage"
    assert links.sign_in(tenant, SubjectKind.GIVER, TOKEN) == f"{base}/sign-in/giver/{TOKEN}"
    assert links.church_pages(tenant) == f"{base}/church"
