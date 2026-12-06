# SPDX-License-Identifier: AGPL-3.0-or-later
"""People and roles, the steward's look-up and the record of who did what, on the real
stack: the 24-hour steward grant and its cancel, a lost authenticator reset, removing a
person for good, the look-up logged before the name is opened, and the record's page and
download."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.contracts.auth import SIGN_IN_CODE_STEP_UP
from giving.contracts.authz import Role
from giving.web import wording
from tests.fixtures.factories import agreed_policy, giver_email, giver_name
from tests.web.support import Site

pytestmark = pytest.mark.db


@pytest.fixture
def officer(site: Site) -> Site:
    site.sign_in_officer()
    site.step_up()
    return site


def person_id(site: Site, n: int) -> str:
    """The id of the person invited as user ``n`` (the newest user)."""
    ((user_id,),) = site.rows("select id::text from users order by created_at desc, id limit 1")
    del n
    return str(user_id)


def invite(officer: Site, n: int, role: str) -> str:
    answer = officer.post(
        f"{officer.base}/church/people",
        {"name": f"Test User {n:03d}", "email": f"user{n:03d}@example.test", "role": role},
    )
    assert answer.status_code == 303, answer.text
    rows = officer.rows(
        "select id::text from users where id <> %s order by created_at desc", officer.church.officer
    )
    return str(rows[0][0])


def test_people_are_listed_and_invited_with_a_first_role(officer: Site) -> None:
    page = officer.client.get(f"{officer.base}/church/people")
    assert page.status_code == 200
    assert "(you)" in page.text
    user_id = invite(officer, 801, "leader")
    page = officer.client.get(f"{officer.base}/church/people?done=1")
    assert user_id in page.text
    assert "Test User 801" in page.text  # church users' names, through a decided read
    assert "user801@example.test" not in page.text
    assert wording.SAVED in page.text
    # Each showing of the names is written down (manage_users, "listed"), the invitation too.
    assert officer.rows(
        "select data::jsonb->>'change' from audit_log where action = 'manage_users' order by seq"
    ) == [("listed",), ("invited",), ("listed",)]


def test_an_invitation_that_is_not_right_is_refused(officer: Site) -> None:
    for form in (
        {"name": "Test User 802", "email": "nonsense", "role": "leader"},
        {"name": "Test User 802", "email": "user802@example.test", "role": "giver"},
    ):
        page = officer.post(f"{officer.base}/church/people", form)
        assert page.status_code == 400
        assert wording.REFUSED_CHANGE in page.text
    assert officer.rows("select count(*) from users") == [(1,)]


def test_a_steward_starts_a_day_later_and_can_be_cancelled_before(officer: Site) -> None:
    # Someone this officer did not bring in (hardening fix A: an officer does not make a
    # steward of a person they invited or gave a role within 30 days; see the next test).
    user_id = str(officer.person(803, Role.LEADER).user_id)
    officer.step_up()
    granted = officer.post(f"{officer.base}/church/people/{user_id}/grant", {"role": "steward"})
    assert granted.status_code == 303
    page = officer.client.get(f"{officer.base}/church/people")
    assert "steward from" in page.text
    assert "Cancel" in page.text
    cancelled = officer.post(f"{officer.base}/church/people/{user_id}/remove", {"role": "steward"})
    assert cancelled.status_code == 303
    actions = officer.rows(
        "select action from audit_log where left(action, 5) = 'role.' order by seq"
    )
    # the first officer's, the new person's leader role, the steward, its cancel
    assert actions == [("role.granted",)] * 3 + [("role.grant_cancelled",)]


def test_an_officer_does_not_make_a_steward_of_someone_they_just_invited(officer: Site) -> None:
    user_id = invite(officer, 804, "leader")
    page = officer.post(f"{officer.base}/church/people/{user_id}/grant", {"role": "steward"})
    assert page.status_code == 400
    assert wording.REFUSED_CHANGE in page.text
    assert officer.rows("select count(*) from user_roles where role = 'steward'") == [(0,)]


def test_nobody_makes_themselves_steward_and_the_last_officer_stays(officer: Site) -> None:
    me = str(officer.church.officer)
    for what, role in (("grant", "steward"), ("remove", "officer")):
        page = officer.post(f"{officer.base}/church/people/{me}/{what}", {"role": role})
        assert page.status_code == 400
        assert wording.REFUSED_CHANGE in page.text


def test_a_lost_authenticator_is_reset_and_a_person_removed_for_good(officer: Site) -> None:
    helper = officer.person(805, Role.LEADER)
    helper_id = str(helper.user_id)
    officer.step_up()
    assert officer.post(f"{officer.base}/church/people/{helper_id}/reset").status_code == 303
    assert officer.rows("select status from users where id = %s", helper_id) == [("invited",)]
    assert helper.client.get(f"{officer.base}/church").status_code == 404  # signed out
    assert officer.post(f"{officer.base}/church/people/{helper_id}/disable").status_code == 303
    assert officer.rows("select status from users where id = %s", helper_id) == [("disabled",)]
    assert officer.rows(
        "select data::jsonb->>'change' from audit_log where action = 'manage_users' order by seq"
    ) == [("disabled",)]


def test_changing_someone_unknown_or_in_an_unknown_way(officer: Site) -> None:
    nobody = "00000000-0000-4000-8000-000000000000"
    page = officer.post(f"{officer.base}/church/people/{nobody}/remove", {"role": "leader"})
    assert page.status_code == 400
    assert wording.WRONG_PERSON in page.text
    assert officer.post(f"{officer.base}/church/people/nonsense/grant").status_code == 404
    assert officer.post(f"{officer.base}/church/people/{nobody}/promote").status_code == 404


def test_people_and_roles_need_a_fresh_code(site: Site) -> None:
    site.sign_in_officer()
    site.later(timedelta(minutes=11))
    page = site.client.get(f"{site.base}/church/people")
    assert page.status_code == 303
    assert "/church/step-up" in page.headers["location"]
    posted = site.post(f"{site.base}/church/people/x/grant", {"role": "leader"})
    assert posted.status_code == 303
    assert posted.headers["location"] == f"{site.base}/church/step-up?next={site.base}/church"


# --- The steward's look-up ---------------------------------------------------------------------


def test_the_steward_opens_one_givers_record_and_the_look_is_written_first(site: Site) -> None:
    site.paid_gift(1)
    ((giver_id,),) = site.rows("select id::text from givers")
    steward = site.person(810, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    assert "Giver number" in steward.client.get(f"{site.base}/church/look-up").text
    form = {"giver": giver_id, "reason": "giver_asked", "note": ""}
    asked = steward.post(f"{site.base}/church/look-up", form)
    assert asked.status_code == 303  # a fresh code first
    steward.fresh_code()
    page = steward.post(f"{site.base}/church/look-up", form)
    assert page.status_code == 200
    assert giver_name(1) in page.text
    assert giver_email(1) in page.text
    assert site.audited("look_up_giver") == [  # the refusal without a fresh code, then the look
        ("denied:step_up_required", "giver_record", giver_id, "giver_asked"),
        ("done", "giver", giver_id, "giver_asked"),
    ]
    assert steward.post(f"{site.base}/church/look-up", {**form, "giver": "x"}).status_code == 404


def test_an_officer_is_not_the_steward(officer: Site) -> None:
    officer.paid_gift(1)
    ((giver_id,),) = officer.rows("select id::text from givers")
    page = officer.post(
        f"{officer.base}/church/look-up", {"giver": giver_id, "reason": "giver_asked"}
    )
    assert page.status_code == 403
    assert giver_name(1) not in page.text
    assert [entry[:2] for entry in officer.audited("look_up_giver")] == [
        ("denied:not_permitted", "giver_record")
    ]


# --- The record of who did what ----------------------------------------------------------------


def test_the_record_is_shown_a_page_at_a_time_and_the_look_is_in_it(officer: Site) -> None:
    page = officer.client.get(f"{officer.base}/church/audit")
    assert page.status_code == 200
    assert "Looked at the record" in page.text  # the look itself, written first
    assert "Next page" in page.text
    later = officer.client.get(f"{officer.base}/church/audit?after=10000")
    assert later.status_code == 200
    assert "Next page" not in later.text


def test_the_records_download_needs_the_right_and_a_reason(site: Site) -> None:
    with site.tx() as conn:
        from dataclasses import replace

        policy = site.stack.tenancy.get_policy(conn)
    # Turning the reviewer on shows more, so two officers agree it (hardening fix A).
    agreed_policy(
        site.church.tenant_id,
        replace(policy, reviewer_enabled=True),
        vault=site.stack.vault,
        at=site.stack.clock.now(),
    )
    site.sign_in_officer()
    site.step_up()
    refused = site.post(f"{site.base}/church/audit/export", {"reason": "board_review"})
    assert refused.status_code == 403
    reviewer = site.person(820, Role.REVIEWER)
    reviewer.fresh_code()
    download = reviewer.post(f"{site.base}/church/audit/export", {"reason": "board_review"})
    assert download.status_code == 200
    assert download.headers["content-disposition"] == 'attachment; filename="record.txt"'
    assert "export_audit_log" in download.text
    assert giver_name(1) not in download.text
