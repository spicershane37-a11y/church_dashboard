# SPDX-License-Identifier: AGPL-3.0-or-later
"""Practice mode: the real program on the built-in pretend processor (hardening fix B, item
3; R4 finding 3). ``docs/self-host/trial.md`` walks through it.

With ``GIVING_ENVIRONMENT=trial`` a church or a volunteer can try everything with pretend
money: the same pages, the same database rules, the same jobs, the same emails, but the
processor is ``FakeProvider`` (the in-memory processor the tests use, which behaves like
Stripe wherever the program could notice), wrapped here so that:

* its "hosted payment page" is a simple page of our own (``/practice/pay/...``,
  ``web.routes.practice``): the giver presses "Pay with a pretend card" (or bank account)
  and the pretend processor's signed events go straight to the real webhook handling;
* time-based steps (a bank debit settling, a page expiring) and a pretend payout once a
  day are done by ``PracticeJobs``, a thread the web process runs beside the real job runner
  (``JobRunner.run_due`` every minute). The pretend processor lives in that one process, so in
  practice mode the jobs run inside ``serve`` and the command line refuses the commands that
  would ask a processor (``run-due``, ``run-job``, ``run-scheduler``, ``checks``);
* every page carries ``PRACTICE_LINE`` and every email starts with it (``PracticeSender``).

**Why a fake processor ships in ``src/`` (R2 F11, S19).** It is deliberate now: practice mode
is a product feature, the safest way for a church to rehearse. It is guarded so it can never
meet real money or real data:

* only ``GIVING_ENVIRONMENT=trial`` builds the pretend processor; every other environment
  gets no registry, and a ``fake`` account then refuses to open (``providers.factory``);
* in practice mode no real processor can be opened (``refuse_real_processor``) and the
  settings screen offers only the pretend processor; outside it, the screen refuses ``fake``;
* live keys are refused everywhere anyway (ADR 0041);
* a database records once whether it is a practice database (``ops.installation``): a
  practice database is never opened by a real program, and the reverse.

What practice mode does **not** keep: the pretend processor's memory. Restarting ``serve``
forgets pretend payments that were not yet settled or paid out; the program's own records
stay, and the self-check may then report differences with the pretend processor. Start a
new practice database for a clean run.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from giving.contracts.email import OutgoingEmail
from giving.contracts.provider import CheckoutRedirect, CheckoutRequest
from giving.core.errors import ConfigError, Conflict
from giving.core.ids import ProviderAccountId, TenantId
from giving.ops.jobs import JobRunner, error_code
from giving.providers.factory import FakeProviderRegistry
from giving.providers.fake import FakeProvider

if TYPE_CHECKING:
    from giving.contracts.email import EmailSender
    from giving.core.clock import Clock
    from giving.ops.compose import Services
    from giving.providers.stripe_api import StripeApi

log = logging.getLogger(__name__)

PRACTICE_LINE: Final = "Practice mode. No real money moves."
"""On every page and at the top of every email in practice mode."""

PAY_PATH: Final = "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}"
"""The pretend processor's payment page (``web.routes.practice``)."""

PRACTICE_KEY: Final = "rk_test_PRACTICE0000000001"
"""The pretend processor's key, offered on the settings screen in practice mode. It opens
nothing anywhere: only the pretend processor accepts it, and only in practice mode."""
PRACTICE_SECRET: Final = "whsec_PRACTICE0000000001"  # noqa: S105 - pretend, public on purpose
"""The pretend processor's webhook signing secret, offered the same way."""

PAYOUT_EVERY: Final = timedelta(days=1)


def refuse_real_processor(api_key: str) -> StripeApi:
    """The factory's way to build a real processor client, in practice mode: refused."""
    del api_key
    raise ConfigError("practice mode uses only the pretend processor; no real processor opens")


def _locked[F: Callable[..., Any]](method: F) -> F:
    @functools.wraps(method)
    def locked(self: PracticeProvider, *args: Any, **kwargs: Any) -> Any:
        with self.lock:
            return method(self, *args, **kwargs)

    return locked  # type: ignore[return-value]


