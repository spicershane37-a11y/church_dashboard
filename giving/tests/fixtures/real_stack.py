# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real packages wired together on ``FakeProvider`` (DECISIONS-AFTER-REVIEW R6).

Phase 1 tested every package against stand-ins of its neighbours, and the stand-ins accepted
what the real neighbours refuse (contract-gaps section 2). A fix-phase test that needs a
neighbour builds it from here instead: ``build_real_stack(pool, clock)`` wires every package
exactly as the wiring map does (``docs/dev/package-contracts.md`` section "Wiring"), with
``FakeProviderRegistry`` in place of Stripe and ``ConsoleSender`` writing to a buffer.

``ready_church(stack)`` makes a church the way the operator and an officer would: the church,
its first data keys under the real ``LocalKeyVault``, a safe fake processor account with its
webhook secret, an active officer, ``active``, giving switched on. Every write goes through
the owning package, so a rule any package enforces applies here too.

The pytest fixture ``real_stack`` (``tests/conftest.py``) gives one stack per test.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from typing import TYPE_CHECKING

from giving.audit import AuditWriter
from giving.auth import AuthService, DbRateLimiter
from giving.authz import decide
from giving.authz.roles import Roles
from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.core.clock import FakeClock
from giving.core.ids import ProviderAccountId, TenantId, UserId
from giving.db import service_tx, tenant_tx
from giving.givers import Givers
from giving.ledger import Ledger
from giving.notify import BaseUrlLinks, ConsoleSender, Delivery, NotifyDeps, Outbox, Statements
from giving.providers.accounts import ProviderAccounts
from giving.providers.factory import DefaultProviderFactory, FakeProviderRegistry
from giving.reconcile import Reconciler
from giving.scheduler import Scheduler
from giving.scheduler.charging import SchedulerDeps
from giving.tenancy import ChurchAdmin, Tenancy
from giving.vault import LocalKeyVault, blind_index, ensure_church_keys, open_sealed, seal
from giving.webhooks import WebhookService
from tests.fixtures.factories import (
    church_name,
    church_profile,
    grant_role_row,
    insert_user,
    next_church_number,
    restricted_key,
    webhook_secret,
)

if TYPE_CHECKING:
    from giving.db.pool import Pool

BASE_URL = "https://giving.example.test"


@dataclass(frozen=True)
class PoolSlugs:
    """``SlugLookup`` as I1 will build it: the church's slug, read in a ``service_tx``."""

    pool: Pool
    tenancy: Tenancy

    def slug_for(self, tenant_id: TenantId) -> str:
        with service_tx(self.pool) as conn:
            found = conn.execute("select slug from tenants where id = %s", (tenant_id,))
            row = found.fetchone()
        if row is None:
            raise LookupError("no such church")
        return str(row[0])


@dataclass
class RealStack:
    """Every package's real implementation, wired once (the wiring map)."""

    pool: Pool
    clock: FakeClock
    vault: LocalKeyVault
    audit: AuditWriter
    roles: Roles
    tenancy: Tenancy
    givers: Givers
    ledger: Ledger
    fakes: FakeProviderRegistry
    factory: DefaultProviderFactory
    accounts: ProviderAccounts
    church_admin: ChurchAdmin
    outbox: Outbox
    sent: io.StringIO
    delivery: Delivery
    statements: Statements
    limiter: DbRateLimiter
    auth: AuthService
    reconciler: Reconciler
    scheduler: Scheduler
    checkout: CheckoutService
    webhooks: WebhookService


