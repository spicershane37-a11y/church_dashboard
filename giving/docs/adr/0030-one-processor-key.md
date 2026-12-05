# 0030. One restricted key per account, for giving and for reading deposits

Status: Accepted, 2026-12-05 (D36). Phase 0 review M12.

## Context

PLAN 1.3 mentions two restricted keys (giving, reconcile-read); the schema holds one.

## Decision

One restricted key per processor account, with the permissions to create payments and to
read balances and payouts, and none to refund, pay out, transfer or edit bank accounts. The
capability probe proves the forbidden powers are absent. A second, read-only key adds a
secret to protect without removing a power the giving key lacks.

## Consequences

If a later review wants the split, it is a new migration adding a sealed column.
