# 0040. Wording changes after the review

Status: Accepted, 2026-12-06 (D46; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

"Kept as new gift" changed no books; the card wording said retries would not happen; one-time bank gifts record no authorization of ours (contract-gaps 83, 88, 89).

## Decision

Decisions 36-38: `kept_as_new_gift` is removed (contract and CHECK) until a flow makes a real gift; one-time bank gifts rely on the processor's mandate wording, flagged for the attorney; the card authorization says a declined card is tried up to three more times, within 10 days of the date it was due (the scheduler's `RETRY_EXPIRES_AFTER`; the lead's choice at the integration, since "over five days" would have been untrue of rules that retry 1, 3 and 5 days after each failure). At the integration the bank authorization gained the same sentence for a debit refused for want of money (up to two more times, within 10 days). All wording stays DRAFT.

## Consequences

The attorney and the church approve before real money.
