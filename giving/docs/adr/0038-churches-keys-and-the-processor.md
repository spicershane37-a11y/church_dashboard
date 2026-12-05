# 0038. Churches, keys and the processor after the review

Status: Accepted, 2026-12-06 (D44; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

No code made a church's first keys (contract-gaps 3); a church could lift its own suspension in SQL (tenancy T6); the probe tried one route per power (P04-4); unsigned webhook posts opened keys and wrote audit rows (webhooks F5); events without an object id broke catch-up (P04-2).

## Decision

Decisions 26-35: `create_church` makes the first keys in the same transaction (`add_first_church_keys`); a church needs an active officer and both keys to be active, and moves itself only pending <-> active; jobs that resolve, record and reconcile visit suspended and closed churches (`churches_for_jobs`); the probe must see every `MoneyRoute` refused with a permission error (the database checks `refused_routes`); the Stripe logger is fixed at WARNING; events without an object id are recorded `skipped`; a webhook's signature is checked before anything is opened or audited (`verifier_for_account`), and unsigned posts are rate-limited per church and per address; instant bank verification only; a fund with active schedules cannot be archived; switching giving off skips that day's recurring gifts for good, and the global switch is recorded in every church's log.

## Consequences

The database's `set_tenant_status` was replaced in migration 0002; `tenant_keys` gained a guard.
