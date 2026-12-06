# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every status, kind, alert and reason a church screen shows is in plain words, from one
table (``giving.web.plain``; R4 finding 26). A value with no wording, a wording that is not
plain, or a template that prints a raw code fails here."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from giving.contracts.audit import AUDIT_ACTIONS
from giving.contracts.authz import ResourceKind
from giving.contracts.email import AlertState
from giving.contracts.states import ProviderMode
from giving.notify.templates import ALERT_WORDS
from giving.scheduler.settle import ItemKind
from giving.web import plain, wording
from tests.web.support import Site

SRC = Path(__file__).resolve().parents[2] / "src" / "giving"
MIGRATIONS = SRC.parents[1] / "migrations"
TEMPLATES = SRC / "web" / "templates"
_RAW = re.compile(
    r"\{\{\s*[\w.]+\.(?:kind|status|category|action|mode|processor|reason_code|actor_kind"
    r"|subject_kind|state)(?:\.value)?\s*\}\}"
)
_VALUE = re.compile(r"\{\{[^}]*\.value\s*\}\}")
_DASHES = (chr(0x2014), chr(0x2013))  # the em and en dashes


def _is_plain(words: str) -> bool:
    return (
        bool(words)
        and words[0].isupper()
        and "_" not in words
        and not any(d in words for d in _DASHES)
    )


@pytest.mark.parametrize("enum", sorted(plain.PLAIN, key=lambda e: e.__name__))
def test_every_value_of_every_enumeration_shown_has_plain_words(enum: type) -> None:
    table = plain.PLAIN[enum]
    assert set(table) == {v.value for v in enum}  # type: ignore[attr-defined]
    assert all(_is_plain(words) for words in table.values()), table


def test_every_action_of_the_record_has_plain_words() -> None:
    assert set(plain.ACTIONS) == set(AUDIT_ACTIONS)
    assert all(_is_plain(words) for words in plain.ACTIONS.values())


def _subject_kinds() -> set[str]:
    """Every subject kind the program writes: literal ``SubjectRef(kind=...)`` in the code,
    every resource kind (a refusal's subject), and those the database functions write."""
    found = {k.value for k in ResourceKind}
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", "")) == "SubjectRef"
            ):
                for kw in node.keywords:
                    if kw.arg == "kind" and isinstance(kw.value, ast.Constant):
                        found.add(str(kw.value.value))
    sql = " ".join(p.read_text(encoding="utf-8") for p in MIGRATIONS.glob("*.sql"))
    for call in re.findall(r"append_audit\((.*?)\)", sql, flags=re.DOTALL):
        quoted = re.findall(r"'([a-z_]+)'", call)
        found.update(q for q in quoted if q in {"church_change", "settings", "user"})
    return found


def test_every_subject_has_plain_words() -> None:
    assert _subject_kinds() <= set(plain.SUBJECTS)
    assert all(_is_plain(words) for words in plain.SUBJECTS.values())


def test_every_alert_and_the_screens_own_tables_are_plain() -> None:
    for title, sentence in ALERT_WORDS.values():
        assert _is_plain(title), title
        assert _is_plain(sentence), title
    for table in (wording.GIFT_STATUS, wording.SCHEDULE_STATUS, wording.ALERT_STATE,
                  wording.SETTLE_KIND):  # fmt: skip
        assert all(_is_plain(words) for words in table.values())
    assert set(plain.CODE_FILTERS.values()) <= set(plain.PLAIN)
    assert set(wording.ALERT_STATE) == {s.value for s in AlertState}
    assert set(wording.SETTLE_KIND) == {k.value for k in ItemKind}


def test_no_template_prints_a_raw_code() -> None:
    wrong = []
    for path in sorted(TEMPLATES.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        wrong += [f"{path.name}: {m.group(0)}" for m in _RAW.finditer(text)]
        wrong += [f"{path.name}: {m.group(0)}" for m in _VALUE.finditer(text)]
    assert wrong == []


def test_the_raw_code_check_catches_one() -> None:
    assert _RAW.search("<td>{{ item.kind.value }}</td>")
    assert _RAW.search("<td>{{ e.action }}</td>")
    assert not _RAW.search("<td>{{ e.action | action }}</td>")
    assert _VALUE.search("{{ fund.status.value }}")


def test_a_percent_is_written_as_people_write_it() -> None:
    assert plain.percent(220) == "2.20%"
    assert plain.percent(5) == "0.05%"
    assert plain.plain_code(ProviderMode, None) == ""


@pytest.mark.db
def test_the_record_page_shows_plain_words(site: Site) -> None:
    site.sign_in_officer()
    site.step_up()
    page = site.client.get(f"{site.base}/church/audit").text
    assert plain.ACTIONS["sign_in.code_confirmed"] in page
    assert plain.ACTIONS["view_audit_log"] in page
    for code in AUDIT_ACTIONS:
        assert f">{code}<" not in page
    assert "operator operator" not in page
