# SPDX-License-Identifier: AGPL-3.0-or-later
"""Practice mode (``GIVING_ENVIRONMENT=trial``, ``ops.trial``; fix B item 3, R4 finding 3):
the real program, pages, database and jobs on the built-in pretend processor, with the
practice line on every page and email, and never mixed with real keys or real data."""

from __future__ import annotations

import io
import logging
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from giving.contracts.states import ProcessorName
from giving.core.clock import FakeClock
from giving.core.config import Environment
from giving.core.errors import ConfigError
from giving.db import service_tx, tenant_tx
from giving.db.migrate import migrate
from giving.db.pool import Pool, make_pool
from giving.ops import trial
from giving.ops.cli import EXIT_USAGE, main
from giving.ops.compose import Services, build_services, open_services
from giving.ops.installation import WrongInstallation, check_installation
from giving.ops.jobs import JobRunner
from giving.ops.settings import load_settings
from giving.ops.trial import (
    PRACTICE_KEY,
    PRACTICE_LINE,
    PRACTICE_SECRET,
    PracticeJobs,
    PracticeProvider,
    PracticeRegistry,
    pretend_processor_step,
)
from giving.vault import LocalKeyVault
from giving.web.app import create_app
from tests.conftest import EPOCH, TestDatabase
from tests.fixtures.real_stack import BASE_URL, ready_church
from tests.ops.conftest import as_url
from tests.web.support import Site, browser, csrf_of, settings_for

pytestmark = pytest.mark.db

_PAY = re.compile(r"/practice/pay/[0-9a-f-]+/[0-9a-f-]+/(cs_[A-Za-z0-9_]+)$")


@dataclass
class Practice:
    db: TestDatabase
    pool: Pool
    services: Services
    sent: io.StringIO
    spec: str

    @property
    def registry(self) -> PracticeRegistry:
        assert self.services.practice is not None
        return self.services.practice

    def env(self, environment: str = "trial") -> dict[str, str]:
        return {
            "GIVING_ENVIRONMENT": environment,
            "GIVING_DATABASE_URL": as_url(self.db.app_url),
            "GIVING_MASTER_KEYS": self.spec,
            "GIVING_PUBLIC_BASE_URL": BASE_URL,
        }


@pytest.fixture
def practice(empty_database: TestDatabase) -> Iterator[Practice]:
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    pool = make_pool(empty_database.app_url, min_size=1, max_size=8)
    spec = LocalKeyVault.generate_spec()
    sent = io.StringIO()
    services = build_services(
        pool=pool, clock=FakeClock(EPOCH), vault=LocalKeyVault.from_spec(spec),
        public_base_url=BASE_URL, mail_stream=sent, practice=True,
    )  # fmt: skip
    try:
        yield Practice(empty_database, pool, services, sent, spec)
    finally:
        pool.close()


def _site(p: Practice) -> Site:
    church = ready_church(p.services)  # type: ignore[arg-type]
    with tenant_tx(p.pool, church.tenant_id) as conn:
        fund = p.services.ledger.create_fund(
            conn, name="General Fund", description=None, at=p.services.clock.now()
        )
    app = create_app(p.services, settings_for(GIVING_ENVIRONMENT="trial"))
    stack = SimpleNamespace(**vars(p.services), sent=p.sent)  # what Site reads of a stack
    return Site(stack=stack, church=church, fund_id=fund, app=app, client=browser(app))  # type: ignore[arg-type]