class PracticeProvider(FakeProvider):
    """``FakeProvider`` with its payment page on our own site and every public call under
    one lock (web requests, the job runner and ``PracticeJobs`` share it)."""

    def __init__(
        self,
        clock: Clock,
        *,
        base_url: str,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        account_ref: str,
        webhook_secret: str | None,
    ) -> None:
        super().__init__(clock, account_ref=account_ref, webhook_secret=webhook_secret)
        self.lock = threading.RLock()
        self.tenant_id = tenant_id
        self.account_id = account_id
        self._base_url = base_url
        self.last_payout_at: datetime | None = None

    def create_checkout(self, req: CheckoutRequest, *, idempotency_key: str) -> CheckoutRedirect:
        redirect = super().create_checkout(req, idempotency_key=idempotency_key)
        path = PAY_PATH.format(
            tenant_id=self.tenant_id, account_id=self.account_id, checkout_ref=redirect.checkout_ref
        )
        return replace(redirect, url=self._base_url + path)

    def checkout_request(self, checkout_ref: str) -> CheckoutRequest | None:
        """What the program asked for on this page (``None`` for a page it never made)."""
        session = self._checkouts.get(checkout_ref)
        return None if session is None else session.request


for _name, _member in list(vars(FakeProvider).items()):
    if callable(_member) and not _name.startswith("_"):
        setattr(PracticeProvider, _name, _locked(getattr(PracticeProvider, _name)))
PracticeProvider.checkout_request = _locked(PracticeProvider.checkout_request)  # type: ignore[method-assign]


class PracticeRegistry(FakeProviderRegistry):
    """One ``PracticeProvider`` per (church, account), made on first use."""

    def __init__(self, clock: Clock, *, base_url: str) -> None:
        super().__init__(clock)
        self._base_url = base_url
        self._made: dict[tuple[TenantId, ProviderAccountId], PracticeProvider] = {}

    def provider(
        self,
        tenant_id: TenantId,
        account_id: ProviderAccountId,
        *,
        webhook_secret: str | None,
        account_ref: str | None,
    ) -> FakeProvider:
        key = (tenant_id, account_id)
        made = self._made.get(key)
        if made is None:
            made = PracticeProvider(
                self._clock,
                base_url=self._base_url,
                tenant_id=tenant_id,
                account_id=account_id,
                account_ref=account_ref or f"acct_PRACTICE{account_id.hex[:12]}",
                webhook_secret=webhook_secret,
            )
            self._made[key] = made
            self._providers[key] = made
        elif made._webhook_secret is None:  # set after the account was first opened
            made._webhook_secret = webhook_secret
        return made

    def find(self, tenant_id: TenantId, account_id: ProviderAccountId) -> PracticeProvider | None:
        return self._made.get((tenant_id, account_id))

    def all(self) -> list[PracticeProvider]:
        return list(self._made.values())


class PracticeSender:
    """Every email says it is practice, in the subject and on its first line."""

    def __init__(self, inner: EmailSender) -> None:
        self._inner = inner

    def send(self, msg: OutgoingEmail) -> None:
        self._inner.send(
            replace(
                msg,
                subject=f"[PRACTICE] {msg.subject}",
                text_body=f"{PRACTICE_LINE}\n\n{msg.text_body}",
            )
        )


def deliver_events(s: Services, provider: PracticeProvider) -> list[int]:
    """Hand the pretend processor's new signed events to the real webhook handling, as the
    processor's posts would arrive; the answers."""
    answers: list[int] = []
    for event in provider.take_events():
        reply = s.webhooks.receive(provider.tenant_id, provider.account_id, event.body,
                                   {k.lower(): v for k, v in event.headers.items()})  # fmt: skip
        answers.append(reply.status_code)
    return answers


def pretend_processor_step(s: Services, registry: PracticeRegistry) -> None:
    """What a real processor does on its own over time: due steps (a bank debit settling, a
    page expiring), a payout of the balance once a day, and its events delivered."""
    now = s.clock.now()
    for provider in registry.all():
        with provider.lock:
            provider.advance()
            if provider.last_payout_at is None or now - provider.last_payout_at >= PAYOUT_EVERY:
                with suppress(Conflict):  # nothing to pay out yet
                    provider.add_payout()
                provider.last_payout_at = now
        deliver_events(s, provider)


class PracticeJobs:
    """The job runner and the pretend processor, every ``interval`` seconds, in a thread of
    the web process (module docstring). A failure is logged by its code and the loop goes on."""

    def __init__(self, s: Services, registry: PracticeRegistry, *, interval: float = 60.0):
        self._s = s
        self._registry = registry
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="practice-jobs", daemon=True)

    def run_once(self) -> None:
        for name, step in (
            ("pretend processor", lambda: pretend_processor_step(self._s, self._registry)),
            ("jobs", lambda: JobRunner(self._s).run_due()),
        ):
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - logged by code; the next round tries again
                log.warning("practice mode: the %s step failed (%s)", name, error_code(exc))

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self._interval)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 5)
