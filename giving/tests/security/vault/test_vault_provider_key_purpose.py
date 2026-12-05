# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only the processor package opens a church's processor key (review vault-givers F14,
ENGINEERING-STANDARDS S7).

``open_sealed`` opens any purpose for any caller, so the vault itself cannot tell P04 from
anyone else. This scan is the enforcement: outside ``providers/`` (and the contract that
names it), no program code mentions ``SealPurpose.PROVIDER_API_KEY`` or its value, so no
other package can seal or open a processor key. P04 audits each opening
(``provider.key_opened``)."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "giving"
ALLOWED = ("providers/", "contracts/vault.py")
NAMES = ("PROVIDER_API_KEY", "provider.api_key")


def mentions(root: Path) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith(ALLOWED):
            continue
        for number, line in enumerate(path.read_text().splitlines(), start=1):
            if any(name in line for name in NAMES):
                found.append(f"{relative}:{number}")
    return found


def test_only_the_processor_package_names_the_processor_key_purpose() -> None:
    assert mentions(SRC) == []


def test_the_scan_catches_a_planted_use(tmp_path: Path) -> None:
    (tmp_path / "providers").mkdir()
    (tmp_path / "providers" / "ok.py").write_text("p = SealPurpose.PROVIDER_API_KEY\n")
    (tmp_path / "notify").mkdir()
    (tmp_path / "notify" / "bad.py").write_text(
        "x = 1\nopen_sealed(s, purpose=SealPurpose('provider.api_key'))\n"
    )
    assert mentions(tmp_path) == ["notify/bad.py:2"]
