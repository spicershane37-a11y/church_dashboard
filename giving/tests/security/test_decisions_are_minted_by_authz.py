# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only ``giving.authz`` makes an allowing ``Decision`` (decision 14; reviews vault-givers F1,
authz F12).

At run time a hand-made allowing decision is refused (``Decision.__post_init__`` wants the
proof only ``mint_decision`` makes). This scan closes the other way round it: no code in
``src/`` outside ``giving/authz/`` and the contract itself calls ``mint_decision``, names the
private minter, or builds a ``Decision`` with ``Effect.ALLOW``.
"""

from __future__ import annotations

import ast
from pathlib import Path

from tests.security._scan import SRC, python_files, relative

ALLOWED_DIRS = ("giving/authz/",)
CONTRACT = "giving/contracts/authz.py"
FORBIDDEN_NAMES = {"mint_decision", "_MINTER", "_binding", "_Minter"}


def offences(path: Path, source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        name = None
        if isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.alias):
            name = node.name
        if name in FORBIDDEN_NAMES:
            found.append(f"{path}:{getattr(node, 'lineno', 0)}: {name}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Decision"
            and "ALLOW" in ast.unparse(node)
        ):
            found.append(f"{path}:{node.lineno}: Decision(... ALLOW ...)")
    return found


def scanned() -> list[tuple[str, str]]:
    out = []
    for path in python_files(SRC):
        name = relative(path)
        if name.endswith(CONTRACT) or any(part in name for part in ALLOWED_DIRS):
            continue
        out.append((name, path.read_text(encoding="utf-8")))
    return out


def test_no_code_outside_authz_makes_an_allowing_decision() -> None:
    files = scanned()
    assert len(files) > 50, "the scan found too few files: it is broken"
    problems = [problem for name, text in files for problem in offences(Path(name), text)]
    assert problems == []


def test_the_scan_catches_each_way_of_making_one() -> None:
    samples = [
        "from giving.contracts.authz import mint_decision\n",
        "import giving.contracts.authz as a\na.mint_decision(p, x, r, redact=0, must_audit=0)\n",
        "d = Decision(Effect.ALLOW)\n",
        "from giving.contracts import authz\nauthz._MINTER\n",
    ]
    for sample in samples:
        assert offences(Path("sample.py"), sample) != [], sample
    assert offences(Path("ok.py"), "d = Decision(Effect.DENY, deny_reason=r)\n") == []
