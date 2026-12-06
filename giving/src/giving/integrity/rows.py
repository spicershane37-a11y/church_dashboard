# SPDX-License-Identifier: AGPL-3.0-or-later
"""Exactly what each protected row's MAC binds (fix-integrity item 2).

Every MAC (``vault.integrity.row_mac``) binds its purpose, the church, the table and the
row's primary key; the constructors below add every field whose change would matter, in a
fixed order. The program makes a ``Bound`` when it writes a row and again, from the row as
read, every time it uses the row for a security decision; ``mac`` and ``checks`` do the
rest. A field left out here is a field someone with the database could change unseen, so
each constructor says why the others are left out.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from giving.vault.integrity import (
    Field,
    RowPurpose,
    listed_sealed_place,
    row_mac,
    row_mac_checks,
)

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn
    from giving.vault.keys import KeyRing


@dataclass(frozen=True, slots=True)
class Bound:
    """One row as its MAC sees it."""

    purpose: RowPurpose
    table: str
    row_id: Field
    fields: tuple[Field, ...]

    @property
    def ref(self) -> str:
        """``<table>.<row>``, how an integrity event names the row (ids only)."""
        return f"{self.table}.{self.row_id!s}"[:64]


def mac(conn: Conn, tenant_id: TenantId, bound: Bound, *, vault: KeyVault, at: datetime) -> bytes:
    """The stored MAC (37 bytes) of ``bound``. A MAC of protected state also names its part
    of the church's manifest, checked and signed again before the transaction commits
    (``integrity.manifest``)."""
    from giving.integrity import manifest

    part = manifest.key_of(bound)
    if part is not None:
        manifest.touch(conn, tenant_id, part, vault=vault, at=at)
    return row_mac(
        conn, tenant_id, bound.purpose, bound.table, bound.row_id, *bound.fields,
        vault=vault, at=at,
    )  # fmt: skip


def checks(
    conn: Conn,
    tenant_id: TenantId,
    bound: Bound,
    stored: bytes | memoryview | None,
    *,
    vault: KeyVault,
    ring: KeyRing | None = None,
) -> bool:
    """Whether ``stored`` is the MAC of exactly ``bound``."""
    return row_mac_checks(
        conn, tenant_id, bound.purpose, bound.table, bound.row_id, *bound.fields,
        stored=stored, vault=vault, ring=ring,
    )  # fmt: skip


# --- Bearer tokens (CONFIRM-2 X1) -----------------------------------------------------------


def session(
    session_id: UUID,
    *,
    token_hash: bytes,
    subject_kind: str,
    giver_id: UUID | None,
    user_id: UUID | None,
    created_at: datetime,
    expires_at: datetime,
    code_confirmed_at: datetime | None,
    stepped_up_at: datetime | None,
) -> Bound:
    """A session: its token's keyed MAC, whose it is (kind and person), when it was made and
    ends, and its code and step-up state. ``last_seen_at`` (moved on every request) and
    ``revoked_at`` (only ever set, which only ends a session) are not bound."""
    return Bound(
        RowPurpose.SESSION, "sessions", session_id,
        (bytes(token_hash), subject_kind, giver_id, user_id, created_at, expires_at,
         code_confirmed_at, stepped_up_at),
    )  # fmt: skip


def login_token(
    token_id: UUID,
    *,
    token_hash: bytes,
    purpose: str,
    giver_id: UUID | None,
    user_id: UUID | None,
    created_at: datetime,
    expires_at: datetime,
) -> Bound:
    """A sign-in link: its token's keyed MAC, its purpose, whose it is, its times.
    ``used_at`` (only ever set) is not bound."""
    return Bound(
        RowPurpose.LOGIN_TOKEN, "login_tokens", token_id,
        (bytes(token_hash), purpose, giver_id, user_id, created_at, expires_at),
    )  # fmt: skip


def stop_token(
    token_id: UUID, *, token_mac: bytes, change_id: UUID, recipient: str, created_at: datetime
) -> Bound:
    """A "Stop this change" link: its token's keyed MAC, the change and the recipient it was
    sent to (``contact`` or a user id), when it was made. ``used_at`` is not bound."""
    return Bound(
        RowPurpose.STOP_TOKEN, "stop_tokens", token_id,
        (bytes(token_mac), change_id, recipient, created_at),
    )  # fmt: skip


# --- People and roles -----------------------------------------------------------------------


def user(user_id: UUID, *, status: str) -> Bound:
    """A church user's status (invited, active, disabled). The sealed identity is bound to its
    own row by its sealing (``vault.sealing``), so it is not repeated here; the sign-in
    counters are not security facts (a wrong code count changed by the database can only
    lock or unlock early); the times are not used for any decision."""
    return Bound(RowPurpose.USER, "users", user_id, (status,))


def role(
    user_id: UUID,
    role_name: str,
    *,
    granted_at: datetime,
    granted_by: UUID | None,
    effective_at: datetime,
) -> Bound:
    """A role: whose, which, when granted, by whom, from when."""
    return Bound(
        RowPurpose.USER_ROLE, "user_roles", f"{user_id}/{role_name}",
        (user_id, role_name, granted_at, granted_by, effective_at),
    )  # fmt: skip


def contact(tenant_id: UUID, *, address: str | None, set_by_change: UUID | None) -> Bound:
    """The church's contact address and the change that set it (``None``: set when the church
    was made). The change binds it to its place in time: an older address with its older MAC
    is not the address now, because its change is not the newest applied one."""
    return Bound(RowPurpose.CONTACT, "tenant_settings", tenant_id, (address, set_by_change))


# --- Changes (CONFIRM-2 X2) -----------------------------------------------------------------


def recipients_json(officers: Iterable[UUID], contact_address: str | None) -> str:
    """Who had to be told of a change when it was proposed, as stored and bound."""
    return json.dumps(
        {"contact": contact_address, "officers": sorted(str(o) for o in set(officers))},
        sort_keys=True,
        separators=(",", ":"),
    )


def change_proposed(
    change_id: UUID,
    *,
    kind: str,
    mode: str,
    proposed_by: UUID | None,
    proposed_session: UUID | None,
    proposed_at: datetime,
    account_id: UUID | None,
    account_ref: str | None,
    from_account_id: UUID | None,
    contact_email: str | None,
    subject_user: UUID | None,
    removal: str | None,
    recipients: str,
) -> Bound:
    """A proposal: what it changes to (account and its processor id, the address, the
    officer and how), how it is decided, who proposed it and in which session, when, and who
    had to be told then. ``effective_at`` and ``expires_at`` are the database's own
    estimates, moved by an approval; the job counts the wait itself (``tenancy.changes``)."""
    return Bound(
        RowPurpose.CHANGE_PROPOSED, "church_changes", change_id,
        (kind, mode, proposed_by, proposed_session, proposed_at, account_id, account_ref,
         from_account_id, contact_email, subject_user, removal, recipients),
    )  # fmt: skip


def change_approved(
    change_id: UUID, *, approved_by: UUID, approved_session: UUID | None, approved_at: datetime
) -> Bound:
    """The second officer's approval: who, in which session, when."""
    return Bound(
        RowPurpose.CHANGE_APPROVED, "church_changes", change_id,
        (approved_by, approved_session, approved_at),
    )  # fmt: skip


