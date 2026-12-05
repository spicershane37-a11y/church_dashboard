# Database change rules

From decision D5 and ENGINEERING-STANDARDS 3.3 item 11 (after Zulip's rules).

1. **A change is a new numbered file** in `migrations/`: `0002_what_it_does.sql`, then
   `0003_...`. Numbers run 1, 2, 3 with no gaps; names are lower-case words joined by `_`.
2. **Never edit a file once it is merged.** The runner stores each file's SHA-256 and stops
   if an applied file has changed. Fix a mistake with a new file.
3. **Safe while the previous program version is still running.** Add before you remove: a
   new column is nullable or has a default; a column is dropped only in a later release, once
   no running code reads it; a rename is add-copy-switch-drop over several releases.
4. **Safe to run twice.** The runner applies each file once inside a transaction, but write
   each statement so that a partial manual re-run cannot harm data.
5. **Has its own test** in `tests/integration/`, including a test that the wrong thing is
   refused.
6. **Every new church table** has `tenant_id uuid not null references tenants (id)`,
   `unique (tenant_id, id)`, composite `(tenant_id, x)` foreign keys to other church tables,
   row-level security **enabled and forced**, the `tenant_isolation` policy, an index for
   `tenant_id` and every foreign key, and only the grants to `giving_app` it needs. The
   tests in `tests/tenancy/` check all of this for every table automatically, and fail on a
   table they do not know about.
7. **Money is `bigint` cents with a `CHECK`.** Status columns are `text` with a `CHECK` list
   that equals the matching enumeration in `contracts/` (`tests/integration/test_contracts_match_schema.py`).
8. **Times are `timestamptz` with no default**; the program passes them from its `Clock`.
9. **Append-only tables** get `BEFORE UPDATE OR DELETE` and `BEFORE TRUNCATE` triggers that
   raise, and no UPDATE or DELETE grant.
10. Trigger functions that query tables set `search_path = pg_catalog, public, pg_temp` and
    name tables with `public.`.
11. A `CHECK` that compares a value that can be missing is wrapped in `coalesce(..., false)`:
    a `CHECK` that evaluates to NULL passes.
12. Migrations run as `giving_owner`, never as a superuser (the runner refuses).
