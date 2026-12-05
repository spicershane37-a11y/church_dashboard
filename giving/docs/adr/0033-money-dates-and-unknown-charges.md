# 0033. Money and dates after the review

Status: Accepted, 2026-12-06 (D39; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

The ledger dated card gifts by when we handled the message (review ledger H1); the resolver turned "not found after 20 hours" into a new charge, so a clock skew of a minute could charge twice (review scheduler B1); a run for a past date caught up missed gifts (H1); retries had no age limit (M1); late failures had two owners (webhooks F6).

## Decision

Decisions 1-11: a gift's date is the processor's time of success (`PaymentFacts.succeeded_at`); the amount taken must equal the gift's total (`PaymentFacts.amount_cents`); a lookup reaches 48 hours either side of our clock (`LOOKUP_SLACK`) and "not found" is `NEVER_CONFIRMED`: failed, never retried automatically, giver and officers told; the scheduler runs only for today; a missed gift is charged at most 3 days late from the real date; a failed gift waiting for a retry expires 10 days after its due date (`RETRY_EXPIRES_AFTER`); `SchedulerApi.record_failure` is the single owner of late-failure rules; checkout makes one processor customer per giver under a lock, starts in two transactions and records money first; deposits match only exact amounts; the rate check locks its row and ignores gifts under 500 cents; fee rates are capped (5% + 100 c card, 2% and a 1,000 c cap bank); statements wait for unsettled gifts, are re-issued on any correction, and are never abandoned.

## Consequences

Replaces the "not found means never sent" half of note 0027. Some gifts that were never charged will now not be retried automatically; a person may re-run them. Card retry wording changes to match (note 0040).
