# SPDX-License-Identifier: AGPL-3.0-or-later
"""What notify needs from the other packages, passed in once at start-up.

Notify never imports another package's implementation (BUILD.md 2.1 rule 1; the Phase 1
brief): it is handed objects that meet the frozen Protocols in ``giving.contracts``. The
integrator (I1) builds one ``NotifyDeps`` from the real packages; tests build one from
small fakes.

``LinkBuilder`` is notify's own small interface for the web addresses an email carries
(Manage My Giving, a sign-in link, the church's pages). The page addresses belong to I1's
routes, so I1 supplies it; no frozen contract names them (see the hand-back note).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from giving.contracts.authz import (
    Action,
    DecideFunction,
    Decision,
    Principal,
    PrincipalKind,
    Resource,
)
from giving.contracts.email import SlugLookup
from giving.contracts.givers import GiversApi
from giving.contracts.ledger import LedgerApi
from giving.contracts.states import SubjectKind
from giving.contracts.tenancy import TenancyApi
from giving.contracts.vault import OpenFunction, SealFunction
from giving.core.errors import PermissionDenied
from giving.core.ids import TenantId
from giving.db.pool import Conn

SYSTEM_LABEL = "notify"


class LinkBuilder(Protocol):
    """The absolute web addresses an email may carry. Each answer is one line with no
    spaces (the email puts it on a line of its own)."""

    def manage_giving(self, tenant_id: TenantId) -> str:
        """The giver's Manage My Giving page of this church."""
        ...

    def sign_in(self, tenant_id: TenantId, subject: SubjectKind, token: str) -> str:
        """The page that redeems a single-use sign-in token."""
        ...

    def church_pages(self, tenant_id: TenantId) -> str:
        """The church users' pages (totals, deposits, the record of who did what)."""
        ...


@dataclass(frozen=True, slots=True)
class BaseUrlLinks:
    """A ``LinkBuilder`` from one base address and the church's slug, laid out as
    ``<base>/c/<slug>/...`` (BUILD.md I1, ``TenantRecord.slug``). The slug comes from
    ``contracts.email.SlugLookup``, which I1 builds from ``TenancyApi.tenant_by_id``
    (contract-gaps 6). I1 may replace it."""

    base_url: str
    slugs: SlugLookup

    def _church(self, tenant_id: TenantId) -> str:
        return f"{self.base_url.rstrip('/')}/c/{self.slugs.slug_for(tenant_id)}"

    def manage_giving(self, tenant_id: TenantId) -> str:
        return f"{self._church(tenant_id)}/manage"

    def sign_in(self, tenant_id: TenantId, subject: SubjectKind, token: str) -> str:
        return f"{self._church(tenant_id)}/sign-in/{subject.value}/{token}"

    def church_pages(self, tenant_id: TenantId) -> str:
        return f"{self._church(tenant_id)}/church"


@dataclass(frozen=True, slots=True)
class NotifyDeps:
    """Everything notify calls, by contract (``docs/dev/package-contracts.md`` P11)."""

    givers: GiversApi  # read_identity (with a SEND_MESSAGE decision), get_payment_method
    ledger: LedgerApi  # get_gift, list_funds, statement_lines, authorization_text,
    #                    unsettled_gifts_in_year
    tenancy: TenancyApi  # get_profile, get_policy, get_settings (time zone), get_tenant
    decide: DecideFunction  # authz.decide (P10)
    seal: SealFunction  # vault.seal (P02)
    open_sealed: OpenFunction  # vault.open_sealed (P02)
    links: LinkBuilder


def system_principal(tenant_id: TenantId) -> Principal:
    """The program itself, sending a message for this church."""
    return Principal(kind=PrincipalKind.SYSTEM, tenant_id=tenant_id, label=SYSTEM_LABEL)


def require_send(deps: NotifyDeps, conn: Conn, resource: Resource) -> Decision:
    """Ask ``authz.decide`` for ``SEND_MESSAGE`` on ``resource`` as the system principal.
    Anything but an allow with nothing withheld raises ``PermissionDenied``, whatever the
    package that opens the address also checks."""
    policy = deps.tenancy.get_policy(conn)
    decision = deps.decide(
        system_principal(resource.tenant_id), Action.SEND_MESSAGE, resource, policy
    )
    if not decision.allowed or decision.redact:
        raise PermissionDenied("the program may not open this recipient's address")
    return decision