def change_applied(change_id: UUID, *, kind: str, applied_at: datetime) -> Bound:
    """That the change took effect, and when (the 30-day rules count from it)."""
    return Bound(RowPurpose.CHANGE_APPLIED, "church_changes", change_id, (kind, applied_at))


# --- Alerts and their delivery (CONFIRM-2 X2) -----------------------------------------------


def outbox(
    outbox_id: UUID,
    *,
    kind: str,
    template_version: str,
    dedupe_key: str,
    address: str,
    params_json: str,
) -> Bound:
    """An email as queued: its kind and wording version, its key (which names the alert, the
    change and the recipient), the exact address it goes to and its parameters. The sender
    checks it before sending: a row the program did not queue is never sent."""
    return Bound(
        RowPurpose.OUTBOX, "outbox_emails", outbox_id,
        (kind, template_version, dedupe_key, address, params_json),
    )  # fmt: skip


def delivery(outbox_id: UUID, *, outbox_mac: bytes, sent_at: datetime) -> Bound:
    """That the sender handed this email over, at the database's time; bound to the outbox
    row's own MAC, so to its recipient, address and change."""
    return Bound(RowPurpose.DELIVERY, "outbox_deliveries", outbox_id, (bytes(outbox_mac), sent_at))


# --- Accounts and the record ----------------------------------------------------------------


