# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each church's protected state as one signed set: the manifest (``fix-integrity-2.md``
item 5; CONFIRM-3 Y1 to Y4; migration 0016).

**Why.** A row MAC shows that a row the program wrote is unchanged. It cannot show that a row
is missing (an officer's role deleted, the newer contact change deleted), nor that a complete
older row was put back (a disabled officer's earlier status, a lapsed change revived, the
account the church moved away from made active again). The manifest can.

**What it holds** (``state_now``; ids and codes, one address): every user's status; every
role (whose, which, granted when and by whom, from when); the contact address and the change
that set it; the privacy policy's fingerprint and where it came from; the account gifts go to
(its id and processor account id); every change (kind, state, its lifetime, who approved it,
when it took effect, who stopped it, whether it is held); every policy proposal (state,
lifetime, decision, taking effect). A change or proposal that lapsed counts as still pending
(lapsing is the database's own clock at work; reviving one achieves nothing without moving its
lifetime, which is held).

**How it is kept.** One row per church (``church_manifests``): a version that only moves
forward and the content, under a row MAC binding both. Every time the program writes a
protected row's MAC (``integrity.rows.mac``), or changes protected state otherwise (a change
cancelled or stopped, roles taken away by a change), it names the part of the manifest it
changed (``touch``). Just before that transaction commits (``db.tx.before_commit``) the
program compares the rows with the stored manifest: every difference must be a part it named
in this transaction; then it writes the next version. A difference it did not make (a row the
owner deleted, changed or put back) fails the transaction, and is found and alerted by the
next check (``verify``).

