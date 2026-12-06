# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item 2 of the integrity leftovers (``fix-integrity-2.md``): the privacy policy and its
proposals carry MACs the program writes at their origin (migration 0015), and the program
uses neither without them.

Each test is an attack by someone with the program's database login (``giving_app``) or the
database's owner, WITHOUT the master keys: a policy or a proposal inserted round the program,
a bound field changed, a MAC copied from another row, another church or another table. Each
is refused where it would be used (the church runs on ``LOCKED_POLICY``; an approval is
refused; the job applies nothing), recorded and alerted. A complete older row put back is
item 5 (``test_state_anchor.py``)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from giving.contracts.authz import ChurchPolicy
from giving.core.errors import PermissionDenied
from giving.integrity.policy import LOCKED_POLICY
from giving.ops.recover import WAIT, recover_integrity
from giving.tenancy.admin import policy_hash
from tests.fixtures.factories import user_email
from tests.fixtures.real_stack import ready_church
from tests.hardening_integrity_2.conftest import (
    app,
    as_church,
    owner,
    policy_now,
    refused,
    run_job,
    second_officer,
    site,
    sweep_finds,
)
from tests.web.support import Site, services_of

__all__ = ["owner", "site"]

pytestmark = pytest.mark.db

RAISE = {"threshold": "5", "signoffs": "1", "reviewer": ""}
LOWER = {"threshold": "3", "signoffs": "1", "reviewer": ""}


def _threshold_stored(site: Site) -> int:
    ((value,),) = site.rows("select policy->>'small_group_threshold' from tenant_settings")
    return int(value)


def _raised(site: Site) -> Site:
    """The officer, signed in with a fresh code, raises the threshold to 5 (one officer may:
    it hides more). The policy's MAC names them and their session."""
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/settings/policy", RAISE).status_code == 303
    assert policy_now(site).small_group_threshold == 5
    return site


def _propose_round_the_program(site: Site, mode: str = "two_officer") -> int:
    """``giving_app`` calls ``policy_propose`` itself, naming the church's officer, to lower
    the threshold back to 3."""
    officer = site.church.officer
    with app(site) as conn:
        ((stored,),) = conn.execute("select policy from tenant_settings").fetchall()
        ((seq,),) = conn.execute(
            "select policy_propose(%s, 'user', %s, %s, %s, %s, '{}', %s, %s)",
            (officer, str(officer), Jsonb(ChurchPolicy(small_group_threshold=3).to_json()),
             policy_hash(ChurchPolicy.from_json(stored)), site.now() + timedelta(days=15),
             site.now(), mode),
        ).fetchall()  # fmt: skip
    return int(seq)


# --- The policy itself -----------------------------------------------------------------------


def test_a_policy_set_by_calling_the_database_functions_is_never_used(site: Site) -> None:
    """The program's login proposes and approves a change itself, naming two officers: the
    database stores it, the program never uses it."""
    second = second_officer(site)
    _raised(site)
    seq = _propose_round_the_program(site)
    with app(site) as conn:
        conn.execute(
            "select policy_decide(%s, %s, 'user', %s, 'approved', %s)",
            (seq, second.user_id, str(second.user_id), site.now()),
        )
    assert _threshold_stored(site) == 3
    assert policy_now(site) == LOCKED_POLICY  # every group under 100 givers hidden
    refused(site, "policy")
    assert {"policy", "policy.proposed", "policy.decided"} <= set(sweep_finds(site))
    # The church's signed list no longer matches (a proposal and a policy nobody signed):
    # every change is held until the operator accepts the rows (everyone told, 72 hours).
    assert "manifest" in sweep_finds(site)
    services = services_of(site.stack)
    recover_integrity(services, site.church.tenant_id)
    site.later(WAIT + timedelta(minutes=1))
    recover_integrity(services, site.church.tenant_id)
    assert policy_now(site) == LOCKED_POLICY  # the policy's own MAC still does not check
    # Two officers agree a policy again (from the narrowest, any change shows more): the
    # church leaves the narrowest policy.
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/settings/policy", RAISE).status_code == 200
    ((agreed,),) = site.rows("select max(seq) from policy_proposals")
    _sign_in_again(site, second)
    second.post(f"{site.base}/church/settings/proposals/{agreed}/approve")
    assert policy_now(site).small_group_threshold == 5


