# SPDX-License-Identifier: AGPL-3.0-or-later
"""Helpers for the tests that read the source tree."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

GIVING_ROOT = Path(__file__).resolve().parents[2]
SRC = GIVING_ROOT / "src" / "giving"
TESTS = GIVING_ROOT / "tests"
SPDX_LINE = "# SPDX-License-Identifier: AGPL-3.0-or-later"


def python_files(root: Path) -> Iterator[Path]:
    """Every .py file under ``root``, skipping caches."""
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path


def relative(path: Path) -> str:
    return path.relative_to(GIVING_ROOT).as_posix()
