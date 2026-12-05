# 0032. Rules for fixing what the reviews found

Status: Accepted, 2026-12-06 (D38; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

Eleven packages were built in parallel against stand-ins of each other; eleven reviews found 4 blockers and about 30 high findings, many where one package's stand-in accepted what the real neighbour refused (`build-notes/contract-gaps.md` section 2).

## Decision

Seven rules bind every change from now on (`build-notes/DECISIONS-AFTER-REVIEW.md` R1-R7): nothing fails silently (an alert and the self-check); one stuck item never blocks the ones behind it (each item isolated, counted in `stuck_items`, set aside after `SET_ASIDE_AFTER_TRIES`); a double charge is worse than a missed gift; record the money first; no database transaction open across a processor call; tests use the real neighbour (`tests/fixtures/real_stack.py`) and only strict stand-ins (`tests/fixtures/strict.py`); every protection has a test that fails without it, proved by removal.

## Consequences

`giving.db.stuck` is a shared writer of one table (the only table not owned by one package) so that R2 is counted the same way everywhere. Fix builders change only their own package; the contracts and migration 0002 are complete for the fix phase.
