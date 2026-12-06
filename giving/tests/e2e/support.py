# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end helpers (I2): the web app and the **real job runner** on the real stack, the
processor ``FakeProvider``, the clock injected.

``World`` is ``tests.web.support.Site`` (one church, one fund, one browser) plus:

* ``jobs(name)``: the operations job runner (``ops.jobs.JobRunner``) running one job for this
  church only (``only=``), exactly as ``python -m giving run-job`` would;
* ``deliver(order)``: the processor's undelivered events, signed, posted to the church's
  webhook address over HTTP, in the order asked;
* ``facts()``: the money facts after a journey (``MoneyFacts``), read from our database and
  from the processor's own records, and ``assert_money_agrees()``, which checks them:
  every payment that took money is exactly one gift or one recorded unmatched payment, each
  gift's total equals what the processor took, nothing is counted twice.

Nothing here reaches past the program's own doors except to read: the tests drive the web
pages, the webhook address and the job runner, and only read the database and the fake.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from httpx import Response

from giving.contracts.fake_provider import ChargeScript, EventOrder, SignedEvent
from giving.contracts.provider import MethodKind, PaymentStatus
from giving.core.clock import local_date
from giving.ops.jobs import JobReport, JobRunner
from giving.providers.fake import FakeProvider
from tests.fixtures.real_stack import RealStack
from tests.web.support import Site, browser, csrf_of, make_site, services_of

PROCESSOR_ADDRESS = ("192.0.2.80", 443)
"""Where the processor's webhook posts come from (a documentation address)."""

_CHECKOUT = re.compile(r"(cs_[A-Za-z0-9_]+)")
MONEY_TAKEN = frozenset({PaymentStatus.SUCCEEDED, PaymentStatus.PROCESSING})


