# 0009. Churches are separated by forced row-level security; Lakeland is simply the first tenant

Status: Accepted, 2026-12-05 (D9, D10 in `docs/giving/BUILD.md` section 1).

## Context

The service is shared between churches. Separation done only in application code fails the first time someone forgets (S1, S2). Building one church first and many later would mean rebuilding.

## Decision

Every church table has `tenant_id`, row-level security enabled and forced, and a policy for reading and writing. The program connects as `giving_app`, which owns nothing and cannot bypass it; migrations run as `giving_owner`. The church is set per transaction with `set_config('app.tenant_id', $1, true)`. There is no single-church mode; Lakeland Family Church is the first tenant.

## Consequences

With no church set the database returns nothing. Details of the global tables and the service scope are in note 0020.
