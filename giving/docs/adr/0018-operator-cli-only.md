# 0018. The operator has no web login

Status: Accepted, 2026-12-05 (D22 in `docs/giving/BUILD.md` section 1).

## Context

The operator should have no standing access to live data (S15).

## Decision

Operator actions are command-line only and are written to the affected church's audit log.

## Consequences

`audit_log.actor_kind` includes `operator`. There is an email template for telling a church of operator access.
