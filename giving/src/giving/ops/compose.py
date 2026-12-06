# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one place the real services are built and wired (``docs/dev/package-contracts.md``,
"Wiring"). The command line, the job runner and the web app all use it, so there is exactly
one wiring in the program; ``tests/fixtures/real_stack.py`` builds the same graph for tests
(``tests/ops/test_compose.py`` keeps the two equal).

* ``build_services(...)`` takes what the outside world supplies (the pool, the clock, the key
  vault, the public address, where the console sender writes, and, in tests only, the
  ``FakeProviderRegistry``) and returns a ``Services`` holding every package's one instance.
* ``open_services(settings, ...)`` is the program's entry: it opens the pool sized for
  ``web_workers`` requests and ``job_workers`` jobs at once (``db.pool.pool_size_for``),
  makes the vault, calls ``build_services``, and then, before anything else can happen,
  checks the master keys against the database (``vault.keycheck.check_master_keys``: a
  wrong key is refused and nothing is done; fix B item 4). The caller closes
  ``services.pool`` when it stops; on a refusal the pool is closed here.

The processor library's logger is set to WARNING here, before anything can call it
(decision 30), and the console sender's stream must not be the program's log (an email's body
can hold a name or a sign-in link).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, TextIO

from giving.audit import AuditWriter, seal_entry
from giving.auth import AuthService, DbRateLimiter
from giving.authz import Deposits, Guard, Roles, Totals, decide
from giving.checkout import CheckoutService, HttpsReturnUrls, PgCheckoutReads
from giving.contracts.vault import Reindexer, Resealer
from giving.core.errors import NotFound
from giving.core.ids import TenantId
from giving.db import make_pool, service_tx
from giving.db.pool import pool_size_for
from giving.givers import GIVER_REINDEXERS, GIVER_RESEALERS, Givers
from giving.ledger import Ledger
from giving.notify import BaseUrlLinks, ConsoleSender, Delivery, NotifyDeps, Outbox, Statements
from giving.notify.rotation import outbox_resealers
from giving.ops.installation import check_installation
from giving.ops.trial import PracticeRegistry, PracticeSender, refuse_real_processor
from giving.providers.accounts import ProviderAccounts
from giving.providers.factory import DefaultProviderFactory, FakeProviderRegistry
from giving.providers.rotation import provider_resealers
from giving.reconcile import Reconciler
from giving.reconcile.resealer import AckNoteResealer
from giving.scheduler import Scheduler
from giving.scheduler.charging import SchedulerDeps
from giving.tenancy import ChurchAdmin, Tenancy
from giving.vault import blind_index, first_church_keys, open_sealed, payer_key_for, seal
from giving.vault.keycheck import check_master_keys
from giving.webhooks import WebhookService

if TYPE_CHECKING:
    from giving.contracts.email import EmailSender
    from giving.contracts.vault import KeyVault
    from giving.core.clock import Clock
    from giving.db.pool import Pool
    from giving.ops.settings import Settings

STRIPE_LOGGER = "stripe"


@dataclass(frozen=True)
class TenancySlugs:
    """``contracts.email.SlugLookup``: a church's slug from its id, read in a ``service_tx``
    through ``TenancyApi.tenant_by_id`` (contract-gaps 6). ``LookupError`` for no church."""

    pool: Pool
    tenancy: Tenancy

    def slug_for(self, tenant_id: TenantId) -> str:
        with service_tx(self.pool) as conn:
            record = self.tenancy.tenant_by_id(conn, tenant_id)
        if record is None:
            raise NotFound("no such church")
        return record.slug


@dataclass(frozen=True)
class Services:
    """Every package's one real instance, wired (the wiring map), plus the key rotation lists."""

    pool: Pool
    clock: Clock
    vault: KeyVault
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
    resealers: tuple[Resealer, ...]
    reindexers: tuple[Reindexer, ...]
    practice: PracticeRegistry | None = None  # practice mode only (ops.trial)


def quiet_processor_library() -> None:
    """Decision 30: the processor library logs at WARNING or above (its debug lines carry
    request bodies)."""
    logging.getLogger(STRIPE_LOGGER).setLevel(logging.WARNING)


def rotation_lists(auth: AuthService) -> tuple[tuple[Resealer, ...], tuple[Reindexer, ...]]:
    """Every package's resealer and reindexer (the wiring map's key rotation lists), in the
    order ``rotate-key`` and ``rotate-index-key`` run them."""
    resealers: tuple[Resealer, ...] = (
        *GIVER_RESEALERS,
        *auth.resealers(),
        *provider_resealers(seal=seal, open_sealed=open_sealed),
        *outbox_resealers(seal=seal, open_sealed=open_sealed),
        AckNoteResealer(seal=seal, open_sealed=open_sealed),
    )
    return resealers, (*GIVER_REINDEXERS, *auth.reindexers())


