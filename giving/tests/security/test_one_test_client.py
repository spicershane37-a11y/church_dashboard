# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every test takes the web test client from ``tests/fixtures/client.py`` (R1 defect T1), so
no test module fails at collection because of the import's warning, whatever the order."""

from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
_IMPORT = re.compile(r"^\s*(?:from|import)\s+(?:fastapi|starlette)\.testclient\b", re.MULTILINE)


def test_only_the_fixture_imports_the_test_client() -> None:
    found = sorted(
        path.relative_to(TESTS).as_posix()
        for path in TESTS.rglob("*.py")
        if _IMPORT.search(path.read_text(encoding="utf-8"))
    )
    assert found == ["fixtures/client.py"]
