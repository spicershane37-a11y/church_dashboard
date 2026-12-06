# SPDX-License-Identifier: AGPL-3.0-or-later
"""``docs/self-host/trial.md``'s walk-through, followed from nothing against a real practice
install (CONFIRM N9: the guide never turned giving on, so a volunteer following it was stopped
at step 7).

The commands are read from the guide itself, in the order it gives them, and run with the
command line (``ops.cli``) against a new, empty database, with the settings the guide's step 1
exports (each name must be one the test sets). Then the screens are used as the guide says, in
its order, on the practice web app: the officer signs in with the link from the mail file and
sets up an authenticator, fills in the profile, adds a fund, connects the pretend processor
in three steps, opens the church, **turns giving on**, and a giver gives and pays on the
pretend page; the receipt arrives in the mail file marked practice. Each screen step's words
must be in the guide, in this order."""

from __future__ import annotations

import io
import re
import shlex
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from giving.auth import totp
from giving.ops.cli import main
from giving.ops.compose import open_services
from giving.ops.jobs import JobRunner
from giving.ops.settings import load_settings, open_mail_file
from giving.ops.trial import PRACTICE_LINE
from giving.vault import LocalKeyVault
from giving.web.app import create_app
from tests.conftest import TestDatabase
from tests.fixtures.real_clock import TickingClock
from tests.ops.conftest import as_url
from tests.web.support import browser, csrf_of, settings_for

pytestmark = pytest.mark.db

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "self-host" / "trial.md"
_EXPORT = re.compile(r"export ([A-Z_][A-Z0-9_ =]*?)(?:=|\s|$)")
SCREEN_STEPS = (
    "/church/sign-in",
    "authenticator",
    "profile",
    "fund",
    '"Add the key"',
    '"Save the secret"',
    '"Check the key and use this account"',
    "Invite a second officer",
    '"Open the church for giving"',
    "**Off switches**",
    '"Save the switches"',
    "/give",
    '"Pay with a pretend card"',
)


def _walk_through() -> str:
    return GUIDE.read_text(encoding="utf-8").split("## Walk-through", 1)[1]


def _words() -> str:
    """The walk-through with its lines joined (a phrase may wrap)."""
    return " ".join(_walk_through().split())


def _commands() -> list[list[str]]:
    found = []
    for line in _walk_through().splitlines():
        if "python -m giving " in line:
            found.append(shlex.split(line.split("python -m giving ", 1)[1]))
    return found


def _exported() -> set[str]:
    names: set[str] = set()
    for line in _walk_through().splitlines():
        line = line.strip()
        if line.startswith("export "):
            for word in shlex.split(line.removeprefix("export ")):
                names.add(word.split("=", 1)[0])
    return names


def test_the_guide_gives_every_step_in_order() -> None:
    text = _words()
    places = [text.find(step) for step in SCREEN_STEPS]
    assert -1 not in places, [s for s, p in zip(SCREEN_STEPS, places, strict=True) if p < 0]
    assert places == sorted(places), "the guide's steps are not in the order they must be done"
    assert [c[0] for c in _commands()] == [
        "setup-database", "create-church", "invite-officer", "serve"
    ]  # fmt: skip


