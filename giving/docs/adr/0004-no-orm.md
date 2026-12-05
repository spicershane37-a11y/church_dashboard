# 0004. No ORM; explicit SQL with psycopg 3

Status: Accepted, 2026-12-05 (D4 in `docs/giving/BUILD.md` section 1).

## Context

Row-level security and the database rules are SQL. Generated SQL is harder to review and hides which queries run.

## Decision

`psycopg` 3 with explicit SQL, kept in one repository module per package. Queries are composed with `psycopg.sql`, never by string formatting of values.

## Consequences

More SQL to write; easier to review and to reason about under row-level security. Fewer libraries.