def build_real_stack(pool: Pool, clock: FakeClock) -> RealStack:
    vault = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    audit = AuditWriter(seal=seal)
    roles = Roles(audit=audit, vault=vault)
    tenancy, givers = Tenancy(), Givers()
    ledger = Ledger(seal=seal, open_sealed=open_sealed)
    fakes = FakeProviderRegistry(clock)
    factory = DefaultProviderFactory(
        vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=fakes
    )
    accounts = ProviderAccounts(vault=vault, seal=seal, factory=factory)
    church_admin = ChurchAdmin(
        tenancy=tenancy, decide=decide, audit=audit, vault=vault, accounts=accounts
    )
    links = BaseUrlLinks(BASE_URL, slugs=PoolSlugs(pool, tenancy))
    notify_deps = NotifyDeps(
        givers=givers, ledger=ledger, tenancy=tenancy, decide=decide, seal=seal,
        open_sealed=open_sealed, links=links,
    )  # fmt: skip
    outbox = Outbox(notify_deps)
    sent = io.StringIO()
    delivery = Delivery(notify_deps, ConsoleSender(sent), clock=clock, vault=vault)
    statements = Statements(notify_deps, outbox)
    limiter = DbRateLimiter(blind_index=blind_index)
    auth = AuthService(
        givers=givers, enqueue_email=outbox, seal=seal, open_sealed=open_sealed,
        blind_index=blind_index, rate_limiter=limiter,
    )  # fmt: skip
    reconciler = Reconciler(
        pool=pool, clock=clock, providers=factory, enqueue_email=outbox, vault=vault
    )
    scheduler = Scheduler(
        SchedulerDeps(
            pool=pool,
            clock=clock,
            vault=vault,
            tenancy=tenancy,
            ledger=ledger,
            givers=givers,
            providers=factory,
            enqueue_email=outbox,
        )
    )
    checkout = CheckoutService(
        tenancy=tenancy, givers=givers, ledger=ledger, scheduler=scheduler,
        reconcile=reconciler, providers=factory, enqueue_email=outbox, vault=vault,
        return_urls=HttpsReturnUrls(BASE_URL), reads=PgCheckoutReads(),
    )  # fmt: skip
    webhooks = WebhookService(
        pool=pool, providers=factory, clock=clock, vault=vault, ledger=ledger,
        checkout=checkout, givers=givers, reconcile=reconciler, tenancy=tenancy,
        enqueue_email=outbox,
    )  # fmt: skip
    return RealStack(
        pool=pool, clock=clock, vault=vault, audit=audit, roles=roles, tenancy=tenancy,
        givers=givers, ledger=ledger, fakes=fakes, factory=factory, accounts=accounts,
        church_admin=church_admin, outbox=outbox, sent=sent, delivery=delivery,
        statements=statements, limiter=limiter, auth=auth, reconciler=reconciler,
        scheduler=scheduler, checkout=checkout, webhooks=webhooks,
    )  # fmt: skip


@dataclass(frozen=True)
class ReadyChurch:
    tenant_id: TenantId
    slug: str
    account_id: ProviderAccountId
    officer: UserId

    def officer_principal(self, *, stepped_up: bool = True) -> Principal:
        return Principal(
            kind=PrincipalKind.USER,
            tenant_id=self.tenant_id,
            user_id=self.officer,
            roles=frozenset({Role.OFFICER}),
            stepped_up=stepped_up,
        )


def ready_church(stack: RealStack, *, time_zone: str = "America/New_York") -> ReadyChurch:
    """An active church with giving on, made through the real packages (module docstring).

    FIX-PHASE(tenancy): once ``create_church`` makes the first keys itself (decision 26) and
    ``connect_processor`` is split (contract-gaps 14), use those steps here.
    """
    clock, n = stack.clock, next_church_number()
    slug = f"test-church-{n:03d}"
    with service_tx(stack.pool) as conn:
        tenant_id = stack.tenancy.create_church(
            conn,
            slug=slug,
            display_name=church_name(n),
            time_zone=time_zone,
            at=clock.now(),
            profile=church_profile(n),
        )
    with tenant_tx(stack.pool, tenant_id) as conn:
        ensure_church_keys(conn, tenant_id, vault=stack.vault, at=clock.now())
    with tenant_tx(stack.pool, tenant_id) as conn:
        officer = insert_user(conn, tenant_id, clock)
        grant_role_row(conn, officer, Role.OFFICER.value, clock)
        account_id = stack.accounts.add_account(
            conn,
            processor=ProcessorName.FAKE,
            mode=ProviderMode.TEST,
            api_key=restricted_key(n),
            webhook_secret=webhook_secret(n),
            at=clock.now(),
        )
        stack.accounts.probe_and_activate(conn, account_id, at=clock.now())
        stack.tenancy.set_status(conn, tenant_id, TenantStatus.ACTIVE, at=clock.now())
        stack.tenancy.set_church_switches(conn, at=clock.now(), giving_enabled=True)
    return ReadyChurch(tenant_id=tenant_id, slug=slug, account_id=account_id, officer=officer)
