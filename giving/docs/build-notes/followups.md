# Follow-ups after the join (hand-back)

Builder: the follow-ups builder, 2026-12-06, in its own worktree (branch
`worktree-agent-ac5da6955f5c900c4`), reset to `8ad789d` (the join's hand-back) before any
work. Not pushed, not merged, no pull request. No real Stripe account was touched and no
email was sent. Inputs: `join-web-ops.md` (its section 5 and 7 lists are the work list),
`DECISIONS-AFTER-REVIEW.md` (R1 to R7, decisions 12 and 13), `fix-authz-audit.md` (the
totals oracle), `docs/giving/BUILD.md` section 2, `docs/giving/PLAN.md` part 5, and the
lead's eight decisions in the brief. I own migration `0006`; `CHANGELOG.md` is untouched
(suggested entry in section 8). Own PostgreSQL on port 5583 (`/tmp/followups-pg`) for
day-to-day runs; the final check ran on a fresh throwaway cluster (section 7).

## 1. Commits

| Commit | What |
|---|---|
| `32a7440` | migration 0006 part 1: the database refuses a live schedule on an archived fund, and archiving a fund with live schedules (item 5) |
| `2b3fbc4` | `verify-with-stripe.md` item 27; webhooks during a flood in `docs/self-host/run.md` (items 7, 8) |
| `ba51622` | checkout: a completed page whose payment already failed follows cancel-first (item 3) |
| `deca5e5` | the `held_payments` job and release of a held item at once on a final event (item 4) |
| `40d3676` | R6: the webhooks tests use the real `CheckoutService`; checkout's unit tests the shared strict outbox and stuck items (item 6) |
| `6eeac55` | deposits: splits decided once with complementary hiding, corrections folded; migration 0006 part 2; the oracle (items 1, 2) |
| `2f9500e` | deposits: rule 1 checks each fund on its own (found by soaking the oracle) |
| `ccd52b0` | the end-to-end tester's three deposit leaks (section 2a); `DepositView.to_explain` |
| `6efbd68` | deposits: rules 2 and 3 also over each whole window (found by soaking) |
| `12f6fae` | a test for a hand-hidden decision (coverage) |
| (this) | this note |

## 2. Each item

### Item 1. Blind giving: the fund of a deposit by difference with the totals

**What I found first (please read).** The lead's rule ("the hidden deposits of one
published-totals period together come from at least *k* givers, or are all of them") is
necessary but not enough, for three reasons the oracle showed on small worlds:

1. **Per fund.** The totals show each fund separately. If the hidden deposits of a period
   come from three givers but only one of them gave to fund X, then fund X's total less the
   shown rows of fund X is that one giver's gift to X.
2. **Windows, not months.** The totals screen is a series of *snapshots* (the daily job
   publishes one whenever *k* new givers have given). Anyone who looks every day sees each
   fund-month's change between two snapshots. Payouts are cut at other times (the
   processor's day), so a deposit usually **straddles two snapshot windows**, and its part
   in each window can be worked out from the window's change and the other deposits.
3. **Corrections apart and gross rows.** A shown deposit's fund row is gross; the totals
   are net of refunds. Row less the fund's change is that fund's refunds in the deposit.

So the rule as built is the lead's, taken window by window and fund by fund, with two more
conditions. It lives in `authz/deposits.py` (`plan_splits`, pure; `Deposits.decide_splits`
reads the books and stores the answers) and the module docstring states it in full.

**The hiding rule exactly as built.** *k* is the church's `small_group_threshold`.

* *Entries*: every gift's move to `succeeded` and every adjustment (refund, dispute,
  return and their reversals), as the totals count them. Each lies in one **cell**: the
  published snapshot window its recorded time falls in (between two watermarks of its year)
  and its month in the church's zone. Not yet published: no cell.
* A window is **settled** once every entry in it is on a pulled payout.
* A payout is **ready** when it is `paid`, every charge and correction line on it is one of
  the ledger's entries (no unknown charge, no unlinked refund), and every one of its entries
  lies in a published, settled window.
* Each payout's split is decided **once** and stored in `deposit_splits` (migration 0006,
  append-only, row-level security ENABLED and FORCED, the tenant policy; only select and
  insert granted). Sticky both ways. Until decided, and when decided hidden, the deposit
  is shown **total only** (arrival date and amount).
