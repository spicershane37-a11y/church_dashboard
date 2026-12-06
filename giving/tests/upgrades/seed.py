# SPDX-License-Identifier: AGPL-3.0-or-later
"""A church as an older program left it, at an earlier migration level (the upgrade tier,
``fix-integrity-2.md`` item 1).

``migrate_to`` applies only the first ``level`` migration files. ``seed_church`` then writes,
through the program's own login (``giving_app``) and the database functions that existed at
that level, what the program of that level would have written for one church in use: the
church and its first data keys, an officer with an authenticator (signed in once: a session
row), the processor account in use (made active the way that level did it), a fund, a giver
and a gift that succeeded on the account, entries in the record, and an email still queued.
Every sealed value is sealed as before migration 0013 (format 1: church and purpose only).

No real install exists yet; this stands in for one, so that every later migration is run
against data the way it will be on the first real upgrade.
"""

from __future__ import annotations

import json
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import psycopg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.auth import totp
from giving.contracts.authz import ChurchPolicy
from giving.contracts.settings import Features, FeeRates, Limits
from giving.contracts.states import DataKeyKind
from giving.contracts.vault import IndexPurpose, Sealed, SealPurpose, aad_for
from giving.core.clock import FakeClock
from giving.core.ids import TenantId
from giving.db.migrate import MIGRATIONS_DIR, migrate
from giving.db.pool import Conn
from giving.vault import LocalKeyVault, first_church_keys
from giving.vault.church_mac import MacPurpose, _mac
from giving.vault.keys import audit_key, current_key
from giving.vault.sealing import blind_index_versioned
from tests.fixtures.factories import (
    SAFE_CAPABILITIES,
    church_name,
    church_profile,
    giver_email,
    giver_name,
    next_church_number,
    restricted_key,
    user_email,
    user_name,
    webhook_secret,
)

HEAD = len(list(MIGRATIONS_DIR.glob("*.sql")))
"""The number of the newest migration."""


def migrate_to(owner_url: str, level: int, at: datetime) -> None:
    """Apply migrations 1 to ``level`` (all of them when ``level`` is ``HEAD``), recorded as
    applied at ``at``."""
    with tempfile.TemporaryDirectory() as folder:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql"))[:level]:
            shutil.copy(path, Path(folder) / path.name)
        migrate(owner_url, FakeClock(at), Path(folder))


@dataclass(frozen=True)
class Seeded:
    """What ``seed_church`` made."""

    tenant_id: TenantId
    number: int
    slug: str
    officer: UUID
    account_id: UUID
    account_ref: str
    fund_id: UUID
    giver_id: UUID
    gift_id: UUID
    session_token: str
    entries: int
    """How many entries the church's record holds."""


def seal_v1(conn: Conn, tenant_id: TenantId, purpose: SealPurpose, plain: bytes,
            vault: LocalKeyVault) -> bytes:  # fmt: skip
    """``plain`` sealed as a program before migration 0013 sealed it (format 1)."""
    version, key = current_key(conn, tenant_id, DataKeyKind.SEAL, vault=vault)
    nonce = secrets.token_bytes(12)
    sealed = Sealed(version, nonce, AESGCM(key).encrypt(nonce, plain, aad_for(tenant_id, purpose,
                                                                             version)))  # fmt: skip
    return sealed.encode()


def _index(conn: Conn, tenant_id: TenantId, purpose: IndexPurpose, value: str,
           vault: LocalKeyVault) -> bytes:  # fmt: skip
    return blind_index_versioned(value, tenant_id=tenant_id, purpose=purpose, vault=vault,
                                 conn=conn)[0]  # fmt: skip


def _church(conn: Conn, tenant_id: TenantId) -> None:
    conn.execute(
        "select set_config('app.tenant_id', %s, true), set_config('app.scope', 'tenant', true)",
        (str(tenant_id),),
    )


