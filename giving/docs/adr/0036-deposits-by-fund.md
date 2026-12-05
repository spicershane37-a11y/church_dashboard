# 0036. Deposits shown by fund

Status: Accepted, 2026-12-06 (D42; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

Deposit lines with individual amounts undid small-group hiding (review authz F2, blocker).

## Decision

Decision 13 (`contracts.authz.DepositsApi`): a deposit is shown as gross by fund, fees and corrections, never gift by gift and never with names or giver ids; funds from fewer than the threshold of givers in that payout are merged into "other funds". Individual lines (`VIEW_DEPOSIT_LINES`) are the steward's only, with a reason and a fresh code, logged first. Officers may acknowledge a processor line or payout status change the books cannot explain, with a code, a sealed note and a fresh code, audited (decision 8; `payout_lines.ack_*`, `payout_status_changes`).

## Consequences

The bookkeeper loses per-line amounts; reconciliation itself still checks every line to the cent.
