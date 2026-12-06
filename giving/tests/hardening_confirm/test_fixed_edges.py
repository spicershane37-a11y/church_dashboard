# SPDX-License-Identifier: AGPL-3.0-or-later
"""The edges of the fixes after the confirming review (fix-confirm items 2, 4, 5, 6): each
refusal and each fallback of the new code, through the real services and pages."""

from __future__ import annotations

import html
import io
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from giving.audit import verify_chain
from giving.audit.verify import Problem
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.email import ClaimLink, claim_mac
from giving.contracts.ledger import PaymentMethodStatus
from giving.core.errors import Conflict, NotFound, PermissionDenied
from giving.core.ids import ProviderAccountId
from giving.ops.upgrade import Upgraded
from giving.ops.upgrade import _lists as upgrade_lists
from giving.providers.activation import activation_confirmed
from giving.vault.church_mac import MacPurpose, church_mac_checks
from giving.web import wording
from tests.fixtures.factories import owner_tx
from tests.hardening_confirm.conftest import alerts, propose_new_account
from tests.hardening_confirm.test_fixed_not_mine import _paid
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db

DAY = timedelta(days=1)


def _as_officer(site: Site, user_id: object) -> Principal:
    """A principal that says it is an officer (what the screens would pass): the database
    decides whether it really is one."""
    return Principal(kind=PrincipalKind.USER, tenant_id=site.church.tenant_id,
                     user_id=user_id, roles=frozenset({Role.OFFICER}),  # type: ignore[arg-type]
                     stepped_up=True, session_id=uuid4())  # fmt: skip


# --- Removing an officer (item 2) ------------------------------------------------------------


def test_removing_an_officer_is_refused_plainly(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=DAY)
    leader = site.person(72, Role.LEADER)
    admin = site.stack.church_admin
    me = site.church.officer_principal()
    with pytest.raises(PermissionDenied), site.tx() as conn:  # oneself: that is leave
        admin.remove_officer(conn, me, site.church.officer, "disable", at=site.now())
    with pytest.raises(NotFound), site.tx() as conn:  # not an officer
        admin.remove_officer(conn, me, leader.user_id, "disable", at=site.now())  # type: ignore[arg-type]
    with pytest.raises(PermissionDenied), site.tx() as conn:  # not really an officer
        admin.remove_officer(
            conn,
            _as_officer(site, leader.user_id),
            honest.user_id,
            "disable",
            at=site.now(),  # type: ignore[arg-type]
        )
    with site.tx() as conn:
        change = admin.remove_officer(conn, me, honest.user_id, "remove_role", at=site.now())  # type: ignore[arg-type]
    with pytest.raises(Conflict), site.tx() as conn:  # already waiting
        admin.remove_officer(conn, me, honest.user_id, "disable", at=site.now())  # type: ignore[arg-type]
    with site.tx() as conn:
        admin.cancel_change(conn, me, change.id, at=site.now())
    with pytest.raises(Conflict, match="cancelled"), site.tx() as conn:  # closed already
        admin.cancel_change(conn, me, change.id, at=site.now())


def test_the_last_officer_cannot_leave_nor_someone_who_is_not_one(site: Site) -> None:
    with pytest.raises(Conflict), site.tx() as conn:
        site.stack.church_admin.leave(
            conn, site.church.officer_principal(), "disable", at=site.now()
        )
    leader = site.person(72, Role.LEADER)
    with pytest.raises(NotFound), site.tx() as conn:
        site.stack.church_admin.leave(
            conn, _as_officer(site, leader.user_id), "remove_role", at=site.now()
        )


def test_an_officer_in_effect_is_never_removed_through_the_roles_alone(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=DAY)
    with pytest.raises(PermissionDenied, match="change everyone is told of"), site.tx() as conn:
        site.stack.roles.remove_role(
            conn, honest.user_id, Role.OFFICER,  # type: ignore[arg-type]
            by=site.church.officer_principal(), at=site.now(),
        )  # fmt: skip


