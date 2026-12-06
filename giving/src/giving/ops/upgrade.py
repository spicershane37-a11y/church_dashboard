# SPDX-License-Identifier: AGPL-3.0-or-later
"""``giving upgrade-integrity``: the one-time step after migration 0013 (fix-integrity item
1; ``docs/build-notes/hardening/fix-integrity.md``, "Migration 0013").

Run once per church, with the master keys, **with the program stopped**, right after
migrating. It does two things:

1. **Row MACs for the rows that exist now.** Migration 0013 adds a MAC to every row a
   security decision depends on; rows written before it have none, and the program refuses
   a row without one. This step gives them one, as they stand at this moment: it trusts the
   database as it is now (it cannot know what someone with the database did before), and
   says so. Where an older MAC exists it is checked first and a row whose older MAC does not
   check is **not** given a new one (it stays refused, and is listed): an activation
   (``church_mac`` ``ACTIVATION``), an email's delivery (``DELIVERY``) and the record's
   anchor (``ANCHOR``). Sessions and sign-in links are not carried over: people sign in
   again. Every email still queued, every unused stop link, every user's status, every
   role, the contact address (with the newest contact change that took effect) and every
   change and each of its steps get theirs.
2. **Sealed values bound to their row.** Every value sealed before 0013 (format 1) that a
   package's resealer can rewrite is sealed again bound to its table, column and row
   (format 2), resumably (``vault.rotation.reseal_all``). Values in append-only tables (the
   authorization wording, the record's notes, statements) keep format 1 and open only where
   the migration found them (``sealed_before_0013``).

Running it again does nothing more (every row already has its MAC; nothing is left in
format 1 that can be rewritten). It writes ``operator.access`` to the church's record.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from giving.contracts.audit import JsonValue, SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.vault import SealPurpose
from giving.core.errors import GivingError
from giving.db.tx import tenant_tx
from giving.integrity import changes as integrity_changes
from giving.integrity import manifest, recipients, rows
from giving.integrity.policy import (
    UPGRADE,
    proposals,
    seal_applied,
    seal_decided,
    seal_policy,
    seal_proposed,
)
from giving.integrity.users import seal_contact, seal_user_status
from giving.notify.outbox import Outbox
from giving.vault.church_mac import MacPurpose, church_mac_checks
from giving.vault.rotation import reseal_all

if TYPE_CHECKING:
    from datetime import datetime

    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn
    from giving.ops.compose import Services

_USERS: Final = "select id, status from users where row_mac is null"
_ROLES: Final = (
    "select user_id, role, granted_at, granted_by, effective_at from user_roles"
    " where row_mac is null"
)
_CONTACT: Final = "select profile ->> 'contact_email', contact_mac from tenant_settings"
_NEWEST_CONTACT: Final = (
    "select id from church_changes where kind = 'contact_email' and status = 'applied'"
    " order by applied_at desc, seq desc limit 1"
)
_ACTIVATIONS: Final = (
    "select id, account_id, change_id, account_ref, activated_at, key_version, mac"
    " from account_activations where row_mac is null"
)
_OUTBOX: Final = (
    "select id, kind, template_version, recipient_sealed, params_sealed, dedupe_key"
    " from outbox_emails where row_mac is null"
)
_DELIVERIES: Final = (
    "select d.outbox_id, d.sent_at, d.key_version, d.mac, o.dedupe_key, o.row_mac"
    " from outbox_deliveries d join outbox_emails o"
    " on o.tenant_id = d.tenant_id and o.id = d.outbox_id where d.row_mac is null"
)
_STOPS: Final = (
    "select id, token_mac, change_id, recipient, created_at from stop_tokens"
    " where row_mac is null and used_at is null"
)
_ANCHOR: Final = "select seq, entry_hash, mac_count, key_version, mac, row_mac from audit_anchors"
_LISTED_ACCOUNTS: Final = (
    "select account_id, account_ref from accounts_before_0012 where row_mac is null"
)
_LISTED_SEALED: Final = (
    "select tbl, col, row_ref, digest from sealed_before_0013 where row_mac is null"
)
_END_SESSIONS: Final = (
    "update sessions set revoked_at = %s where row_mac is null and revoked_at is null"
)
_END_LINKS: Final = "update login_tokens set used_at = %s where row_mac is null and used_at is null"


@dataclass
class Upgraded:
    """What the step did for one church: rows given their MAC, by table, and rows whose
    older MAC did not check (left refused), by table and key."""

    sealed: dict[str, int] = field(default_factory=dict)
    refused: list[str] = field(default_factory=list)

    def count(self, table: str) -> None:
        self.sealed[table] = self.sealed.get(table, 0) + 1


class AlreadyUpgraded(GivingError):  # noqa: N818 - "raise AlreadyUpgraded" reads as a sentence
    """``upgrade-integrity`` refused: the church was upgraded already, or never needed it
    (CONFIRM-3 Y6). Nothing was written."""


_ONCE: Final = (
    "select exists (select 1 from church_manifests),"
    " exists (select 1 from audit_log where action = 'operator.access'"
    '         and data like \'%%"command":"upgrade_integrity"%%\'),'
    " exists (select 1 from audit_all_macs_from)"
)


def _refuse_unless_first_time(conn: Conn) -> None:
    """Strictly once per church (CONFIRM-3 Y6): refused when the church has a manifest (it was
    made since, or upgraded: the manifest is the signed marker), when its record holds this
    command's own entry, or when it did not exist when migration 0013 ran (it has no
    ``audit_all_macs_from`` row, which only that migration writes)."""
    ((manifested, recorded, listed),) = conn.execute(_ONCE).fetchall()
    if manifested or recorded:
        raise AlreadyUpgraded(
            "this church was upgraded already, or made since: upgrade-integrity runs once, and"
            " a row without its MAC now is damage to report, not to seal"
        )
    if not listed:
        raise AlreadyUpgraded("this church was made after migration 0013: it needs no upgrade")


def upgrade_integrity(s: Services, tenant_id: TenantId) -> Upgraded:
    """Both parts of the step for one church (module docstring), once."""
    at = s.clock.now()
    done = Upgraded()
    with tenant_tx(s.pool, tenant_id) as conn:
        _refuse_unless_first_time(conn)
        _lists(conn, tenant_id, s.vault, at, done)
        _policy(conn, tenant_id, s.vault, at, done)
        _people(conn, tenant_id, s.vault, at, done)
        _changes(conn, tenant_id, s.vault, at, done)
        _outbox(conn, tenant_id, s.outbox, s.vault, at, done)
        _evidence(conn, tenant_id, s.vault, at, done)
        _contact(conn, tenant_id, s.vault, at, done)
        # Sessions and sign-in links made before carry no MAC: they end here, so that nobody
        # is alerted about rows that were never meant to be used again.
        conn.execute(_END_SESSIONS, (at,))
        conn.execute(_END_LINKS, (at,))
        # The signed marker that it ran, and from now on the church's protected state as one
        # signed set (fix-integrity-2 item 5).
        manifest.create(conn, tenant_id, vault=s.vault, at=at)
        s.audit(
            conn,
            actor=Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="operator"),
            action="operator.access",
            subject=SubjectRef(kind="church", id=str(tenant_id)),
            data={"command": "upgrade_integrity", "tables": list[JsonValue](sorted(done.sealed))},
            occurred_at=at,
            vault=s.vault,
        )
    reseal_all(s.pool, tenant_id, vault=s.vault, resealers=s.resealers)
    return done


def _lists(conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded) -> None:
    """What migrations listed (0012, 0013; filled on an upgrade by 0014), as it stands: each
    listing its MAC (migration 0015), so a listing added later is not used."""
    for account_id, ref in conn.execute(_LISTED_ACCOUNTS).fetchall():
        bound = rows.listed_account(account_id, account_ref=ref)
        conn.execute(
            "update accounts_before_0012 set row_mac = %s where account_id = %s",
            (rows.mac(conn, tenant_id, bound, vault=vault, at=at), account_id),
        )
        done.count("accounts_before_0012")
    for table, column, ref, digest in conn.execute(_LISTED_SEALED).fetchall():
        bound = rows.listed_sealed(table, column, ref, digest=bytes(digest))
        conn.execute(
            "update sealed_before_0013 set row_mac = %s where tbl = %s and col = %s"
            " and row_ref = %s",
            (rows.mac(conn, tenant_id, bound, vault=vault, at=at), table, column, ref),
        )
        done.count("sealed_before_0013")
    for table in ("audit_rules_from", "audit_all_macs_from"):
        found = conn.execute(
            f"select from_seq from {table} where row_mac is null"  # noqa: S608  # nosec B608 - two fixed names
        ).fetchone()
        if found is not None:
            bound = rows.record_rules(tenant_id, table=table, from_seq=int(found[0]))
            conn.execute(
                f"update {table} set row_mac = %s",  # noqa: S608  # nosec B608 - two fixed names
                (rows.mac(conn, tenant_id, bound, vault=vault, at=at),),
            )
            done.count(table)


def _policy(conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded) -> None:
    """The privacy policy and every step of every proposal, as they stand (migration 0015)."""
    ((stored,),) = conn.execute("select policy_mac from tenant_settings").fetchall()
    if stored is None:
        seal_policy(conn, tenant_id, set_by=UPGRADE, vault=vault, at=at)
        done.count("tenant_settings.policy")
    for row in proposals(conn):
        if row.proposal_mac is None:
            seal_proposed(conn, tenant_id, row.seq, session=None, vault=vault, at=at)
            done.count("policy_proposals")
        if row.decided_by is not None and row.decision_mac is None:
            seal_decided(conn, tenant_id, row.seq, session=None, vault=vault, at=at)
        if row.applied_at is not None and row.applied_mac is None:
            seal_applied(conn, tenant_id, row.seq, vault=vault, at=at)


def _people(conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded) -> None:
    for user_id, status in conn.execute(_USERS).fetchall():
        seal_user_status(conn, tenant_id, user_id, str(status), vault=vault, at=at)
        done.count("users")
    for user_id, role, granted_at, granted_by, effective_at in conn.execute(_ROLES).fetchall():
        bound = rows.role(user_id, str(role), granted_at=granted_at, granted_by=granted_by,
                          effective_at=effective_at)  # fmt: skip
        conn.execute(
            "select user_role_seal(%s, %s, %s)",
            (user_id, role, rows.mac(conn, tenant_id, bound, vault=vault, at=at)),
        )
        done.count("user_roles")


def _contact(
    conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded
) -> None:
    ((address, stored),) = conn.execute(_CONTACT).fetchall()
    if stored is not None:
        return
    newest = conn.execute(_NEWEST_CONTACT).fetchone()
    seal_contact(
        conn, tenant_id, address, set_by_change=None if newest is None else newest[0],
        vault=vault, at=at,
    )  # fmt: skip
    done.count("tenant_settings")


def _changes(
    conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded
) -> None:
    for change in integrity_changes.all_changes(conn):
        if change.proposal_mac is None:
            try:
                told = recipients.snapshot(conn, tenant_id, vault=vault)
            except recipients.Hostile:
                told = rows.recipients_json((), None)
            integrity_changes.seal_proposal(
                conn, tenant_id, change.id, session=None, recipients=told, vault=vault, at=at
            )
            done.count("church_changes")
        if change.approved_by is not None and change.approval_mac is None:
            integrity_changes.seal_approval(
                conn, tenant_id, change.id, session=None, vault=vault, at=at
            )
        if change.status == "applied" and change.applied_mac is None:
            integrity_changes.seal_applied(conn, tenant_id, change.id, vault=vault, at=at)


def _outbox(
    conn: Conn, tenant_id: TenantId, outbox: Outbox, vault: KeyVault, at: datetime,
    done: Upgraded,
) -> None:  # fmt: skip
    for outbox_id, kind, version, recipient, params, key in conn.execute(_OUTBOX).fetchall():
        try:
            address = outbox.open_raw(
                conn, tenant_id, outbox_id, bytes(recipient), SealPurpose.OUTBOX_RECIPIENT, vault
            )
            raw = outbox.open_raw(
                conn, tenant_id, outbox_id, bytes(params), SealPurpose.OUTBOX_PARAMS, vault
            )
            json.loads(raw)
        except (GivingError, ValueError):
            done.refused.append(f"outbox_emails.{outbox_id}")
            continue
        bound = rows.outbox(outbox_id, kind=str(kind), template_version=str(version),
                            dedupe_key=str(key), address=address, params_json=raw)  # fmt: skip
        conn.execute(
            "update outbox_emails set row_mac = %s where id = %s",
            (rows.mac(conn, tenant_id, bound, vault=vault, at=at), outbox_id),
        )
        done.count("outbox_emails")


def _evidence(
    conn: Conn, tenant_id: TenantId, vault: KeyVault, at: datetime, done: Upgraded
) -> None:
    """Activations, deliveries and the anchor: carried over only where the older MAC checks."""
    for row_id, account_id, change_id, ref, when, version, mac in conn.execute(
        _ACTIVATIONS
    ).fetchall():
        if church_mac_checks(conn, tenant_id, MacPurpose.ACTIVATION, account_id, ref, change_id,
                             when, version=version, mac=bytes(mac), vault=vault):  # fmt: skip
            bound = rows.activation(row_id, account_id=account_id, account_ref=ref,
                                    change_id=change_id, activated_at=when)  # fmt: skip
            conn.execute(
                "update account_activations set row_mac = %s where id = %s",
                (rows.mac(conn, tenant_id, bound, vault=vault, at=at), row_id),
            )
            done.count("account_activations")
        else:
            done.refused.append(f"account_activations.{row_id}")
    for outbox_id, sent_at, version, mac, key, outbox_mac in conn.execute(_DELIVERIES).fetchall():
        if outbox_mac is not None and church_mac_checks(
            conn, tenant_id, MacPurpose.DELIVERY, outbox_id, key, sent_at, version=version,
            mac=bytes(mac), vault=vault,
        ):  # fmt: skip
            bound = rows.delivery(outbox_id, outbox_mac=bytes(outbox_mac), sent_at=sent_at)
            conn.execute(
                "update outbox_deliveries set row_mac = %s where outbox_id = %s",
                (rows.mac(conn, tenant_id, bound, vault=vault, at=at), outbox_id),
            )
            done.count("outbox_deliveries")
        else:
            done.refused.append(f"outbox_deliveries.{outbox_id}")
    for token_id, token, change_id, recipient, created_at in conn.execute(_STOPS).fetchall():
        bound = rows.stop_token(token_id, token_mac=bytes(token), change_id=change_id,
                                recipient=str(recipient), created_at=created_at)  # fmt: skip
        conn.execute(
            "update stop_tokens set row_mac = %s where id = %s",
            (rows.mac(conn, tenant_id, bound, vault=vault, at=at), token_id),
        )
        done.count("stop_tokens")
    found = conn.execute(_ANCHOR).fetchone()
    if found is None or found[5] is not None:
        return
    seq, entry_hash, count, version, mac, _ = found
    if church_mac_checks(conn, tenant_id, MacPurpose.ANCHOR, seq, bytes(entry_hash), count,
                         version=version, mac=bytes(mac), vault=vault):  # fmt: skip
        bound = rows.anchor(tenant_id, seq=seq, entry_hash=bytes(entry_hash), mac_count=count)
        conn.execute(
            "update audit_anchors set row_mac = %s where tenant_id = %s",
            (rows.mac(conn, tenant_id, bound, vault=vault, at=at), tenant_id),
        )
        done.count("audit_anchors")
    else:
        done.refused.append("audit_anchors")
