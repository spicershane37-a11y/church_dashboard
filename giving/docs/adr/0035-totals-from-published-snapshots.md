# 0035. Totals only from published snapshots of one standard breakdown

Status: Accepted, 2026-12-06 (D41; `build-notes/DECISIONS-AFTER-REVIEW.md`). **Amended by
0042**: totals now count only money paid out in deposits, by the deposit's date, published
monthly by default; the "recorded" date and the "k givers changed" trigger below no longer
describe the program.

## Context

`view_totals` accepted any caller-built tree, so two reads of overlapping periods, or the same period twice, revealed one giver by subtraction (review authz F1, blocker); lower-bound counts made one tree unsafe (F3).

## Decision

Decision 12, designed in `contracts.authz.TotalsApi`. There is one breakdown per church: fund by calendar month in the church's zone, rolled up to quarter and year, and all funds together for the year only (all funds by month or quarter would form a second hierarchy over the same gifts, outside the proof); figures are net cents counted by the date they were **recorded** (`LedgerApi.breakdown`), so a month stops changing once it ends. Screens show only **published snapshots** (`totals_snapshots`, `totals_snapshot_cells`). A snapshot is published only when at least k (the church's threshold) distinct givers have something recorded since the previous one (exact count). A cell is shown in snapshot n only if (1) the snapshot's own tree passes complementary small-group hiding with exact giver sets at every node, (2) the change tree from snapshot n-1 (with each cell's exact set of givers who changed it) passes the same rule, an unchanged cell counting as safe, and (3) it was shown in snapshot n-1 of the same year.

**Why no difference between shown figures isolates fewer than k givers.** By (3) every cell shown in n was shown in all earlier snapshots of the year, so the figures a viewer can see from snapshots 1..n are exactly the sums of each window's change restricted to shown cells. The windows cover disjoint sets of recorded gifts and corrections, so they are independent unknowns: a linear combination of shown figures reveals a quantity about a group of givers only if, in every window where that group changed something, the group's part is derivable from that window's shown changes, which rule (2) refuses for a group under k. Rule (1) gives the same guarantee for one snapshot read alone, and the publication rule keeps the all-funds year figure meaningful.

## Consequences

The cost is visibility: a fund that ever changes by fewer than k givers in one window has its current cells hidden for the rest of the year. The year's all-funds total is always shown. Snapshots and their cells are append-only; no giver ids or counts are stored with them. Replaces the "caller builds the tree" part of P10's Phase 1 design (`authz.totals`): the public `protect_totals` is gone; the hiding is the private `authz.totals._protect`, reachable only through `Totals.publish_snapshot` and `Totals.view_totals`.