@dataclass
class World:
    """One church on the web app and the job runner (module docstring)."""

    site: Site
    runner: JobRunner
    processor: Any  # the processor's own client (no cookies)
    delivered: list[int] = field(default_factory=list)

    # --- shortcuts ---------------------------------------------------------------------

    @property
    def stack(self) -> RealStack:
        return self.site.stack

    @property
    def base(self) -> str:
        return self.site.base

    @property
    def tenant_id(self) -> Any:
        return self.site.church.tenant_id

    def fake(self) -> FakeProvider:
        found = self.site.fake()
        assert isinstance(found, FakeProvider)
        return found

    def now(self) -> datetime:
        now: datetime = self.stack.clock.now()
        return now

    def today(self) -> date:
        return local_date(self.now(), "America/New_York")

    def later(self, delta: timedelta) -> None:
        self.site.later(delta)

    def rows(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        return self.site.rows(sql, *args)

    # --- the giver on our pages and the processor's ---------------------------------------

    def start(self, n: int = 1, **changes: str) -> str:
        """Giver ``n`` fills in the give page, reviews and is sent to the processor; the
        checkout page's reference is returned."""
        answer = self.site.give(n, **changes)
        assert answer.status_code == 303, answer.text
        found = _CHECKOUT.search(answer.headers["location"])
        assert found is not None, answer.headers["location"]
        return found.group(1)

    def pay(
        self,
        checkout_ref: str,
        kind: MethodKind = MethodKind.CARD,
        script: ChargeScript | None = None,
    ) -> Any:
        return self.fake().complete_checkout(checkout_ref, method_kind=kind, script=script)

    def gift_of(self, checkout_ref: str) -> str:
        found = self.rows("select id::text from gifts where checkout_ref = %s", checkout_ref)
        if found:
            return str(found[0][0])
        ((gift_id,),) = self.rows(
            "select g.id::text from gifts g join gift_attempts a on a.gift_id = g.id"
            " where a.checkout_ref = %s",
            checkout_ref,
        )
        return str(gift_id)

    def schedule_of(self, checkout_ref: str) -> str:
        found = self.rows(
            "select schedule_id::text from gifts where checkout_ref = %s", checkout_ref
        )
        if found and found[0][0] is not None:
            return str(found[0][0])
        ((schedule_id,),) = self.rows(
            "select id::text from schedules where setup_checkout_ref = %s", checkout_ref
        )
        return str(schedule_id)

    def confirm_from_receipt(
        self, gift_id: str | None = None, schedule_id: str | None = None
    ) -> None:
        """R3 F6: the owner of the address opens the receipt (or confirmation) email the outbox
        sent for this gift (or repeating gift), follows "confirm it" and presses the button,
        in a browser of their own: it is theirs from then on."""
        ((claim,),) = (
            self.rows("select id::text from gift_claims where schedule_id = %s", schedule_id)
            if schedule_id is not None
            else self.rows(
                "select c.id::text from gift_claims c join gifts g on c.gift_id = g.id"
                " or (g.schedule_id is not null and c.schedule_id = g.schedule_id)"
                " where g.id = %s",
                gift_id,
            )
        )
        self.jobs("outbox")
        links = re.findall(rf"https://\S+(/c/\S+/claim/{claim}/confirm/[0-9a-f]{{64}})",
                           self.stack.sent.getvalue())  # fmt: skip
        assert links, "the receipt carries no confirm link"
        reader = browser(self.site.app, ("203.0.113.252", 1))
        answer = reader.post(links[-1], data={"csrf": csrf_of(reader.get(links[-1]))})
        assert answer.status_code == 200, answer.text

    def schedule_reference(self, checkout_ref: str) -> str:
        """What the return page is named by: the gift paid on the page, or, for a set-up
        page (a repeating gift starting later), the schedule."""
        found = self.rows("select id::text from gifts where checkout_ref = %s", checkout_ref)
        return str(found[0][0]) if found else self.schedule_of(checkout_ref)

    def come_back(self, reference: str, checkout_ref: str | None = None) -> Response:
        """The processor sends the giver back to our return page."""
        query = f"?session_id={checkout_ref}" if checkout_ref else ""
        answer: Response = self.site.client.get(f"{self.base}/give/return/{reference}{query}")
        return answer

    # --- the processor's side -------------------------------------------------------------

    def events(
        self, order: EventOrder = EventOrder.AS_HAPPENED, seed: int = 0
    ) -> list[SignedEvent]:
        return self.fake().take_events(order, seed=seed)

    def post_event(self, event: SignedEvent, path: str | None = None) -> int:
        target = path or f"/hooks/{self.tenant_id}/{self.site.church.account_id}"
        answer = self.processor.post(target, content=event.body, headers=event.headers)
        self.delivered.append(answer.status_code)
        return int(answer.status_code)

    def deliver(self, order: EventOrder = EventOrder.AS_HAPPENED, seed: int = 0) -> list[int]:
        """Post every event not yet taken, in ``order``; their answers."""
        return [self.post_event(e) for e in self.events(order, seed)]

    def advance(self, delta: timedelta = timedelta(0)) -> None:
        """Time passes: the clock moves and the processor does what is due."""
        if delta:
            self.later(delta)
        self.fake().advance()

    # --- the job runner -----------------------------------------------------------------

    def jobs(self, *names: str, ok: bool = True) -> list[JobReport]:
        reports = []
        for name in names:
            report = self.runner.run(name, only=self.tenant_id)
            assert not report.locked, name
            if ok:
                assert report.ok, (name, report)
            reports.append(report)
        return reports

    def hourly(self) -> None:
        """What the runner does every hour for this church (catch-up, sweeps, the run)."""
        self.jobs("events_catch_up", "abandoned_pages", "resolver", "daily_run")

    def daily(self) -> None:
        """Every job of a day for this church, in the runner's table order."""
        for job in self.runner.jobs:
            self.jobs(job.name, ok=job.name not in {"self_check"})

    # --- the money facts --------------------------------------------------------------------

    def facts(self) -> MoneyFacts:
        # A gift's payment: on the gift once it succeeded, on its attempt while processing.
        gifts = self.rows(
            "select g.id::text, g.status, g.total_cents,"
            " coalesce(g.payment_ref, (select a.payment_ref from gift_attempts a"
            "   where a.gift_id = g.id and a.payment_ref is not null"
            "   and a.status in ('processing', 'succeeded') order by a.attempt_no desc limit 1)),"
            " g.schedule_id::text, g.due_date"
            " from gifts g order by g.created_at, g.id"
        )
        unmatched = self.rows("select payment_ref, amount_cents from unmatched_payments")
        payments = list(self.fake()._payments.values())  # the processor's own book
        return MoneyFacts(gifts=gifts, unmatched=unmatched, payments=payments)

    def assert_money_agrees(self) -> MoneyFacts:
        facts = self.facts()
        facts.check()
        return facts


@dataclass
class MoneyFacts:
    gifts: list[tuple[Any, ...]]
    unmatched: list[tuple[Any, ...]]
    payments: list[Any]

    def by_status(self, status: str) -> list[tuple[Any, ...]]:
        return [g for g in self.gifts if g[1] == status]

    def taken(self) -> list[Any]:
        """The processor's payments that took (or are taking) money."""
        return [p for p in self.payments if p.status in MONEY_TAKEN]

    def check(self) -> None:
        gift_refs = {g[3]: g for g in self.gifts if g[3] is not None}
        unmatched_refs = {u[0]: u for u in self.unmatched}
        # 1. Every payment that took money is exactly one gift or one unmatched payment.
        for p in self.taken():
            in_gifts, in_unmatched = p.ref in gift_refs, p.ref in unmatched_refs
            assert in_gifts != in_unmatched or not (in_gifts or in_unmatched), p.ref
            assert in_gifts or in_unmatched, f"money taken but not in our books: {p.ref}"
            if in_gifts:
                gift = gift_refs[p.ref]
                assert gift[2] == p.amount, ("the processor took another amount", gift, p.amount)
                expected = "succeeded" if p.status is PaymentStatus.SUCCEEDED else "processing"
                assert gift[1] in {expected, "succeeded"}, (gift, p.status)
            else:
                assert unmatched_refs[p.ref][1] == p.amount
        # 2. Every gift we say took money is a payment that did, for exactly its total.
        by_ref = {p.ref: p for p in self.payments}
        for gift in self.gifts:
            if gift[1] in {"succeeded", "processing"}:
                assert gift[3] in by_ref, ("a gift with no payment at the processor", gift)
                payment = by_ref[gift[3]]
                assert payment.amount == gift[2]
                assert payment.status in MONEY_TAKEN or payment.returned, (gift, payment.status)
            assert isinstance(gift[2], int)
            assert gift[2] > 0
        # 3. Never two gifts for one schedule and date (the database refuses it too).
        keys = [(g[4], g[5]) for g in self.gifts if g[4] is not None]
        assert len(keys) == len(set(keys)), keys
        # 4. The ledger's money equals the processor's.
        ours = sum(g[2] for g in self.gifts if g[1] in {"succeeded", "processing"})
        ours += sum(u[1] for u in self.unmatched)
        theirs = sum(p.amount for p in self.taken())
        assert ours == theirs, (ours, theirs)
        # 5. Never two payments that took money for one attempt.
        attempts = [
            p.attempt_reference
            for p in self.taken()
            if p.attempt_reference and p.ref not in unmatched_refs
        ]
        assert len(attempts) == len(set(attempts)), attempts


_addresses = itertools.count(1)


def own_address() -> tuple[str, int]:
    """A client address of its own for each world (198.18.0.0/15, the benchmarking range),
    so the per-address limits of one test never meet another's in the shared database."""
    n = next(_addresses)
    return (f"198.18.{n // 250}.{n % 250 + 1}", 50000)


def make_world(stack: RealStack) -> World:
    site = make_site(stack)
    site.client = browser(site.app, own_address())
    return World(
        site=site,
        runner=JobRunner(services_of(stack)),
        processor=browser(site.app, PROCESSOR_ADDRESS),
    )