def test_a_practice_gift_goes_through_the_real_program_on_the_pretend_page(
    practice: Practice,
) -> None:
    """The walk-through of ``docs/self-host/trial.md`` in one test: give, pay on the pretend
    page, come back thanked, the gift recorded from the processor's signed events, the
    receipt marked practice, a pretend payout pulled and matched."""
    site = _site(practice)
    answer = site.give(1)
    assert answer.status_code == 303
    location = answer.headers["location"]
    assert location.startswith(f"{BASE_URL}/practice/pay/{site.church.tenant_id}/")
    found = _PAY.search(location)
    assert found is not None
    pay_page = site.client.get(location.removeprefix(BASE_URL))
    assert pay_page.status_code == 200
    assert PRACTICE_LINE in pay_page.text
    assert "Pay with a pretend card" in pay_page.text
    assert "Leave without paying" in pay_page.text
    paid = site.client.post(
        location.removeprefix(BASE_URL), data={"csrf": csrf_of(pay_page), "choice": "card"}
    )
    assert paid.status_code == 303
    back = paid.headers["location"]
    assert f"session_id={found.group(1)}" in back
    thanks = site.client.get(back.removeprefix(BASE_URL))
    assert "Thank you" in thanks.text
    assert PRACTICE_LINE in thanks.text
    assert site.rows("select status from gifts") == [("succeeded",)]
    assert site.rows("select count(*) from provider_events")[0][0] >= 1  # by the webhook path

    JobRunner(practice.services).run("outbox")
    mail = practice.sent.getvalue()
    assert "Subject: [PRACTICE] " in mail
    assert f"\n\n{PRACTICE_LINE}\n\n" in mail

    pretend_processor_step(practice.services, practice.registry)  # a payout of the balance
    practice.services.clock.advance(timedelta(days=3))  # type: ignore[attr-defined]
    pretend_processor_step(practice.services, practice.registry)  # it arrives; no second one
    report = JobRunner(practice.services).run("payouts")
    assert report.ok
    assert site.rows("select count(*) from payouts") == [(1,)]


def test_the_pretend_page_offers_only_what_was_asked_and_can_be_left(practice: Practice) -> None:
    site = _site(practice)
    location = site.give(1, method="bank").headers["location"].removeprefix(BASE_URL)
    pay_page = site.client.get(location)
    assert "Pay with a pretend bank account" in pay_page.text
    assert "Pay with a pretend card" not in pay_page.text
    csrf = csrf_of(pay_page)
    assert site.client.post(location, data={"csrf": csrf, "choice": "card"}).status_code == 400
    assert site.client.post(location, data={"csrf": csrf, "choice": "x"}).status_code == 400
    left = site.client.post(location, data={"csrf": csrf, "choice": "leave"})
    assert left.status_code == 303
    assert "/give/cancelled/" in left.headers["location"]
    paid = site.client.post(location, data={"csrf": csrf, "choice": "bank"})
    assert paid.status_code == 303
    again = site.client.post(location, data={"csrf": csrf, "choice": "bank"})
    assert again.status_code == 409  # a page is paid once


def test_pretend_pages_that_do_not_exist_are_not_found(practice: Practice) -> None:
    site = _site(practice)
    tid, aid = site.church.tenant_id, site.church.account_id
    for path in (
        f"/practice/pay/{tid}/{aid}/cs_none",
        f"/practice/pay/{tid}/00000000-0000-4000-8000-000000000000/cs_none",
        f"/practice/pay/not-an-id/{aid}/cs_none",
    ):
        assert site.client.get(path).status_code == 404
    csrf = csrf_of(site.client.get(f"{site.base}/give"))
    posted = site.client.post(
        f"/practice/pay/{tid}/{aid}/cs_none", data={"csrf": csrf, "choice": "card"}
    )
    assert posted.status_code == 404


def test_outside_practice_mode_there_is_no_pretend_page(practice: Practice) -> None:
    site = _site(practice)
    plain = build_services(
        pool=practice.pool, clock=practice.services.clock, vault=practice.services.vault,
        public_base_url=BASE_URL, mail_stream=io.StringIO(),
    )  # fmt: skip
    assert plain.practice is None
    app = create_app(plain, settings_for())
    client = browser(app)
    path = f"/practice/pay/{site.church.tenant_id}/{site.church.account_id}/cs_any"
    assert client.get(path).status_code == 404
    assert PRACTICE_LINE not in client.get(f"{site.base}/give").text


