# SPDX-License-Identifier: AGPL-3.0-or-later
"""The activation MAC of a processor account (CONFIRM N3 b; migration 0012).

The database rules decide when an account may become active (migration 0009, 0012), but they
are rules the program's database login can try to get round: it can call the change
functions itself, write evidence rows, or (as the owner) write the tables directly. So an
account is used to take gifts only if its activation carries a MAC that only the key vault
can make: HMAC under the church's own audit key (``vault.church_mac``) of (church, account,
processor account id, the change that made it active, the activation time). The program
writes it in the same transaction as the change takes effect (``record_activation``): for a
church's first account and a new key for the same account when the officer connects it
(``providers.accounts``), and for every other account in the change-applying job once the
wait, counted from the alerts' proven delivery, is over (``tenancy.changes``).

``DefaultProviderFactory`` checks it (``activation_confirmed``) every time it opens the key of
an account that is not ``pending``, and refuses otherwise (``AccountNotConfirmed``); the daily
self-check reports such an account to the officers (``AlertCode.ACCOUNT_NOT_CONFIRMED``).
Accounts already in use when migration 0012 ran are accepted by the migration's own list
(``accounts_before_0012``), which only a migration writes.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Final

from giving.core.errors import SwitchedOff
from giving.vault.church_mac import MacPurpose, church_mac, church_mac_checks

if TYPE_CHECKING:
    from uuid import UUID

    from giving.contracts.vault import KeyVault
    from giving.core.ids import ProviderAccountId, TenantId
    from giving.db.pool import Conn


class AccountNotConfirmed(SwitchedOff):
    """The account is marked in use, but no confirmed change made it so (no activation MAC
    that checks). No key is opened and nothing is charged."""


_ACCOUNT: Final = (
    "select account_ref, activated_at from provider_accounts where tenant_id = %s and id = %s"
)
_ACTIVATIONS: Final = (
    "select change_id, account_ref, activated_at, key_version, mac from account_activations"
    " where tenant_id = %s and account_id = %s"
)
_BEFORE: Final = (
    "select account_ref from accounts_before_0012 where tenant_id = %s and account_id = %s"
)


def record_activation(
    conn: Conn,
    tenant_id: TenantId,
    account_id: ProviderAccountId,
    change_id: UUID,
    *,
    vault: KeyVault,
    at: datetime,
) -> None:
    """Write the activation MAC of an account a change just made active (in that change's
    transaction)."""
    ((account_ref, activated_at),) = conn.execute(_ACCOUNT, (tenant_id, account_id)).fetchall()
    version, mac = church_mac(
        conn, tenant_id, MacPurpose.ACTIVATION, account_id, account_ref, change_id,
        activated_at, vault=vault, at=at,
    )  # fmt: skip
    conn.execute(
        "insert into account_activations (tenant_id, account_id, change_id, account_ref,"
        " activated_at, key_version, mac, created_at) values (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, account_id, change_id, account_ref, activated_at, version, mac, at),
    )


def activation_confirmed(
    conn: Conn, tenant_id: TenantId, account_id: ProviderAccountId, *, vault: KeyVault
) -> bool:
    """Whether the account's current processor id and first activation time carry an
    activation MAC that checks (or the account was in use before migration 0012)."""
    row = conn.execute(_ACCOUNT, (tenant_id, account_id)).fetchone()
    if row is None:
        return False
    account_ref, activated_at = row
    before = conn.execute(_BEFORE, (tenant_id, account_id)).fetchone()
    if before is not None and before[0] == account_ref:
        return True
    for change_id, ref, when, version, mac in conn.execute(
        _ACTIVATIONS, (tenant_id, account_id)
    ).fetchall():
        if (ref, when) != (account_ref, activated_at):
            continue
        if church_mac_checks(
            conn, tenant_id, MacPurpose.ACTIVATION, account_id, ref, change_id, when,
            version=version, mac=bytes(mac), vault=vault,
        ):  # fmt: skip
            return True
    return False