def _sign_in_again(site: Site, other: Site) -> None:
    other.post(f"{site.base}/church/sign-in", {"email": user_email(64)})
    other.use_link(other.last_link())
    other.later(timedelta(seconds=31))
    assert other.post(f"{site.base}/church/code", {"code": other.code()}).status_code == 303
    other.fresh_code()


@pytest.mark.parametrize("how", ["written", "another church's", "the contact address's MAC"])
def test_a_policy_the_owner_writes_or_copies_is_never_used(
    site: Site, owner: Any, how: str
) -> None:
    _raised(site)
    other = ready_church(site.stack)
    with site.tx(other.tenant_id) as conn:
        ((theirs, their_by, their_mac),) = conn.execute(
            "select policy, policy_set_by, policy_mac from tenant_settings"
        ).fetchall()
    as_church(owner, site)
    lowered = Jsonb(ChurchPolicy(small_group_threshold=3).to_json())
    if how == "written":
        owner.execute("update tenant_settings set policy = %s", (lowered,))
    elif how == "another church's":
        owner.execute(
            "update tenant_settings set policy = %s, policy_set_by = %s, policy_mac = %s",
            (Jsonb(theirs), their_by, their_mac),
        )
    else:
        owner.execute("update tenant_settings set policy_mac = contact_mac")
    assert policy_now(site) == LOCKED_POLICY
    refused(site, "policy")


def test_the_program_is_always_built_to_check_the_policy(site: Site) -> None:
    """The program's own wiring (``ops.compose``, which ``real_stack`` mirrors) gives the
    tenancy package the vault: without it the policy would be used unchecked."""
    from giving.ops.compose import build_services

    services = build_services(
        pool=site.stack.pool, clock=site.stack.clock, vault=site.stack.vault,
        public_base_url="https://giving.example.test", mail_stream=site.stack.sent,
    )  # fmt: skip
    assert services.tenancy._vault is site.stack.vault
    assert services.tenancy._report is not None


# --- Proposals -------------------------------------------------------------------------------


def test_a_proposal_made_round_the_program_is_never_approved(site: Site) -> None:
    second = second_officer(site)
    _raised(site)
    seq = _propose_round_the_program(site)
    second.fresh_code()
    second.post(f"{site.base}/church/settings/proposals/{seq}/approve")
    assert _threshold_stored(site) == 5
    assert site.rows("select status from policy_proposals where seq = %s", seq) == [("pending",)]
    assert "policy.proposed" in sweep_finds(site)
    refused(site, "policy.proposed")
    # The church's signed list does not name it either: every change is held, and the
    # officers are told, until the operator accepts the rows (``test_state_anchor.py``).
    assert "manifest" in sweep_finds(site)
    with pytest.raises(PermissionDenied), site.tx() as conn:
        site.stack.church_admin.withdraw_policy(
            conn, site.church.officer_principal(), seq, at=site.now()
        )


def test_a_proposal_left_to_wait_round_the_program_is_never_applied(site: Site) -> None:
    """A church with one officer: a change waits 7 days. One the program did not make is
    never applied by the job."""
    _raised(site)
    seq = _propose_round_the_program(site, mode="wait")
    site.later(timedelta(days=8))
    run_job(site)
    assert site.rows("select status from policy_proposals where seq = %s", seq) == [("pending",)]
    assert _threshold_stored(site) == 5
    refused(site, "manifest")  # the job holds everything while the signed list differs
    assert "policy.proposed" in sweep_finds(site)