def seed_church(app_url: str, vault: LocalKeyVault, *, level: int, at: datetime) -> Seeded:
    """One church in use, as the program of migration ``level`` left it (module docstring).
    Every time written is ``at`` or a moment after."""
    n = next_church_number()
    slug = f"test-church-{n:03d}"
    with psycopg.Connection.connect(app_url) as conn:
        with conn.transaction():
            conn.execute(
                "select set_config('app.tenant_id', '', true),"
                " set_config('app.scope', 'service', true)"
            )
            ((tenant,),) = conn.execute(
                "select create_tenant(%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (slug, church_name(n), "America/New_York",
                 json.dumps(church_profile(n).to_json()), json.dumps(ChurchPolicy().to_json()),
                 json.dumps(Features().to_json()), json.dumps(FeeRates().to_json()),
                 json.dumps(Limits().to_json()), at),
            ).fetchall()  # fmt: skip
            tid = TenantId(tenant)
            kek_id, kek_version, seal_wrapped, index_wrapped = first_church_keys(vault)(tid)
            conn.execute(
                "select add_first_church_keys(%s, %s, %s, %s, %s, %s)",
                (tid, kek_id, kek_version, seal_wrapped, index_wrapped, at),
            )
        with conn.transaction():
            _church(conn, tid)
            made = _people_and_money(conn, tid, n, vault, level=level, at=at)
        with conn.transaction():
            conn.execute(
                "select set_config('app.tenant_id', '', true),"
                " set_config('app.scope', 'service', true)"
            )
            conn.execute("select set_tenant_status(%s, 'active', %s)", (tid, at))
        with conn.transaction():
            _church(conn, tid)
            ((entries,),) = conn.execute("select count(*) from audit_log").fetchall()
    return Seeded(tenant_id=tid, number=n, slug=slug, entries=int(entries), **made)


def _activation_0012(conn: Conn, tid: TenantId, account: UUID, change: UUID,
                     vault: LocalKeyVault, at: datetime) -> None:  # fmt: skip
    """The activation row as migration 0012's program wrote it (``vault.church_mac``)."""
    version, key = audit_key(conn, tid, vault=vault, at=at)
    ((ref, when),) = conn.execute(
        "select account_ref, activated_at from provider_accounts where id = %s", (account,)
    ).fetchall()
    activation = UUID(bytes=secrets.token_bytes(16), version=4)
    conn.execute(
        "insert into account_activations (tenant_id, id, account_id, change_id, account_ref,"
        " activated_at, key_version, mac, created_at) values (%s, %s, %s, %s, %s, %s, %s, %s,"
        " %s)",
        (tid, activation, account, change, ref, when, version,
         _mac(key, MacPurpose.ACTIVATION, (tid, account, ref, change, when)), at),
    )  # fmt: skip


