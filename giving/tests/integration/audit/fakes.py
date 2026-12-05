# SPDX-License-Identifier: AGPL-3.0-or-later
"""In-test stand-ins for the packages P10 calls (P02's ``seal`` and ``KeyVault``, P02's
``GiversApi.read_identity``), and principals for the tests. Not P02's code: the fake seal
only has the right shape and never holds the words it is given."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field

from giving.contracts.authz import Decision, Field, Principal, PrincipalKind, Role
from giving.contracts.givers import GiverIdentity
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import KeyVault, Sealed, SealPurpose, WrappedKey
from giving.core.errors import PermissionDenied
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

    def __call__(
        self,
        plaintext: bytes,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
    ) -> Sealed:
        self.calls.append((tenant_id, purpose))
        digest = hashlib.sha256(b"fake-seal|" + plaintext).digest()
        return Sealed(key_version=1, nonce=digest[:12], ciphertext=digest + bytes(16))


@dataclass
class FakeGivers:
    """Just ``read_identity``, applying P02's documented rule; ``enforce=False`` plays a
    P02 that forgot it, to show P10 does not rely on it."""

    opened: list[GiverId] = field(default_factory=list)
    enforce: bool = True

    def read_identity(
        self, conn: Conn, giver_id: GiverId, *, decision: Decision, vault: KeyVault
    ) -> GiverIdentity:
        denied = not decision.allowed or decision.redact & {Field.GIVER_NAME, Field.GIVER_EMAIL}
        if self.enforce and denied:
            raise PermissionDenied("not_permitted")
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