def test_practice_mode_connects_only_the_pretend_processor(practice: Practice) -> None:
    """The settings screen offers the pretend processor with its key and secret filled in,
    refuses a real processor, and the factory cannot open one."""
    site = _site(practice)
    site.sign_in_officer()
    site.step_up()
    settings = site.client.get(f"{site.base}/church/settings").text
    assert PRACTICE_KEY in settings
    assert 'value="fake"' in settings
    assert PRACTICE_LINE in settings
    refused = site.post(
        f"{site.base}/church/processor",
        {"processor": "stripe", "mode": "test", "key": "rk_test_FAKE931"},
    )
    assert refused.status_code == 400
    assert "only the pretend processor works" in refused.text
    added = site.post(
        f"{site.base}/church/processor", {"processor": "fake", "mode": "test", "key": PRACTICE_KEY}
    )
    assert added.status_code == 200
    assert PRACTICE_SECRET in site.client.get(f"{site.base}/church/settings").text
    with pytest.raises(ConfigError, match="practice mode uses only the pretend processor"):
        trial.refuse_real_processor("rk_test_FAKE932")


def test_outside_practice_mode_the_pretend_processor_is_refused(practice: Practice) -> None:
    """R2 F11 (S19): a ``fake`` account cannot be chosen on a real program's screen."""
    production = load_settings(practice.env("production"))
    development = load_settings(practice.env("development"))
    assert production.processors_allowed == {ProcessorName.STRIPE}
    assert development.processors_allowed == {ProcessorName.STRIPE}
    assert load_settings(practice.env("trial")).processors_allowed == {ProcessorName.FAKE}
    assert load_settings(practice.env("test")).processors_allowed == {
        ProcessorName.FAKE, ProcessorName.STRIPE,
    }  # fmt: skip
    assert production.config.environment is Environment.PRODUCTION
    assert not production.trial


def test_a_database_is_practice_or_real_for_good(practice: Practice) -> None:
    """A practice database is never opened by a real program, nor the reverse. Removal proof
    (fix-B.md): without ``check_installation`` in ``open_services`` the production program
    opens the practice database."""
    at = practice.services.clock.now()
    assert check_installation(practice.pool, trial=True, at=at) == "trial"
    assert check_installation(practice.pool, trial=True, at=at) == "trial"
    with pytest.raises(WrongInstallation, match="practice \\(trial\\) database"):
        check_installation(practice.pool, trial=False, at=at)
    out = io.StringIO()
    assert main(["status"], env=practice.env("production"), out=out) == EXIT_USAGE
    assert "this database is a practice (trial) database" in out.getvalue()


def test_a_real_database_cannot_be_opened_in_practice_mode(
    empty_database: TestDatabase,
) -> None:
    migrate(empty_database.owner_url, FakeClock(EPOCH))
    env = {
        "GIVING_ENVIRONMENT": "production",
        "GIVING_DATABASE_URL": as_url(empty_database.app_url),
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
        "GIVING_PUBLIC_BASE_URL": BASE_URL,
    }
    real = open_services(load_settings(env), clock=FakeClock(EPOCH), mail_stream=io.StringIO())
    assert real.practice is None
    real.pool.close()
    with pytest.raises(WrongInstallation, match="this database is a real one"):
        open_services(
            load_settings({**env, "GIVING_ENVIRONMENT": "trial"}),
            clock=FakeClock(EPOCH),
            mail_stream=io.StringIO(),
        )


def test_the_practice_web_process_writes_its_mail_to_the_mail_file(
    practice: Practice, tmp_path: Path
) -> None:
    """In practice mode the job runner runs in the web process, so its emails go to the
    mail file (created owner-only), not nowhere."""
    from giving.web.app import create_app_from_env

    mail = tmp_path / "practice-mail.txt"
    app = create_app_from_env({**practice.env(), "GIVING_MAIL_FILE": str(mail)})
    services = app.state.web.services
    try:
        assert services.practice is not None
        assert stat.S_IMODE(mail.stat().st_mode) == 0o600
    finally:
        services.pool.close()
        app.state.mail.close()


def test_practice_mode_runs_its_jobs_in_serve_not_from_the_command_line(
    practice: Practice,
) -> None:
    for command in (["run-due"], ["run-job", "outbox"], ["run-scheduler"], ["checks"]):
        out = io.StringIO()
        assert main(command, env=practice.env(), out=out) == EXIT_USAGE
        assert "in practice mode the jobs run inside the serve process" in out.getvalue()