* Ready payouts are decided in order: most givers first, ties by payout id (so the smallest
  are hidden first, the lead's order). One is shown only if, counting it and every split
  shown before as shown:
  1. *its rows hold no small part*: each fund's part of it (its gifts, and its corrections
     when folded), cut by cell, comes from at least *k* distinct givers; when its
     corrections are shown apart, they too come from at least *k* givers in each cell,
     together and fund by fund (a gross row less the fund's net total is the fund's
     corrections), unless a fund has none. So a shown deposit never has an "other funds"
     row: the totals show each fund, and a fund's part of a merged row came out by
     difference (found by soaking the oracle; example `MERGED`);
  2. *the rest of each cell it touches is no small group*: the cell's entries (all funds)
     not in a shown split come from at least *k* givers, or there are none; and the same
     for each whole window it touches (the totals' quarter and year figures add a window's
     months together; found by soaking the oracle, example `WINDOW`);
  3. *nor fund by fund*: the cell's (and the window's) entries of one fund not in a shown
     split, leaving out hidden deposits lying wholly inside that fund-cell (or fund-window:
     their bank amount is already that part), come from at least *k* givers, or none.

  Otherwise it is hidden for good. The threshold used is stored with the decision, and the
  view merges funds by it (a later change of threshold never reshapes a shown split).
* Run by the totals job right after it publishes (a window may now be published) and by the
  payouts job right after the pull (a window may now be settled), each in the church's own
  transaction (`ops.jobs.decide_deposit_splits`).
* "A split once shown is taken into account before publishing anything later": by
  construction, every entry of a shown split lies in an already published window, so no
  later snapshot covers it; the planner sees every earlier decision.

**The screen.** The deposit page (an existing template, not a new screen) now says "Here
only its total is shown, as the bank shows it. A deposit is shown by fund once the totals of
its gifts are published, and only if that cannot tell what fewer than *k* givers gave,
alone or with the other deposits." Wording DRAFT.

**What the oracle proves** (`tests/property/authz/test_authz_deposits_oracle.py`). Written
independently of `authz.deposits`: it runs the totals publisher and the planner run after
run as the jobs do, then reads only the *shape* of what was shown (which funds a row names,
whether corrections are apart) and builds by itself which entries each figure covers,
checking each amount is that sum. Every gift and every refund is its own unknown. Figures:
every shown cell of every published snapshot, every deposit's bank amount (fee taken as
known from the gross, which only helps the viewer), and every shown deposit's rows and
corrections. Two ways of knowing: *known structure* (the viewer knows each gift's giver,
fund, time and payout) and *fund-blind* (the viewer knows giver, time and payout but not the
fund: each entry is one unknown per fund, which catches "the lone gift went to fund X" even
when its whole amount is a bank amount). Exact integer and rational rank; a group of *k*-1
givers stands for its subsets.

* **Property 1, every world, both models:** no group of fewer than *k* givers is isolated by
  everything shown beyond what **the published totals and the bank amounts together**
  isolate. In words: the deposits screen adds nothing about a small group.
* **Property 2, every world in which every entry is paid out and each payout lies in one
  cell, fund-blind:** nothing is isolated beyond what **the totals alone or the bank amounts
  alone** isolate.
* Worlds: 1,500 derandomized Hypothesis worlds (up to 8 givers, 3 funds, 3 runs, 3
  payouts, refunds, payouts that straddle runs, entries never paid out; thresholds 3 and
  4) plus four worked examples; and an enumerated family for 1, 2, 3, 4 and 5 givers (*k*-2
  to *k*+2 for *k* = 3: one gift each, one or two funds, every split into up to three
  payouts, with and without a refund, one run and two runs), 3,510 worlds. Soaked outside
  the suite: 25,000 random (not derandomized) worlds of both generators on the final rule,
  no failure (`/tmp/claude-0/s/782697927357/scratchpad/followups/oracle_soak.py`; earlier
  soaks are what found the gaps below).
