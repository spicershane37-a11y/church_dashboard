# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real packages wired together on ``FakeProvider`` (DECISIONS-AFTER-REVIEW R6).

Phase 1 tested every package against stand-ins of its neighbours, and the stand-ins accepted
what the real neighbours refuse (contract-gaps section 2). A fix-phase test that needs a
neighbour builds it from here instead: ``build_real_stack(pool, clock)`` wires every package
exactly as the wiring map does (``docs/dev/package-contracts.md`` section "Wiring"), with
``FakeProviderRegistry`` in place of Stripe and ``ConsoleSender`` writing to a buffer.

``ready_church(stack)`` makes a church the way the operator and an officer would
(``docs/dev/package-contracts.md`` "Per church"): ``create_church`` with its first data keys
under the stack's ``LocalKeyVault`` (decision 26), the first user invited through P09 (so their
address is really sealed and the real outbox can open it) and made officer by the operator
through P10's ``Roles``, then the officer's three processor steps and the church's activation
through P01's ``ChurchAdmin``, and giving switched on. Every write goes through the owning
package, so a rule any package enforces applies here too. The one step not driven is the
officer's first sign-in (link, authenticator enrolment): their row is set ``active`` directly,
as that flow is P09's own subject and would queue sign-in emails into every test.

The pytest fixture ``real_stack`` (``tests/conftest.py``) gives one stack per test.
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING

from giving.audit import AuditWriter, seal_entry
from giving.auth import AuthService, DbRateLimiter, totp
from giving.authz import Deposits, Guard, Roles, Totals, decide
from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.states import ProcessorName, ProviderMode, TenantStatus
from giving.contracts.vault import SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.ids import ProviderAccountId, TenantId, UserId
from giving.db import service_tx, tenant_tx
from giving.givers import Givers
from giving.integrity import manifest
from giving.integrity.policy import CREATED, seal_policy
from giving.integrity.users import seal_contact, seal_user_status
from giving.ledger import Ledger
from giving.notify import BaseUrlLinks, ConsoleSender, Delivery, NotifyDeps, Outbox, Statements
from giving.providers.accounts import ProviderAccounts
from giving.providers.factory import DefaultProviderFactory, FakeProviderRegistry
from giving.reconcile import Reconciler
from giving.scheduler import Scheduler
from giving.scheduler.charging import SchedulerDeps
from giving.tenancy import ChurchAdmin, Tenancy
from giving.vault import (
    LocalKeyVault,
    blind_index,
    first_church_keys,
    open_sealed,
    payer_key_for,
    seal,
)
from giving.webhooks import WebhookService
from tests.fixtures.factories import (
    church_name,
    church_profile,
    next_church_number,
    restricted_key,
    user_email,
    user_name,
    webhook_secret,
)

if TYPE_CHECKING:
    from giving.db.pool import Pool

BASE_URL = "https://giving.example.test"
ESTABLISHED = timedelta(days=8)
"""How long before "now" ``ready_church`` makes the church and its first officer."""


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
    guard: Guard
    totals: Totals
    deposits: Deposits


def build_real_stack(
    pool: Pool, clock: FakeClock, *, vault: LocalKeyVault | None = None
) -> RealStack:
    """The stack on ``pool``, under a new master key unless ``vault`` is given (a database
    whose churches were made under that key: the upgrade tier)."""
    vault = vault or LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
    audit = AuditWriter(seal=seal, mac=seal_entry)
    tenancy, givers = Tenancy(first_keys=first_church_keys(vault), vault=vault), Givers()
    ledger = Ledger(
        seal=seal, open_sealed=open_sealed, payer_key=partial(payer_key_for, vault=vault)
    )
    fakes = FakeProviderRegistry(clock)
    factory = DefaultProviderFactory(
        vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=fakes
    )
    links = BaseUrlLinks(BASE_URL, slugs=PoolSlugs(pool, tenancy))
    notify_deps = NotifyDeps(
        givers=givers, ledger=ledger, tenancy=tenancy, decide=decide, seal=seal,
        open_sealed=open_sealed, links=links,
    )  # fmt: skip
    outbox = Outbox(notify_deps)
    # A policy that fails its MAC is recorded and alerted (fix-integrity-2 item 2).
    tenancy.on_hostile(
        lambda conn, tid, bound: outbox.report_hostile(
            conn, tid, bound, vault=vault, at=clock.now()
        )
    )
    sent = io.StringIO()
    delivery = Delivery(notify_deps, ConsoleSender(sent), clock=clock, vault=vault)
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
        return_urls=HttpsReturnUrls(BASE_URL), reads=PgCheckoutReads(), pool=pool,
    )  # fmt: skip
    webhooks = WebhookService(
        pool=pool, providers=factory, clock=clock, vault=vault, ledger=ledger,
        checkout=checkout, givers=givers, reconcile=reconciler, tenancy=tenancy,
        enqueue_email=outbox, scheduler=scheduler,
    )  # fmt: skip
    guard = Guard(pool=pool, audit=audit, vault=vault, givers=givers)
    totals = Totals(pool=pool, ledger=ledger, audit=audit, vault=vault)
    deposits = Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault)
    return RealStack(
        pool=pool, clock=clock, vault=vault, audit=audit, roles=roles, tenancy=tenancy,
        givers=givers, ledger=ledger, fakes=fakes, factory=factory, accounts=accounts,
        church_admin=church_admin, outbox=outbox, sent=sent, delivery=delivery,
        statements=statements, limiter=limiter, auth=auth, reconciler=reconciler,
        scheduler=scheduler, checkout=checkout, webhooks=webhooks, guard=guard,
        totals=totals, deposits=deposits,
    )  # fmt: skip


