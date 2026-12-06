# SPDX-License-Identifier: AGPL-3.0-or-later
"""The guides name only commands and pages that exist (hardening fix B item 7; R4 findings
13 and 16).

Every ``python -m giving ...`` command written in the operator's guide, the runbooks, the
README and the developer page must parse with the real command line (``ops.cli``), its
placeholders filled with example values; every other command named in backticks must be a
real command; and every address of the program they mention (``/c/...``, ``/hooks/...``,
``/practice/...``, ``/health``, ``/ready``) must be a route of the real web app. A guide that
names a command or a screen that is not there fails here, not in front of a volunteer.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, cast

import pytest

from giving.ops import cli
from giving.web.app import create_app, route_table
from tests.web.support import settings_for

GIVING = Path(__file__).resolve().parents[2]
GUIDES = sorted(
    [
        GIVING / "README.md",
        GIVING / "docs" / "dev" / "setup.md",
        *(GIVING / "docs" / "self-host").glob("*.md"),
        *(GIVING / "docs" / "runbooks").glob("*.md"),
        *(GIVING / "docs" / "user").glob("*.md"),
    ]
)

PLACEHOLDERS = {
    "SLUG": "test-church",
    "USER_ID": "00000000-0000-4000-8000-000000000001",
    "JOB": "outbox",
    "FILE": "/var/backups/giving/x.dump",
    "NAME": "giving_restored",
}
_ANGLE = re.compile(r"<[^>]*>")
_COMMAND = re.compile(r"python -m giving ([^`\n]*)")
_SPAN = re.compile(r"`([a-z][a-z-]+)(?: [^`]*)?`")
_ADDRESS = re.compile(
    r"(?:https://[A-Za-z0-9.:-]+|(?<![\w.]))"
    r"(/(?:c|hooks|practice)/[^\s`)'\",;]*|/health\b|/ready\b)"
)


def _text(path: Path) -> str:
    """The file with shell line continuations joined and ``<...>`` placeholders made one
    word."""
    return _ANGLE.sub("X", path.read_text(encoding="utf-8").replace("\\\n", " "))


def _commands() -> list[tuple[str, str]]:
    found = []
    for path in GUIDES:
        for match in _COMMAND.finditer(_text(path)):
            found.append((path.relative_to(GIVING).as_posix(), match.group(1).strip()))
    return found


def _argv(command: str) -> list[str]:
    words = shlex.split(command.split(" #", 1)[0])
    return [PLACEHOLDERS.get(word, word) for word in words]


def test_the_guides_name_commands() -> None:
    assert len(_commands()) > 30


@pytest.mark.parametrize(("where", "command"), _commands())
def test_every_written_command_parses(where: str, command: str) -> None:
    try:
        cli._parser().parse_args(_argv(command))
    except SystemExit as exc:
        pytest.fail(f"{where}: `python -m giving {command}` does not parse ({exc.code})")


def _command_names() -> set[str]:
    parser = cli._parser()
    sub = next(a for a in parser._actions if a.dest == "command")
    return set(cast(dict[str, Any], sub.choices))


def test_every_command_named_in_backticks_exists() -> None:
    """Spans such as `run-job events_catch_up` or `checks` in a runbook."""
    names = _command_names()
    shell = {"cd", "pip", "export", "unset", "history", "chmod", "pg-dump", "python3"}
    looks_like = {n.split("-")[0] for n in names}
    wrong = []
    for path in GUIDES:
        for match in _SPAN.finditer(_text(path)):
            word = match.group(1)
            if word in names or word in shell:
                continue
            if word.split("-")[0] in looks_like and "-" in word:
                wrong.append(f"{path.relative_to(GIVING)}: `{match.group(0)}`")
    assert wrong == []


def _routes() -> list[list[str]]:
    app = create_app(cast(Any, object()), settings_for())
    return [path.strip("/").split("/") for _, path in route_table(app)]


def _matches(address: str, route: list[str]) -> bool:
    parts = address.split("?", 1)[0].strip("/").rstrip(".").split("/")
    if len(parts) != len(route):
        return False
    return all(r.startswith("{") or r == p for p, r in zip(parts, route, strict=True))


def test_every_address_in_the_guides_is_a_route() -> None:
    routes = _routes()
    seen, wrong = 0, []
    for path in GUIDES:
        for match in _ADDRESS.finditer(_text(path)):
            seen += 1
            address = match.group(1).rstrip(".:")
            if not any(_matches(address, route) for route in routes):
                wrong.append(f"{path.relative_to(GIVING)}: {address}")
    assert seen > 5
    assert wrong == []


def test_the_address_check_catches_a_page_that_is_not_there() -> None:
    routes = _routes()
    assert any(_matches("/c/test-church/church/sign-in", r) for r in routes)
    assert not any(_matches("/c/test-church/church/statements", r) for r in routes)
    assert not any(_matches("/c/test-church/sign-in/extra/more/words", r) for r in routes)


def _guides_text() -> str:
    return " ".join(" ".join(_text(path).split()) for path in GUIDES)


def test_every_command_is_in_the_guides() -> None:
    """The reverse of the checks above (join of fixes A and B): every command of the program
    is named in the operator's guide or a runbook, fix A's ``unmatched`` and
    ``invite-officer`` among them."""
    text = _guides_text()
    missing = sorted(
        n for n in _command_names() if f"`{n}" not in text and f"giving {n}" not in text
    )
    assert missing == []


def _screen_words() -> dict[str, str]:
    """What fix A (and the join) put on the church's and the giver's screens, each with the
    words that must be in the guides about it: the screen's name as the page shows it."""
    from giving.web import wording

    return {
        "the page that cancels the operator's officer": wording.INVITE_CANCEL_TITLE,
        "the payments the steward explains": "Payments waiting for a decision",
        "the record page's newest entry": "The newest entry is number",
        "the record page's head from the last weekly email": "The last weekly email said",
        "a proposed change of the account": "The account that receives your church's gifts"
        " is about to change",
        "a new officer starts later": "24 hours",
        "the operator's officer starts later": "72 hours",
        "the second person's rule": "at least 7 days",
        "a gift given under the giver's address": "Is this yours?",
        "its two answers": wording.CLAIM_BUTTON["not-mine"],
    }


@pytest.mark.parametrize("what", sorted(_screen_words()))
def test_the_guides_describe_fix_as_screens_and_rules(what: str) -> None:
    """Fix A's rules and screens (changing the receiving account, adding an officer, the
    operator's recovery, the payments to explain, the record page's two chain heads) and the
    join's (gifts given under someone's address) are described in the guides, in the words
    the screens use. Each phrase is read from the program where the program has it."""
    assert _screen_words()[what] in _guides_text(), what
