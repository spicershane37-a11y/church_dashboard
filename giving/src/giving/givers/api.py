# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Givers``: the ``contracts.givers.GiversApi`` implementation (P02). The only writer of
``givers`` and ``payment_methods`` and the only code that opens a giver's identity. All of
the package's SQL is in this module.

Every method takes the church's ``tenant_tx``. The church is read from that transaction
itself (a church transaction sees exactly its own ``tenants`` row, decision D31), never
taken from the caller, so a method cannot be pointed at another church.

Rules kept here beyond the contract's docstrings (each has a test):

* Identity opens only with an allowing ``Decision`` that redacts neither name nor email.
* An erased giver's email index is replaced by random bytes, so the erased person can no
  longer be found by their address and a later gift with it makes a new giver; their saved
  bank names are cleared.
* A payment method whose processor customer differs from the giver's is refused
  (``Conflict``): one giver's card can never be saved against another.
* ``removed`` is final; ``blocked`` can only become ``removed``.
* Creating, finding and erasing a giver hold the church's key lock in shared mode, so a
  key rotation (which holds it exclusively) never commits between computing an index or
  seal and storing or looking it up. A bank name sealed while a re-seal runs may stay
  under the old key; it still opens, ``rotation_status`` shows it and a re-run fixes it.
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime
from typing import Any, Final

from psycopg.errors import UniqueViolation

from giving.contracts.authz import Decision, Field
from giving.contracts.givers import GiverIdentity, GiverRecord, PaymentMethodRecord
from giving.contracts.ledger import GiverStatus, PaymentMethodStatus
from giving.contracts.provider import CardBrand, Funding, MethodKind, PaymentMethodState
from giving.contracts.states import DataKeyKind
from giving.contracts.vault import IndexPurpose, KeyVault, Sealed, SealPurpose
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, PaymentMethodId, TenantId
from giving.db.pool import Conn
from giving.givers.identity import (
    ERASED_IDENTITY,
    check_last4,
    check_ref,
    clean_email,
    clean_name,
    identity_bytes,
    parse_identity,
)
from giving.vault.keys import current_version, ensure_church_keys, share_church_keys
from giving.vault.sealing import blind_index, blind_index_versioned, open_sealed, seal

log = logging.getLogger(__name__)

# Queries list their columns in full (no SQL is built by string formatting): a giver is
# "id, status, processor_customer_ref, created_at" (``_giver``); a method is "id, giver_id,
# kind, processor_ref, card_brand, last4, funding, mandate_ref, status" (``_method``).

METHOD_TRANSITIONS: Final[dict[PaymentMethodStatus, frozenset[PaymentMethodStatus]]] = {
    PaymentMethodStatus.PENDING_VERIFICATION: frozenset(
        {PaymentMethodStatus.ACTIVE, PaymentMethodStatus.BLOCKED, PaymentMethodStatus.REMOVED}
    ),
    PaymentMethodStatus.ACTIVE: frozenset(
        {PaymentMethodStatus.BLOCKED, PaymentMethodStatus.REMOVED}
    ),
    PaymentMethodStatus.BLOCKED: frozenset({PaymentMethodStatus.REMOVED}),
    PaymentMethodStatus.REMOVED: frozenset(),
}
"""Where a saved method may go next (the same status again is a no-op)."""

IDENTITY_FIELDS: Final = frozenset({Field.GIVER_NAME, Field.GIVER_EMAIL})


def church_of(conn: Conn) -> TenantId:
    """The church of this ``tenant_tx``: the one ``tenants`` row it can see."""
    rows = conn.execute("select id from tenants").fetchall()
    if len(rows) != 1:
        raise InvalidInput("this is not one church's transaction")
    return TenantId(rows[0][0])


def _giver(row: tuple[Any, ...]) -> GiverRecord:
    giver_id, status, customer_ref, created_at = row
    return GiverRecord(
        id=GiverId(giver_id),
        status=GiverStatus(status),
        processor_customer_ref=customer_ref,
        created_at=created_at,
    )


