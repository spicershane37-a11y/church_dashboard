# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only core/clock.py reads the system time (decision D8, ENGINEERING-STANDARDS M8)."""

from __future__ import annotations

from tests.security._scan import SRC, python_files, relative

FORBIDDEN = ("datetime.now(", "datetime.utcnow(", "datetime.today(", "date.today(", "time.time(")
ALLOWED = {"src/giving/core/clock.py"}


def test_nothing_outside_core_clock_reads_the_system_time() -> None:
    offenders = [
        f"{relative(path)}: {pattern}"
        for path in python_files(SRC)
        if relative(path) not in ALLOWED
        for pattern in FORBIDDEN
        if pattern in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_the_scan_would_notice_a_forbidden_call() -> None:
    # Guard against the scan silently matching nothing (for example a wrong path).
    assert any(python_files(SRC))
    assert "datetime.now(" in (SRC / "core" / "clock.py").read_text(encoding="utf-8")