def test_the_settings_page_shows_a_waiting_removal(site: Site) -> None:
    honest = site.person(71, Role.OFFICER, settle=DAY)
    site.sign_in_officer()
    site.step_up()
    site.post(f"{site.base}/church/people/{honest.user_id}/disable")
    page = html.unescape(site.client.get(f"{site.base}/church/settings").text)
    assert wording.REMOVAL_TITLE in page
    assert f"disable officer {honest.user_id}" in page


def test_an_officer_who_disables_their_own_account_leaves_at_once(site: Site) -> None:
    other = site.person(72, Role.OFFICER, settle=DAY)
    other.fresh_code()
    left = other.post(f"{site.base}/church/people/{other.user_id}/disable")
    assert wording.LEFT in html.unescape(left.text)
    assert site.rows("select status from users where id = %s", other.user_id) == [("disabled",)]
    assert "contact" in alerts(site, "officer_removed")


# --- Former officers told (item 2) -----------------------------------------------------------


def test_an_officer_who_left_and_came_back_gets_one_copy(site: Site) -> None:
    back = site.person(72, Role.OFFICER, settle=DAY)
    back.fresh_code()
    back.post(f"{site.base}/church/people/{back.user_id}/remove", {"role": "officer"})
    with site.tx() as conn:  # made an officer again by the church's officer
        site.stack.roles.grant_role(
            conn,
            back.user_id,
            Role.OFFICER,
            by=site.church.officer_principal(),
            at=site.now(),  # type: ignore[arg-type]
        )
    site.later(DAY + timedelta(minutes=1))
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    told = alerts(site, "account_change_proposed")
    assert told.count(str(back.user_id)) == 1


def test_a_former_officers_address_that_will_not_open_is_recorded(site: Site) -> None:
    gone = site.person(72, Role.OFFICER, settle=DAY)
    gone.fresh_code()
    gone.post(f"{site.base}/church/people/{gone.user_id}/remove", {"role": "officer"})
    with owner_tx(site.church.tenant_id) as owner:  # damaged, as by a bad restore
        owner.execute(
            "update users set identity_sealed = '\\x00'::bytea where id = %s", (gone.user_id,)
        )
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    told = alerts(site, "account_change_proposed")
    assert str(gone.user_id) not in told
    assert "contact" in told
    stuck = site.rows(
        "select last_error_code from stuck_items where subject_id like %s",
        f"%:{gone.user_id}",
    )
    assert stuck == [("address_unreadable",)]


# --- "This was not me" (item 6) --------------------------------------------------------------


def test_not_mine_leaves_a_card_already_blocked_as_it_is(site: Site) -> None:
    outsider = _paid(site, 5, frequency="monthly", name="Someone Else FAKE", amount="9.00")
    ((schedule, method),) = site.rows(
        "select s.id::text, s.payment_method_id from schedules s join gifts g"
        " on g.schedule_id = s.id where g.id = %s", outsider
    )  # fmt: skip
    ((claim,),) = site.rows("select id::text from gift_claims where schedule_id = %s", schedule)
    with site.tx() as conn:  # blocked already (a processor said the card is closed)
        site.stack.givers.set_payment_method_status(
            conn, method, PaymentMethodStatus.BLOCKED, at=site.now()
        )
    ((before,),) = site.rows("select updated_at from payment_methods where id = %s", method)
    mac = claim_mac(site.stack.vault, site.church.tenant_id, claim, ClaimLink.NOT_MINE)
    link = f"{site.base}/claim/{claim}/not-mine/{mac}"
    reader = browser(site.app, ("203.0.113.250", 1))
    site.later(timedelta(minutes=5))
    assert reader.post(link, data={"csrf": csrf_of(reader.get(link))}).status_code == 200
    assert site.rows("select status, updated_at from payment_methods where id = %s", method) == [
        ("blocked", before)
    ]


# --- Activation MACs (item 4) ----------------------------------------------------------------