def test_the_practice_jobs_run_the_runner_and_the_pretend_processor_and_survive_a_failure(
    practice: Practice, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _site(practice)
    jobs = PracticeJobs(practice.services, practice.registry, interval=0.01)
    jobs.run_once()
    assert _job_states(practice) > 0  # the real runner ran every due job

    def broken(*args: object) -> None:
        raise RuntimeError("test")

    monkeypatch.setattr(trial, "pretend_processor_step", broken)
    with caplog.at_level(logging.WARNING, logger="giving.ops.trial"):
        jobs.run_once()
    assert "practice mode: the pretend processor step failed (runtime_error)" in caplog.text
    jobs.start()
    jobs.stop()


def _job_states(p: Practice) -> int:
    with service_tx(p.pool) as conn:
        row = conn.execute("select count(*) from job_state").fetchone()
    return int(row[0]) if row else 0


def test_the_web_process_runs_the_practice_jobs_while_it_serves(practice: Practice) -> None:
    site = _site(practice)
    assert isinstance(practice.registry.all()[0], PracticeProvider)
    assert _job_states(practice) == 0
    with browser(site.app) as client:  # the app's start-up and shut-down run
        assert client.get("/health").status_code == 200
    assert _job_states(practice) > 0  # the first round ran before the process stopped


def test_the_pretend_processor_pays_out_once_a_day_and_takes_a_late_secret(
    practice: Practice,
) -> None:
    site = _site(practice)
    provider = practice.registry.all()[0]
    pretend_processor_step(practice.services, practice.registry)
    first = provider.last_payout_at
    assert first is not None
    practice.services.clock.advance(timedelta(hours=1))  # type: ignore[attr-defined]
    pretend_processor_step(practice.services, practice.registry)
    assert provider.last_payout_at == first  # not due again within the day
    unsigned = practice.registry.provider(
        site.church.tenant_id, site.church.account_id, webhook_secret=None, account_ref=None
    )
    assert unsigned is provider
    from giving.core.ids import ProviderAccountId, new_uuid

    other = ProviderAccountId(new_uuid())
    made = practice.registry.provider(
        site.church.tenant_id, other, webhook_secret=None, account_ref=None
    )
    assert (
        practice.registry.provider(
            site.church.tenant_id, other, webhook_secret="whsec_PRACTICE2", account_ref=None
        )
        is made
    )
    assert made._webhook_secret == "whsec_PRACTICE2"


def test_the_pretend_account_follows_the_first_account_and_second_officer_rules(
    practice: Practice,
) -> None:
    """Join of fixes A and B: practice mode offers no way round fix A's rules. The church's
    first pretend account was used at once as its first account; a second pretend account is
    only proposed (another pretend account is another account), the first keeps receiving,
    the proposer cannot approve it, and nothing makes it active before a second officer and
    the wait (or 7 days)."""
    site = _site(practice)
    assert site.rows("select mode, status from church_changes") == [("first", "applied")]
    site.sign_in_officer()
    site.step_up()
    old = str(site.church.account_id)
    added = site.post(
        f"{site.base}/church/processor", {"processor": "fake", "mode": "test", "key": PRACTICE_KEY}
    )
    assert added.status_code == 200
    ((new,),) = site.rows("select id::text from provider_accounts where status = 'pending'")
    assert site.post(
        f"{site.base}/church/processor/{new}/secret", {"secret": PRACTICE_SECRET}
    ).status_code == 303
    used = site.post(f"{site.base}/church/processor/{new}/activate")
    assert used.status_code == 200
    assert site.rows("select mode, status from church_changes order by proposed_at") == [
        ("first", "applied"), ("wait", "pending"),
    ]  # fmt: skip
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [
        (old,)
    ]
    ((change,),) = site.rows("select id::text from church_changes where status = 'pending'")
    own = site.post(f"{site.base}/church/changes/{change}/approve")
    assert own.status_code == 400  # the proposer is never the second person
    assert site.rows("select status from church_changes where id = %s", change) == [
        ("pending",)
    ]
    # With no other officer it waits 7 days, practice or not: after 3 days, still waiting,
    # however the practice jobs run.
    site.later(timedelta(days=3))
    pretend_processor_step(practice.services, practice.registry)
    JobRunner(practice.services).run_due()
    assert site.rows("select id::text from provider_accounts where status = 'active'") == [
        (old,)
    ]
