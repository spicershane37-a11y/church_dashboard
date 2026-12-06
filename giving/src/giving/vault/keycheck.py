# SPDX-License-Identifier: AGPL-3.0-or-later
"""The master keys are checked before anything else is done (hardening fix B, item 4; R4
finding 6).

A mistyped master key used to be accepted: ``rotate-key`` then wrapped the church's new seal
key under it, and nothing could be sealed for that church with the right key afterwards.
``check_master_keys`` runs at the start of every command that opens the services and when
the web process starts (``ops.compose.open_services``), before any church is touched:

1. Each master key version the program was given and that the database has seen before
   must give the same check value (``LocalKeyVault.key_check``) as the one stored in
   ``master_key_checks``. One that differs is refused (``WrongMasterKey``) and nothing is
   done.
2. A version the database has never seen (a new install, a new master key, or a database
   from before migration 0010) must open every church data key that names it, and no church
   key may be wrapped under a version the program was not given (an old key removed too
   early). Only then is its check value recorded, once (the table is append-only).
3. In a database that has recorded a version before, a new version that wraps no church key
   yet (so opening nothing proves it) is recorded only when the operator confirms it by hand
   (``confirm-master-key``), after checking it against the password manager's copy (CONFIRM
   N13: a mistyped new version is otherwise recorded for good the first time it is seen).

The check value is derived from the master key under its own label, so storing it in the
database reveals nothing usable about the master key or the keys derived from it.
"""

from __future__ import annotations

import hmac
from collections.abc import Sequence
from datetime import datetime

from giving.core.errors import ConfigError
from giving.core.ids import TenantId
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.vault.keys import DataKeyInfo, list_keys
from giving.vault.local import LocalKeyVault, WrappedKeyDoesNotOpen


class WrongMasterKey(ConfigError):  # noqa: N818 - reads as a sentence
    """The master keys given are not the ones this database's keys were made with. The
    message names the version, never a key."""


def _keys(pool: Pool, tenant_id: TenantId) -> list[DataKeyInfo]:
    with tenant_tx(pool, tenant_id) as conn:
        return list_keys(conn, tenant_id)


def _stored(pool: Pool) -> dict[int, bytes]:
    with service_tx(pool) as conn:
        rows = conn.execute("select kek_version, check_value from master_key_checks").fetchall()
    return {int(version): bytes(value) for version, value in rows}


def check_master_keys(
    pool: Pool,
    vault: LocalKeyVault,
    churches: Sequence[TenantId],
    *,
    at: datetime,
    confirmed: frozenset[int] = frozenset(),
) -> tuple[int, ...]:
    """Refuse (``WrongMasterKey``) unless ``vault``'s master keys are this database's
    (module docstring). ``churches`` are every church's ids (read in a ``service_tx`` by the
    caller). ``confirmed``: new versions the operator confirmed by hand (``confirm-master-key``,
    CONFIRM N13). Returns the versions whose check value was recorded now."""
    stored = _stored(pool)
    unseen: list[int] = []
    for version in vault.versions:
        known = stored.get(version)
        if known is None:
            unseen.append(version)
        elif not hmac.compare_digest(known, vault.key_check(version)):
            raise WrongMasterKey(
                f"master key version {version} is not the key this database was set up with;"
                " nothing was done (check GIVING_MASTER_KEYS against the password manager)"
            )
    if not unseen:
        return ()
    for tenant_id in churches:
        with tenant_tx(pool, tenant_id) as conn:
            keys = list_keys(conn, tenant_id)
        for info in keys:
            if info.kek_version not in vault.versions:
                raise WrongMasterKey(
                    f"a church's keys are wrapped by master key version {info.kek_version},"
                    " which GIVING_MASTER_KEYS does not hold; nothing was done"
                )
            if info.kek_version in unseen:
                try:
                    vault.unwrap(info.wrapped, tenant_id)
                except WrappedKeyDoesNotOpen:
                    raise WrongMasterKey(
                        f"master key version {info.kek_version} does not open this database's"
                        " keys; nothing was done (check GIVING_MASTER_KEYS)"
                    ) from None
    # CONFIRM N13: in a database that has recorded a master key before, a new version that
    # wraps no key of any church yet proves nothing by opening them; it is recorded only
    # once the operator has checked it against the password manager and confirmed it.
    proven = {info.kek_version for tenant_id in churches for info in _keys(pool, tenant_id)}
    for version in unseen:
        if stored and version not in proven and version not in confirmed:
            raise WrongMasterKey(
                f"master key version {version} is new to this database: check it against the"
                " password manager's copy, then run 'python -m giving confirm-master-key"
                f" {version}'; nothing was done"
            )
    with service_tx(pool) as conn:
        for version in unseen:
            conn.execute(
                "insert into master_key_checks (kek_version, check_value, recorded_at)"
                " values (%s, %s, %s) on conflict (kek_version) do nothing",
                (version, vault.key_check(version), at),
            )
    # Two programs starting at once with different new keys: the first one recorded wins.
    for version, value in _stored(pool).items():
        if version in unseen and not hmac.compare_digest(value, vault.key_check(version)):
            raise WrongMasterKey(
                f"master key version {version} was just recorded with another key; nothing was done"
            )
    return tuple(unseen)
