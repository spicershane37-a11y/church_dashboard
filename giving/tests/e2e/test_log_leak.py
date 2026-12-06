# SPDX-License-Identifier: AGPL-3.0-or-later
"""The log-leak test (I2 item 6; ENGINEERING-STANDARDS S10).

Everything the program writes outside an email is captured for a whole journey: every log
record at every level from every logger, the process's standard output and standard error
(at the file-descriptor level), and the operator's command-line output. The journey is a
one-time gift and a repeating gift by card and by bank, the giver signing in and changing and
stopping a gift, the officer and the steward on every church screen, the steward's look-up,
the record's download, a payout, a year-end statement, a seal-key rotation, every job of the
runner, and the command line's read commands.

None of it may hold: a giver's or church user's name or email address, a sign-in link's
token, a session or anti-forgery cookie, an authenticator secret, a processor key or webhook
secret, a card's or bank account's last four digits or the bank's name, or any amount a
giver gave.
"""

from __future__ import annotations

import io
import logging
import re
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta

import pytest

from giving.contracts.authz import Role
from giving.contracts.provider import MethodKind
from giving.ops import cli
from giving.ops.jobs import JOBS
from giving.vault import LocalKeyVault
from tests.e2e.support import World, make_world
from tests.e2e.test_repeating_and_manage import change
from tests.fixtures.factories import (
    giver_email,
    giver_name,
    restricted_key,
    user_email,
    user_name,
    webhook_secret,
)
from tests.fixtures.real_stack import RealStack
from tests.web.support import services_of

pytestmark = pytest.mark.db

LINK = re.compile(r"/sign-in/(?:giver|user)/([A-Za-z0-9_-]+)")
HARNESS = ("httpx", "httpcore", "asyncio")
AMOUNTS = ("31.37", "3137", "52.19", "5219", "75.25", "7525", "61.17", "6117")


def cookies(world: World, *clients: object) -> set[str]:
    found = set()
    for client in (world.site.client, *clients):
        for cookie in client.cookies.jar:  # type: ignore[attr-defined]
            found.add(cookie.value)
    return found


def cli_run(world: World, *argv: str) -> str:
    out = io.StringIO()

    def connector(settings: object, clock: object, stack: ExitStack) -> object:
        return services_of(world.stack)

    env = {
        "GIVING_ENVIRONMENT": "test",
        "GIVING_DATABASE_URL": "postgresql://giving_app@127.0.0.1/unused",
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),  # read, then unused: connector
        "GIVING_PUBLIC_BASE_URL": "https://giving.example.test",
    }
    code = cli.main(list(argv), env=env, out=out, clock=world.stack.clock, connector=connector)  # type: ignore[arg-type]
    assert code in {cli.EXIT_OK, cli.EXIT_PROBLEMS}, (argv, out.getvalue())
    return out.getvalue()


def test_a_whole_journey_and_every_job_leave_nothing_personal_or_secret_anywhere(
    real_stack: RealStack, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    logging.getLogger().setLevel(logging.DEBUG)
    real_stack.clock.set(datetime(2026, 12, 1, 17, tzinfo=UTC))
    world = make_world(real_stack)
    site = world.site
    clients: list[object] = []
    secrets: set[str] = set()
    command_output: list[str] = []

    # A one-time card gift with the fee covered, and a monthly bank gift.
    ref = world.start(1, amount="31.37", cover_fee="yes")
    world.pay(ref)
    world.come_back(world.gift_of(ref), ref)
    world.deliver()
    monthly = world.start(1, amount="52.19", frequency="monthly", method="bank")
    world.pay(monthly, MethodKind.BANK)
    world.come_back(world.gift_of(monthly), monthly)
    world.deliver()
    schedule_id = world.schedule_of(monthly)
    world.confirm_from_receipt(schedule_id=schedule_id)  # R3 F6: the giver says it is theirs
    world.advance(timedelta(days=5))
    world.deliver()
    # The giver signs in, changes and stops the repeating gift.
    site.sign_in_giver(1)
    change(world, schedule_id, amount="75.25")
    change(world, schedule_id, amount="61.17")
    site.post(f"{site.base}/manage/schedules/{schedule_id}/cancel")
    secrets |= cookies(world)
    # A payout; then the officer, the steward and a bookkeeper on every screen.
    payout = site.payout()
    site.sign_in_officer()
    site.step_up()
    steward = site.person(81, Role.STEWARD)
    steward.fresh_code()
    secrets.add(steward.secret)
    clients.append(steward.client)
    site.sign_in_officer()
    site.step_up()
    for path in ("", "/settings", "/switches", "/totals", "/deposits", f"/deposits/{payout}",
                 "/explain", "/sign-off", "/rate", "/stuck", "/people", "/audit"):  # fmt: skip
        assert site.client.get(f"{site.base}/church{path}").status_code == 200, path
    site.post(f"{site.base}/church/audit/export", {"reason": "board_review"})
    ((giver,),) = world.rows("select id::text from givers limit 1")
    looked = steward.post(f"{site.base}/church/look-up", {"giver": giver, "reason": "giver_asked"})
    assert giver_email(1) in looked.text  # the page shows it (to the steward); logs must not
    steward.post(f"{site.base}/church/deposits/{payout}/lines", {"reason": "fix_failed_gift"})
    secrets |= cookies(world, steward.client)
    # Every job, in January: statements are made; then the command line.
    world.stack.clock.set(datetime(2027, 1, 5, 17, tzinfo=UTC))
    for job in JOBS:
        world.runner.run(job.name, only=world.tenant_id)
    world.jobs("outbox")
    slug = site.church.slug
    for argv in (("verify-audit", slug), ("run-job", "outbox", slug),
                 ("run-scheduler", slug), ("rotate-key", slug), ("jobs",), ("status",),
                 ("health",)):  # fmt: skip
        command_output.append(cli_run(world, *argv))
    world.jobs("outbox")

    assert all(command_output), command_output
    sent = world.stack.sent.getvalue()
    tokens = set(LINK.findall(sent))
    assert len(tokens) >= 3
    captured = capfd.readouterr()
    # The test client's own loggers (httpx, httpcore, asyncio) are the browser's, not the
    # program's. uvicorn's access log is never on (I2-D4 fixed: tests/web/test_serve.py
    # runs a real server both ways).
    program = [r for r in caplog.records if not r.name.startswith(HARNESS)]
    everything = "\n".join(
        [
            *(r.getMessage() for r in program),
            *(str(r.args) for r in program),
            *(r.exc_text or "" for r in program),
            captured.out,
            captured.err,
            *command_output,
        ]
    )
    assert "GET /c/{slug}/church/deposits/{payout} 200" in everything  # the log was captured
    forbidden = {
        giver_name(1), giver_email(1), user_name(81), user_email(81),
        *(user_email(n) for n in range(1, 200) if user_email(n) in sent),
        *(user_name(n) for n in range(1, 200) if user_name(n) in sent),
        *tokens, *secrets,
        "rk_test_", "whsec_", restricted_key(1), webhook_secret(1),
        "FAKE TEST BANK", "Test Giver",
    }  # fmt: skip
    found = [s for s in forbidden if s and s in everything]
    found += [
        a for a in AMOUNTS if re.search(rf"(?<![0-9A-Za-z.]){re.escape(a)}(?![0-9])", everything)
    ]
    found += [
        d for d in ("4242", "6789") if re.search(rf"(?<![0-9A-Za-z]){d}(?![0-9A-Za-z])", everything)
    ]
    where = [everything[max(0, everything.find(s) - 300) : everything.find(s) + 60] for s in found]
    assert found == [], "\n----\n".join(where)