def _method(row: tuple[Any, ...]) -> PaymentMethodRecord:
    method_id, giver_id, kind, ref, brand, last4, funding, mandate, status = row
    return PaymentMethodRecord(
        id=PaymentMethodId(method_id),
        giver_id=GiverId(giver_id),
        kind=MethodKind(kind),
        processor_ref=ref,
        card_brand=None if brand is None else CardBrand(brand),
        last4=last4,
        funding=Funding(funding),
        mandate_ref=mandate,
        status=PaymentMethodStatus(status),
    )


def _check_method_state(state: PaymentMethodState) -> None:
    check_ref(state.payment_method_ref, "the payment method")
    if state.customer_ref is not None:
        check_ref(state.customer_ref, "the customer")
    if state.mandate_ref is not None:
        check_ref(state.mandate_ref, "the mandate")
    if state.last4 is not None:
        check_last4(state.last4)
    if not state.usable:
        raise InvalidInput("a payment method the processor cannot use is not saved")
    if state.kind is MethodKind.CARD and state.bank_name is not None:
        raise InvalidInput("a card has no bank name")
    if state.kind is MethodKind.BANK and (
        state.card_brand is not None or state.funding is not Funding.UNKNOWN
    ):
        raise InvalidInput("a bank account has no card brand and no card funding")
    if state.bank_name is not None and not 1 <= len(state.bank_name) <= 200:
        raise InvalidInput("a bank name is 1 to 200 characters")
    if state.kind is MethodKind.BANK and state.verified and state.mandate_ref is None:
        raise InvalidInput("a verified bank account needs its mandate")


