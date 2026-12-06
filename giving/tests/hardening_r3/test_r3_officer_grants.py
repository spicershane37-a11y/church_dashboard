# SPDX-License-Identifier: AGPL-3.0-or-later
"""R3 findings F2 and F3 (HIGH), fixed by hardening fix A items 2 and 3.

* F2: an officer made a second account they controlled an officer, at once and silently,
  and that account approved the first officer's own privacy proposal and could be made
  steward by them. Now an officer grant waits 24 hours with every officer and the contact
  address told; an approver must be an officer of a week whom the proposer did not bring in
  within 30 days; a steward granter likewise, in both directions.
* F3: the operator's ``invite-officer`` on a church that has officers made an officer and
  told nobody. Now it is refused: officers invite officers.

Was ``defect_officer_grants.py`` (not collected while the defects stood). The operator test
asserted that the church was told; by the lead's decision the command is refused instead
for a church with an active officer, so it asserts the refusal and that nothing changed."""

from __future__ import annotations

import pytest

from giving.contracts.authz import Role
from giving.core.errors import PermissionDenied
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
    sock = officer.person(72, Role.OFFICER)  # made by the proposer, a day ago
    sock.fresh_code()
    sock.post(f"{sock.base}/church/settings/proposals/{seq}/approve")
    ((policy,),) = officer.rows("select policy::text from tenant_settings")
    assert "export_church_data" not in policy, "the proposer's own new account approved it"


def test_an_officer_cannot_make_their_own_new_account_steward(officer: Site) -> None:
    sock = officer.person(73, Role.OFFICER)
    officer.sign_in_officer()  # a day passed: sign in again
    officer.step_up()
    answer = officer.post(f"{officer.base}/church/people/{sock.user_id}/grant", {"role": "steward"})
    pending = officer.rows("select role from user_roles where user_id = %s and role = 'steward'",
                           sock.user_id)  # fmt: skip
    assert answer.status_code != 303 or not pending, (
        "an officer made the account they created a minute ago steward"
    )
    assert not pending


def test_the_operator_cannot_add_an_officer_to_a_church_that_has_one(site: Site) -> None:
    before = officer_alerts(site)
    users = site.rows("select count(*) from users")
    with pytest.raises(PermissionDenied):
        commands.invite_officer(
            services_of(site.stack), site.church.tenant_id, name="Operator FAKE",
            email="operator-fake@example.test",
        )  # fmt: skip
    assert site.rows("select count(*) from users") == users
    assert officer_alerts(site) == before
