# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every source file starts with the licence line (decision D2)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.security._scan import GIVING_ROOT, SPDX_LINE, python_files, relative


def _source_files() -> list[Path]:
    files = list(python_files(GIVING_ROOT / "src")) + list(python_files(GIVING_ROOT / "tests"))
    files += sorted((GIVING_ROOT / "migrations").glob("*.sql"))
    files += sorted((GIVING_ROOT / "scripts").glob("*"))
    return files


@pytest.mark.parametrize("path", _source_files(), ids=relative)
def test_the_file_carries_the_licence_line(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    head = lines[:2]
    expected = {SPDX_LINE, "-- " + SPDX_LINE.removeprefix("# ")}
    assert expected & set(head), f"{relative(path)} must start with {SPDX_LINE!r}"
