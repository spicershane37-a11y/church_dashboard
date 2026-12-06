# SPDX-License-Identifier: AGPL-3.0-or-later
"""P01 against its real neighbours (DECISIONS-AFTER-REVIEW R6): P10's ``decide`` and
``AuditWriter``, P04's ``ProviderAccounts`` on the fake processor, P02's vault and sealing.
Each test reads what the real writer stored in ``audit_log``."""

from __future__ import annotations

import json

import pytest

from giving.contracts.authz import Action, ChurchPolicy, Role
from giving.contracts.settings import FeeRate, FeeRates
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.vault import SealPurpose, bind
from giving.core.errors import Conflict, InvalidInput
from giving.core.money import BasisPoints, Cents
from giving.db import service_tx, tenant_tx
from giving.db.pool import Conn
from giving.integrity.policy import CREATED, seal_policy
from giving.tenancy import Tenancy
from giving.vault import first_church_keys, open_sealed, seal
from tests.fixtures.factories import (
    church_name,
    church_profile,
    grant_role_row,
    insert_user,
    next_church_number,
    restricted_key,
    signed_state,
    webhook_secret,
)
from tests.fixtures.real_stack import ReadyChurch, RealStack, ready_church

SOMEWHERE = bind("outbox_emails", "params_sealed", "a-row")


def logged(conn: Conn) -> list[tuple[str, object]]:
    rows = conn.execute("select action, data from audit_log order by seq").fetchall()
    return [(str(action), json.loads(data)) for action, data in rows]


def test_a_policy_and_fee_rate_change_is_logged_as_codes_by_the_real_writer(
    real_stack: RealStack,
) -> None:
    """Review T1 and T8."""
    church = ready_church(real_stack)
    stack = real_stack
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.church_admin.change_settings(
            conn,
            church.officer_principal(),
            at=stack.clock.now(),
            policy=ChurchPolicy(
                widen={Role.LEADER: frozenset({Action.VIEW_DEPOSITS})}, small_group_threshold=5
            ),
            fee_rates=FeeRates(bank=FeeRate(BasisPoints(80), Cents(0), Cents(400))),
        )
        assert logged(conn)[-1] == (
            "settings.update",
            {
                "changed": [
                    "policy.widen.leader+view_deposits",
                    "policy.small_group_threshold:3>5",
                    "fee_rates.bank.cap_cents:500>400",
                ]
            },
        )


def test_lock_outs_and_greedy_fee_rates_are_refused_and_nothing_is_logged(
    real_stack: RealStack,
) -> None:
    """Reviews T3 and T4 through the real stack: ``InvalidInput``, nothing changed."""
    church = ready_church(real_stack)
    stack = real_stack
    lockout = ChurchPolicy()
    object.__setattr__(lockout, "narrow", {Role.OFFICER: frozenset({Action.OPERATE_SWITCHES})})
    greedy = FeeRates()
    object.__setattr__(greedy, "bank", FeeRate(BasisPoints(80), Cents(0), Cents(5_000)))
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        before, entries = stack.tenancy.get_settings(conn), len(logged(conn))
    for change in ({"policy": lockout}, {"fee_rates": greedy}):
        with pytest.raises(InvalidInput), tenant_tx(stack.pool, church.tenant_id) as conn:
            stack.church_admin.change_settings(
                conn,
                church.officer_principal(),
                at=stack.clock.now(),
                **change,  # type: ignore[arg-type]
            )
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        assert stack.tenancy.get_settings(conn) == before
        assert len(logged(conn)) == entries


def test_stepping_back_and_activating_again_is_logged(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    stack, actor = real_stack, church.officer_principal()
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.church_admin.set_church_status(
            conn, actor, TenantStatus.PENDING, at=stack.clock.now()
        )
        stack.church_admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=stack.clock.now())
        assert [entry for entry in logged(conn) if entry[0] == "church.status"] == [
            ("church.status", {"from_status": "pending", "to_status": "active"}),  # ready_church
            ("church.status", {"from_status": "active", "to_status": "pending"}),
            ("church.status", {"from_status": "pending", "to_status": "active"}),
        ]