* The oracle is shown to bite: under the join's design (every deposit from *k* givers shown,
  corrections apart) it finds the lone gift's fund (fund-blind), the lone refund and the
  per-fund remainder (known structure); brute force over every sum and difference of the
  figure vectors confirms each is a real sum or difference not given by the totals and
  banks alone (`test_the_rank_test_agrees_with_enumerating_every_sum_and_difference`). It
  found three real gaps during the build, all closed: the per-fund corrections when shown
  apart and the merged "other funds" row (rule 1), and whole windows (rules 2 and 3).

**What remains inferable (for the lead to report honestly).**

1. **The bank amount of every deposit.** Shown on the screen and on the bank statement. A
   one-gift deposit's amount is that gift's gross less the published fee: its amount, and
   from the fee formula whether it was card or bank and whether the fee was covered. This is
   inherent.
2. **What the totals snapshots and the bank amounts give together, without the deposits
   screen** (property 1 allows it; it is not the deposits screen's to close):
   * *a deposit's part in a window*: a deposit that straddles two snapshot windows, less the
     change of one window, can leave its part in the other; with daily snapshots and daily
     payouts this is the usual case, and a part can be one gift;
   * *money not yet paid out*: a window's change less the bank amounts of its deposits;
   * *known structure*: a fund-month change less the bank amount of a one-gift deposit the
     viewer knows went to that fund gives the other givers' sum.

   Closing these needs a totals decision, not a deposits one: for example publishing
   snapshots only at payout cut-offs, or less often (monthly), or not showing deposit amounts
   to roles that see the totals (the treasurer sees the bank anyway). **For the lead.**
3. **Inequalities.** The oracle proves sums and differences only. Amounts are never
   negative: if the hidden deposits of a cell add up exactly to one fund's remainder, each
   gave only to that fund. Not covered.
4. **That a deposit is total only** says little: it is so while its window is not published
   or settled, and for good when its split would tell on a small group, alone or with its
   neighbours; the screen does not say which.
5. **Fees** shown with a split hint at how many card and bank gifts it holds (not amounts).
6. **The model's own assumptions**: small worlds only; the viewer is assumed to know which
   payout holds which gift and when each was recorded (stronger than real); totals entries
   are placed in windows by their recorded time, as the totals module does (an entry
   committed after a snapshot with a recorded time before its watermark would fall outside
   the window the totals proof assumes; pre-existing, totals side, not seen in practice).
7. **Usability cost.** A deposit is shown by fund only if each of its parts per window and
   month has *k* givers. A small church with daily snapshots will see most deposits total
   only. The bookkeeper's fund split then comes from the monthly totals. Flagged.

### 2a. The end-to-end tester's three deposit leaks (lead addition)

1. **Fund inference** (givers 1-3 day 1 and 5-7 day 3 shown by fund, giver 4 alone day 2
   total only, then a snapshot): named `TESTER` in the oracle (the church has a second fund,
   which is what makes the fund secret). Under the join's design the oracle finds giver 4's
   money in fund 0 exactly (fund-blind); under ours the day-2 deposit is hidden and so is a
   neighbour (the last big deposit by id), so each fund's total less the shown rows is two
   deposits' money together: `test_the_end_to_end_testers_fund_inference_is_closed`.
   Inequality reasoning (amounts never negative, plausible amounts) is outside the proof.
2. **"Not yet explained" = a second payment** (two tabs): a payout holding a charge or
   correction line that is no recorded gift or correction is **never ready**, so it is shown
   total only. Its screen now shows only a flag ("Something in this deposit is not explained
   yet", `DepositView.to_explain`, from the payout's `mismatch` state), never an amount; the
   steward's logged lines path is unchanged. A shown split's "not yet explained" can then
   hold only lines that are no giver's money (reserves, the processor's own adjustments,
   lump fees). The lines-to-explain list already lists only `NOT_A_GIFT` categories and the
   changes list shows no amounts (`test_a_payment_that_is_no_gift_is_not_shown_to_officers`
   now also checks the deposit page). The oracle models such a payment (`DUPLICATE`, and at
   random): the unexplained figure is in its set of visible figures, and under the join's
   design it alone isolates the giver. **Inherent and flagged:** once every gift of a window
   is paid out, the deposit's bank amount less the window's total still gives the duplicate
   (totals plus bank amounts, section 2 item 1 point 2).
3. **A refund shown whole under "Refunds and corrections"**: item 2 below (`REFUND`).

### Item 2. Corrections in a large deposit

Folded into the hiding rule (rule 1). A shown deposit's corrections are shown apart only
when they come from at least *k* givers **and** each fund row's own corrections do too, cut
by cell (found by the oracle: with corrections apart, a gross row less the fund's net total
is that row's corrections). Otherwise each correction is folded into its fund's row (rows
are then net of corrections, like the totals) and `corrections_cents` is `None`; the screen
says "Included in the funds above". An officer-acknowledged line (no giver's money) still
shows in the corrections figure. Figures always add up to the amount. Covered by the
oracle (`REFUND` example: caught under the join's design, safe under ours) and by
`test_authz_deposits.py::test_corrections_from_few_givers_are_folded_into_their_funds`.

### Item 3. A completed hosted page whose payment already failed

`CheckoutService._complete_payment` now reads the payment first and refuses "not ready"
(decision 33) only while the payment **waits on the giver** (`requires_action`). A page
whose payment failed follows the cancel-first rule directly, on every path: the return page
and the sweep cancel with no transaction open (`_gather`), the webhook's read-ahead cancels
(`EventApplier._read_ahead`). Canceled: the gift is closed failed, the attempt freed, the
giver told, no alert, no sweep failure. Not confirmed: held (blocking, alerted, listed).
Money taken at the cancel: recorded (R4). Also fixed on the way: a stale "not ready" page
read with a payment that took the money after all is recorded, not refused (R4).
Tests: `tests/integration/checkout/test_checkout_failed_page.py` (new section, by event, by
return page and by sweep; real stack, R6), `tests/unit/checkout/test_checkout_complete.py`.

### Item 4. Retrying the cancel of held payments

* New job `held_payments` (`ops/jobs.py`, hourly, churches ever active) calls
  `WebhookService.settle_held` (contract `WebhookApi.settle_held`). Each held item is asked
  about at the next run after it was held, then once a day (`StuckItemsApi.due_again`: an
  item's code is `cancel_not_confirmed` until the retry looked, then `cancel_retried` with
  its time; `HELD_RETRY_EVERY` one day).
* Per item, in its own transactions (R2): read the attempt; if no longer blocking, release;
  bind the account (committed); **with no transaction open** (R5) read the payment, and if
  it has taken no money (`failed` or `requires_action`) cancel it; then apply what the
  processor answered exactly as a payment event would be applied
  (`EventApplier.apply_payment`, the same rules, no event id). Canceled: the attempt is
  closed failed (freeing the gift); succeeded or processing: the money is recorded (R4);
  still failed: stays held, marked retried, alerted daily by the self-check (R1). It never
  creates a charge (only reads and cancels; a test counts attempts).
* An attempt held while still `processing` (a bank debit whose failure could not be shown
  canceled) was never closed by a later `payment_intent.canceled` before: it now fails as
  any late failure does, through the scheduler's `record_failure` (decision 7).
* **Release at once:** every payment event (and every retry) that leaves a held attempt
  final resolves its item immediately (`EventApplier._release_if_final`); the daily
  self-check's `release_held` stays as the backstop.
* Tests: `tests/integration/checkout/test_checkout_held_retry.py` (real stack),
  `tests/integration/webhooks/test_webhooks_held_retry.py`, `tests/ops/test_jobs_followups.py`.

### Item 5. The fund archive race

Migration 0006 part 1: `schedules_fund_guard` (before insert, or update of status or fund)
refuses a schedule that becomes live (written live, moved to live from `cancelled`/`blocked`,
or moved to another fund while live) on an archived fund, after locking the fund row
`FOR SHARE`; `funds_archive_guard` refuses archiving a fund while a live schedule names it
(the update holds the row lock). Whichever writes second waits for the first and then sees
it (the program's READ COMMITTED; under REPEATABLE READ the race would return, flagged in
the migration's comment). Tests: `tests/integration/test_migration_0006_funds.py`, including
two transactions at the same moment in both orders. A ledger test that set a fund archived
under a live schedule (the pre-decision-34 state) now does so as a database administrator
with triggers off. **Not done:** the scheduler and checkout do not translate this trigger's
refusal into a plain `Conflict`; the losing request of the race gets the error page (safe).

### Item 6. R6: hand-made stand-ins

* `tests/integration/webhooks`: `FakeCheckout` is gone; the world builds P05's real
  `CheckoutService` with the same neighbours (real ledger, scheduler, givers, tenancy). All
  165 webhooks tests pass on it; the two that spied on `FakeCheckout.calls` now check the
  receipt P05 itself queues.
* `tests/unit/checkout`: the outbox is the shared `StrictOutbox` and the stuck items the new
  shared `StrictStuck` (`tests/fixtures/strict.py`: the real writer's rules, `due_again`
  included). The unit provider no longer takes "ready" as a free setting: it maps readiness
  as P04 maps a Stripe session (payment mode: the payment succeeded or processing, read now;
  set-up mode: the set-up succeeded).
* **What the stricter tests revealed:** the old unit world could complete a page whose
  payment waited on the giver as "ready", which Stripe never answers; with the real mapping
  that page is refused "not ready" (test changed to say so), and the stale-read case of item
  3 appeared (money refused on an old read; fixed).
* **Still hand-made** (no database in a unit test): the unit checkout's ledger, scheduler,
  givers, tenancy and provider fakes. Their rules are the contracts' (transitions,
  `check_reason`, the outbox key), and the behaviour across packages runs on the real stack
  in `tests/integration/checkout`. Moving the 280 unit tests onto the database was not done.

### Item 7. `verify-with-stripe.md` item 27

Added: cancelling the PaymentIntent of a **completed Checkout Session** whose payment then
failed, used by items 3 and 4. I flag that Stripe's documentation is understood to say a
PaymentIntent created by Checkout cannot be canceled directly (the session is expired
instead, and a completed one cannot be): if so, the cancel is refused, the intent is read
back still failed and the attempt stays **held** (no retry, alerted daily) for an officer.
Noise, not a double charge. Marked `# VERIFY-WITH-STRIPE: 27` at `StripeProvider.cancel_payment`;
the test asserting the item count now expects 27.

### Item 8. Webhook flood; names on the people screen

Documented in `docs/self-host/run.md` ("Webhooks during a flood"): signed posts get 429 too
while a limit is full; Stripe retries and the hourly catch-up fills gaps; what an operator
does. Names with `MANAGE_USERS`: confirmed by the lead, no change.

## 3. Removal proofs (R7)

Runner `/tmp/claude-0/s/782697927357/scratchpad/followups/mut/run.py` on a scratch copy
of `giving/` (`/tmp/claude-0/s/782697927357/scratchpad/followups/copy/giving`), one textual
change at a time, the named tests (`-x`), the file restored. Results:
`/tmp/claude-0/s/782697927357/scratchpad/followups/mut/proofs-run1.txt` to `proofs-run4.txt`.
**31 removals: 30 caught, 1 (D5) deleted as redundant.**

| # | Protection removed | Result |
|---|---|---|
| F1 | db: a schedule may become live on an archived fund | caught |
| F2 | db: a fund with live schedules may be archived | caught |
| F3 | db: the schedule's check does not lock the fund row | caught (the race test) |
| F4 | db: a re-activated or moved schedule is not checked | caught |
| C1 | checkout: a completed page whose payment failed is refused "not ready" again | caught |
| C2 | checkout: money taken after a stale "not ready" read is refused | caught |
| H1 | held: the retry never cancels | caught |
| H2 | held: a final event does not release the item at once | caught |
| H3 | held: every item asked about every run (not once a day) | caught |
| H4 | held: an item resolved although its attempt still blocks | caught |
| H5 | held: a debit held while processing is never closed once canceled | caught |
| H6 | held: an attempt naming no payment is released unasked | caught |
| D1 | deposits: rule 2 (all funds of a cell) not applied | caught |
| D2 | deposits: rule 3 (each fund of a cell) not applied | caught |
| D3 | deposits: rule 1 not cut by cell | caught |
| D4 | deposits: each fund's own corrections not checked when shown apart | caught (run 2) |
| D5 | deposits: corrections apart from fewer than *k* givers (the separate count) | **survived; deleted as redundant**: rule 1 already asks the corrections to come from *k* givers in each cell, so in all |
| D15 | deposits: rule 1 checks a deposit's funds together, not each fund | caught |
| D6 | deposits: a window with money not paid out does not wait | caught |
| D7 | deposits: a decided split is decided again | caught |
| D8 | deposits: an undecided deposit is shown by fund | caught |
| D9 | deposits: the view merges by today's threshold, not the decided one | caught (run 2; run 1's text did not match after formatting) |
| D10 | deposits: entries of unpublished windows count as ready | caught |
| D11 | deposits: a payout with money the ledger does not hold counts as ready | caught |
| D12 | deposits: corrections not folded when not shown apart | caught |
| D13 | jobs: the totals job does not decide deposits | caught |
| D14 | jobs: the payouts job does not decide deposits | caught |
| D17 | deposits: rules 2 and 3 not taken over whole windows | caught (run 4) |
| D16 | deposits: a mismatched deposit shows no flag (total-only view) | caught (run 3) |

Not proved by removal: item 6 (test stand-ins), item 7 and 8 (documents).

## 4. Shared problems (not mine to fix, or for the lead)

1. **Totals and bank amounts together** (item 1, "what remains inferable" point 2): a
   totals-side decision.
2. **The losing request of the archive race** gets a database error page rather than plain
   words (item 5).
3. **`providers/fake.py` maps set-up readiness from the method's verification**, while the
   Stripe mapping uses the SetupIntent's status (they differ for a bank account awaiting
   micro-deposits on a set-up that succeeded). The unit fake now follows Stripe. P04.
4. **Flaky test seen once, before any change of mine**:
   `tests/integration/checkout/test_checkout_flows.py::test_the_return_page_holds_no_connection_while_the_processor_is_asked[True]`
   compares pool counts that can move under it; it passed alone and in the full runs.
5. **Migration numbering**: the web builder may add `0007`; `tests/ops/test_cli.py` now
   follows the migration files, so it will not need editing for it.
6. **`StuckItemsApi` and `DepositsApi` grew a method each** (`due_again`,
   `decide_splits`), and `WebhookApi` one (`settle_held`): contract files, edited here.

## 5. Not done, and why

* Moving checkout's unit tests onto the real neighbours (item 6, section above).
* Translating the archive trigger's refusal into a plain message (item 5).
* The totals-plus-bank inference (item 1, point 2): needs a lead decision.
* No new web screen (another builder's).

## 6. How to run

```
cd giving
.venv/bin/pytest -q tests/property/authz/test_authz_deposits_oracle.py \
  tests/integration/authz/test_authz_deposit_splits.py tests/integration/test_migration_0006_funds.py \
  tests/integration/checkout/test_checkout_failed_page.py tests/integration/checkout/test_checkout_held_retry.py \
  tests/integration/webhooks/test_webhooks_held_retry.py tests/ops/test_jobs_followups.py
```

## 7. Checks

`bash scripts/check.sh` at `12f6fae` (code identical to this note's commit), on a fresh
throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format (465 files),
`mypy --strict src` (149 files), bandit and pip-audit (no known vulnerabilities) clean;
**4998 passed** (4936 at the start), line and branch coverage **100.00%** (14951
statements, 3400 branches, none missed); `core/` and `db/` 100% on their own; "All checks
passed.", exit 0, 9 min 42 s. No xfail or skip added. The deposits oracle takes about 90 s
of that (the rational null spaces of property 2).

## 8. Suggested CHANGELOG entry

> **Follow-ups after the join.** A deposit is shown by fund only once the totals of its gifts
> are published and every gift of that period is paid out, and only if neither it nor what
> stays hidden around it, window by window and fund by fund, comes from fewer givers than the
> church's threshold; the decision is stored and never changes. Refunds in a deposit are
> shown apart only when they come from enough givers; otherwise they are counted in their
> funds. A completed giving page whose payment already failed is canceled at the processor
> and closed (no officer alert); payments held because a cancel was not confirmed are asked
> about again (at the next hourly run, then daily) and released the moment they are final.
> The database refuses a repeating gift on an archived fund and archiving a fund with live
> repeating gifts (migration 0006). Operators: a webhook flood also delays the processor's
> signed posts (`docs/self-host/run.md`). To verify with Stripe: cancelling the payment of a
> completed Checkout page (item 27).
