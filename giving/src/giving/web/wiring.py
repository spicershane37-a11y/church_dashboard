# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one composition root: every package's real implementation, wired once, exactly as the
wiring map in ``docs/dev/package-contracts.md`` says (and as ``tests/fixtures/real_stack.py``
does for the tests).

``build_services`` takes the pool, the clock, the key vault and the public address; it builds
nothing else from the environment. ``fakes`` is the ``FakeProviderRegistry`` for development
and tests (a ``fake`` processor account works only in test mode, which the database checks);
``None`` in production, where only Stripe accounts can be used. ``outbox_stream`` is where
the console sender writes emails (decision D21): a developer's terminal, **never** the
program's log (an email body can hold a name or a sign-in link).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TextIO

from giving.audit import AuditWriter
from giving.auth import AuthService, DbRateLimiter
from giving.authz import Deposits, Guard, Roles, Totals, decide
from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads
from giving.db import service_tx
from giving.givers import Givers
from giving.ledger import Ledger
from giving.notify import BaseUrlLinks, ConsoleSender, Delivery, NotifyDeps, Outbox, Statements
from giving.providers.accounts import ProviderAccounts
from giving.providers.factory import DefaultProviderFactory
from giving.reconcile import Reconciler
from giving.scheduler import Scheduler
from giving.scheduler.charging import SchedulerDeps
from giving.tenancy import ChurchAdmin, Tenancy
from giving.vault import blind_index, first_church_keys, open_sealed, seal
from giving.webhooks import WebhookService

if TYPE_CHECKING:
    from giving.core.clock import Clock
    from giving.core.ids import TenantId
    from giving.db.pool import Pool
    from giving.providers.factory import FakeProviderRegistry
    from giving.vault import LocalKeyVault


@dataclass(frozen=True, slots=True)
class PoolSlugs:
    """``contracts.email.SlugLookup``: a church's slug from its id, in a ``service_tx``
    through ``TenancyApi.tenant_by_id`` (contract-gaps 6)."""

    pool: Pool
    tenancy: Tenancy

    def slug_for(self, tenant_id: TenantId) -> str:
        with service_tx(self.pool) as conn:
            tenant = self.tenancy.tenant_by_id(conn, tenant_id)
        if tenant is None:
            raise LookupError("no such church")
        return tenant.slug


@dataclass(frozen=True, slots=True)
class Services:
    """Every package, wired once (module docstring)."""

    pool: Pool
    clock: Clock
    vault: LocalKeyVault
    audit: AuditWriter
    tenancy: Tenancy
    givers: Givers
    ledger: Ledger
    factory: DefaultProviderFactory
    outbox: Outbox
    delivery: Delivery
    statements: Statements
    roles: Roles
    accounts: ProviderAccounts
    church_admin: ChurchAdmin
    limiter: DbRateLimiter
    auth: AuthService
    reconciler: Reconciler
    scheduler: Scheduler
    checkout: CheckoutService
    webhooks: WebhookService
    guard: Guard
    totals: Totals
    deposits: Deposits


def build_services(
    *,
    pool: Pool,
    clock: Clock,
    vault: LocalKeyVault,
    public_base_url: str,
    outbox_stream: TextIO,
    fakes: FakeProviderRegistry | None = None,
) -> Services:
    """The wiring map, in order (no cycle)."""
    audit = AuditWriter(seal=seal)
    tenancy, givers = Tenancy(first_keys=first_church_keys(vault)), Givers()
    ledger = Ledger(seal=seal, open_sealed=open_sealed)
    factory = DefaultProviderFactory(
        vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=fakes
    )
    links = BaseUrlLinks(public_base_url, slugs=PoolSlugs(pool, tenancy))
    notify_deps = NotifyDeps(
        givers=givers, ledger=ledger, tenancy=tenancy, decide=decide, seal=seal,
        open_sealed=open_sealed, links=links,
    )  # fmt: skip
    outbox = Outbox(notify_deps)
    delivery = Delivery(notify_deps, ConsoleSender(outbox_stream), clock=clock, vault=vault)
    statements = Statements(notify_deps, outbox)
    roles = Roles(audit=audit, vault=vault, enqueue_email=outbox)
    accounts = ProviderAccounts(
        vault=vault, seal=seal, factory=factory, tenancy=tenancy, enqueue_email=outbox
    )
    church_admin = ChurchAdmin(
        tenancy=tenancy, decide=decide, audit=audit, vault=vault, accounts=accounts,
        enqueue_email=outbox,
    )  # fmt: skip
    limiter = DbRateLimiter(blind_index=blind_index)
    auth = AuthService(
        givers=givers, enqueue_email=outbox, seal=seal, open_sealed=open_sealed,
        blind_index=blind_index, rate_limiter=limiter, audit=audit, vault=vault,
    )  # fmt: skip
    reconciler = Reconciler(
        pool=pool, clock=clock, providers=factory, enqueue_email=outbox, vault=vault,
        audit=audit, tenancy=tenancy,
    )  # fmt: skip
    scheduler = Scheduler(
        SchedulerDeps(
            pool=pool, clock=clock, vault=vault, tenancy=tenancy, ledger=ledger,
            givers=givers, providers=factory, enqueue_email=outbox,
        )
    )  # fmt: skip
    checkout = CheckoutService(
        tenancy=tenancy, givers=givers, ledger=ledger, scheduler=scheduler,
        reconcile=reconciler, providers=factory, enqueue_email=outbox, vault=vault,
        return_urls=HttpsReturnUrls(public_base_url), reads=PgCheckoutReads(), pool=pool,
    )  # fmt: skip
    webhooks = WebhookService(
        pool=pool, providers=factory, clock=clock, vault=vault, ledger=ledger,
        checkout=checkout, givers=givers, reconcile=reconciler, tenancy=tenancy,
        enqueue_email=outbox, scheduler=scheduler,
    )  # fmt: skip
    return Services(
        pool=pool, clock=clock, vault=vault, audit=audit, tenancy=tenancy, givers=givers,
        ledger=ledger, factory=factory, outbox=outbox, delivery=delivery,
        statements=statements, roles=roles, accounts=accounts, church_admin=church_admin,
        limiter=limiter, auth=auth, reconciler=reconciler, scheduler=scheduler,
        checkout=checkout, webhooks=webhooks,
        guard=Guard(pool=pool, audit=audit, vault=vault, givers=givers),
        totals=Totals(pool=pool, ledger=ledger, audit=audit, vault=vault),
        deposits=Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault),
    )  # fmt: skip
