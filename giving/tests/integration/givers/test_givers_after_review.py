# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Givers`` after the Phase 1 review (reviews/vault-givers.md): an erasure and a saved
method never race into an erased giver with a live method (F2), erasure removes every
method (F15), another customer's card is never saved (F3), a method is found by the
processor's reference (contract-gaps 13), and the identity gate works with the real
``authz`` and audit writer (decision 14, R6)."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from typing import cast

import pytest

from giving.authz import look_up_giver
from giving.contracts.authz import ChurchPolicy, Principal, PrincipalKind, Role
from giving.contracts.ledger import GiverStatus, PaymentMethodStatus
from giving.contracts.reasons import AccessReason
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, PermissionDenied
from giving.core.ids import GiverId, TenantId, UserId
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.givers import Givers
from tests.fixtures.factories import fake_ref, giver_email, giver_name, make_church
from tests.fixtures.real_stack import RealStack, ready_church
from tests.integration.vault.support import bank_state, card_state, new_vault, send_to

VAULT = new_vault()
API = Givers()
_people = iter(range(20_000, 30_000))


def _giver(pool: Pool, tenant: TenantId, clock: FakeClock) -> GiverId:
    n = next(_people)
    with tenant_tx(pool, tenant) as conn:
        return API.find_or_create_by_email(
            conn, email=giver_email(n), name=giver_name(n), vault=VAULT, at=clock.now()
        ).id


def _blocked_or_done(pool: Pool, thread: threading.Thread, timeout: float = 5.0) -> None:
    """Wait until some transaction is waiting for a lock, or ``thread`` has finished."""
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        with service_tx(pool) as conn:
            row = conn.execute("select count(*) from pg_locks where not granted").fetchone()
        if row is not None and row[0] > 0:
            return
        time.sleep(0.02)


def _in_thread(work: Callable[[], None]) -> tuple[threading.Thread, list[BaseException]]:
    failures: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - handed to the test to assert on
            failures.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, failures


def _methods(pool: Pool, tenant: TenantId, giver: GiverId) -> list[tuple[str, bool]]:
    with tenant_tx(pool, tenant) as conn:
        rows = conn.execute(
            "select status, bank_name_sealed is not null from payment_methods"
            " where giver_id = %s order by created_at, id",
            (giver,),
        ).fetchall()
    return [(str(status), bool(sealed)) for status, sealed in rows]


# --- F2: erasure against a saved method ----------------------------------------------------


