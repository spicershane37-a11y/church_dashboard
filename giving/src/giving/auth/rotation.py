# SPDX-License-Identifier: AGPL-3.0-or-later
"""P09's part of key rotation (decision 24; review auth H1): re-sealing
``users.identity_sealed`` and ``users.totp_secret_sealed``, re-indexing ``users.email_bidx``,
and dropping queued sign-in requests indexed under an old key. ``giving.vault.rotation`` runs
them (``AuthService.resealers()`` / ``reindexers()``).

A value is opened only to be sealed or indexed again inside this module; it is never
returned or logged. Every write here is compare and swap (the row is changed only if it still
holds what was read), so a concurrent writer is never overwritten; ``invite_user`` also holds
the church's key lock in shared mode, and ``rotate_index_key`` runs the reindexers under the
same lock held exclusively.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from giving.auth import repo
from giving.contracts.vault import IndexPurpose, Sealed, SealPurpose, place
from giving.core.errors import Conflict, InvalidInput

if TYPE_CHECKING:
    from giving.contracts.vault import (
        BlindIndexVersionedFunction,
        KeyVault,
        OpenFunction,
        SealFunction,
    )
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

log = logging.getLogger(__name__)


def email_of(identity: bytes) -> str:
    """The address in a user's opened identity (``{"name": ..., "email": ...}``)."""
    try:
        parsed = json.loads(identity)
    except ValueError as exc:
        raise InvalidInput("a user's sealed identity is not an object") from exc
    email = parsed.get("email") if isinstance(parsed, dict) else None
    if not isinstance(email, str) or not email:
        raise InvalidInput("a user's sealed identity has no address")
    return email


class UserColumnResealer:
    """``contracts.vault.Resealer`` for one sealed column of ``users``. A value that does not
    open is skipped (and logged without the value), never stops the run."""

    def __init__(
        self, column: str, purpose: SealPurpose, *, seal: SealFunction, open_sealed: OpenFunction
    ) -> None:
        if column not in repo.USER_SEALED_COLUMNS:
            raise InvalidInput("not a sealed column of users")
        self._column = column
        self._purpose = purpose
        self._seal = seal
        self._open = open_sealed

    @property
    def name(self) -> str:
        return f"users.{self._column}"

    def reseal_batch(
        self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int, limit: int
    ) -> int:
        done = 0
        after = None
        while done < limit:
            rows = repo.users_sealed_below(
                conn, tenant_id, self._column, version=version, after=after, limit=limit
            )
            if not rows:
                break
            for user_id, old in rows:
                after = user_id
                try:
                    plaintext = self._open(
                        Sealed.decode(old),
                        tenant_id=tenant_id,
                        purpose=self._purpose,
                        vault=vault,
                        conn=conn,
                        bind=place(self._purpose, user_id),
                    )
                except InvalidInput:
                    log.warning("%s of user %s does not open; skipped", self.name, user_id)
                    continue
                new = self._seal(
                    plaintext, tenant_id=tenant_id, purpose=self._purpose, vault=vault,
                    conn=conn, bind=place(self._purpose, user_id),
                )  # fmt: skip
                if repo.replace_sealed(conn, tenant_id, self._column, user_id, old, new.encode()):
                    done += 1
        return done


class UserEmailReindexer:
    """``contracts.vault.Reindexer`` for ``users.email_bidx``: opens each identity and
    computes the index again under the new key. A user whose identity does not open cannot
    be indexed: the error stops the rotation, which rolls back whole (a user who could no
    longer sign in is worse than a key not yet rotated)."""

    name = "users.email_bidx"

    def __init__(
        self, *, open_sealed: OpenFunction, blind_index_versioned: BlindIndexVersionedFunction
    ) -> None:
        self._open = open_sealed
        self._index = blind_index_versioned

    def reindex(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int) -> int:
        changed = 0
        for user_id, old, sealed in repo.users_indexed_not_under(conn, tenant_id, version):
            email = email_of(
                self._open(
                    Sealed.decode(sealed),
                    tenant_id=tenant_id,
                    purpose=SealPurpose.USER_IDENTITY,
                    vault=vault,
                    conn=conn,
                    bind=place(SealPurpose.USER_IDENTITY, user_id),
                )
            )
            new, made_under = self._index(
                email, tenant_id=tenant_id, purpose=IndexPurpose.USER_EMAIL, vault=vault, conn=conn
            )
            if made_under != version:
                raise Conflict("the current index key is not the one being rotated to")
            as_giver, _ = self._index(
                email, tenant_id=tenant_id, purpose=IndexPurpose.GIVER_EMAIL, vault=vault,
                conn=conn,
            )  # fmt: skip
            repo.set_giver_index(conn, tenant_id, user_id, bidx=as_giver, version=version)
            if repo.replace_email_index(
                conn, tenant_id, user_id, old=old, new=new, version=version
            ):
                changed += 1
        return changed


class SignInRequestReindexer:
    """``contracts.vault.Reindexer`` for ``sign_in_requests.email_bidx``. The queue keeps only
    the index, never the address, so a request made under an old key cannot be computed
    again: it is dropped (at most a minute's requests; the person asks again)."""

    name = "sign_in_requests.email_bidx"

    def reindex(self, conn: Conn, tenant_id: TenantId, *, vault: KeyVault, version: int) -> int:
        return repo.delete_requests_not_under(conn, tenant_id, version)
