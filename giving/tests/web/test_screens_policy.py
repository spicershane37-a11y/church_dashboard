# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two-officer step for a sensitive privacy change, on the real stack
(build-notes/screens.md item 1): one officer proposes, a different officer approves with a
fresh code, the proposer never can, proposals lapse, every officer is alerted on proposing and
on approving, and all of it is in the record."""

from __future__ import annotations

import html
from datetime import timedelta

import psycopg
import pytest

from giving.contracts.authz import Action, ChurchPolicy, Principal, PrincipalKind, Role
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.ops.jobs import apply_changes
from giving.tenancy.admin import PROPOSAL_LIFETIME, PROPOSER_CANNOT_APPROVE
from giving.web import wording
from tests.conftest import TestDatabase
from tests.fixtures.factories import agreed_policy, user_email
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db

LOWER = {"threshold": "3", "signoffs": "1", "reviewer": ""}


ELIGIBLE = timedelta(days=91)  # CONFIRM N1: not linked to the proposer within 90 days
"""Hardening fix A item 2: a second officer may approve once an officer for 7 days and, if
the proposer brought them in, 30 days after that."""

_SECONDS: dict[int, Site] = {}


@pytest.fixture
def first(site: Site) -> Site:
    """The church's officer, with a fresh code, after raising the threshold to 5 (a change
    that hides more needs no second officer). A second officer (63), whom the first made a
    month ago, is eligible to approve (fix A)."""
    _SECONDS[id(site)] = site.person(63, Role.OFFICER, settle=ELIGIBLE)
    site.sign_in_officer()
    site.step_up()
    raised = site.post(f"{site.base}/church/settings/policy", {**LOWER, "threshold": "5"})
    assert raised.status_code == 303
    return site


def _text(response: object) -> str:
    return html.unescape(response.text)  # type: ignore[attr-defined]


def _threshold(site: Site) -> str:
    ((value,),) = site.rows("select policy->>'small_group_threshold' from tenant_settings")
    return str(value)


def _seq(site: Site) -> int:
    ((seq,),) = site.rows("select max(seq) from audit_log where action = 'policy.proposed'")
    return int(seq)


def _alerts(site: Site, code: str) -> int:
    ((count,),) = site.rows(
        "select count(*) from outbox_emails where dedupe_key like %s", f"officer_alert:{code}:%"
    )
    return int(count)


def _second(site: Site, n: int = 63, by: Site | None = None) -> Site:
    """The eligible second officer (63) with a fresh code; or a new officer ``n`` made now
    by ``by`` (not eligible to approve for a month)."""
    if n == 63:
        other = _SECONDS[id(site)]
    else:
        granter = None
        if by is not None:
            granter = Principal(
                kind=PrincipalKind.USER, tenant_id=site.church.tenant_id, user_id=by.user_id,
                roles=frozenset({Role.OFFICER}), stepped_up=True,
            )  # fmt: skip
        other = site.person(n, Role.OFFICER, by=granter)
    other.fresh_code()
    return other


def test_lowering_the_threshold_is_proposed_then_approved_by_another_officer(first: Site) -> None:
    proposed = first.post(f"{first.base}/church/settings/policy", LOWER)
    assert proposed.status_code == 200
    assert wording.PROPOSED in _text(proposed)
    assert _threshold(first) == "5"  # nothing changed yet
    seq = _seq(first)
    assert _alerts(first, "policy_proposed") == 2  # both officers
    page = _text(first.client.get(f"{first.base}/church/settings"))
    assert "Hide any total from fewer than this many givers: from 5 to 3" in page
    assert "You proposed this change." in page
    assert f"/proposals/{seq}/approve" not in page
    # The proposer cannot approve it, even by posting the form.
    own = first.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.OWN_PROPOSAL in _text(own)
    assert _threshold(first) == "5"
    second = _second(first)
    page = _text(second.client.get(f"{first.base}/church/settings"))
    assert f"/proposals/{seq}/approve" in page
    approved = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_APPROVED in _text(approved)
    assert _threshold(first) == "3"
    assert _alerts(first, "policy_approved") == 2  # both officers
    actions = [
        (str(a), str(actor))
        for a, actor in first.rows(
            "select action, actor_id from audit_log where action like 'policy.%%'"
            " or action = 'settings.update' order by seq"
        )
    ]
    officer, other = str(first.church.officer), str(second.user_id)
    assert actions[-3:] == [
        ("policy.proposed", officer),
        ("settings.update", other),
        ("policy.approved", other),
    ]
    # Approved once: a second approval is refused.
    again = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_REFUSED in _text(again)


def _cadence(site: Site) -> str | None:
    ((value,),) = site.rows("select policy->>'totals_cadence' from tenant_settings")
    return None if value is None else str(value)


def test_totals_after_each_deposit_needs_a_second_officer_and_once_a_month_does_not(
    first: Site,
) -> None:
    """Fix-round-2 C1: publishing totals more often shows changes over shorter windows, so
    one officer alone only proposes it; going back to monthly is made at once."""
    page = _text(first.client.get(f"{first.base}/church/settings"))
    assert '<option value="monthly" selected>' in page
    keep = {"threshold": "5", "signoffs": "1", "reviewer": ""}
    proposed = first.post(
        f"{first.base}/church/settings/policy", {**keep, "cadence": "per_deposit"}
    )
    assert wording.PROPOSED in _text(proposed)
    assert _cadence(first) is None  # still monthly (the default is not written)
    page = _text(first.client.get(f"{first.base}/church/settings"))
    assert (
        "How often the totals are brought up to date: from once a month to after each deposit"
        in page
    )
    second = _second(first)
    approved = second.post(f"{first.base}/church/settings/proposals/{_seq(first)}/approve")
    assert wording.PROPOSAL_APPROVED in _text(approved)
    assert _cadence(first) == "per_deposit"
    back = second.post(f"{first.base}/church/settings/policy", {**keep, "cadence": "monthly"})
    assert back.status_code == 303
    assert _cadence(first) is None
    wrong = second.post(f"{first.base}/church/settings/policy", {**keep, "cadence": "hourly"})
    assert wrong.status_code == 400  # refused plainly, like a threshold that is no number
    assert _cadence(first) is None


def test_a_proposal_lapses(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    second = _second(first)
    first.later(PROPOSAL_LIFETIME)
    # Three days end any session: the second officer signs in again.
    second.post(f"{first.base}/church/sign-in", {"email": user_email(63)})
    second.use_link(second.last_link())
    second.later(timedelta(seconds=31))
    assert second.post(f"{first.base}/church/code", {"code": second.code()}).status_code == 303
    second.fresh_code()
    answer = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_REFUSED in _text(answer)
    assert _threshold(first) == "5"
    assert "A change waiting for a second officer" not in _text(
        second.client.get(f"{first.base}/church/settings")
    )
    # A lapsed proposal no longer blocks a new one.
    again = second.post(f"{first.base}/church/settings/policy", LOWER)
    assert wording.PROPOSED in _text(again)


def test_any_officer_may_withdraw_it(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    withdrawn = first.post(f"{first.base}/church/settings/proposals/{seq}/withdraw")
    assert wording.PROPOSAL_WITHDRAWN in _text(withdrawn)
    second = _second(first)
    answer = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_REFUSED in _text(answer)
    assert _threshold(first) == "5"
    assert first.rows("select count(*) from audit_log where action = 'policy.withdrawn'") == [(1,)]


def test_one_proposal_at_a_time(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    reviewer = first.post(f"{first.base}/church/settings/policy", {**LOWER, "reviewer": "yes"})
    assert wording.PROPOSAL_WAITING in _text(reviewer)
    assert first.rows("select count(*) from audit_log where action = 'policy.proposed'") == [(1,)]


def test_a_proposal_made_stale_by_another_change_cannot_be_approved(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    # A change that needs no second officer, made since: the proposal no longer describes
    # the change the officers were told of.
    assert (
        first.post(
            f"{first.base}/church/settings/policy", {**LOWER, "threshold": "5", "signoffs": "2"}
        ).status_code
        == 303
    )
    second = _second(first)
    answer = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_REFUSED in _text(answer)
    assert _threshold(first) == "5"


def test_widening_who_may_download_the_churchs_data_needs_a_second_officer(
    first: Site,
) -> None:
    answer = first.post(
        f"{first.base}/church/settings/policy",
        {**LOWER, "threshold": "5", "export_officer": "yes", "export_steward": "yes"},
    )
    assert wording.PROPOSED in _text(answer)
    page = _text(first.client.get(f"{first.base}/church/settings"))
    assert "Officers may download the church's data" in page
    assert "The giving steward may download the church's data" in page
    seq = _seq(first)
    second = _second(first)
    second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    with first.tx() as conn:
        policy = first.stack.tenancy.get_policy(conn)
    assert Action.EXPORT_CHURCH_DATA in policy.permissions(Role.OFFICER)
    assert Action.EXPORT_CHURCH_DATA in policy.permissions(Role.STEWARD)
    # Taking it away again hides more: no second officer needed.
    assert (
        second.post(f"{first.base}/church/settings/policy", {**LOWER, "threshold": "5"}).status_code
        == 303
    )
    with first.tx() as conn:
        policy = first.stack.tenancy.get_policy(conn)
    assert Action.EXPORT_CHURCH_DATA not in policy.permissions(Role.OFFICER)
    assert dict(policy.widen) == {}


def test_approving_needs_a_fresh_code_and_the_officer_role(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    second = _SECONDS[id(first)]
    second.later(timedelta(minutes=30))
    answer = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert answer.status_code == 303
    assert "/church/step-up" in answer.headers["location"]
    bookkeeper = first.person(64, Role.BOOKKEEPER)
    bookkeeper.fresh_code()
    refused = bookkeeper.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert refused.status_code == 403
    assert _threshold(first) == "5"


def test_unknown_proposals_and_actions_are_not_found(first: Site) -> None:
    base = f"{first.base}/church/settings/proposals"
    assert first.post(f"{base}/999/approve").status_code == 404
    assert first.post(f"{base}/x/approve").status_code == 404
    assert first.post(f"{base}/1/explode").status_code == 404


def test_the_rules_in_the_package(first: Site) -> None:
    admin = first.stack.church_admin
    officer = first.church.officer_principal()
    with first.tx() as conn:
        current = first.stack.tenancy.get_policy(conn)
        with pytest.raises(InvalidInput):  # hides more: made directly, not proposed
            admin.propose_policy(
                conn, officer, ChurchPolicy(small_group_threshold=6), at=first.now()
            )
        with pytest.raises(NotFound):
            admin.withdraw_policy(conn, officer, 1, at=first.now())
        proposal = admin.propose_policy(
            conn, officer, ChurchPolicy(small_group_threshold=3), at=first.now()
        )
        assert proposal.status == "pending"
        assert current.small_group_threshold == 5
        with pytest.raises(PermissionDenied, match=PROPOSER_CANNOT_APPROVE):
            admin.approve_policy(conn, officer, proposal.seq, at=first.now())
        with pytest.raises(Conflict):
            admin.propose_policy(conn, officer, ChurchPolicy(reviewer_enabled=True), at=first.now())
        statuses = [p.status for p in admin.policy_proposals(conn, at=first.now())]
        assert statuses == ["pending"]


def test_a_later_proposal_after_a_withdrawn_one(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    first.post(f"{first.base}/church/settings/proposals/{_seq(first)}/withdraw")
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    second = _second(first)
    approved = second.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_APPROVED in _text(approved)
    assert _threshold(first) == "3"


def test_a_role_given_the_settings_is_still_no_second_officer(first: Site) -> None:
    """A church may let another role manage settings; approving a sensitive change still
    needs an officer as the second (``check_policy_change`` on approval)."""
    from dataclasses import replace

    with first.tx() as conn:
        policy = first.stack.tenancy.get_policy(conn)
        widened = replace(policy, widen={Role.BOOKKEEPER: frozenset({Action.MANAGE_SETTINGS})})
    # As two officers agreed it: the policy with its MAC and the signed manifest.
    agreed_policy(first.church.tenant_id, widened, vault=first.stack.vault, at=first.now())
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    bookkeeper = first.person(66, Role.BOOKKEEPER)
    bookkeeper.fresh_code()
    answer = bookkeeper.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert answer.status_code == 403
    assert _threshold(first) == "5"


# --- The proposals' own table (fix-round-2 C4) ------------------------------------------------


def test_the_database_refuses_an_approval_by_the_proposer_and_any_direct_write(
    first: Site, test_db: TestDatabase
) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    officer = first.church.officer
    with first.tx() as conn:
        assert conn.execute("select seq, status from policy_proposals").fetchall() == [
            (seq, "pending")
        ]
    # The program's login writes proposals only through the two functions.
    for sql in (
        "update policy_proposals set status = 'withdrawn'",
        "delete from policy_proposals",
        "insert into policy_proposals (tenant_id, seq, proposed_by, proposed_at, expires_at,"
        " policy, base_hash) select tenant_id, seq + 1, proposed_by, proposed_at, expires_at,"
        " policy, base_hash from policy_proposals",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), first.tx() as conn:
            conn.execute(sql)
    # The function refuses the proposer as approver, whatever the program asked.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), first.tx() as conn:
        conn.execute(
            "select policy_decide(%s, %s, 'user', %s, 'approved', %s)",
            (seq, officer, str(officer), first.now()),
        )
    # And the table itself, even for its owner.
    with (
        psycopg.Connection.connect(test_db.owner_url) as owner,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        owner.execute(
            "select set_config('app.tenant_id', %s, false)", (str(first.church.tenant_id),)
        )
        owner.execute(
            "update policy_proposals set status = 'approved', decided_by = proposed_by,"
            " decided_at = proposed_at"
        )
    assert _threshold(first) == "5"


def test_an_approval_needs_the_proposer_still_an_active_officer(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    second = _second(first)
    removed = second.post(
        f"{first.base}/church/people/{first.church.officer}/remove", {"role": "officer"}
    )
    assert removed.status_code in {200, 303}, removed.text
    # Removing an officer waits 24 hours after everyone is told (migration 0012).
    first.run_mail()
    first.later(timedelta(hours=25))
    apply_changes(services_of(first.stack), first.church.tenant_id, first.now())
    with first.tx() as conn:
        ((still,),) = conn.execute(
            "select is_active_officer(%s, %s)", (first.church.officer, first.now())
        ).fetchall()
    assert still is False
    third = _second(first, 64, by=second)
    answer = third.post(f"{first.base}/church/settings/proposals/{seq}/approve")
    assert wording.PROPOSAL_REFUSED in _text(answer)
    assert _threshold(first) == "5"
    # The database says the same if the program did not ask.
    with pytest.raises(psycopg.errors.InsufficientPrivilege), first.tx() as conn:
        conn.execute(
            "select policy_decide(%s, %s, 'user', %s, 'approved', %s)",
            (seq, third.user_id, str(third.user_id), first.now()),
        )


def test_an_approval_needs_the_approver_an_active_officer(first: Site) -> None:
    """A principal that claims the officer role (a stale session) but is no active
    officer in the church's own rows is refused, by the program and the database."""
    from giving.contracts.authz import Principal, PrincipalKind

    first.post(f"{first.base}/church/settings/policy", LOWER)
    seq = _seq(first)
    leader = first.person(65, Role.LEADER)
    claimed = Principal(
        kind=PrincipalKind.USER, tenant_id=first.church.tenant_id, user_id=leader.user_id,
        roles=frozenset({Role.OFFICER}), stepped_up=True,
    )  # fmt: skip
    with pytest.raises(PermissionDenied), first.tx() as conn:
        first.stack.church_admin.approve_policy(conn, claimed, seq, at=first.now())
    with pytest.raises(psycopg.errors.InsufficientPrivilege), first.tx() as conn:
        conn.execute(
            "select policy_decide(%s, %s, 'user', %s, 'approved', %s)",
            (seq, leader.user_id, str(leader.user_id), first.now()),
        )
    assert _threshold(first) == "5"


def test_a_lapsed_proposal_makes_way_for_a_new_one(first: Site) -> None:
    first.post(f"{first.base}/church/settings/policy", LOWER)
    old = _seq(first)
    first.later(PROPOSAL_LIFETIME + timedelta(minutes=1))
    first.sign_in_officer()
    first.step_up()
    again = first.post(f"{first.base}/church/settings/policy", LOWER)
    assert wording.PROPOSED in _text(again)
    with first.tx() as conn:
        rows = conn.execute("select seq, status from policy_proposals order by seq").fetchall()
    assert rows == [(old, "lapsed"), (_seq(first), "pending")]