def activation(
    activation_id: UUID,
    *,
    account_id: UUID,
    account_ref: str | None,
    change_id: UUID,
    activated_at: datetime,
) -> Bound:
    """An account made active by a change: which account and processor account, by which
    change, when."""
    return Bound(
        RowPurpose.ACTIVATION, "account_activations", activation_id,
        (account_id, account_ref, change_id, activated_at),
    )  # fmt: skip


def anchor(tenant_id: UUID, *, seq: int, entry_hash: bytes, mac_count: int) -> Bound:
    """The record's newest MACed entry, its hash and how many entries carry a MAC."""
    return Bound(RowPurpose.ANCHOR, "audit_anchors", tenant_id, (seq, bytes(entry_hash), mac_count))


def set_aside(event_id: UUID, *, ref: str, purpose: str, seen_at: datetime) -> Bound:
    """An integrity event the program recorded (so a row put there by someone else is not
    one)."""
    return Bound(RowPurpose.SET_ASIDE, "integrity_events", event_id, (ref, purpose, seen_at))


# --- The privacy policy and its proposals (fix-integrity-2 item 2; migration 0015) --------


def policy(tenant_id: UUID, *, policy_json: str, set_by: str) -> Bound:
    """The church's privacy policy as stored (``integrity.policy.policy_json``) and where it
    came from (``integrity.policy``: the church's making, one officer's narrowing in a
    session, an approval, the job after a wait, the upgrade)."""
    return Bound(RowPurpose.POLICY, "tenant_settings", tenant_id, (policy_json, set_by))


def policy_proposed(
    seq: int,
    *,
    proposed_by: UUID,
    proposed_session: UUID | None,
    proposed_at: datetime,
    expires_at: datetime,
    policy_json: str,
    base_hash: str,
    mode: str,
    effective_at: datetime | None,
) -> Bound:
    """A proposed policy change: who, in which session, when, until when, the whole new
    policy, the policy it changes (its hash), how it is decided and, left to wait, from when
    it may take effect (the database's own time, read back after it set it)."""
    return Bound(
        RowPurpose.POLICY_PROPOSED, "policy_proposals", seq,
        (proposed_by, proposed_session, proposed_at, expires_at, policy_json, base_hash, mode,
         effective_at),
    )  # fmt: skip


def policy_decided(
    seq: int, *, status: str, decided_by: UUID, decided_session: UUID | None, decided_at: datetime
) -> Bound:
    """An approval or a withdrawal: which, by whom, in which session, when."""
    return Bound(
        RowPurpose.POLICY_DECIDED, "policy_proposals", seq,
        (status, decided_by, decided_session, decided_at),
    )  # fmt: skip


def policy_applied(seq: int, *, applied_at: datetime) -> Bound:
    """A proposal left to wait that the job applied, and when."""
    return Bound(RowPurpose.POLICY_APPLIED, "policy_proposals", seq, (applied_at,))


# --- What migrations listed (fix-integrity-2 item 2; migration 0015) ----------------------


def listed_account(account_id: UUID, *, account_ref: str | None) -> Bound:
    """An account in use before migration 0012 (``accounts_before_0012``), with the processor
    account it was then."""
    return Bound(RowPurpose.LISTED_ACCOUNT, "accounts_before_0012", account_id, (account_ref,))


def listed_sealed(table: str, column: str, row_ref: str, *, digest: bytes) -> Bound:
    """A value sealed before migration 0013 and where it was (``sealed_before_0013``)."""
    row_id, fields = listed_sealed_place(table, column, row_ref, digest)
    return Bound(RowPurpose.LISTED_SEALED, "sealed_before_0013", row_id, fields)


def record_rules(tenant_id: UUID, *, table: str, from_seq: int) -> Bound:
    """Where a church's record starts to need MACs (``audit_rules_from``, migration 0012) or a
    MAC on every entry (``audit_all_macs_from``, migration 0013)."""
    return Bound(RowPurpose.RECORD_RULES, table, tenant_id, (from_seq,))
