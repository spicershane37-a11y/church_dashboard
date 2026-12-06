# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-test stand-ins for the packages P10 calls (P02's ``seal`` and ``KeyVault``, P02's
``GiversApi.read_identity``), and principals for the tests. Not P02's code: the fake seal
only has the right shape and never holds the words it is given."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field

from giving.contracts.authz import (
    Action,
    Decision,
    Field,
    Principal,
    PrincipalKind,
    ResourceKind,
    Role,
    require_decision_for,
)
from giving.contracts.givers import GiverIdentity
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import KeyVault, RowBinding, Sealed, SealPurpose, WrappedKey
from giving.core.errors import NotFound
from giving.core.ids import GiverId, TenantId, UserId
from giving.db.pool import Conn
from tests.fixtures.factories import giver_email, giver_name

NOTE = "The giver phoned: their card failed twice this month."


class FakeVault:
    """A ``KeyVault`` that must never be asked for anything by P10 directly."""

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        raise AssertionError("P10 never wraps keys")

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        raise AssertionError("P10 never unwraps keys")

    def service_mac(self, message: bytes) -> bytes:
        raise AssertionError("P10 never uses the service MAC")


@dataclass
class FakeSeal:
    """Records what it was asked to seal (purpose and church) and returns a sealed-looking
    value made from a hash, so the words themselves never reach the database."""

    calls: list[tuple[TenantId, SealPurpose]] = field(default_factory=list)
    places: list[RowBinding] = field(default_factory=list)

    def __call__(
        self,
        plaintext: bytes,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
        bind: RowBinding,
    ) -> Sealed:
        self.calls.append((tenant_id, purpose))
        self.places.append(bind)
        digest = hashlib.sha256(b"fake-seal|" + plaintext).digest()
        return Sealed(key_version=1, nonce=digest[:12], ciphertext=digest + bytes(16), bound=True)


@dataclass
class FakeGivers:
    """Just ``read_identity``, applying P02's documented rule exactly
    (``contracts.givers.GiversApi.read_identity``: ``require_decision_for`` with this church,
    a look-up or send-message decision, a giver record **of this giver**, identity not
    redacted); ``enforce=False`` plays a P02 that forgot it, to show P10 does not rely on it.
    ``missing`` are giver ids this church does not have (``NotFound`` after the check)."""

    opened: list[GiverId] = field(default_factory=list)
    enforce: bool = True
    missing: frozenset[GiverId] = frozenset()

    def read_identity(
        self, conn: Conn, giver_id: GiverId, *, decision: Decision, vault: KeyVault
    ) -> GiverIdentity:
        if self.enforce:
            [(church,)] = conn.execute("select id from tenants").fetchall()
            require_decision_for(
                decision,
                tenant_id=TenantId(church),
                actions=frozenset({Action.LOOK_UP_GIVER, Action.SEND_MESSAGE}),
                kind=ResourceKind.GIVER_RECORD,
                owner_giver_id=giver_id,
                unredacted=frozenset({Field.GIVER_NAME, Field.GIVER_EMAIL}),
            )
        if giver_id in self.missing:
            raise NotFound("no such giver")
        self.opened.append(giver_id)
        return GiverIdentity(name=giver_name(1), email=giver_email(1))


def church_user(
    tenant_id: TenantId,
    *roles: Role,
    user_id: UserId | None = None,
    code: AccessReason | None = None,
    note: str | None = None,
    stepped_up: bool = True,
) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant_id,
        user_id=user_id or UserId(uuid.uuid4()),
        roles=frozenset(roles),
        stepped_up=stepped_up,
        reason_code=code,
        reason_note=note,
    )


def system(tenant_id: TenantId | None, label: str = "scheduler") -> Principal:
    return Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=label)