def test_a_church_set_up_with_its_first_keys_from_create_church_goes_live(
    real_stack: RealStack,
) -> None:
    """Decision 26: the keys ``create_church`` makes are the ones the real vault, sealing and
    processor accounts use; no ``ensure_church_keys`` step is needed before activation."""
    stack, clock = real_stack, real_stack.clock
    tenancy = Tenancy(first_church_keys(stack.vault))  # P02's, as the stack wires it
    n = next_church_number()
    with service_tx(stack.pool) as conn:
        tenant_id = tenancy.create_church(
            conn,
            slug=f"test-church-{n:03d}",
            display_name=church_name(n),
            time_zone="America/New_York",
            at=clock.now(),
            profile=church_profile(n),
        )
    with tenant_tx(stack.pool, tenant_id) as conn:
        officer = insert_user(conn, tenant_id, clock)
        grant_role_row(conn, officer, Role.OFFICER.value, clock)
        # What ``giving create-church`` adds (ops.commands): the default policy's MAC and the
        # first signed manifest (fix-integrity-2), here with the officer the test made.
        seal_policy(conn, tenant_id, set_by=CREATED, vault=stack.vault, at=clock.now())
        signed_state(conn, tenant_id, vault=stack.vault, at=clock.now())
    with tenant_tx(stack.pool, tenant_id) as conn:
        account_id = stack.accounts.add_account(
            conn,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(n),
            webhook_secret=webhook_secret(n),
            at=clock.now(),
        )
    probed = stack.accounts.probe(stack.pool, tenant_id, account_id)
    with tenant_tx(stack.pool, tenant_id) as conn:
        stack.accounts.activate_probed(conn, probed, at=clock.now())
        church = ReadyChurch(tenant_id, f"test-church-{n:03d}", account_id, officer)
        stack.church_admin.set_church_status(
            conn, church.officer_principal(), TenantStatus.ACTIVE, at=clock.now()
        )
        sealed = seal(
            b"test",
            tenant_id=tenant_id,
            purpose=SealPurpose.OUTBOX_PARAMS,
            vault=stack.vault,
            conn=conn,
            bind=SOMEWHERE,
        )
        opened = open_sealed(
            sealed,
            tenant_id=tenant_id,
            purpose=SealPurpose.OUTBOX_PARAMS,
            vault=stack.vault,
            conn=conn,
            bind=SOMEWHERE,
        )
        assert tenancy.get_tenant(conn).status is TenantStatus.ACTIVE
    assert opened == b"test"


def test_connecting_a_processor_in_three_steps_through_the_real_accounts(
    real_stack: RealStack,
) -> None:
    """Contract-gaps 14 with P04's real ``ProviderAccounts``: add (no secret yet), set the
    secret, probe and activate. Activation before the secret is refused."""
    church = ready_church(real_stack)
    stack, actor, n = real_stack, church.officer_principal(), next_church_number()
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        added = stack.church_admin.add_processor(
            conn,
            actor,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(n),
            at=stack.clock.now(),
        )
    assert added.webhook_path == f"/hooks/{church.tenant_id}/{added.account_id}"
    with pytest.raises(Conflict):
        stack.church_admin.activate_processor(
            stack.pool, church.tenant_id, actor, added.account_id, at=stack.clock.now()
        )
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        stack.church_admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(n), at=stack.clock.now()
        )
    # A new key for the account the church already uses is made active at once (hardening fix
    # A; another account waits for the change rules, tests/web/test_account_change.py).
    old_ref = stack.fakes.get(church.tenant_id, church.account_id).account_ref
    stack.fakes.provider(
        church.tenant_id, added.account_id, webhook_secret=None, account_ref=old_ref
    )
    outcome = stack.church_admin.activate_processor(
        stack.pool, church.tenant_id, actor, added.account_id, at=stack.clock.now()
    )
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        actions = [action for action, _ in logged(conn)]
    assert outcome.active
    assert actions[-6:] == [
        "manage_processor",
        "manage_processor",
        "provider.key_opened",
        "change.proposed",
        "change.applied",
        "processor.connect",
    ]