def build_services(
    *,
    pool: Pool,
    clock: Clock,
    vault: KeyVault,
    public_base_url: str,
    mail_stream: TextIO,
    fakes: FakeProviderRegistry | None = None,
    practice: bool = False,
) -> Services:
    """Wire every package exactly as the wiring map does. ``fakes`` is for tests (the
    processor is ``FakeProvider``). The program passes none, so only real accounts work,
    except in practice mode (``practice``, ``ops.trial``): then the pretend processor is the
    only one, no real processor can be opened, and every email says it is practice."""
    quiet_processor_library()
    audit = AuditWriter(seal=seal, mac=seal_entry)
    tenancy = Tenancy(first_keys=first_church_keys(vault), vault=vault)
    givers = Givers()
    ledger = Ledger(
        seal=seal, open_sealed=open_sealed, payer_key=partial(payer_key_for, vault=vault)
    )
    registry = PracticeRegistry(clock, base_url=public_base_url) if practice else None
    if registry is not None:
        factory = DefaultProviderFactory(
            vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=registry,
            stripe_api_for=refuse_real_processor,
        )  # fmt: skip
    else:
        factory = DefaultProviderFactory(
            vault=vault, open_sealed=open_sealed, audit=audit, clock=clock, fakes=fakes
        )
    links = BaseUrlLinks(public_base_url, slugs=TenancySlugs(pool, tenancy))
    notify_deps = NotifyDeps(
        givers=givers,
        ledger=ledger,
        tenancy=tenancy,
        decide=decide,
        seal=seal,
        open_sealed=open_sealed,
        links=links,
    )
    outbox = Outbox(notify_deps)
    # A policy that fails its MAC is recorded and alerted (fix-integrity-2 item 2).
    tenancy.on_hostile(
        lambda conn, tid, bound: outbox.report_hostile(
            conn, tid, bound, vault=vault, at=clock.now()
        )
    )
    sender: EmailSender = ConsoleSender(mail_stream)
    if registry is not None:
        sender = PracticeSender(sender)
    delivery = Delivery(notify_deps, sender, clock=clock, vault=vault)
    statements = Statements(notify_deps, outbox)
    roles = Roles(audit=audit, vault=vault, enqueue_email=outbox)
    accounts = ProviderAccounts(
        vault=vault, seal=seal, factory=factory, tenancy=tenancy, enqueue_email=outbox
    )
    church_admin = ChurchAdmin(
        tenancy=tenancy,
        decide=decide,
        audit=audit,
        vault=vault,
        accounts=accounts,
        enqueue_email=outbox,
    )
    limiter = DbRateLimiter(blind_index=blind_index)
    auth = AuthService(
        givers=givers,
        enqueue_email=outbox,
        seal=seal,
        open_sealed=open_sealed,
        blind_index=blind_index,
        rate_limiter=limiter,
        audit=audit,
        vault=vault,
    )
    reconciler = Reconciler(
        pool=pool,
        clock=clock,
        providers=factory,
        enqueue_email=outbox,
        vault=vault,
        audit=audit,
        tenancy=tenancy,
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
        tenancy=tenancy,
        givers=givers,
        ledger=ledger,
        scheduler=scheduler,
        reconcile=reconciler,
        providers=factory,
        enqueue_email=outbox,
        vault=vault,
        return_urls=HttpsReturnUrls(public_base_url),
        reads=PgCheckoutReads(),
        pool=pool,
    )
    webhooks = WebhookService(
        pool=pool,
        providers=factory,
        clock=clock,
        vault=vault,
        ledger=ledger,
        checkout=checkout,
        givers=givers,
        reconcile=reconciler,
        tenancy=tenancy,
        enqueue_email=outbox,
        scheduler=scheduler,
    )
    resealers, reindexers = rotation_lists(auth)
    return Services(
        pool=pool,
        clock=clock,
        vault=vault,
        audit=audit,
        tenancy=tenancy,
        givers=givers,
        ledger=ledger,
        factory=factory,
        outbox=outbox,
        delivery=delivery,
        statements=statements,
        roles=roles,
        accounts=accounts,
        church_admin=church_admin,
        limiter=limiter,
        auth=auth,
        reconciler=reconciler,
        scheduler=scheduler,
        checkout=checkout,
        webhooks=webhooks,
        guard=Guard(pool=pool, audit=audit, vault=vault, givers=givers),
        totals=Totals(pool=pool, ledger=ledger, audit=audit, vault=vault),
        deposits=Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault),
        resealers=resealers,
        reindexers=reindexers,
        practice=registry,
    )


def open_services(
    settings: Settings,
    *,
    clock: Clock,
    mail_stream: TextIO,
    web_workers: int = 0,
    job_workers: int = 1,
) -> Services:
    """The program's services from its settings: a pool for ``web_workers`` requests and
    ``job_workers`` jobs at once (two connections each, never more than the configured
    maximum's floor), the vault, and ``build_services``. The caller closes ``pool``."""
    config = settings.config
    size = max(config.pool_max_size, pool_size_for(web_workers, job_workers))
    pool = make_pool(config.database_url, min_size=min(config.pool_min_size, size), max_size=size)
    vault = settings.vault()
    try:
        services = build_services(
            pool=pool,
            clock=clock,
            vault=vault,
            public_base_url=settings.public_base_url,
            mail_stream=mail_stream,
            practice=settings.trial,
        )
        check_installation(pool, trial=settings.trial, at=clock.now())
        with service_tx(pool) as conn:  # every church, whatever its status (CONFIRM N13)
            churches = [TenantId(r[0]) for r in conn.execute("select id from tenants")]
        check_master_keys(pool, vault, churches, at=clock.now())
    except BaseException:
        pool.close()
        raise
    return services
