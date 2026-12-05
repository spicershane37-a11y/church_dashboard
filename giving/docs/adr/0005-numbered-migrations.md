# 0005. Database changes are numbered SQL files

Status: Accepted, 2026-12-05 (D5 in `docs/giving/BUILD.md` section 1).

## Context

The rules live in SQL anyway. Migration frameworks add a library and hide the SQL.

## Decision

`migrations/NNNN_name.sql`, applied in order by `giving.db.migrate` as `giving_owner`, each in its own transaction, recorded with its SHA-256. A file is never edited after it is merged; the runner stops if one has been. Rules in `docs/dev/database-changes.md`.

## Consequences

Every change is a readable SQL file. `0001_initial.sql` holds the whole schema of this build and is frozen after Phase 0.
