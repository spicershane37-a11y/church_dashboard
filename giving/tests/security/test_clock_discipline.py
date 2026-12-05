# SPDX-License-Identifier: AGPL-3.0-or-later
"""Only core/clock.py reads the system time (decision D8, ENGINEERING-STANDARDS M8)."""

from __future__ import annotations

import re

from tests.security._scan import SRC, python_files, relative

FORBIDDEN = (
    "datetime.now(",
    "datetime.utcnow(",
    "datetime.today(",
    "date.today(",
    "time.time(",
    "time.time_ns(",
    "time.gmtime(",
    "time.localtime(",
    "time.ctime(",
    "time.strftime(",
)
ALLOWED = {"src/giving/core/clock.py"}

# Review L8: SQL that reads the database server's clock is the same mistake. Every time in a
# query comes from the program's Clock as a parameter.
SQL_CLOCK = re.compile(
    r"(?<![.\w])(now\(\)|current_date|current_timestamp|current_time|localtimestamp|localtime"
    r"|clock_timestamp\(\)|statement_timestamp\(\)|transaction_timestamp\(\))",
    re.IGNORECASE,
)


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


def test_no_query_in_the_program_reads_the_database_clock() -> None:
    offenders = [
        f"{relative(path)}: {match.group(0)}"
        for path in python_files(SRC)
        for match in SQL_CLOCK.finditer(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_the_sql_clock_scan_would_notice_one() -> None:
    assert SQL_CLOCK.search("update gifts set updated_at = now() where id = %s")
    assert SQL_CLOCK.search("select CURRENT_DATE")
    assert not SQL_CLOCK.search("select %s::timestamptz")
    assert not SQL_CLOCK.search("when = clock.now()")
