# SPDX-License-Identifier: AGPL-3.0-or-later
"""The less travelled paths of hardening fix A on the real stack: the contact address's
cancel link for an officer the operator adds, a second change of a kind already waiting, a
change decided twice, a contact address changed by a second officer or after its wait, a
privacy change left to wait, and the change-applying job when a change cannot be applied."""

from __future__ import annotations

import html
from datetime import timedelta
from uuid import UUID, uuid4

import psycopg
import pytest

from giving.contracts.authz import (
    Principal,
    PrincipalKind,
    Role,
)
from giving.contracts.email import invite_cancel_mac
from giving.contracts.stuck import SET_ASIDE_AFTER_TRIES
from giving.core.errors import Conflict, InvalidInput, PermissionDenied
from giving.integrity.users import seal_contact
from giving.ops import commands
from giving.ops.jobs import apply_changes
from giving.tenancy.admin import NOT_ELIGIBLE
from giving.web import wording
from tests.fixtures.factories import (
    every_user_left,
    owner_tx,
    resigned_state,
    user_email,
    user_name,
)
from tests.web.support import Site, services_of
from tests.web.test_account_change import ELIGIBLE, _change_id, _monthly, _new_key

pytestmark = pytest.mark.db

WEEK = timedelta(days=7, minutes=1)


def _contact(site: Site) -> str:
    with site.tx() as conn:
        return str(site.stack.tenancy.get_profile(conn).contact_email)


def _profile_form(site: Site, contact: str) -> dict[str, str]:
    with site.tx() as conn:
        p = site.stack.tenancy.get_profile(conn)
    return {
        "legal_name": p.legal_name or "", "display_name": p.display_name or "",
        "address": "\n".join(p.address_lines or ()), "phone": p.phone or "",
        "contact_email": contact, "tax_id": p.tax_id or "", "website": p.website or "",
    }  # fmt: skip


# --- The operator's officer and the contact address's link -------------------------------


def _operator_officer(site: Site) -> tuple[UUID, str]:
    with owner_tx(site.church.tenant_id) as owner:  # the last officer left (set-up)
        every_user_left(owner, site.church.tenant_id, vault=site.stack.vault, at=site.now())
    services = services_of(site.stack)
    user_id = commands.invite_officer(
        services, site.church.tenant_id, name=user_name(91), email=user_email(91)
    ).user_id
    proof = invite_cancel_mac(site.stack.vault, site.church.tenant_id, str(user_id))
    return user_id, f"{site.base}/church/invite/{user_id}/{proof}"


def test_the_contact_address_cancels_the_operators_officer_before_it_starts(site: Site) -> None:
    user_id, link = _operator_officer(site)
    page = site.client.get(link)
    assert page.status_code == 200
    assert wording.INVITE_CANCEL in html.unescape(page.text)
    done = site.post(link)
    assert wording.INVITE_CANCELLED in html.unescape(done.text)
    assert site.rows("select count(*) from user_roles where user_id = %s", user_id) == [(0,)]
    again = site.post(link)  # nothing left to cancel
    assert wording.INVITE_NOTHING in html.unescape(again.text)
    for bad in (link[:-1] + ("0" if link[-1] != "0" else "1"), link.replace(str(user_id), "x")):
        assert site.client.get(bad).status_code == 404


def test_once_in_effect_the_contact_address_cannot_remove_the_officer(site: Site) -> None:
    user_id, link = _operator_officer(site)
    site.later(timedelta(hours=73))
    assert wording.INVITE_NOTHING in html.unescape(site.post(link).text)
    contact = Principal(kind=PrincipalKind.SYSTEM, tenant_id=site.church.tenant_id,
                        label="contact")  # fmt: skip
    with pytest.raises(PermissionDenied), site.tx() as conn:
        site.stack.roles.remove_role(conn, user_id, Role.OFFICER, by=contact, at=site.now())


# --- The contact address ---------------------------------------------------------------------


