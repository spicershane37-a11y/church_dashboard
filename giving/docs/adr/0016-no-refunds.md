# 0016. This software never issues refunds

Status: Accepted, 2026-12-05 (D20 in `docs/giving/BUILD.md` section 1).

## Context

A key that can refund can move money out of the church (PLAN 1.3).

## Decision

Refunds are made by a church officer in the processor's dashboard. The program learns of them and records them as adjustments; it never edits the gift.

## Consequences

`adjustments` is append-only, signed, and unique per processor reference.