@dataclass(frozen=True)
class ReadyChurch:
    tenant_id: TenantId
    slug: str
    account_id: ProviderAccountId
    officer: UserId

    def officer_principal(self, *, stepped_up: bool = True) -> Principal:
        """The officer as ``principal_for`` returns them in a signed-in session. The session's
        id stands for that session (the packages take it as the web layer found it; a change
        proposed or approved in it binds it, fix-integrity item 2)."""
        return Principal(
            kind=PrincipalKind.USER,
            tenant_id=self.tenant_id,
            user_id=self.officer,
            roles=frozenset({Role.OFFICER}),
            stepped_up=stepped_up,
            session_id=uuid.uuid5(uuid.NAMESPACE_URL, f"test-session:{self.officer}"),
        )


def ready_church(
    stack: RealStack, *, time_zone: str = "America/New_York", established: bool = True
) -> ReadyChurch:
    """An active church with giving on, made through the real packages (module docstring).
    The officer's name and address are ``user_name(n)`` / ``user_email(n)`` for the
    church's number ``n``."""
    clock, n = stack.clock, next_church_number()
    slug = f"test-church-{n:03d}"
    # The church and its first officer are made ESTABLISHED days before "now" (hardening fix
    # A: an officer may grant a steward, or approve another officer's change, only once an
    # officer for a week); everything else happens now. ``established=False``: all now.
    past = clock.now() - (ESTABLISHED if established else timedelta(0))
    with service_tx(stack.pool) as conn:
        tenant_id = stack.tenancy.create_church(
            conn,
            slug=slug,
            display_name=church_name(n),
            time_zone=time_zone,
            at=past,
            profile=church_profile(n),
        )
    operator = Principal(kind=PrincipalKind.OPERATOR, tenant_id=tenant_id, label="operator")
    with tenant_tx(stack.pool, tenant_id) as conn:
        # As ``create-church`` does: the contact address's MAC (fix-integrity item 2).
        seal_contact(
            conn, tenant_id, church_profile(n).contact_email, set_by_change=None,
            vault=stack.vault, at=past,
        )  # fmt: skip
        seal_policy(conn, tenant_id, set_by=CREATED, vault=stack.vault, at=past)
        manifest.create(conn, tenant_id, vault=stack.vault, at=past)
        officer = stack.auth.invite_user(
            conn, name=user_name(n), email=user_email(n), vault=stack.vault, at=past
        )
        stack.roles.grant_role(conn, officer, Role.OFFICER, by=operator, at=past)
        # The first sign-in is not driven here (module docstring): the authenticator seed is
        # sealed as P09's enrolment seals it, and the row made active as its confirmation does.
        seed = seal(
            totp.new_secret().encode("ascii"), tenant_id=tenant_id,
            purpose=SealPurpose.USER_TOTP_SEED, vault=stack.vault, conn=conn,
            bind=place(SealPurpose.USER_TOTP_SEED, officer),
        )  # fmt: skip
        conn.execute(
            "update users set totp_secret_sealed = %s, status = 'active' where id = %s",
            (seed.encode(), officer),
        )
        seal_user_status(conn, tenant_id, officer, "active", vault=stack.vault, at=past)
    actor = Principal(
        kind=PrincipalKind.USER,
        tenant_id=tenant_id,
        user_id=officer,
        roles=frozenset({Role.OFFICER}),
        stepped_up=True,
    )
    with tenant_tx(stack.pool, tenant_id) as conn:
        added = stack.church_admin.add_processor(
            conn, actor, processor=ProcessorName.FAKE, mode=ProviderMode.TEST,
            api_key=restricted_key(n), at=clock.now(),
        )  # fmt: skip
        stack.church_admin.set_processor_webhook_secret(
            conn, actor, added.account_id, webhook_secret=webhook_secret(n), at=clock.now()
        )
    connected = stack.church_admin.activate_processor(
        stack.pool, tenant_id, actor, added.account_id, at=clock.now()
    )
    if not connected.active:  # pragma: no cover - the fake processor's key is always safe
        raise AssertionError("the fake processor account did not activate")
    with tenant_tx(stack.pool, tenant_id) as conn:
        stack.church_admin.set_church_status(conn, actor, TenantStatus.ACTIVE, at=clock.now())
        stack.church_admin.set_church_switches(conn, actor, at=clock.now(), giving_enabled=True)
    # Connecting the first account told every officer and the contact address (fix A); those
    # set-up emails go out now, so a test's own counts start from nothing waiting.
    stack.delivery.deliver_due(stack.pool, tenant_id)
    return ReadyChurch(tenant_id=tenant_id, slug=slug, account_id=added.account_id, officer=officer)