# FIX-PHASE(vault-givers): implement GiversApi.payment_method_by_ref; read_identity must call
#   require_decision_for (decision 14).
class Givers:
    """``GiversApi``. Holds nothing: the vault and the time are passed to each call."""

    # --- Givers -------------------------------------------------------------------------

    def find_or_create_by_email(
        self, conn: Conn, *, email: str, name: str, vault: KeyVault, at: datetime
    ) -> GiverRecord:
        email = clean_email(email)
        name = clean_name(name)
        tenant_id = church_of(conn)
        ensure_church_keys(conn, tenant_id, vault=vault, at=at)
        share_church_keys(conn, tenant_id)
        version, bidx = blind_index_versioned(
            email, tenant_id=tenant_id, purpose=IndexPurpose.GIVER_EMAIL, vault=vault, conn=conn
        )
        sealed = seal(
            identity_bytes(name, email),
            tenant_id=tenant_id,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=vault,
            conn=conn,
        )
        # Two first gifts from one address at once make one giver. The no-op update on a
        # conflict returns the existing row; an existing giver's name is not changed.
        rows = conn.execute(
            "insert into givers (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
            " status, created_at, updated_at) values (%s, %s, %s, %s, 'active', %s, %s)"
            " on conflict (tenant_id, email_bidx) do update set updated_at = givers.updated_at"
            " returning id, status, processor_customer_ref, created_at, xmax = 0",
            (tenant_id, bidx, version, sealed.encode(), at, at),
        ).fetchall()
        *giver, inserted = rows[0]
        if inserted:
            log.info("new giver %s in church %s", giver[0], tenant_id)
        return _giver(tuple(giver))

    def find_by_email(self, conn: Conn, *, email: str, vault: KeyVault) -> GiverRecord | None:
        try:
            email = clean_email(email)
        except InvalidInput:
            return None
        tenant_id = church_of(conn)
        share_church_keys(conn, tenant_id)
        if current_version(conn, tenant_id, DataKeyKind.INDEX) is None:
            return None  # a church with no index key has no givers
        bidx = blind_index(
            email, tenant_id=tenant_id, purpose=IndexPurpose.GIVER_EMAIL, vault=vault, conn=conn
        )
        row = conn.execute(
            "select id, status, processor_customer_ref, created_at from givers where tenant_id = %s"
            " and email_bidx = %s",
            (tenant_id, bidx),
        ).fetchone()
        return None if row is None else _giver(row)

    def get_giver(self, conn: Conn, giver_id: GiverId) -> GiverRecord:
        row = conn.execute(
            "select id, status, processor_customer_ref, created_at from givers where tenant_id ="
            " %s and id = %s",
            (church_of(conn), giver_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such giver")
        return _giver(row)

    def read_identity(
        self, conn: Conn, giver_id: GiverId, *, decision: Decision, vault: KeyVault
    ) -> GiverIdentity:
        if not decision.allowed or decision.redact & IDENTITY_FIELDS:
            raise PermissionDenied("not allowed to see this giver's name and email")
        tenant_id = church_of(conn)
        row = conn.execute(
            "select identity_sealed from givers where tenant_id = %s and id = %s",
            (tenant_id, giver_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such giver")
        identity = parse_identity(
            open_sealed(
                Sealed.decode(bytes(row[0])),
                tenant_id=tenant_id,
                purpose=SealPurpose.GIVER_IDENTITY,
                vault=vault,
                conn=conn,
            )
        )
        if identity is None:
            raise NotFound("this giver's name and email were erased")
        return identity

    def set_customer_ref(self, conn: Conn, giver_id: GiverId, customer_ref: str) -> None:
        check_ref(customer_ref, "the customer")
        tenant_id = church_of(conn)
        row = conn.execute(
            "select processor_customer_ref from givers where tenant_id = %s and id = %s for update",
            (tenant_id, giver_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such giver")
        if row[0] == customer_ref:
            return
        if row[0] is not None:
            raise Conflict("this giver already has another processor customer")
        try:
            with conn.transaction():  # a savepoint: the caller's transaction survives
                conn.execute(
                    "update givers set processor_customer_ref = %s"
                    " where tenant_id = %s and id = %s",
                    (customer_ref, tenant_id, giver_id),
                )
        except UniqueViolation:
            raise Conflict("that processor customer belongs to another giver") from None

    def erase(self, conn: Conn, giver_id: GiverId, *, vault: KeyVault, at: datetime) -> None:
        tenant_id = church_of(conn)
        giver = self.get_giver(conn, giver_id)
        if giver.status is GiverStatus.ERASED:
            return
        ensure_church_keys(conn, tenant_id, vault=vault, at=at)
        share_church_keys(conn, tenant_id)
        sealed = seal(
            ERASED_IDENTITY,
            tenant_id=tenant_id,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=vault,
            conn=conn,
        )
        # Random bytes in place of the email index: nothing links the address to this row.
        conn.execute(
            "update givers set identity_sealed = %s, email_bidx = %s,"
            " email_bidx_key_version = %s, status = 'erased', updated_at = %s"
            " where tenant_id = %s and id = %s",
            (
                sealed.encode(),
                secrets.token_bytes(32),
                current_version(conn, tenant_id, DataKeyKind.INDEX),
                at,
                tenant_id,
                giver_id,
            ),
        )
        conn.execute(
            "update payment_methods set bank_name_sealed = null, updated_at = %s"
            " where tenant_id = %s and giver_id = %s and bank_name_sealed is not null",
            (at, tenant_id, giver_id),
        )
        log.info("erased giver %s in church %s", giver_id, tenant_id)

    # --- Saved payment methods ----------------------------------------------------------

    def save_payment_method(
        self,
        conn: Conn,
        giver_id: GiverId,
        state: PaymentMethodState,
        *,
        vault: KeyVault,
        at: datetime,
    ) -> PaymentMethodRecord:
        _check_method_state(state)
        tenant_id = church_of(conn)
        giver = self.get_giver(conn, giver_id)
        if giver.status is not GiverStatus.ACTIVE:
            raise Conflict("this giver cannot save a payment method")
        if (
            state.customer_ref is not None
            and giver.processor_customer_ref is not None
            and state.customer_ref != giver.processor_customer_ref
        ):
            raise Conflict("that payment method belongs to another processor customer")
        status = (
            PaymentMethodStatus.ACTIVE
            if state.verified
            else PaymentMethodStatus.PENDING_VERIFICATION
        )
        bank_name = None
        if state.bank_name is not None:
            ensure_church_keys(conn, tenant_id, vault=vault, at=at)
            bank_name = seal(
                state.bank_name.encode(),
                tenant_id=tenant_id,
                purpose=SealPurpose.BANK_NAME,
                vault=vault,
                conn=conn,
            ).encode()
        rows = conn.execute(
            "insert into payment_methods (tenant_id, giver_id, processor_ref, kind, card_brand,"
            " bank_name_sealed, last4, funding, mandate_ref, status, created_at, updated_at)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " on conflict (tenant_id, processor_ref)"
            " do update set updated_at = payment_methods.updated_at"
            " returning id, giver_id, kind, processor_ref, card_brand, last4, funding,"
            " mandate_ref, status, xmax = 0",
            (
                tenant_id,
                giver_id,
                state.payment_method_ref,
                state.kind.value,
                None if state.card_brand is None else state.card_brand.value,
                bank_name,
                state.last4,
                state.funding.value,
                state.mandate_ref,
                status.value,
                at,
                at,
            ),
        ).fetchall()
        *method, inserted = rows[0]
        if inserted:
            return _method(tuple(method))
        return self._save_again(conn, tenant_id, giver_id, _method(tuple(method)), state, at)

    def _save_again(
        self,
        conn: Conn,
        tenant_id: TenantId,
        giver_id: GiverId,
        existing: PaymentMethodRecord,
        state: PaymentMethodState,
        at: datetime,
    ) -> PaymentMethodRecord:
        """The processor told us about a method we already have (the upsert locked its row):
        the same answer again, except that a bank account now verified becomes active."""
        if existing.giver_id != giver_id or existing.kind is not state.kind:
            raise Conflict("that payment method is already saved for another giver")
        if existing.status is PaymentMethodStatus.PENDING_VERIFICATION and state.verified:
            rows = conn.execute(
                "update payment_methods set status = 'active',"
                " mandate_ref = coalesce(mandate_ref, %s), updated_at = %s"
                " where tenant_id = %s and id = %s returning id, giver_id, kind, processor_ref,"
                " card_brand, last4, funding, mandate_ref, status",
                (state.mandate_ref, at, tenant_id, existing.id),
            ).fetchall()
            return _method(rows[0])
        return existing

    def get_payment_method(self, conn: Conn, method_id: PaymentMethodId) -> PaymentMethodRecord:
        row = conn.execute(
            "select id, giver_id, kind, processor_ref, card_brand, last4, funding, mandate_ref,"
            " status from payment_methods where tenant_id = %s and id = %s",
            (church_of(conn), method_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such payment method")
        return _method(row)

    def list_payment_methods(self, conn: Conn, giver_id: GiverId) -> list[PaymentMethodRecord]:
        rows = conn.execute(
            "select id, giver_id, kind, processor_ref, card_brand, last4, funding, mandate_ref,"
            " status from payment_methods"
            " where tenant_id = %s and giver_id = %s order by created_at, id",
            (church_of(conn), giver_id),
        ).fetchall()
        return [_method(row) for row in rows]

    def set_payment_method_status(
        self, conn: Conn, method_id: PaymentMethodId, status: PaymentMethodStatus, *, at: datetime
    ) -> PaymentMethodRecord:
        tenant_id = church_of(conn)
        row = conn.execute(
            "select id, giver_id, kind, processor_ref, card_brand, last4, funding, mandate_ref,"
            " status from payment_methods"
            " where tenant_id = %s and id = %s for update",
            (tenant_id, method_id),
        ).fetchone()
        if row is None:
            raise NotFound("no such payment method")
        method = _method(row)
        if method.status is status:
            return method
        if status not in METHOD_TRANSITIONS[method.status]:
            raise Conflict("a payment method cannot move to that status from its current one")
        if (
            status is PaymentMethodStatus.ACTIVE
            and method.kind is MethodKind.BANK
            and method.mandate_ref is None
        ):
            raise Conflict("a bank account becomes active only with its mandate")
        rows = conn.execute(
            "update payment_methods set status = %s, updated_at = %s"
            " where tenant_id = %s and id = %s returning id, giver_id, kind, processor_ref,"
            " card_brand, last4, funding, mandate_ref, status",
            (status.value, at, tenant_id, method_id),
        ).fetchall()
        return _method(rows[0])
