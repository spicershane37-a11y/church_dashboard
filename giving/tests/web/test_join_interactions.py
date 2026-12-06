# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where fix A (who can do what alone) and fix B (operations) meet, on the real stack with
the web app and the change-applying job (``join-A-B.md``).

* A live key is refused when it is proposed, not after the 72-hour wait: no account is
  added, no change is proposed, nobody is alerted to a change that cannot happen.
* A test key whose probe reports a live account is never proposed either.
* A key that turns live during the wait is dropped by the job before it takes effect.

Practice mode's side (the pretend account follows the same first-account and second-officer
rules) is in ``tests/ops/test_trial.py``."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from giving.contracts.authz import Role
from giving.core.ids import ProviderAccountId
from giving.ops.jobs import apply_changes
from giving.providers.keys import NOT_FOR_REAL_MONEY
from tests.fixtures.factories import SAFE_CAPABILITIES, restricted_key
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

WAIT_72 = timedelta(hours=72)


def _changes(site: Site) -> list[tuple[str, str]]:
    return [(str(m), str(s)) for m, s in site.rows("select mode, status from church_changes"
                                                   " order by proposed_at")]  # fmt: skip


def _proposed_alerts(site: Site) -> int:
    ((count,),) = site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s",
        "officer_alert:account_change_proposed:%",
    )
    return int(count)


def _signed_in(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


@pytest.mark.parametrize("key", ["rk_live_FAKE907", "sk_live_FAKE908"])
def test_a_live_key_is_refused_when_proposed_not_after_the_wait(site: Site, key: str) -> None:
    _signed_in(site)
    accounts = site.rows("select count(*) from provider_accounts")
    answer = site.post(
        f"{site.base}/church/processor", {"processor": "fake", "mode": "test", "key": key}
    )
    assert answer.status_code == 400
    assert NOT_FOR_REAL_MONEY.replace("'", "&#39;") in answer.text
    assert site.rows("select count(*) from provider_accounts") == accounts  # nothing added
    assert _changes(site) == [("first", "applied")]  # no change proposed
    assert _proposed_alerts(site) == 0


def test_live_mode_asked_for_is_refused_at_once(site: Site) -> None:
    _signed_in(site)
    answer = site.post(
        f"{site.base}/church/processor",
        {"processor": "fake", "mode": "live", "key": restricted_key(667)},
    )
    assert answer.status_code == 400
    assert _changes(site) == [("first", "applied")]


def _new_account(site: Site, n: int = 668) -> str:
    page = site.post(
        f"{site.base}/church/processor",
        {"processor": "fake", "mode": "test", "key": restricted_key(n)},
    )
    assert page.status_code == 200, page.text
    ((account,),) = site.rows(
        "select id::text from provider_accounts where status = 'pending'"
        " order by created_at desc limit 1"
    )
    secret = site.post(f"{site.base}/church/processor/{account}/secret", {"secret": "whsec_FAKE7"})
    assert secret.status_code == 303
    return str(account)


def test_a_test_key_whose_account_is_live_is_never_proposed(site: Site) -> None:
    _signed_in(site)
    old = str(site.church.account_id)
    account = _new_account(site)
    fake = site.stack.fakes.provider(
        site.church.tenant_id, ProviderAccountId(UUID(account)), webhook_secret=None,
        account_ref="acct_FAKElive0001",
    )  # fmt: skip
    fake.set_capabilities(replace(SAFE_CAPABILITIES, livemode=True))
    answer = site.post(f"{site.base}/church/processor/{account}/activate")
    assert answer.status_code == 400
    assert _changes(site) == [("first", "applied")]
    assert _proposed_alerts(site) == 0
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [(old,)]


def test_a_key_that_turns_live_during_the_wait_is_dropped_before_it_takes_effect(
    site: Site,
) -> None:
    eligible = site.person(63, Role.OFFICER, settle=timedelta(days=91))
    _signed_in(site)
    old = str(site.church.account_id)
    account = _new_account(site)
    assert site.post(f"{site.base}/church/processor/{account}/activate").status_code == 200
    ((change,),) = site.rows("select id::text from church_changes where status = 'pending'")
    eligible.fresh_code()  # approved on the screens (an approval only the program writes)
    eligible.post(f"{site.base}/church/changes/{change}/approve")
    assert site.rows("select status from church_changes where id = %s", change) == [("approved",)]
    fake = site.stack.fakes.get(site.church.tenant_id, ProviderAccountId(UUID(account)))
    fake.set_capabilities(replace(SAFE_CAPABILITIES, livemode=True))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())  # queues alerts
    site.run_mail()
    site.later(WAIT_72 + timedelta(minutes=1))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select status from church_changes where id = %s", change) == [("cancelled",)]
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [(old,)]
