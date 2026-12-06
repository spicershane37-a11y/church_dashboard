# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixed in the integrity round (fix-integrity.md); was ``defect_*.py``.

CONFIRM-2 X3 (HIGH) and X4 (HIGH): one officer takes the other out of an account change
at once, and anyone can make every stop link of a church answer "too many tries".

X3. Removing or disabling another officer now waits 24 hours with everyone told (N2). But
"Reset authenticator" is still at once: the other officer becomes ``invited``, which is not
an active officer, so (a) nobody can approve, and the resetting officer's account change is
left to the 7-day wait; (b) the reset officer is not among the "officers" any alert of the
change is sent to, so they get no email and no stop link; (c) the reset alert itself goes to
active officers only, which is the resetting officer: neither the reset officer nor the
contact address is told of the reset. (The reset also links the two in the record, so the
reset officer cannot approve the other's changes for 90 days even after they set up again.)

X4. ``POST /c/<church>/stop/<token>`` counts every post, good token or not, against the
church's limit of 100 an hour before it looks at the token. Ten addresses posting ten made-up
tokens each fill it: every real stop link of the church (the contact address's included,
whose only way to stop a change is that link) answers "Please wait a little" for the hour,
and again every hour the posts are repeated, for the whole wait."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.authz import Role
from tests.hardening_confirm.conftest import (
    alerts,
    open_change,
    propose_new_account,
    stop_links,
)
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db


def test_resetting_the_other_officer_does_not_leave_them_out(site: Site) -> None:
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    assert second.user_id is not None
    site.sign_in_officer()
    site.step_up()
    reset = site.post(f"{site.base}/church/people/{second.user_id}/reset")
    # Fixed (fix-integrity item 4): a reset of another officer is now a change that waits 24
    # hours, everyone told, so the page answers with that (200), not a redirect.
    assert reset.status_code == 200, reset.text
    assert "Resetting an officer" in reset.text
    told_of_reset = alerts(site, "authenticator_reset")
    propose_new_account(site)
    _, mode, _ = open_change(site)
    told = alerts(site, "account_change_proposed")
    assert mode == "two_officer" or str(second.user_id) in told, (
        f"mode {mode}; the change's alert went to {told}; the reset's to {told_of_reset}"
    )


def test_the_contact_address_can_stop_a_change_whatever_others_post(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    site.run_mail()
    contact = stop_links(site)["contact"][0]
    made_up = f"{site.base}/stop/" + "A" * 43
    for n in range(10):
        outsider = browser(site.app, (f"2001:db8:{n:x}::1", 1))
        page = outsider.get(made_up)
        for _ in range(10):
            outsider.post(made_up, data={"csrf": csrf_of(page)})
    reader = browser(site.app, ("192.0.2.200", 1))
    answer = reader.post(contact, data={"csrf": csrf_of(reader.get(contact))})
    status = site.rows("select status from church_changes where id = %s", change)
    assert status == [("cancelled",)], (answer.status_code, status)
