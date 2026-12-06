# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real-clock tier (fix-integrity item 7; CONFIRM-2 X5).

Every other test runs the program on a ``FakeClock`` and makes the database's ``db_now()``
return the very same instant, which hid a class of bugs: on a server the program reads its
clock when a request begins and the database reads its own later, so the two never agree.
Here neither clock stands still:

* the program's clock is ``TickingClock``: the machine's real time plus a shift;
* the test database's ``db_now()`` is the database server's real ``clock_timestamp()`` plus
  the same shift (``tests.conftest.push_shift``), read whenever the database reads it.

**Short waits.** A wait of 24 hours or 7 days is crossed by moving the shift forward on
both at once (``advance``); nothing in the program or the database is made shorter. **How
production cannot do this:** the shift lives in ``test_support.clock`` and ``db_now()`` reads
it only because the test harness, as the database's superuser, replaced ``db_now()`` in the
test database (``tests.conftest.use_test_clock``). No migration creates that table or that
version of the function, the program's login cannot replace a function, and no setting of
the program refers to either: a production database's ``db_now()`` is migration 0012's
``clock_timestamp()``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.conftest import push_shift


class TickingClock:
    """The real time plus a shift; ``advance`` moves the shift (here and in the database)."""

    def __init__(self) -> None:
        self._shift = timedelta(0)
        push_shift(self._shift)

    def now(self) -> datetime:
        return datetime.now(UTC) + self._shift

    def advance(self, delta: timedelta) -> datetime:
        self._shift += delta
        push_shift(self._shift)
        return self.now()

    def set(self, instant: datetime) -> None:
        self.advance(instant - self.now())
