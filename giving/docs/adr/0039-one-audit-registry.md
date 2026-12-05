# 0039. One registry of audit actions

Status: Accepted, 2026-12-06 (D45; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

Packages invented audit action names and keys the writer then refused (tenancy T1, providers P04-3): the first end-to-end run would have broken.

## Decision

Decision 39: `contracts.audit.AUDIT_ACTIONS` lists every action any package writes and the data keys it may carry, with the writing package. The writer, the strict test stand-in and a source scan (`tests/security/test_audit_registry.py`) all read it.

## Consequences

A new action is a shared contract change. `audit/actions.py` now derives from the registry.