def _program_proposal(site: Site) -> int:
    assert site.post(f"{site.base}/church/settings/policy", LOWER).status_code == 200
    ((seq,),) = site.rows("select max(seq) from policy_proposals")
    return int(seq)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("policy", "'{\"version\": 1, \"widen\": {}, \"narrow\": {}, \"reviewer_enabled\": false,"
                   " \"small_group_threshold\": 4, \"signoffs_required\": 1}'::jsonb"),
        ("base_hash", "repeat('0', 64)"),
        ("expires_at", "expires_at + interval '1 day'"),
        ("proposed_at", "proposed_at - interval '1 minute'"),
        ("proposed_session", "gen_random_uuid()"),
        ("proposal_mac", "(select proposal_mac from policy_proposals p2 where p2.seq <> seq"
                         " order by p2.seq limit 1)"),
    ],
)  # fmt: skip
def test_a_proposal_changed_by_the_owner_is_never_approved(
    site: Site, owner: Any, column: str, value: str
) -> None:
    second = second_officer(site)
    _raised(site)
    earlier = _program_proposal(site)
    with site.tx() as conn:
        site.stack.church_admin.withdraw_policy(
            conn, site.church.officer_principal(), earlier, at=site.now()
        )
    seq = _program_proposal(site)
    as_church(owner, site)
    owner.execute(
        f"update policy_proposals set {column} = {value} where seq = %s",  # noqa: S608
        (seq,),
    )
    second.fresh_code()
    second.post(f"{site.base}/church/settings/proposals/{seq}/approve")
    assert _threshold_stored(site) == 5
    assert "policy.proposed" in sweep_finds(site)


def test_a_decision_written_by_the_owner_is_found(site: Site, owner: Any) -> None:
    """A withdrawn proposal turned into an approved one: nothing uses a decision but the
    policy it set (whose MAC the owner cannot write), and the daily check finds it."""
    second = second_officer(site)
    _raised(site)
    seq = _program_proposal(site)
    with site.tx() as conn:
        site.stack.church_admin.withdraw_policy(
            conn, site.church.officer_principal(), seq, at=site.now()
        )
    as_church(owner, site)
    owner.execute(
        "update policy_proposals set status = 'approved', decided_by = %s where seq = %s",
        (second.user_id, seq),
    )
    assert "policy.decided" in sweep_finds(site)
    refused(site, "policy.decided")


def test_a_proposal_the_program_made_is_approved_and_its_policy_used(site: Site) -> None:
    """The way that works: proposed and approved on the screens, each step sealed."""
    second = second_officer(site)
    _raised(site)
    seq = _program_proposal(site)
    second.fresh_code()
    second.post(f"{site.base}/church/settings/proposals/{seq}/approve")
    assert _threshold_stored(site) == 3
    assert policy_now(site).small_group_threshold == 3
    assert sweep_finds(site) == []
    ((by,),) = site.rows("select policy_set_by from tenant_settings")
    assert by.startswith(f"approved:{seq:x}:{second.user_id}:")
    assert uuid.UUID(by.rsplit(":", 1)[1])  # the approver's session


def test_a_waiting_proposal_changed_by_the_owner_is_never_applied(site: Site, owner: Any) -> None:
    """A church with one officer; a proposal the program made, left to wait. The owner
    changes the policy it would set (no part of the signed list, so only the proposal's own
    MAC shows it): the job never applies it, and records it."""
    _raised(site)
    assert site.post(f"{site.base}/church/settings/policy", LOWER).status_code == 200
    ((seq,),) = site.rows("select max(seq) from policy_proposals")
    as_church(owner, site)
    owner.execute(
        "update policy_proposals set policy = jsonb_set(policy, '{small_group_threshold}',"
        " '4') where seq = %s",
        (seq,),
    )
    site.later(timedelta(days=8))
    run_job(site)
    assert _threshold_stored(site) == 5
    refused(site, "policy.proposed")