def test_the_walk_through_works_from_nothing(
    empty_database: TestDatabase, admin_url: str, tmp_path: Path
) -> None:
    mail_file = tmp_path / "practice-mail.txt"
    env = {
        "PYTHONPATH": "src",
        "GIVING_ENVIRONMENT": "trial",
        "GIVING_ADMIN_DATABASE_URL": admin_url,
        "GIVING_OWNER_DATABASE_URL": as_url(empty_database.owner_url),
        "GIVING_DATABASE_URL": as_url(empty_database.app_url),
        "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
        "GIVING_PUBLIC_BASE_URL": "https://localhost:8443",
        "GIVING_MAIL_FILE": str(mail_file),
        "GIVING_OPERATOR_EMAIL": "operator@example.test",
    }
    assert _exported() == set(env), "the guide's settings are not the ones the program needs"
    # Real clocks (fix-integrity item 7; CONFIRM-2 X5): the program's ticks on its own, and
    # this database's db_now() is the server's clock_timestamp(), as the guide installs it.
    clock = TickingClock()
    commands = _commands()
    for argv in commands[:-1]:  # every command but serve, in the guide's order
        out = io.StringIO()
        code = main(argv, env=env, out=out, clock=clock)
        assert code == 0, (argv, out.getvalue())
        if argv[0] == "setup-database":
            del env["GIVING_ADMIN_DATABASE_URL"]  # as the guide says
    slug = commands[1][1]
    officer_email = commands[2][commands[2].index("--email") + 1]

    settings = load_settings(env)
    mail = open_mail_file(settings.mail_file)
    services = open_services(settings, clock=clock, mail_stream=mail)
    try:
        app = create_app(services, settings_for(GIVING_ENVIRONMENT="trial"))
        client = browser(app)
        base = f"/c/{slug}"
        jobs = JobRunner(services)

        def post(path: str, data: dict[str, str] | None = None) -> Any:
            page = client.get(f"{base}/sign-in")
            return client.post(path, data={"csrf": csrf_of(page), **(data or {})})

        def run_mail() -> str:
            jobs.run("sign_in_queue")
            jobs.run("outbox")
            return mail_file.read_text(encoding="utf-8")

        # 5. Sign in as the officer: link from the mail file, then an authenticator.
        post(f"{base}/church/sign-in", {"email": officer_email})
        link = re.findall(r"https://localhost:8443(/c/[a-z0-9-]+/sign-in/user/\S+)", run_mail())
        assert link, "no sign-in link in the mail file"
        page = client.get(link[-1])
        kind, token = link[-1].rsplit("/", 2)[-2:]
        used = client.post(f"{base}/sign-in/{kind}", data={"csrf": csrf_of(page), "token": token})
        assert used.status_code == 303
        enrolled = post(f"{base}/church/enrol")
        uri = enrolled.text.split("<pre>", 1)[1].split("</pre>", 1)[0].replace("&amp;", "&")
        secret = parse_qs(urlparse(uri).query)["secret"][0]
        clock.advance(timedelta(seconds=31))
        code = totp.code_for(secret, totp.step_at(clock.now()))
        assert post(f"{base}/church/code", {"code": code}).status_code == 303

        # 6. Set up the church: profile, fund, the pretend processor, open it, giving on.
        profile = {
            "legal_name": "Practice Church FAKE", "display_name": "Practice Church",
            "address": "1 Test Street\nTestville, TS 00000", "phone": "555-0100",
            "contact_email": "board@example.test", "tax_id": "", "website": "",
        }  # fmt: skip
        assert post(f"{base}/church/settings/profile", profile).status_code == 303
        assert post(f"{base}/church/funds", {"name": "General Fund"}).status_code == 303
        settings_page = client.get(f"{base}/church/settings").text
        key = re.search(r'name="key"[^>]*value="([^"]+)"', settings_page)
        assert key is not None, "the pretend key is not filled in"
        added = post(f"{base}/church/processor",
                     {"processor": "fake", "mode": "test", "key": key.group(1)})  # fmt: skip
        account = re.search(r"/hooks/[0-9a-f-]+/([0-9a-f-]+)", added.text)
        assert account is not None
        secret_page = client.get(f"{base}/church/settings").text
        found = re.search(r'name="secret"[^>]*value="([^"]+)"', secret_page)
        assert found is not None, "the pretend secret is not filled in"
        post(f"{base}/church/processor/{account.group(1)}/secret", {"secret": found.group(1)})
        assert post(f"{base}/church/processor/{account.group(1)}/activate").status_code == 303
        invited = post(f"{base}/church/people", {"name": "Second Officer FAKE",
                                                  "email": "second@example.test",
                                                  "role": "officer"})  # fmt: skip
        assert invited.status_code == 303, invited.text  # CONFIRM-2 X5: refused before
        assert post(f"{base}/church/status", {"status": "active"}).status_code == 303
        # Without the next step the give page says giving is not available (CONFIRM N9).
        assert client.get(f"{base}/give").status_code == 503
        switches = {"giving": "on", "recurring": "running", "mail": "sending"}
        assert post(f"{base}/church/switches", switches).status_code == 303

        # 7. Give, pay on the pretend page, come back thanked; the receipt is in the file.
        giver = browser(app, ("203.0.113.77", 1))
        form = client.get(f"{base}/give").text
        fund = re.search(r'name="fund" value="([0-9a-f-]+)"', form) or re.search(
            r'<option value="([0-9a-f-]+)"', form
        )
        assert fund is not None
        values = {"amount": "25.00", "fund": fund.group(1), "frequency": "once", "start": "",
                  "method": "card", "cover_fee": "", "name": "Practice Giver FAKE",
                  "email": "giver@example.test"}  # fmt: skip
        csrf = csrf_of(giver.get(f"{base}/give"))
        review = giver.post(f"{base}/give/review", data={"csrf": csrf, **values})
        shown = re.search(r'name="shown" value="([0-9a-f]*)"', review.text)
        assert shown is not None, review.text
        start = giver.post(f"{base}/give/start", data={"csrf": csrf_of(review), **values,
                                                       "shown": shown.group(1)})  # fmt: skip
        assert start.status_code == 303, start.text
        pay = start.headers["location"].removeprefix("https://localhost:8443")
        pay_page = giver.get(pay)
        assert "Pay with a pretend card" in pay_page.text
        paid = giver.post(pay, data={"csrf": csrf_of(pay_page), "choice": "card"})
        thanks = giver.get(paid.headers["location"].removeprefix("https://localhost:8443"))
        assert "Thank you" in thanks.text
        sent = run_mail()
        assert "Subject: [PRACTICE] " in sent
        assert PRACTICE_LINE in sent
    finally:
        services.pool.close()
        mail.close()
