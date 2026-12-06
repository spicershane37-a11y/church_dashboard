# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 finding F1 (BLOCKER): one officer, with one fresh code, points the church at another
processor account (standing for a Stripe account they own) and the next gift's money goes
there. No second officer, no wait, no alert to anyone; the old account is disabled at once.

Run by hand: ``pytest tests/hardening_r3/defect_processor_swap.py`` (fails while the defect
is there)."""

from __future__ import annotations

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
    # What happens today: the new account is active at once and the old one disabled...
    if active == [(new,)]:
        answer = officer.give(n=7)
        assert answer.status_code == 303
        ((account,),) = officer.rows(
            "select provider_account_id::text from gifts order by created_at desc limit 1"
        )
        assert account == new  # ...and the next gift is made there,
        assert account != old  # not on the old account.
    # What should happen: a second officer, or a wait with every officer told first.
    assert active == [(old,)], "the swap took effect at once, on one officer's word"
    assert officer_alerts(officer) > alerts_before, "no officer was told of the swap"


def test_the_next_payment_is_not_taken_by_the_account_one_officer_chose(officer: Site) -> None:
    """The money path end to end: the giver pays on the new account's page."""
    new = _swap(officer)
    answer = officer.give(n=8)
    assert answer.status_code == 303
    ref = answer.headers["location"].rsplit("/", 1)[1]
    fake = officer.stack.fakes.get(officer.church.tenant_id, ProviderAccountId(UUID(new)))
    fake.complete_checkout(ref, method_kind=MethodKind.CARD)
    assert len(fake._payments) == 0, "the giver's money went to the account one officer chose"
