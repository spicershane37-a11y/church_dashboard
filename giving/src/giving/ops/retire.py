# SPDX-License-Identifier: AGPL-3.0-or-later
"""``giving retire-master-key VERSION``: what dropping a master key version will end, said
before it is done (CONFIRM-2 X8; ``fix-integrity-2.md`` item 6).

The program's service key (the keyed hash of every session, sign-in link and "Stop this
change" link, and of every claim and cancel link) is made from the **lowest** master key
version the vault holds (``vault.local``). Dropping that version ends every one of them. The
command counts, church by church, what would end; refuses while a church has a change still
open (its stop links are how the officers and the contact address stop it), unless
``--force``, which tells each such church's officers and contact address that the links in
earlier emails no longer work and that a change can still be stopped on the screens; and
refuses while any church's data keys are still wrapped under that version (``rewrap-keys``
first). It changes nothing itself: the operator then removes the version from
``GIVING_MASTER_KEYS``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from giving.contracts.audit import SubjectRef
from giving.contracts.authz import Principal, PrincipalKind
from giving.contracts.email import AlertCode, Recipient, RecipientKind, TemplateKind
from giving.core.clock import local_date
from giving.core.errors import Conflict, InvalidInput
from giving.db.tx import service_tx, tenant_tx

if TYPE_CHECKING:
    from giving.core.ids import TenantId
    from giving.ops.compose import Services

_COUNTS: Final = (
    "select (select count(*) from sessions where revoked_at is null and expires_at > db_now()),"
    " (select count(*) from login_tokens where used_at is null and expires_at > db_now()),"
    " (select count(*) from stop_tokens where used_at is null),"
    " (select count(*) from church_changes where status in ('pending', 'approved')),"
    " (select count(*) from tenant_keys where kek_version = %s)"
)


@dataclass(frozen=True, slots=True)
class ChurchEnds:
    """What dropping the version ends in one church."""

    slug: str
    sessions: int
    sign_in_links: int
    stop_links: int
    open_changes: int
    keys_still_wrapped: int


@dataclass
class Retirement:
    """The command's answer: whether the version is the lowest (so links end), each church's
    counts, and the churches told (``--force``)."""

    lowest: bool
    churches: list[ChurchEnds] = field(default_factory=list)
    told: list[str] = field(default_factory=list)


def retire_master_key(s: Services, version: int, *, force: bool = False) -> Retirement:
    """Count, refuse or tell (module docstring). ``Conflict``: refused, nothing told."""
    versions = tuple(getattr(s.vault, "versions", ()))
    if version not in versions:
        raise InvalidInput("the vault holds no master key of that version")
    if version == max(versions):
        raise InvalidInput("that is the newest master key: add a newer one first")
    done = Retirement(lowest=version == min(versions))
    with service_tx(s.pool) as conn:
        churches = conn.execute("select id, slug from tenants order by slug").fetchall()
    for tenant_id, slug in churches:
        with tenant_tx(s.pool, tenant_id) as conn:
            ((sessions, links, stops, changes, wrapped),) = conn.execute(
                _COUNTS, (version,)
            ).fetchall()
        done.churches.append(ChurchEnds(str(slug), sessions, links, stops, changes, wrapped))
    still = [c.slug for c in done.churches if c.keys_still_wrapped]
    if still:
        raise Conflict(f"data keys are still wrapped under that version: rewrap-keys {still[0]}")
    open_now = [c for c in done.churches if c.open_changes and done.lowest]
    if open_now and not force:
        raise Conflict(
            f"{len(open_now)} churches have a change open, whose stop links would end:"
            " wait until they are decided, or use --force (each church is told)"
        )
    for (tenant_id, slug), ends in zip(churches, done.churches, strict=True):
        if ends in open_now:
            _tell(s, tenant_id)
            done.told.append(str(slug))
    return done


def _tell(s: Services, tenant_id: TenantId) -> None:
    at = s.clock.now()
    with tenant_tx(s.pool, tenant_id) as conn:
        s.audit(
            conn,
            actor=Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="operator"),
            action="operator.access",
            subject=SubjectRef(kind="church", id=str(tenant_id)),
            data={"command": "retire_master_key"},
            occurred_at=at,
            vault=s.vault,
        )
        zone = s.tenancy.get_settings(conn).time_zone
        s.outbox(
            conn,
            kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={
                "alert": AlertCode.STOP_LINKS_ENDED.value,
                "subject_id": str(uuid.uuid4()),
                "day": local_date(at, zone).isoformat(),
            },
            vault=s.vault,
            at=at,
        )
