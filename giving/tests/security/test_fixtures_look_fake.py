# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nothing in the tree looks like a real key or a real person (BUILD.md 2.1 rule 4, PLAN 6.1).

The patterns are assembled from pieces so that this file does not match itself.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.fixtures import factories
from tests.security._scan import GIVING_ROOT, relative

LIVE = "_" + "live" + "_"
REAL_LOOKING = [
    # A live Stripe secret or restricted key: the prefix and a long body.
    ("live secret key", re.compile("sk" + LIVE + "[0-9A-Za-z]{8,}")),
    ("live restricted key", re.compile("rk" + LIVE + "[0-9A-Za-z]{8,}")),
    # A webhook signing secret of realistic length.
    ("webhook secret", re.compile("whsec" + "_" + "[0-9A-Za-z+/=]{20,}")),
]
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})\b")
SAFE_EMAIL_DOMAINS = ("example.com", "example.org", "example.net")

SCANNED_SUFFIXES = {".py", ".sql", ".md", ".toml", ".yml", ".yaml", ".json", ".txt", ".sh",
                    ".in", ".cfg", ".html", ".j2", ".ini"}  # fmt: skip
SKIPPED_DIRS = {".venv", "__pycache__", ".mypy_cache", ".ruff_cache", ".pytest_cache",
                ".hypothesis", "htmlcov", "mutants"}  # fmt: skip
SKIPPED_FILES = {"LICENSE", "requirements.txt", "requirements-dev.txt"}


def scanned_files() -> list[Path]:
    files = []
    for path in sorted(GIVING_ROOT.rglob("*")):
        if any(part in SKIPPED_DIRS for part in path.relative_to(GIVING_ROOT).parts):
            continue
        if path.is_file() and path.suffix in SCANNED_SUFFIXES and path.name not in SKIPPED_FILES:
            files.append(path)
    return files


def email_is_fake(domain: str) -> bool:
    domain = domain.lower().rstrip(".")
    return domain.endswith(".test") or any(
        domain == safe or domain.endswith("." + safe) for safe in SAFE_EMAIL_DOMAINS
    )


def problems(text: str) -> list[str]:
    found = [name for name, pattern in REAL_LOOKING if pattern.search(text)]
    found += [
        f"email at {m.group(1)}" for m in EMAIL.finditer(text) if not email_is_fake(m.group(1))
    ]
    return found


@pytest.mark.parametrize("path", scanned_files(), ids=relative)
def test_the_file_holds_nothing_that_looks_real(path: Path) -> None:
    assert problems(path.read_text(encoding="utf-8")) == []


def test_the_scan_covers_src_and_tests() -> None:
    names = {relative(p) for p in scanned_files()}
    assert "src/giving/core/money.py" in names
    assert "tests/fixtures/factories.py" in names


@pytest.mark.parametrize(
    "sample",
    [
        "sk" + LIVE + "51Habcdefghijklmnop",
        "rk" + LIVE + "51Habcdefghijklmnop",
        "whsec" + "_" + "abcdefghijklmnopqrstuvwxyz012345",
        "pastor" + "@" + "realchurch.org",
        "someone" + "@" + "gmail.com",
    ],
)
def test_the_scan_would_catch(sample: str) -> None:
    assert problems(f"value = {sample!r}")


@pytest.mark.parametrize(
    "sample",
    [
        "giver001@example.test",
        "office@church.example.org",
        factories.restricted_key(1, live=True),
        factories.webhook_secret(1),
        "the prefix " + "sk" + LIVE + " on its own",
    ],
)
def test_the_scan_allows_obviously_fake_values(sample: str) -> None:
    assert problems(sample) == []


def test_the_factories_only_make_obviously_fake_values() -> None:
    for n in range(1, 200):
        assert factories.giver_name(n).startswith("Test Giver ")
        assert factories.user_name(n).startswith("Test Officer ")
        assert factories.church_name(n).startswith("Test Church ")
        for address in (factories.giver_email(n), factories.user_email(n)):
            assert address.endswith("@example.test")
        assert factories.restricted_key(n).startswith("rk_test_FAKE")
        assert "FAKE" in factories.restricted_key(n, live=True)
        assert factories.webhook_secret(n).startswith("whsec_FAKE")
        value = " ".join(
            [
                factories.giver_name(n),
                factories.giver_email(n),
                factories.restricted_key(n),
                factories.restricted_key(n, live=True),
                factories.webhook_secret(n),
                factories.fake_ref("pi"),
            ]
        )
        assert problems(value) == []
    assert "FAKE" in factories.fake_ref("cus")


def _slug_functions_without_the_counter(source: str) -> list[int]:
    """Lines of functions that format a ``test-church-...`` slug from a number without calling
    ``next_church_number`` themselves."""
    tree = ast.parse(source)
    bad = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        formats = any(
            isinstance(node, ast.JoinedStr)
            and any(
                isinstance(part, ast.Constant) and "test-church-" in str(part.value)
                for part in node.values
            )
            and any(isinstance(part, ast.FormattedValue) for part in node.values)
            for node in ast.walk(func)
        )
        counts = any(
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", None)) == "next_church_number"
            for node in ast.walk(func)
        )
        if formats and not counts:
            bad.append(func.lineno)
    return bad


def test_church_slugs_come_from_the_one_shared_counter() -> None:
    """Every numbered ``test-church-NNN`` slug is drawn from ``factories.next_church_number``.

    A second counter in the same namespace collided once the merged suite had made about 500
    churches (the ten Phase 1 tenancy failures). Any function that formats such a slug must
    take its number from the shared counter itself.
    """
    offenders = [
        f"{relative(path)}:{line}"
        for path in sorted((GIVING_ROOT / "tests").rglob("*.py"))
        if path.name != "factories.py"
        for line in _slug_functions_without_the_counter(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    sample = "def f():\n    n = 500\n    return f'test-church-{n:03d}'\n"
    assert _slug_functions_without_the_counter(sample) == [1]
    numbers = [factories.next_church_number() for _ in range(3)]
    assert numbers == sorted(numbers)
    assert len(set(numbers)) == 3
