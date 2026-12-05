# 0031. Payouts and month sign-off share one lock; a signed month is frozen

Status: Accepted, 2026-12-05 (D37). Phase 0 review H4. Extends note 0020 item 10.

## Decision

The payout, payout-line and month sign-off triggers take one per-church advisory lock, so a
payout written in another open transaction holds off the sign-off of its month. Once a
month has any sign-off, its payouts and their lines cannot be added or changed; a payout's
reference, account, amount and date never change.

## Consequences

A processor change to a signed month's payout (rare) is refused; P08 raises an officer
alert and the church decides.
