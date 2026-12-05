# 0026. A church reads its own row; creating and activating go through owner functions

Status: Accepted, 2026-12-05 (D31). Phase 0 review B8 and question Q2. Replaces note 0020
item 1 (the part saying a tenant transaction sees no global table).

## Context

A church transaction could not read its own `tenants` row or the global switches, so the
M9 re-check and church creation needed two transactions, and any service transaction could
set a church active without a safe processor account.

## Decision

A `tenant_tx` reads its own `tenants` row and both switches; still nothing of another
church. `giving_app` cannot insert churches or change their status: `create_tenant` (church,
settings and rate check at once, service scope only) and `set_tenant_status` (refuses
`active` without an active, safe processor account and a complete profile) are SECURITY
DEFINER, owned by `giving_owner`, with a fixed `search_path`, executable by `giving_app`
only. A deferred trigger keeps an active church's account active.

## Consequences

`require_giving_enabled` runs in the same transaction as the work it guards.