def test_a_contact_address_waits_7_days_then_the_job_changes_it(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    old = _contact(site)
    form = _profile_form(site, "office@example.test")
    assert wording.CONTACT_PROPOSED in html.unescape(
        site.post(f"{site.base}/church/settings/profile", form).text
    )
    second = site.post(f"{site.base}/church/settings/profile", {**form, "contact_email":
                                                                "other@example.test"})  # fmt: skip
    assert wording.CHANGE_WAITING in html.unescape(second.text)
    # Through the service too: the contact address is not changed by a settings change.
    with pytest.raises(PermissionDenied), site.tx() as conn:
        profile = site.stack.tenancy.get_profile(conn)
        from dataclasses import replace

        site.stack.church_admin.change_settings(
            conn, site.church.officer_principal(), at=site.now(),
            profile=replace(profile, contact_email="third@example.test"),
        )  # fmt: skip
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert _contact(site) == old  # not yet
    site.later(WEEK)
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert _contact(site) == old  # nor a week on: the alerts were never delivered (0012)
    site.run_mail()
    site.later(WEEK)
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert _contact(site) == "office@example.test"
    assert site.rows(
        "select count(*) from outbox_emails"
        " where dedupe_key like 'officer_alert:contact_changed:%%'"
    ) != [(0,)]


def test_an_approved_contact_address_still_waits_7_days_and_the_old_one_can_stop_it(
    site: Site,
) -> None:
    """CONFIRM N1: a second officer's approval no longer changes the contact address at
    once; it waits 7 days after the approval reached everyone, the old address included,
    with a stop link."""
    second = site.person(63, Role.OFFICER, settle=ELIGIBLE)
    site.sign_in_officer()
    site.step_up()
    old = _contact(site)
    site.post(f"{site.base}/church/settings/profile", _profile_form(site, "office@example.test"))
    change = _change_id(site)
    second.fresh_code()
    approved = second.post(f"{site.base}/church/changes/{change}/approve")
    assert wording.CHANGE_APPROVED in html.unescape(approved.text)
    assert _contact(site) == old
    again = second.post(f"{site.base}/church/changes/{change}/approve")  # decided already
    assert wording.CHANGE_REFUSED in html.unescape(again.text)
    site.run_mail()
    site.later(WEEK - timedelta(minutes=5))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert _contact(site) == old
    site.later(timedelta(minutes=10))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert _contact(site) == "office@example.test"


def test_the_database_has_the_last_word_on_a_decision(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page's checks passed on a stale view: the database refuses, and the refusal
    becomes words, not an error page."""
    site.person(63, Role.OFFICER, settle=ELIGIBLE)  # so the change waits for a second officer
    fresh = site.person(65, Role.OFFICER)  # brought in by the proposer: not eligible
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/settings/profile", _profile_form(site, "office@example.test"))
    change = UUID(_change_id(site))
    admin = site.stack.church_admin
    monkeypatch.setattr("giving.tenancy.admin._eligible", lambda *a, **k: True)
    who = Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                    user_id=fresh.user_id, roles=frozenset({Role.OFFICER}),
                    stepped_up=True)  # fmt: skip
    with pytest.raises(PermissionDenied, match=NOT_ELIGIBLE), site.tx() as conn:
        admin.approve_change(conn, who, change, at=site.now())
    with site.tx() as conn:
        stale = admin._change(conn, change, site.now())
        admin.cancel_change(conn, site.church.officer_principal(), change, at=site.now())
    monkeypatch.setattr(admin, "_change", lambda *a, **k: stale)
    with pytest.raises(Conflict), site.tx() as conn:
        admin.cancel_change(conn, site.church.officer_principal(), change, at=site.now())


# --- Where the money goes ---------------------------------------------------------------------


def test_a_second_account_change_waits_for_the_first(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    _, status = _new_key(site, 667)
    assert status == 200
    site.later(timedelta(minutes=1))
    _, again = _new_key(site, 668)
    assert again == 400  # in words: another change of this kind is waiting
    assert site.rows("select count(*) from church_changes where status = 'pending'") == [(1,)]


def test_the_job_drops_a_change_whose_account_is_no_longer_pending(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    new, _ = _new_key(site, 669)
    with owner_tx(site.church.tenant_id) as owner:
        owner.execute("update provider_accounts set status = 'disabled' where id = %s", (new,))
    site.run_mail()
    site.later(WEEK)
    applied = apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    del applied
    assert site.rows("select status from church_changes where status <> 'applied'") == [
        ("cancelled",)
    ]


def test_a_change_the_job_cannot_apply_is_set_aside_and_the_officers_told(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.sign_in_officer()
    site.step_up()
    _new_key(site, 670)
    site.run_mail()
    site.later(WEEK)

    def broken(*args: object, **kwargs: object) -> None:
        raise InvalidInput("the processor answered nonsense")

    monkeypatch.setattr(site.stack.accounts, "probe", broken)
    for _ in range(SET_ASIDE_AFTER_TRIES):
        apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select set_aside_at is not null from stuck_items") == [(True,)]
    assert site.rows(
        "select count(*) from outbox_emails where dedupe_key like 'officer_alert:item_set_aside:%%'"
    ) != [(0,)]


def test_paused_gifts_skip_ended_ones_and_blocked_cards(site: Site) -> None:
    """An account change pauses only live repeating gifts, and blocks only usable methods."""
    live = _monthly(site, 1)
    ended = _monthly(site, 2)
    with site.tx() as conn:
        site.stack.scheduler.cancel_schedule(conn, UUID(ended), at=site.now())  # type: ignore[arg-type]
        conn.execute(
            "update payment_methods set status = 'blocked' where giver_id ="
            " (select giver_id from schedules where id = %s)",
            (ended,),
        )
    second = site.person(63, Role.OFFICER, settle=ELIGIBLE)
    site.sign_in_officer()
    site.step_up()
    _new_key(site, 671)
    second.fresh_code()
    second.post(f"{site.base}/church/changes/{_change_id(site)}/approve")
    site.run_mail()
    site.later(timedelta(hours=73))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select status from schedules where id = %s", live) == [("paused",)]
    assert site.rows("select status from schedules where id = %s", ended) == [("cancelled",)]
    # The giver is told in words they can act on, 7 days later (CONFIRM N14).
    assert "Your repeating gift is paused" not in site.run_mail()
    site.later(timedelta(days=7))
    sent = site.run_mail()
    assert "Your repeating gift is paused" in sent
    assert "The change of payment account is complete" in sent


# --- A privacy change left to wait ----------------------------------------------------------


def test_a_privacy_change_left_to_wait_is_applied_by_the_job_after_7_days(site: Site) -> None:
    fresh = site.person(66, Role.OFFICER)  # brought in by the proposer: not eligible
    site.sign_in_officer()
    site.step_up()
    approver = Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                         user_id=fresh.user_id, roles=frozenset({Role.OFFICER}),
                         stepped_up=True, session_id=uuid4())  # fmt: skip
    form = {"threshold": "3", "signoffs": "1", "reviewer": "yes"}
    page = site.post(f"{site.base}/church/settings/policy", form)
    assert wording.PROPOSED_WAITS in html.unescape(page.text)
    ((seq,),) = site.rows("select seq from policy_proposals where status = 'pending'")
    with (
        pytest.raises(Conflict, match="waits its 7 days"),
        site.tx() as conn,
    ):  # nobody approves a waiting change
        site.stack.church_admin.approve_policy(conn, approver, int(seq), at=site.now())
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select policy->>'reviewer_enabled' from tenant_settings") == [("false",)]
    site.later(WEEK)
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select policy->>'reviewer_enabled' from tenant_settings") == [("true",)]


def test_a_waiting_privacy_change_of_a_departed_officer_is_not_applied(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/settings/policy",
              {"threshold": "3", "signoffs": "1", "reviewer": "yes"})  # fmt: skip
    ((seq,),) = site.rows("select seq from policy_proposals where status = 'pending'")
    site.later(WEEK)
    with owner_tx(site.church.tenant_id) as owner:  # the officer who proposed it has gone
        every_user_left(owner, site.church.tenant_id, vault=site.stack.vault, at=site.now())
    with pytest.raises(psycopg.Error), site.tx() as conn:  # the database checks it too
        conn.execute("select policy_apply(%s, %s)", (seq, site.now()))
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select policy->>'reviewer_enabled' from tenant_settings") == [("false",)]


def test_someone_who_is_not_an_officer_decides_nothing(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/settings/profile", _profile_form(site, "office@example.test"))
    site.post(f"{site.base}/church/settings/policy",
              {"threshold": "3", "signoffs": "1", "reviewer": "yes"})  # fmt: skip
    ((seq,),) = site.rows("select seq from policy_proposals where status = 'pending'")
    leader = site.person(67, Role.LEADER)
    leader.fresh_code()
    for path in (f"changes/{_change_id(site)}/approve", f"settings/proposals/{seq}/approve"):
        assert leader.post(f"{site.base}/church/{path}").status_code == 403


# --- Who is told: every officer and the contact address --------------------------------------


def _alert(site: Site) -> None:
    from giving.contracts.email import Recipient, RecipientKind, TemplateKind

    with site.tx() as conn:
        site.stack.outbox(
            conn, kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={"alert": "change_cancelled", "subject_id": "x",
                    "day": site.now().date().isoformat()},
            vault=site.stack.vault, at=site.now(),
        )  # fmt: skip


def _told(site: Site) -> list[str]:
    rows = site.rows(
        "select dedupe_key from outbox_emails"
        " where dedupe_key like 'officer_alert:change_cancelled:%%'"
    )
    return [str(k) for (k,) in rows]


def test_with_no_officer_the_contact_address_is_told_once(site: Site) -> None:
    with owner_tx(site.church.tenant_id) as owner:
        every_user_left(owner, site.church.tenant_id, vault=site.stack.vault, at=site.now())
    _alert(site)
    keys = _told(site)
    assert len(keys) == 1
    assert keys[0].endswith(":contact")


def test_with_no_contact_address_the_officers_are_told_and_it_is_recorded(site: Site) -> None:
    with owner_tx(site.church.tenant_id) as owner:  # past the guard, as the owner
        owner.execute(
            "update tenant_settings set profile = jsonb_set(profile, '{contact_email}', 'null')"
        )
        # A church that has no contact address, as the program would have signed it: the
        # contact row's MAC and the manifest (fix-integrity-2). The owner taking the address
        # away is another case: the address the last signed manifest names is still told
        # (hardening_integrity_2/test_state_anchor.py,
        # test_a_damaged_contact_row_still_lets_the_signed_contact_address_be_told).
        seal_contact(owner, site.church.tenant_id, None, set_by_change=None,
                     vault=site.stack.vault, at=site.now())  # fmt: skip
        resigned_state(owner, site.church.tenant_id, vault=site.stack.vault, at=site.now())
    _alert(site)
    keys = _told(site)
    assert keys == [f"officer_alert:change_cancelled:x:{site.now().date().isoformat()}:"
                    f"{site.church.officer}"]  # fmt: skip
    # Recorded: nobody but the officers could be told.
    assert site.rows("select last_error_code from stuck_items") == [("no_contact",)]
    assert site.rows("select purpose from integrity_events") == []


def test_the_same_alert_again_reaches_the_contact_address_once(site: Site) -> None:
    _alert(site)
    _alert(site)
    assert len([k for k in _told(site) if k.endswith(":contact")]) == 1


def test_an_officer_brought_in_by_the_proposer_cannot_approve_a_privacy_change(
    site: Site,
) -> None:
    site.person(63, Role.OFFICER, settle=ELIGIBLE)  # so the change waits for a second officer
    fresh = site.person(65, Role.OFFICER)  # brought in by the proposer: not eligible
    site.sign_in_officer()
    site.step_up()
    page = site.post(f"{site.base}/church/settings/policy",
                     {"threshold": "3", "signoffs": "1", "reviewer": "yes"})  # fmt: skip
    assert wording.PROPOSED in html.unescape(page.text)
    ((seq,),) = site.rows("select seq from policy_proposals where status = 'pending'")
    fresh.fresh_code()
    refused = fresh.post(f"{site.base}/church/settings/proposals/{seq}/approve")
    assert wording.NOT_ELIGIBLE in html.unescape(refused.text)
    # The job leaves a proposal that waits for a second officer alone.
    site.later(WEEK)
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())
    assert site.rows("select policy->>'reviewer_enabled' from tenant_settings") == [("false",)]


def test_a_refund_seen_of_a_payment_that_named_no_gift_is_recorded(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refunded unmatched payment named no gift: recorded, and nothing to take off the
    people's list (fix A item 4)."""
    import giving.reconcile.service as service

    monkeypatch.setattr(service.repository, "refunds_seen",
                        lambda conn, lines, at: [("pi_FAKE_nogift", None)])  # fmt: skip
    with site.tx() as conn:
        site.stack.reconciler._refunds_seen(
            conn, site.church.tenant_id, UUID(int=1), [], at=site.now()
        )
    assert site.audited("unmatched.refund_seen")[0][1:3] == ("payment", "pi_FAKE_nogift")
