# SPDX-License-Identifier: AGPL-3.0-or-later
"""No floating point near money (decision D7, ENGINEERING-STANDARDS M1).

Every file in the money paths is parsed and refused if it has a float literal, mentions
``float``, ``Decimal`` or ``math``, or divides with ``/`` (use ``//`` on whole cents).
Phase 1 packages listed here must stay free of them too.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.security._scan import SRC, python_files, relative

MONEY_PATHS = [
    SRC / "core" / "money.py",
    SRC / "contracts",
    SRC / "ledger",
    SRC / "checkout",
    SRC / "scheduler",
    SRC / "reconcile",
]


def _files() -> list[Path]:
    files: list[Path] = []
    for path in MONEY_PATHS:
        files.extend(python_files(path) if path.is_dir() else [path])
    return files


def float_uses(source: str) -> list[str]:
    """Each float-like construct in ``source``, as "line: what"."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Constant) and isinstance(node.value, float | complex):
            found.append(f"{line}: float literal")
        elif isinstance(node, ast.Name) and node.id in {"float", "Decimal", "math"}:
            found.append(f"{line}: {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in {"Decimal", "fsum"}:
            found.append(f"{line}: {node.attr}")
        elif isinstance(node, ast.alias) and node.name.split(".")[0] in {"decimal", "math"}:
            found.append(f"{line}: import {node.name}")
        elif isinstance(node, ast.ImportFrom) and (node.module or "") in {"decimal", "math"}:
            found.append(f"{line}: from {node.module} import")
        elif isinstance(node, ast.BinOp | ast.AugAssign) and isinstance(node.op, ast.Div):
            found.append(f"{line}: true division")
    return found


@pytest.mark.parametrize("path", _files(), ids=relative)
def test_money_code_has_no_floats(path: Path) -> None:
    assert float_uses(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    "snippet",
    [
        "x = 0.5",
        "x = float(y)",
        "x = a / b",
        "x /= 2",
        "import decimal",
        "from decimal import Decimal",
        "import math",
        "x = decimal.Decimal(1)",
    ],
)
def test_the_float_check_catches(snippet: str) -> None:
    assert float_uses(snippet)


def test_the_float_check_allows_whole_number_arithmetic() -> None:
    assert float_uses("x = (a * b + 5000) // 10000\ny = -(-a // b)") == []
