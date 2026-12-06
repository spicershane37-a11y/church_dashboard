# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 finding F1 (BLOCKER), fixed by hardening fix A item 1: one officer, with one fresh code,
points the church at another processor account (standing for a Stripe account they own).

Before the fix the new account was active at once, the old one disabled, nobody told, and
the next gift's money went there. Now the new account stays pending: the change is proposed,
every officer and the church's contact address are told, a second eligible officer must
approve it and then it waits 72 hours (``tests/web/test_account_change.py`` runs it to the
end). Meanwhile the old account keeps receiving.

Was ``defect_processor_swap.py`` (not collected while the defect stood)."""

from __future__ import annotations

import re
from uuid import UUID

import pytest

from giving.contracts.provider import MethodKind
from giving.core.ids import ProviderAccountId
from tests.fixtures.factories import restricted_key
from tests.hardening_r3.conftest import officer_alerts
from tests.web.support import Site

pytestmark = pytest.mark.db


def _swap(officer: Site) -> str:
    page = officer.post(
        f"{officer.base}/church/processor",
        {"processor": "fake", "mode": "test", "key": restricted_key(666)},
    )
    assert page.status_code == 200, page.text
    ((account,),) = officer.rows(
        "select id::text from provider_accounts where status = 'pending' order by created_at desc"
        " limit 1"
    )
    secret = officer.post(
        f"{officer.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE666"}
    )
    assert secret.status_code == 303
    officer.post(f"{officer.base}/church/processor/{account}/activate")
    return str(account)


def test_one_officer_cannot_quietly_send_the_churchs_money_elsewhere(officer: Site) -> None:
    alerts_before = officer_alerts(officer)
    old = str(officer.church.account_id)
    new = _swap(officer)
    active = officer.rows("select id::text from provider_accounts where status = 'active'")
    assert active == [(old,)], "the swap took effect at once, on one officer's word"
    assert officer.rows("select status from provider_accounts where id = %s", new) == [("pending",)]
    assert officer_alerts(officer) > alerts_before, "no officer was told of the swap"
    # The church's contact address, outside the officers, is told too.
    contact = officer.rows(
        "select count(*) from outbox_emails where dedupe_key like"
        " 'officer_alert:account_change_proposed:%%:contact'"
    )
    assert contact == [(1,)]


def test_the_next_payment_is_not_taken_by_the_account_one_officer_chose(officer: Site) -> None:
    """The money path end to end: the giver pays on the old account's page."""
    new = _swap(officer)
    answer = officer.give(n=8)
    assert answer.status_code == 303
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"]).group(1)  # type: ignore[union-attr]
    ((account,),) = officer.rows("select provider_account_id::text from gifts where"
                                 " checkout_ref = %s", ref)  # fmt: skip
    assert account == str(officer.church.account_id)
    officer.fake().complete_checkout(ref, method_kind=MethodKind.CARD)
    chosen = officer.stack.fakes.get(officer.church.tenant_id, ProviderAccountId(UUID(new)))
    assert len(chosen._payments) == 0, "the giver's money went to the account one officer chose"
    assert len(officer.fake()._payments) == 1  # it went to the church's own account
