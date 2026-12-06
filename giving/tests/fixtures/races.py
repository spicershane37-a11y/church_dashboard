# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two transactions at once, driven, not timed (R1-mutation.md: the 26 gaps only a race can
show; generalised from the ledger's ``two_at_once``).

``while_held`` opens transaction A and runs ``hold`` in it: the first actor, part way through
(it has taken the lock the program takes and read what it reads). Then the ``contender``, the
second actor, runs in a thread of its own, through the program's own entry point (it opens
and commits its own transactions). A waits until the contender is **blocked on a lock**
(PostgreSQL's own ``pg_stat_activity``: a backend of this database, not A's and not the
watcher's, waiting on a ``Lock``) or has finished; only then does it run ``then`` (the first
actor's change) and commit. The result says what the contender returned (or raised) and
whether it had to wait.

So a test can say exactly what must happen: with the lock, the contender waits for A and
sees A's change; with the lock removed, the contender does not wait and acts on what it read
before A committed. No sleep decides the order. Used by the scheduler, checkout, reconcile,
tenancy and vault race tests (``tests/mutation_found/test_join_races.py``)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any

from giving.db.pool import Conn

# pg_stat_activity is read once per transaction unless its snapshot is cleared first.
_WAITING = (
    "select count(*) from (select pg_stat_clear_snapshot()) c, pg_stat_activity"
    " where datname = current_database() and pid <> all(%s) and wait_event_type = 'Lock'"
)


@dataclass
class Raced:
    """What the contender returned (``result``) or raised (``error``), whether it was seen
    blocked on a lock while A was open (``waited``), and what ``hold`` and ``then``
    returned."""

    result: Any = None
    error: BaseException | None = None
    waited: bool = False
    held: Any = None
    then: Any = None


def while_held(
    begin: Callable[[], AbstractContextManager[Conn]],
    hold: Callable[[Conn], Any],
    contender: Callable[[], Any],
    *,
    then: Callable[[Conn], Any] | None = None,
    timeout: float = 15.0,
) -> Raced:
    """Run ``contender`` while transaction A (``begin()``) holds what ``hold`` took; let A
    go on (``then``, commit) once the contender is blocked on a lock or done (module
    docstring)."""
    raced = Raced()
    done = threading.Event()

    def run_contender() -> None:
        try:
            raced.result = contender()
        except BaseException as exc:  # noqa: BLE001 - the test inspects it
            raced.error = exc
        finally:
            done.set()

    with begin() as conn:
        raced.held = hold(conn)
        mine = conn.execute("select pg_backend_pid()").fetchone()
        assert mine is not None
        thread = threading.Thread(target=run_contender, daemon=True)
        thread.start()
        with begin() as watcher:
            watcher_pid = watcher.execute("select pg_backend_pid()").fetchone()
            assert watcher_pid is not None
            deadline = time.monotonic() + timeout
            while not done.is_set() and time.monotonic() < deadline:
                ((waiting,),) = watcher.execute(_WAITING, ([mine[0], watcher_pid[0]],)).fetchall()
                if waiting:
                    raced.waited = True
                    break
                time.sleep(0.01)
        if then is not None:
            raced.then = then(conn)
    thread.join(timeout)
    assert not thread.is_alive(), "the contender did not finish"
    return raced


__all__ = ["Raced", "while_held"]
