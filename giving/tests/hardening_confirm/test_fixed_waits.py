# SPDX-License-Identifier: AGPL-3.0-or-later
"""The waits of migration 0012 (``church_change_due_at``), each on its own (fix-confirm items 1
and 3): every copy of an alert must be delivered, the contact address's copy among them; a
contact address waits 7 days after its alert was delivered; an account change never takes
effect while a contact change is open, nor sooner than 30 days after one took effect."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.ops.jobs import apply_changes
from tests.fixtures.factories import owner_tx
from tests.hardening_confirm.conftest import open_change, propose_new_account
from tests.web.support import Site, services_of

pytestmark = pytest.mark.db


def _job(site: Site) -> None:
    apply_changes(services_of(site.stack), site.church.tenant_id, site.now())


def _active(site: Site) -> list[tuple[object]]:
    return site.rows("select id from provider_accounts where status = 'active'")


def _contact(site: Site) -> str:
    ((contact,),) = site.rows("select profile ->> 'contact_email' from tenant_settings")
    return str(contact)


def _propose_contact(site: Site, address: str) -> str:
    with site.tx() as conn:
        change = site.stack.church_admin.propose_contact(
            conn, site.church.officer_principal(), address, at=site.now()
        )
    return str(change.id)


def _officer(site: Site, user_id: object) -> Principal:
    """The officer as signed in with a fresh code (the integrity round: a decision written
    straight into the database is no decision)."""
    return Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                     user_id=user_id, roles=frozenset({Role.OFFICER}),  # type: ignore[arg-type]
                     stepped_up=True, session_id=uuid4())  # fmt: skip


def _approve(site: Site, change: str, by: object) -> None:
    with site.tx() as conn:
        site.stack.church_admin.approve_change(
            conn, _officer(site, by), UUID(change), at=site.now()
        )
    _job(site)  # queues the approval's alert


def test_a_copy_not_delivered_holds_the_change(site: Site) -> None:
    old = _active(site)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    with owner_tx(site.church.tenant_id) as owner:  # the contact's copy fails for good
        owner.execute(
            "update outbox_emails set status = 'failed', tries = 5"
            " where dedupe_key like 'officer_alert:account_change_proposed:%%:contact'"
        )
    site.run_mail()  # every other copy goes
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old


def test_an_officers_copy_not_delivered_holds_the_change(site: Site) -> None:
    old = _active(site)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    with owner_tx(site.church.tenant_id) as owner:  # one officer's copy fails for good
        failed = owner.execute(
            "update outbox_emails set status = 'failed', tries = 5"
            " where dedupe_key like 'officer_alert:account_change_proposed:%%'"
            " and dedupe_key not like '%%:contact'"
        ).rowcount
    assert failed >= 1
    site.run_mail()  # the contact address's copy goes
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old


def test_without_a_contact_address_an_account_change_never_takes_effect(site: Site) -> None:
    old = _active(site)
    with owner_tx(site.church.tenant_id) as owner:
        owner.execute(
            "update tenant_settings set profile = jsonb_set(profile, '{contact_email}', 'null')"
        )
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    site.run_mail()
    site.later(timedelta(days=8))
    _job(site)
    assert _active(site) == old


def test_a_contact_address_waits_7_days_after_its_alert_is_delivered(site: Site) -> None:
    old = _contact(site)
    _propose_contact(site, "board-new@example.test")  # no second officer: it waits
    site.later(timedelta(days=2))
    site.run_mail()  # delivered two days after it was asked for
    site.later(timedelta(days=6))
    _job(site)
    assert _contact(site) == old  # 8 days after the request, 6 after delivery
    site.later(timedelta(days=1, hours=1))
    _job(site)
    assert _contact(site) == "board-new@example.test"


def test_no_account_change_while_the_contact_address_is_changing(site: Site) -> None:
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    old = _active(site)
    site.sign_in_officer()
    site.step_up()
    contact = _propose_contact(site, "board-new@example.test")
    propose_new_account(site)
    change, _, _ = open_change(site)
    _approve(site, change, second.user_id)
    site.run_mail()
    site.later(timedelta(hours=73))
    _job(site)
    assert _active(site) == old
    with site.tx() as conn:  # the contact change is cancelled: the account change may go
        site.stack.church_admin.cancel_change(
            conn, site.church.officer_principal(), UUID(contact), at=site.now()
        )
    _job(site)
    assert _active(site) != old


def test_an_account_change_waits_30_days_after_the_contact_address_changed(site: Site) -> None:
    second = site.person(73, Role.OFFICER, settle=timedelta(days=91))
    old = _active(site)
    contact = _propose_contact(site, "board-new@example.test")
    _approve(site, contact, second.user_id)
    site.run_mail()
    site.later(timedelta(days=7, hours=1))
    _job(site)
    assert _contact(site) == "board-new@example.test"
    ((changed_at,),) = site.rows("select applied_at from church_changes where id = %s", contact)
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    change, _, _ = open_change(site)
    _approve(site, change, second.user_id)
    site.run_mail()
    with site.tx() as conn:
        ((due,),) = conn.execute("select church_change_due_at(%s)", (change,)).fetchall()
    assert due >= changed_at + timedelta(days=30)
    site.later(timedelta(hours=73))
    _job(site)
    assert _active(site) == old
    site.later(changed_at + timedelta(days=30, hours=1) - site.now())
    _job(site)
    assert _active(site) != old
