# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 findings F2 and F3 (HIGH): officer grants are instant and silent, so the two-officer
rules are one person's choice.

* F2: an officer makes a second account they control an officer: no wait, no alert. That
  account then approves the first officer's own privacy proposal (export for stewards and
  officers, per-deposit totals), and can be made steward by the first officer (the chain
  check only stops the reverse direction); 24 hours later it opens any giver's name and
  email and downloads ``givers.csv``. The alerts go only to the two accounts one person holds.
* F3: the operator's ``invite-officer`` on a church that already has officers is recorded in
  the church's log but the church is not told (only ``reset-authenticator`` sends
  ``operator_access_notice``); the operator's new officer can then do F1 or F2.

Run by hand: ``pytest tests/hardening_r3/defect_officer_grants.py``."""

from __future__ import annotations

import pytest

from giving.contracts.authz import Role
from giving.ops import commands
from tests.hardening_r3.conftest import officer_alerts
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

EXPORTS = {"threshold": "3", "signoffs": "1", "export_officer": "yes", "export_steward": "yes"}


def test_making_someone_an_officer_tells_the_other_officers(officer: Site) -> None:
    before = officer_alerts(officer)
    officer.person(71, Role.OFFICER)
    assert officer_alerts(officer) > before, "a new officer was made and nobody was told"


def test_an_officer_one_officer_made_cannot_approve_that_officers_proposal(officer: Site) -> None:
    proposed = officer.post(f"{officer.base}/church/settings/policy", EXPORTS)
    assert proposed.status_code == 200
    ((seq,),) = officer.rows("select max(seq) from policy_proposals")
    sock = officer.person(72, Role.OFFICER)  # made by the proposer, a minute ago
    sock.fresh_code()
    sock.post(f"{sock.base}/church/settings/proposals/{seq}/approve")
    ((policy,),) = officer.rows("select policy::text from tenant_settings")
    assert "export_church_data" not in policy, "the proposer's own new account approved it"


def test_an_officer_cannot_make_their_own_new_account_steward(officer: Site) -> None:
    sock = officer.person(73, Role.OFFICER)
    officer.step_up()
    answer = officer.post(f"{officer.base}/church/people/{sock.user_id}/grant", {"role": "steward"})
    pending = officer.rows("select role from user_roles where user_id = %s and role = 'steward'",
                           sock.user_id)  # fmt: skip
    assert answer.status_code != 303 or not pending, (
        "an officer made the account they created a minute ago steward"
    )


def test_the_operator_adding_an_officer_to_a_church_tells_the_church(site: Site) -> None:
    before = officer_alerts(site)
    commands.invite_officer(
        services_of(site.stack), site.church.tenant_id, name="Operator FAKE",
        email="operator-fake@example.test",
    )  # fmt: skip
    assert officer_alerts(site) > before, (
        "the operator added an officer and the church was not told"
    )
