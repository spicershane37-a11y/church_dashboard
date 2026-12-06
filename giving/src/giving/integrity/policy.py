# SPDX-License-Identifier: AGPL-3.0-or-later
"""The church's privacy policy and its proposals, each with a MAC written at its origin
(``fix-integrity-2.md`` item 2; migration 0015).

The policy (``tenant_settings.policy``) decides who may see givers' names, export the
record with giver ids, grant roles, and how small a group of givers a total may show. The
database writes it in its own functions (``policy_set``, ``policy_decide``,
``policy_apply``), which the program's login could call itself, naming any officers; the
owner can write it directly. So the program writes, right after each of those calls in the
same transaction, a MAC of the policy as stored and of where it came from (``set_by``):

* ``created``: the default policy of a new church, written by ``create-church``;
* ``officer:<user>:<session>``: a change one officer may make alone (it narrows), made in a
  signed-in, stepped-up session;
* ``approved:<seq>:<user>:<session>``: a proposal approved by an eligible second officer;
* ``applied:<seq>``: a proposal left to wait, applied by the job after its 7 days;
* ``upgrade``: the policy as it stood when ``upgrade-integrity`` ran.

Every use of the policy goes through ``Tenancy.get_policy`` or ``get_settings``, which use the
stored policy only when this MAC checks. Otherwise the church runs on ``LOCKED_POLICY`` (no
church role holds any action that shows who gave, exports giver ids or grants roles, beyond
what an officer always keeps; totals hide every group under 100 givers; five sign-offs), the
row is recorded and everyone is alerted, until two officers agree a policy again.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID

from giving.authz.policy import SENSITIVE_ACTIONS
from giving.contracts.authz import (
    CHURCH_ROLES,
    DEFAULT_PERMISSIONS,
    POLICY_FLOOR,
    ChurchPolicy,
    Role,
    TotalsCadence,
)
from giving.integrity import rows

if TYPE_CHECKING:
    from giving.contracts.vault import KeyVault
    from giving.core.ids import TenantId
    from giving.db.pool import Conn

LOCKED_POLICY: Final = ChurchPolicy(
    narrow={
        role: (SENSITIVE_ACTIONS - (POLICY_FLOOR if role is Role.OFFICER else frozenset()))
        & DEFAULT_PERMISSIONS[role]
        for role in CHURCH_ROLES
    },
    reviewer_enabled=False,
    small_group_threshold=100,
    signoffs_required=5,
    totals_cadence=TotalsCadence.MONTHLY,
)
"""The policy a church runs on while its stored policy fails its MAC (module docstring)."""

_READ: Final = "select policy, policy_set_by, policy_mac from tenant_settings"
_WRITE: Final = "update tenant_settings set policy_set_by = %s, policy_mac = %s"


def policy_json(policy: ChurchPolicy) -> str:
    """The policy as its MAC binds it: ``to_json`` with sorted keys, no spaces."""
    return json.dumps(policy.to_json(), sort_keys=True, separators=(",", ":"))


CREATED: Final = "created"
UPGRADE: Final = "upgrade"


def by_officer(user_id: UUID, session_id: UUID | None) -> str:
    return f"officer:{user_id}:{session_id or ''}".rstrip(":")


def by_approval(seq: int, user_id: UUID, session_id: UUID | None) -> str:
    return f"approved:{seq:x}:{user_id}:{session_id or ''}".rstrip(":")


def by_wait(seq: int) -> str:
    return f"applied:{seq:x}"


def seal_policy(
    conn: Conn, tenant_id: TenantId, *, set_by: str, vault: KeyVault, at: datetime
) -> None:
    """Write the MAC of the policy as it is stored now (just set by the program)."""
    ((stored, _, _),) = conn.execute(_READ).fetchall()
    bound = rows.policy(
        tenant_id, policy_json=policy_json(ChurchPolicy.from_json(stored)), set_by=set_by
    )
    conn.execute(_WRITE, (set_by, rows.mac(conn, tenant_id, bound, vault=vault, at=at)))


def stored_policy(conn: Conn, tenant_id: TenantId, *, vault: KeyVault) -> rows.Bound | None:
    """``None`` when the stored policy's MAC checks; otherwise the row as it failed."""
    ((stored, set_by, mac),) = conn.execute(_READ).fetchall()
    bound = rows.policy(
        tenant_id,
        policy_json=policy_json(ChurchPolicy.from_json(stored)),
        set_by=str(set_by or ""),
    )
    return None if rows.checks(conn, tenant_id, bound, mac, vault=vault) else bound


# --- Proposals (policy_proposals) -----------------------------------------------------------

_PROPOSALS: Final = (
    "select seq, proposed_by, proposed_session, proposed_at, expires_at, policy, base_hash,"
    " status, mode, effective_at, proposal_mac, decided_by, decided_session, decided_at,"
    " decision_mac, applied_at, applied_mac from policy_proposals"
)
_SEAL: Final = "select policy_proposal_seal(%s, %s, %s, %s)"