**Where it is checked.** In full (``verify``) before deciding who must be told of a change
(``integrity.recipients``), before the job lets any change take effect, and by the daily check;
the parts a decision reads (``check``) on every request (a user's status and roles), every use
of the policy, and every time the processor account is opened (the account must be the one the
manifest names: CONFIRM-3 Y1). A manifest that is missing, whose MAC does not check, or that
differs from the rows is hostile: the decision is refused, changes and giving are held, and
the officers and contact address are alerted, as the last manifest whose MAC checks names them
too (``last_known``), so deleting someone's rows does not take them out of that alert.

**What it cannot show.** The owner putting back a church's whole protected state together
with an older manifest, all consistent. The weekly digest, kept off the server, carries the
manifest's version and fingerprint (``fingerprint``); ``verify-audit --expect-manifest``
compares them.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from giving.db.tx import before_commit, tx_state
from giving.integrity import rows
from giving.vault.integrity import RowPurpose

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

TABLE: Final = "church_manifests"
_READ: Final = "select version, content, row_mac from church_manifests"
_INSERT: Final = (
    "insert into church_manifests (tenant_id, version, content, updated_at, row_mac)"
    " values (%s, %s, %s, %s, %s)"
)
_UPDATE: Final = (
    "update church_manifests set version = %s, content = %s, updated_at = %s, row_mac = %s"
)
_STATE: Final = (
    ("users", "select id::text, status from users"),
    ("roles", "select user_id::text || '/' || role, granted_at, granted_by::text, effective_at"
              " from user_roles"),
    ("contact", "select 'contact', profile ->> 'contact_email', contact_change::text"
                " from tenant_settings"),
    ("policy", "select 'policy', encode(sha256(convert_to(policy::text, 'UTF8')), 'hex'),"
               " policy_set_by from tenant_settings"),
    ("account", "select 'account', string_agg(id::text || ':' || coalesce(account_ref, ''),"
                " ',' order by id) from provider_accounts where status = 'active'"),
    ("changes", "select id::text, kind, case status when 'lapsed' then 'pending' else status end,"
                " mode, expires_at, approved_by::text, applied_at, stopped_by, override_from,"
                " cancelled_at, subject_user::text, account_id::text, account_ref,"
                " payload::text from church_changes"),
    ("proposals", "select seq::text, case status when 'lapsed' then 'pending' else status end,"
                  " expires_at, decided_by::text, applied_at from policy_proposals"),
)  # fmt: skip


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    return value


def state_now(conn: Conn) -> dict[str, list[Any]]:
    """The church's protected state as the rows hold it now, by part (module docstring)."""
    found: dict[str, list[Any]] = {}
    for part, sql in _STATE:
        for key, *values in conn.execute(sql):
            found[f"{part}/{key}" if part not in ("contact", "policy", "account") else part] = [
                _plain(v) for v in values
            ]
    found.setdefault("account", [None])
    return found


def _text(content: dict[str, list[Any]]) -> str:
    return json.dumps(content, sort_keys=True, separators=(",", ":"))


def _bound(tenant_id: TenantId, version: int, text: str) -> rows.Bound:
    return rows.Bound(
        RowPurpose.MANIFEST, TABLE, f"{tenant_id}/{version}",
        (version, hashlib.sha256(text.encode()).digest()),
    )  # fmt: skip


class Broken(Exception):  # noqa: N818 - "raise Broken" reads as a sentence
    """The church's manifest is missing, does not check, or differs from the rows. ``parts``
    names what differs (part names and ids only, never a value)."""

    def __init__(self, bound: rows.Bound, parts: Iterable[str] = ()) -> None:
        self.parts = sorted(parts)
        super().__init__(f"{bound.ref}: {', '.join(self.parts[:5])}")
        self.bound = bound


@dataclass(frozen=True, slots=True)
class Manifest:
    """The stored manifest, its MAC checked."""

    version: int
    content: dict[str, list[Any]]

    @property
    def fingerprint(self) -> str:
        """``<version>:<16 hex>``: what the weekly digest carries."""
        return f"{self.version}:{hashlib.sha256(_text(self.content).encode()).hexdigest()[:16]}"

    def officers(self) -> frozenset[UUID]:
        """Every user who held the officer role and was not disabled, as signed."""
        return frozenset(
            UUID(key.split("/")[1])
            for key in self.content
            if key.startswith("roles/") and key.endswith("/officer")
            and self.content.get(f"users/{key.split('/')[1]}", ["disabled"])[0] != "disabled"
        )  # fmt: skip

    def contact(self) -> str | None:
        address = self.content.get("contact", [None])[0]
        return None if address is None else str(address)


def load(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> Manifest | None:
    """The stored manifest (``None``: the church has none). Raises ``Broken`` if its MAC does
    not check."""
    found = conn.execute(_READ).fetchone()
    if found is None:
        return None
    version, text, mac = int(found[0]), str(found[1]), found[2]
    bound = _bound(tenant_id, version, text)
    if not rows.checks(conn, tenant_id, bound, mac, vault=vault):
        raise Broken(bound, ["manifest"])
    return Manifest(version, json.loads(text))


def _missing(tenant_id: TenantId) -> Broken:
    return Broken(_bound(tenant_id, 0, ""), ["manifest"])


def _differs(stored: dict[str, list[Any]], now: dict[str, list[Any]]) -> set[str]:
    return {k for k in stored.keys() | now.keys() if stored.get(k) != now.get(k)}


def _own(conn: Conn) -> set[str]:
    """The parts this transaction changed itself: signed again at its commit. (The program
    verifies before it changes a change or a proposal, so a difference someone else made to
    a part the program then changes is found first: ``ChurchAdmin._signed``.)"""
    return set(tx_state(conn).get("manifest", ()))


def verify(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> Manifest:
    """The manifest, if it is there, checks, and the rows hold exactly what it says (apart
    from what this transaction itself changed since it last verified); otherwise
    ``Broken``."""
    stored = load(conn, tenant_id, vault=vault)
    if stored is None:
        raise _missing(tenant_id)
    own = _own(conn)
    differs = {k for k in _differs(stored.content, state_now(conn)) if not _allowed(k, own)}
    if differs:
        raise Broken(_bound(tenant_id, stored.version, _text(stored.content)), differs)
    return stored


def check(conn: Conn, tenant_id: TenantId, prefixes: Iterable[str], *, vault: KeyVault) -> None:
    """Only the parts named by ``prefixes`` (``users/<id>``, ``roles/<id>/``, ``policy``,
    ``account``) compared: the cheap check made on every request. ``Broken`` otherwise."""
    stored = load(conn, tenant_id, vault=vault)
    if stored is None:
        raise _missing(tenant_id)
    wanted, own = tuple(prefixes), _own(conn)
    differs = {
        k
        for k in _differs(stored.content, state_now(conn))
        if k.startswith(wanted) and not _allowed(k, own)
    }
    if differs:
        raise Broken(_bound(tenant_id, stored.version, _text(stored.content)), differs)


def last_known(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> Manifest | None:
    """The stored manifest if its MAC checks, whatever the rows say now (``None``
    otherwise): who an integrity alert must reach as well as who the rows name."""
    try:
        return load(conn, tenant_id, vault=vault)
    except Broken:
        return None


# --- Keeping it --------------------------------------------------------------------------


def key_of(bound: rows.Bound) -> str | None:
    """The part of the manifest a row MAC of ``bound`` stands for (``None``: none)."""
    purpose = bound.purpose
    if purpose is RowPurpose.USER:
        return f"users/{bound.row_id!s}"
    if purpose is RowPurpose.USER_ROLE:
        return f"roles/{bound.row_id!s}"
    if purpose in (RowPurpose.CONTACT, RowPurpose.POLICY):
        return purpose.value
    if purpose is RowPurpose.ACTIVATION:
        return "account"
    if purpose in (RowPurpose.CHANGE_PROPOSED, RowPurpose.CHANGE_APPROVED,
                   RowPurpose.CHANGE_APPLIED):  # fmt: skip
        return f"changes/{bound.row_id!s}"
    if purpose in (RowPurpose.POLICY_PROPOSED, RowPurpose.POLICY_DECIDED,
                   RowPurpose.POLICY_APPLIED):  # fmt: skip
        return f"proposals/{bound.row_id!s}"
    return None


def touch(conn: Conn, tenant_id: TenantId, *parts: str, vault: KeyVault, at: datetime) -> None:
    """The program is changing these parts of the church's protected state in this
    transaction (a part ending in ``/`` names every key under it). The manifest is checked and
    its next version written just before the transaction commits."""
    touched: set[str] = tx_state(conn).setdefault("manifest", set())
    touched.update(parts)

    def reseal() -> None:
        _reseal(conn, tenant_id, set(touched), vault=vault, at=at)

    before_commit(conn, "manifest", reseal)


def _allowed(key: str, touched: set[str]) -> bool:
    return any(key == t or (t.endswith("/") and key.startswith(t)) for t in touched)


def _reseal(
    conn: Conn, tenant_id: TenantId, touched: set[str], *, vault: KeyVault, at: datetime
) -> None:
    found = conn.execute(_READ + " for update").fetchone()
    now = state_now(conn)
    if found is None:
        if "manifest" in touched:  # the church's first manifest (``create``)
            _write(conn, tenant_id, 1, now, vault=vault, at=at, insert=True)
            return
        raise _missing(tenant_id)
    stored = load(conn, tenant_id, vault=vault)
    if stored is None:  # pragma: no cover - the row was just read and locked
        raise _missing(tenant_id)
    unexplained = {k for k in _differs(stored.content, now) if not _allowed(k, touched)}
    if unexplained:
        raise Broken(_bound(tenant_id, stored.version, _text(stored.content)), unexplained)
    if stored.content != now:
        _write(conn, tenant_id, stored.version + 1, now, vault=vault, at=at, insert=False)


def _write(
    conn: Conn,
    tenant_id: TenantId,
    version: int,
    content: dict[str, list[Any]],
    *,
    vault: KeyVault,
    at: datetime,
    insert: bool,
) -> None:
    text = _text(content)
    mac = rows.mac(conn, tenant_id, _bound(tenant_id, version, text), vault=vault, at=at)
    if insert:
        conn.execute(_INSERT, (tenant_id, version, text, at, mac))
    else:
        conn.execute(_UPDATE, (version, text, at, mac))


def accept(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> str:
    """Sign the rows as they stand now as the church's next manifest, whatever the last one
    said: only ``giving recover-integrity`` does this, 72 hours after everyone was told
    (``ops.recover``). Returns the new fingerprint."""
    found = conn.execute(_READ + " for update").fetchone()
    version = 1 if found is None else int(found[0]) + 1
    now = state_now(conn)
    _write(conn, tenant_id, version, now, vault=vault, at=at, insert=found is None)
    return Manifest(version, now).fingerprint


def create(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> None:
    """The church's first manifest, of its state as it stands at the end of this transaction
    (a church just made, or one ``upgrade-integrity`` just gave its MACs)."""
    touch(conn, tenant_id, "manifest", vault=vault, at=at)