def _people_and_money(
    conn: Conn, tid: TenantId, n: int, vault: LocalKeyVault, *, level: int, at: datetime
) -> dict[str, object]:
    # The first officer, signed up and signed in once.
    officer = UUID(bytes=secrets.token_bytes(16), version=4)
    identity = json.dumps({"name": user_name(n), "email": user_email(n)}, separators=(",", ":"))
    seed = totp.new_secret().encode("ascii")
    conn.execute(
        "insert into users (id, tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
        " totp_secret_sealed, status, created_at, updated_at)"
        " values (%s, %s, %s, 1, %s, %s, 'active', %s, %s)",
        (officer, tid, _index(conn, tid, IndexPurpose.USER_EMAIL, user_email(n), vault),
         seal_v1(conn, tid, SealPurpose.USER_IDENTITY, identity.encode(), vault),
         seal_v1(conn, tid, SealPurpose.USER_TOTP_SEED, seed, vault), at, at),
    )  # fmt: skip
    conn.execute(
        "select role_grant(%s, 'officer', null, 'operator', 'operator', %s, %s)",
        (officer, at, at),
    )
    token = secrets.token_urlsafe(32)
    conn.execute(
        "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
        " expires_at, last_seen_at, stepped_up_at, code_confirmed_at)"
        " values (%s, sha256(%s), 'user', %s, %s, %s, %s, %s, %s)",
        (tid, token.encode(), officer, at, at + timedelta(days=400), at, at, at),
    )
    # The processor account in use, made active the way this level made it active.
    ref = f"acct_FAKE{secrets.token_hex(6)}"
    ((account,),) = conn.execute(
        "insert into provider_accounts (tenant_id, processor, mode, account_ref, key_sealed,"
        " webhook_secret_sealed, capabilities, capabilities_probed_at, status, created_at,"
        " updated_at) values (%s, 'fake', 'test', %s, %s, %s, %s, %s, 'pending', %s, %s)"
        " returning id",
        (tid, ref,
         seal_v1(conn, tid, SealPurpose.PROVIDER_API_KEY, restricted_key(n).encode(), vault),
         seal_v1(conn, tid, SealPurpose.PROVIDER_WEBHOOK_SIGNING_KEY,
                 webhook_secret(n).encode(), vault),
         json.dumps(SAFE_CAPABILITIES.to_json()), at, at, at),
    ).fetchall()  # fmt: skip
    if level >= 9:
        ((change,),) = conn.execute(
            "select church_change_propose('processor_account', 'first', %s, 'user', %s, %s,"
            " null, %s)",
            (officer, str(officer), account, at),
        ).fetchall()
        conn.execute("select church_change_apply(%s, %s)", (change, at))
        if level >= 12:  # and the activation MAC the program of 0012 wrote beside it
            _activation_0012(conn, tid, account, change, vault, at)
    else:
        conn.execute("update provider_accounts set status = 'active' where id = %s", (account,))
    conn.execute("update tenant_settings set giving_enabled = true")
    ((fund,),) = conn.execute(
        "insert into funds (tenant_id, name, created_at, updated_at)"
        " values (%s, 'General Fund', %s, %s) returning id",
        (tid, at, at),
    ).fetchall()
    # A giver and their gift, succeeded on the account.
    person = json.dumps({"name": giver_name(n), "email": giver_email(n)}, separators=(",", ":"))
    ((giver,),) = conn.execute(
        "insert into givers (tenant_id, processor_customer_ref, email_bidx,"
        " email_bidx_key_version, identity_sealed, created_at, updated_at)"
        " values (%s, %s, %s, 1, %s, %s, %s) returning id",
        (tid, f"cus_FAKE{secrets.token_hex(6)}",
         _index(conn, tid, IndexPurpose.GIVER_EMAIL, giver_email(n), vault),
         seal_v1(conn, tid, SealPurpose.GIVER_IDENTITY, person.encode(), vault), at, at),
    ).fetchall()  # fmt: skip
    ((gift,),) = conn.execute(
        "insert into gifts (tenant_id, giver_id, fund_id, provider_account_id, amount_cents,"
        " status, created_at, updated_at) values (%s, %s, %s, %s, 2500, 'created', %s, %s)"
        " returning id",
        (tid, giver, fund, account, at, at),
    ).fetchall()
    for before, after, reason in ((None, "created", "gift_created"),
                                  ("created", "succeeded", "payment_succeeded")):  # fmt: skip
        conn.execute(
            "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
            " reason_code) values (%s, %s, %s, %s, %s, %s)",
            (tid, gift, before, after, at, reason),
        )
    conn.execute(
        "update gifts set status = 'succeeded', succeeded_at = %s, effective_date = %s,"
        " payment_ref = %s, method_kind = 'card', updated_at = %s where id = %s",
        (at, at.date(), f"pi_FAKE{secrets.token_hex(6)}", at, gift),
    )
    if level >= 12:
        # The program of 0012 MACed its own entries and kept an anchor; this church's record
        # holds only the database's own entries (which needed no MAC then).
        return {
            "officer": officer, "account_id": account, "account_ref": ref, "fund_id": fund,
            "giver_id": giver, "gift_id": gift, "session_token": token,
        }  # fmt: skip
    conn.execute(
        "select append_audit(%s, %s, 'user', %s, 'settings.update', 'settings', %s, null, null,"
        " %s)",
        (tid, at, str(officer), str(tid), '{"changed":["profile"]}'),
    )
    return {
        "officer": officer, "account_id": account, "account_ref": ref, "fund_id": fund,
        "giver_id": giver, "gift_id": gift, "session_token": token,
    }  # fmt: skip
