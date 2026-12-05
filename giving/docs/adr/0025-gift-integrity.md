# 0025. Recurring set-up order, one open attempt, giver-scoped references

Status: Accepted, 2026-12-05 (D28, D29, D30). Phase 0 review B5, B6, B7, M2, M3, M13, L1.
Extends note 0020 items 6, 7 and 11.

## Context

A recurring gift could not be recorded in the order the flow happens; a second attempt
could be started while one was open (two keys, two charges); a gift's amount could change
after money was asked for; and within a church a schedule could use another giver's card.

## Decision

- Schedules start `pending_setup` without method or authorization. The first gift, if taken
  now, is linked with `due_date = start_date`, so the date can never be charged again.
  Active needs the schedule's own unrevoked authorization for an active method.
- At most one open attempt per gift (partial unique index). Each attempt records the amount
  asked (the gift's total), its kind and its processor account. A gift's money, fund and
  giver freeze when it leaves `created`; how it was paid freezes at success; its method
  cannot change while a charge is in flight.
- `gift_events` are numbered per gift and must follow one another; at commit a gift's
  status equals its latest event.
- Payment methods, authorizations and schedules are referenced with `(tenant_id, giver_id,
  id)` keys, so a row can only name its own giver's rows. Uniqueness is per church.

## Consequences

The ledger (P03) must write the event in the same transaction as every status change; the
database refuses otherwise.
