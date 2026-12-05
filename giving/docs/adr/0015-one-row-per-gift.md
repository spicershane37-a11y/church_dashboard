# 0015. One row per due gift; write first; unknown outcomes are asked about, never retried

Status: Accepted, 2026-12-05 (D18, D19 in `docs/giving/BUILD.md` section 1).

## Context

Double charges come from retrying calls whose outcome is unknown, and from creating two rows for one due date (M3 to M5).

## Decision

One `gifts` row per due gift with `UNIQUE (schedule_id, due_date)`; tries are separate `gift_attempts` rows. Our row is written before the processor is asked, and the idempotency key is derived from the attempt row. A charge with no known result becomes `unknown` and is resolved by asking the processor, never by retrying.

## Consequences

The database checks the key equals `gift-<gift id>-attempt-<n>`. The gift status machine is enforced by code and by a trigger.