@dataclass(frozen=True, slots=True)
class ProposalRow:
    """One ``policy_proposals`` row with every column its MACs bind."""

    seq: int
    proposed_by: UUID
    proposed_session: UUID | None
    proposed_at: datetime
    expires_at: datetime
    policy: ChurchPolicy
    base_hash: str
    status: str
    mode: str
    effective_at: datetime | None
    proposal_mac: bytes | None
    decided_by: UUID | None
    decided_session: UUID | None
    decided_at: datetime | None
    decision_mac: bytes | None
    applied_at: datetime | None
    applied_mac: bytes | None


def _proposal(found: tuple[Any, ...]) -> ProposalRow:
    values = list(found)
    values[0] = int(values[0])
    values[5] = ChurchPolicy.from_json(values[5])
    for i in (10, 14, 16):
        values[i] = None if values[i] is None else bytes(values[i])
    return ProposalRow(*values)


def proposals(conn: Conn) -> list[ProposalRow]:
    """Every proposal of the church, oldest first."""
    return [_proposal(r) for r in conn.execute(_PROPOSALS + " order by seq")]


def proposal(conn: Conn, seq: int) -> ProposalRow | None:
    found = conn.execute(_PROPOSALS + " where seq = %s", (seq,)).fetchone()
    return None if found is None else _proposal(found)


def proposed(row: ProposalRow) -> rows.Bound:
    return rows.policy_proposed(
        row.seq, proposed_by=row.proposed_by, proposed_session=row.proposed_session,
        proposed_at=row.proposed_at, expires_at=row.expires_at,
        policy_json=policy_json(row.policy), base_hash=row.base_hash, mode=row.mode,
        effective_at=row.effective_at,
    )  # fmt: skip


def decided(row: ProposalRow) -> rows.Bound:
    return rows.policy_decided(
        row.seq, status=row.status if row.status in _DECIDED else "approved",
        decided_by=row.decided_by or UUID(int=0), decided_session=row.decided_session,
        decided_at=row.decided_at or row.proposed_at,
    )  # fmt: skip


def applied(row: ProposalRow) -> rows.Bound:
    return rows.policy_applied(row.seq, applied_at=row.applied_at or row.proposed_at)


_DECIDED: Final = frozenset({"approved", "withdrawn"})


def proposal_trusted(conn: Conn, tenant_id: TenantId, row: ProposalRow, *, vault: KeyVault) -> bool:
    """Whether the program made this proposal (its MAC checks)."""
    return rows.checks(conn, tenant_id, proposed(row), row.proposal_mac, vault=vault)


def steps(row: ProposalRow) -> list[tuple[rows.Bound, bytes | None]]:
    """Each step the row claims, with its stored MAC (for the daily sweep)."""
    found = [(proposed(row), row.proposal_mac)]
    if row.decided_by is not None:
        found.append((decided(row), row.decision_mac))
    if row.applied_at is not None:
        found.append((applied(row), row.applied_mac))
    return found


def _seal(conn: Conn, tenant_id: TenantId, seq: int, step: str, session: UUID | None,
          bound: rows.Bound, *, vault: KeyVault, at: datetime) -> None:  # fmt: skip
    conn.execute(_SEAL, (seq, step, session, rows.mac(conn, tenant_id, bound, vault=vault, at=at)))


def _just_written(conn: Conn, seq: int) -> ProposalRow:
    row = proposal(conn, seq)
    if row is None:  # pragma: no cover - the caller's transaction just wrote it
        raise LookupError("no such proposal")
    return row


def seal_proposed(conn: Conn, tenant_id: TenantId, seq: int, *, session: UUID | None,
                  vault: KeyVault, at: datetime) -> None:  # fmt: skip
    """The proposal's MAC, as the database stored it (its times read back), with the session
    it was made in."""
    row = _just_written(conn, seq)
    bound = proposed(replace(row, proposed_session=session))
    _seal(conn, tenant_id, seq, "proposed", session, bound, vault=vault, at=at)


def seal_decided(conn: Conn, tenant_id: TenantId, seq: int, *, session: UUID | None,
                 vault: KeyVault, at: datetime) -> None:  # fmt: skip
    """The approval's or withdrawal's MAC, with the session it was given in."""
    row = _just_written(conn, seq)
    bound = decided(replace(row, decided_session=session))
    _seal(conn, tenant_id, seq, "decided", session, bound, vault=vault, at=at)


def seal_applied(conn: Conn, tenant_id: TenantId, seq: int, *, vault: KeyVault,
                 at: datetime) -> None:  # fmt: skip
    """The MAC of a proposal the job just applied."""
    row = _just_written(conn, seq)
    _seal(conn, tenant_id, seq, "applied", None, applied(row), vault=vault, at=at)