def test_a_method_saved_while_the_giver_is_being_erased_is_refused(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The erasure holds the giver row; the save waits for it, then sees ``erased``."""
    tenant = make_church(app_pool, clock).tenant_id
    giver = _giver(app_pool, tenant, clock)

    def save() -> None:
        with tenant_tx(app_pool, tenant) as conn:
            API.save_payment_method(conn, giver, bank_state(), vault=VAULT, at=clock.now())

    with tenant_tx(app_pool, tenant) as conn:
        API.erase(conn, giver, vault=VAULT, at=clock.now())
        thread, failures = _in_thread(save)
        _blocked_or_done(app_pool, thread)
    thread.join(10)
    assert [type(f) for f in failures] == [Conflict]
    assert _methods(app_pool, tenant, giver) == []


def test_a_giver_erased_while_a_method_is_being_saved_loses_the_method(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The save holds the giver row; the erasure waits for it, then removes the method and
    clears its bank name."""
    tenant = make_church(app_pool, clock).tenant_id
    giver = _giver(app_pool, tenant, clock)

    def erase() -> None:
        with tenant_tx(app_pool, tenant) as conn:
            API.erase(conn, giver, vault=VAULT, at=clock.now())

    with tenant_tx(app_pool, tenant) as conn:
        API.save_payment_method(conn, giver, bank_state(), vault=VAULT, at=clock.now())
        thread, failures = _in_thread(erase)
        _blocked_or_done(app_pool, thread)
    thread.join(10)
    assert failures == []
    assert _methods(app_pool, tenant, giver) == [("removed", False)]


def test_erasure_removes_every_method_whatever_its_status(app_pool: Pool, clock: FakeClock) -> None:
    tenant = make_church(app_pool, clock).tenant_id
    giver = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        API.save_payment_method(conn, giver, card_state(), vault=VAULT, at=clock.now())
        API.save_payment_method(
            conn, giver, bank_state(verified=False, mandate=False), vault=VAULT, at=clock.now()
        )
        blocked = API.save_payment_method(conn, giver, bank_state(), vault=VAULT, at=clock.now())
        API.set_payment_method_status(conn, blocked.id, PaymentMethodStatus.BLOCKED, at=clock.now())
        gone = API.save_payment_method(conn, giver, card_state(), vault=VAULT, at=clock.now())
        API.set_payment_method_status(conn, gone.id, PaymentMethodStatus.REMOVED, at=clock.now())
        API.erase(conn, giver, vault=VAULT, at=clock.now())
        listed = API.list_payment_methods(conn, giver)
        assert API.get_giver(conn, giver).status is GiverStatus.ERASED
    assert {m.status for m in listed} == {PaymentMethodStatus.REMOVED}
    assert len(listed) == 4
    assert _methods(app_pool, tenant, giver) == [("removed", False)] * 4


# --- F3: another customer's card -----------------------------------------------------------


def test_a_card_naming_a_customer_is_refused_while_the_giver_has_none(
    app_pool: Pool, clock: FakeClock
) -> None:
    """The review's demonstration: a card of customer X saved before the giver's customer
    is set, then the giver's customer set to Y. Now the save is refused, so a method of X
    can never sit on a giver whose customer is Y."""
    tenant = make_church(app_pool, clock).tenant_id
    giver = _giver(app_pool, tenant, clock)
    theirs, mine = fake_ref("cus"), fake_ref("cus")
    with tenant_tx(app_pool, tenant) as conn:
        with pytest.raises(Conflict) as info:
            API.save_payment_method(
                conn, giver, card_state(customer_ref=theirs), vault=VAULT, at=clock.now()
            )
        assert theirs not in str(info.value)
        API.set_customer_ref(conn, giver, mine)
        assert API.list_payment_methods(conn, giver) == []
        # A state naming no customer, or the giver's own, is saved.
        API.save_payment_method(conn, giver, card_state(), vault=VAULT, at=clock.now())
        API.save_payment_method(
            conn, giver, card_state(customer_ref=mine), vault=VAULT, at=clock.now()
        )
        assert len(API.list_payment_methods(conn, giver)) == 2


# --- Contract-gaps 13: a method by the processor's reference -------------------------------


def test_a_method_is_found_by_the_processors_reference(app_pool: Pool, clock: FakeClock) -> None:
    tenant, other_church = (make_church(app_pool, clock).tenant_id for _ in range(2))
    giver = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        saved = API.save_payment_method(conn, giver, bank_state(), vault=VAULT, at=clock.now())
        assert API.payment_method_by_ref(conn, saved.processor_ref) == saved
        assert API.payment_method_by_ref(conn, fake_ref("pm")) is None
        assert API.payment_method_by_ref(conn, "pm FAKE not a reference") is None
    with tenant_tx(app_pool, other_church) as conn:
        assert API.payment_method_by_ref(conn, saved.processor_ref) is None


# --- Decision 14 with the real neighbours (R6) ----------------------------------------------


def _steward(tenant: TenantId) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant,
        user_id=UserId(uuid.uuid4()),
        roles=frozenset({Role.STEWARD}),
        stepped_up=True,
        reason_code=AccessReason.GIVER_ASKED,
    )


def test_the_stewards_look_up_through_the_real_authz_and_audit_opens_one_giver(
    real_stack: object,
) -> None:
    stack = cast(RealStack, real_stack)
    church = ready_church(stack)
    tenant, clock = church.tenant_id, stack.clock
    n = next(_people)
    with tenant_tx(stack.pool, tenant) as conn:
        giver = stack.givers.find_or_create_by_email(
            conn, email=giver_email(n), name=giver_name(n), vault=stack.vault, at=clock.now()
        )
        identity = look_up_giver(
            conn, _steward(tenant), giver.id, ChurchPolicy(), tenant_id=tenant,
            givers=stack.givers, audit=stack.audit, vault=stack.vault, at=clock.now(),
        )  # fmt: skip
        logged = conn.execute(
            "select action, subject_id from audit_log where action = 'look_up_giver'"
        ).fetchall()
    assert (identity.name, identity.email) == (giver_name(n), giver_email(n))
    assert logged == [("look_up_giver", str(giver.id))]


def test_a_real_decision_for_one_giver_never_opens_another(real_stack: object) -> None:
    stack = cast(RealStack, real_stack)
    church = ready_church(stack)
    tenant, clock = church.tenant_id, stack.clock
    made = []
    with tenant_tx(stack.pool, tenant) as conn:
        for _ in range(2):
            n = next(_people)
            made.append(
                stack.givers.find_or_create_by_email(
                    conn, email=giver_email(n), name=giver_name(n), vault=stack.vault,
                    at=clock.now(),
                ).id
            )  # fmt: skip
        first, second = made
        assert stack.givers.read_identity(
            conn, first, decision=send_to(tenant, first), vault=stack.vault
        ).email == giver_email(n - 1)
        with pytest.raises(PermissionDenied):
            stack.givers.read_identity(
                conn, second, decision=send_to(tenant, first), vault=stack.vault
            )