def test_an_activation_mac_is_checked_for_this_account_and_this_key(
    site: Site, superuser: Any
) -> None:
    tenant, account = site.church.tenant_id, site.church.account_id
    vault = site.stack.vault
    with site.tx() as conn:
        assert activation_confirmed(conn, tenant, account, vault=vault)
        assert not activation_confirmed(conn, tenant, ProviderAccountId(uuid4()), vault=vault)
        assert not church_mac_checks(  # a key version the church never had
            conn, tenant, MacPurpose.ACTIVATION, account,
            version=999, mac=b"\x00" * 32, vault=vault,
        )  # fmt: skip
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(  # another processor account's activation, copied over
            "insert into account_activations (tenant_id, account_id, change_id, account_ref,"
            " activated_at, key_version, mac, row_mac, created_at) select tenant_id,"
            " account_id, gen_random_uuid(), 'acct_FAKE_other', activated_at, key_version, mac,"
            " row_mac, created_at"  # row_mac: the activation's MAC from migration 0013 on
            " from account_activations where tenant_id = %s and account_id = %s",
            (tenant, account),
        )
        superuser.execute(  # and the account's own MAC overwritten
            "update account_activations set mac = %s, row_mac = %s where tenant_id = %s"
            " and account_id = %s and account_ref <> 'acct_FAKE_other'",
            (b"\x01" * 32, b"\x02" + b"\x00\x00\x00\x01" + b"\x01" * 32, tenant, account),
        )
    with site.tx() as conn:
        assert not activation_confirmed(conn, tenant, account, vault=vault)
    with superuser.transaction():  # what migration 0012 lists as in use before it ran
        superuser.execute(
            "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
            " select tenant_id, id, account_ref from provider_accounts"
            " where tenant_id = %s and id = %s",
            (tenant, account),
        )
    with site.tx() as conn:  # and its MAC, as upgrade-integrity writes it (migration 0015)
        upgrade_lists(conn, tenant, vault, site.now(), Upgraded())
    with site.tx() as conn:
        assert activation_confirmed(conn, tenant, account, vault=vault)


# --- The audit anchor (item 5) ---------------------------------------------------------------


def test_a_mac_cut_from_before_the_rules_is_caught_by_the_anchors_count(
    officer: Site, superuser: Any
) -> None:
    """Entries from before migration 0012 need no MAC, but the anchor counts the MACs there
    were: one cut there is still seen."""
    tenant = officer.church.tenant_id
    for value in ("off", "on"):
        officer.post(f"{officer.base}/church/switches", {"mail": value})
    with superuser.transaction():
        superuser.execute("set local session_replication_role = replica")
        superuser.execute(  # as for a church that was running when 0012 came
            "insert into audit_rules_from (tenant_id, from_seq) values (%s, 1000000)", (tenant,)
        )
        superuser.execute(
            "delete from audit_macs where tenant_id = %s and seq = (select min(seq)"
            " from audit_macs where tenant_id = %s)",
            (tenant, tenant),
        )
    with officer.tx() as conn:  # the starting point's MAC, as upgrade-integrity writes it
        upgrade_lists(conn, tenant, officer.stack.vault, officer.now(), Upgraded())
    with officer.tx() as conn:
        found = verify_chain(conn, tenant_id=tenant, vault=officer.stack.vault)
    assert found.problem is Problem.MACS_FEWER


def test_verify_audit_says_when_the_digests_fingerprint_differs(ops: Any) -> None:
    from giving.ops import cli
    from tests.fixtures.real_stack import ready_church

    church = ready_church(ops.services)

    def run(*extra: str) -> tuple[int, str]:
        buffer = io.StringIO()
        code = cli.main(["verify-audit", church.slug, *extra], env=ops.env(), out=buffer,
                        clock=ops.clock, connector=lambda *a: ops.services)  # fmt: skip
        return code, buffer.getvalue()

    code, said = run()
    head = next(line for line in said.splitlines() if line.startswith("head:")).split()[1]
    seq, short = head.split(":")
    other = ("0" if short[0] != "0" else "1") + short[1:]
    code, said = run("--expect-head", f"{seq}:{other}")
    assert code == 1
    assert "another fingerprint" in said
    code, said = run("--expect-head", f"{seq}:abc")  # too short to mean anything
    assert code != 0
    assert "NUMBER:FINGERPRINT" in said
