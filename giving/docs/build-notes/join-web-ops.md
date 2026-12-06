# Join of I1-web and I1-ops (hand-back)

Builder: the join builder, 2026-12-06, in the main checkout on `claude/inspiring-gates-79ar6p`
(no worktree, not pushed, no pull request). Started from `dd647ec` (both branches merged as
text). Inputs: `i1-web.md`, `i1-ops.md`, `DECISIONS-AFTER-REVIEW.md` (R1 to R7),
`docs/giving/BUILD.md` section 2. No real Stripe account was touched and no email was sent.

## 1. What broke on combination

Static checks (ruff, format, `mypy --strict`) passed on the merged text. The suite did not:

* **4 web tests** read refusals as the old `denied` subject (`test_church_money` x2,
  `test_church_people` x2). I1-ops made a refusal its own action, `access.denied {action,
  deny_reason}` with the resource as subject (migration 0004). The tests now read refusals
  through `Site.audited(action)` (`tests/web/support.py`), which shows a refusal as
  `denied:<reason>` and checks the subject and reason code as before: no assertion dropped.
* Nothing else failed: the web wiring already passed `WebhookService(scheduler=)` and
  `AuthService(vault=)`, nothing in ops called `complete_from_return`, and the web never
  implemented `PaymentProvider`.
* **Not failures but duplicates**: two composition roots (`web/wiring.py`, `ops/compose.py`)
  and two settings readers (`web/settings.py`, `ops/settings.py`), and `core/config.py`
  did not know the web's variables (item 2).
* The ops tests `test_cli` (applied migrations) and `test_health` (a "future" migration
  named `0005`) assumed four migrations; they now follow the migration files (item 4 adds
  `0005`).

## 2. Commits

| Commit | What |
|---|---|
| `7d0fe17` | one composition root and one settings module; web tests read `access.denied` |
| `7c83936` | checkout cancels before it closes an attempt as failed; held attempts are stuck items (migration 0005) |
| `9e0ac5f` | `LedgerApi.archive_fund` refuses a fund with live repeating gifts |
| `e93e053` | a deposit from fewer givers than the threshold shows its bank total only |
| `c5a6438` | the paid-twice test world completes its gift (item 9) |
| `d1927d2` | readiness from ops health, the off-switch screen, unsigned-only webhook limits |
| `d0b7bdc` | the screens read through their owners' APIs; `web/reads.py` removed |
| `af73748` | docs: contracts, checkout note, run instructions, CHANGELOG |
| (this) | this note |

## 3. Each item

### Item 1. The full check

Passes: see section 6.

### Item 2. One composition root, one settings module

* `web/wiring.py` and `web/settings.py` are deleted. `web.app.create_app(services, settings)`
  takes `ops.compose.Services` and `ops.settings.Settings`; `create_app_from_env` calls
  `load_settings` and `open_services(settings, web_workers=settings.web_threads,
  job_workers=settings.job_workers)`. The command line already used `open_services`.
* `ops.settings.Settings` gains `web_threads` (default 40), `job_workers` (default 0) and
  `origin`; `GIVING_PUBLIC_BASE_URL` now also refuses a path (the web needs a bare origin
  for its form check; the ops version allowed `https://host/x`). `GIVING_WEB_THREADS` and
  `GIVING_JOB_WORKERS` are in `core.config.KNOWN_VARIABLES`, once each.
* `ops.compose.rotation_lists(auth)` is the one list of resealers and reindexers, used by
  `build_services` and by the web tests' `services_of(stack)`.
* Compared with `tests/fixtures/real_stack.py` by the existing
  `tests/ops/test_settings_and_compose.py::test_the_wiring_is_the_tests_real_stack`; and
  `tests/web/test_web_units.py::test_the_program_starts_from_its_environment` asserts the
  web process's services are `ops.compose.Services`.
* Tests removed with the code they tested: the web's `PoolSlugs` test (its twin,
  `TenancySlugs`, is tested in `tests/ops`). The web settings tests were rewritten against
  `load_settings` with the same cases plus one (`GIVING_JOB_WORKERS=1.5`).

### Item 3. Checkout: cancel before an attempt is closed as failed

`CheckoutService._record_money` no longer closes an attempt `failed` on a `failed`
payment. Rule, as in the scheduler and webhooks: **an attempt is closed `failed` only once
its processor payment is final and took no money.**

* Where the payment is read with no transaction open, a `failed` payment is canceled first
  (`_final_unless_held`): the return page and the sweep (`_gather`), and the webhook's
  read-ahead (`EventApplier._read_ahead` asks the service for a `("cancel", ref)` fetch,
  the mechanism I1-ops built). Checkout is then handed the state after the cancel:
  `canceled` closes the attempt `failed` (final); `succeeded`/`processing` is recorded as
  money (R4).
* A payment still `failed` at `_record_money` (the cancel was not confirmed, or the payment
  was read inside a transaction, `complete_checkout` without a read-ahead, where the
  processor is never asked to cancel, R5) **holds** the attempt (`_hold`): attempt
  `requires_action` carrying the payment (it blocks a new attempt, ledger M2, and follows
  the payment once more), gift `failed`, giver told (`gift_failed`), officers alerted
  (`item_set_aside`, subject the attempt) and the attempt listed as set aside (item 4).
  Nothing retries it (R3).
* `_mismatch` became `_fits`, returning the attempt when the payment fits, so
  `_record_money` takes a non-optional attempt (no dead branch).
* **Finding while testing:** with Stripe's mapping (and the Fake's), a completed page whose
  PaymentIntent has failed reads `method_ready = False`, so checkout refuses it with
  `METHOD_NOT_READY` before `_record_money`. The case ops flagged is reached only in the
  window between reading the page (still processing, ready) and reading its payment (failed
  by then); the tests make the debit fail in exactly that window. The common case (the debit
  failed before the page is read) is closed by the `payment_intent.payment_failed` event
  through the webhooks rule (cancel first); until then the sweep counts the page as failing
  and sets it aside after its tries. Safe (nothing is charged) but noisy: see section 7.
* Tests: `tests/integration/checkout/test_checkout_failed_page.py` (real stack, FakeProvider,
  R6): by event and by return page, canceled closes; cancel not confirmed holds, is alerted,
  listed, counted by the self-check, and a later confirmation is recorded once and released;
  money taken at the cancel is recorded; the return page's cancel holds no connection (R5).
  `tests/unit/checkout/test_checkout_complete.py`: the old test "a payment that failed fails
  the gift" asserted the rule being removed for its `failed` case; it is replaced by "a
  failed payment read inside the transaction is held, not closed" (the `canceled` case kept),
  plus four return-page tests. The unit fake provider gained `cancel_payment`.

### Item 4. Held attempts counted by the daily self-check

* Migration **0005** adds `held_attempt` to `stuck_items.kind`; `StuckKind.HELD_ATTEMPT`,
  `HELD_ATTEMPT_CODE = "cancel_not_confirmed"`.
* `StuckItemsApi.set_aside_now` (new): an item set aside at once (no tries to count); returns
  whether it was newly set aside.
* Every place that holds an attempt now also calls it: scheduler (`charging.record`, which
  the resolver shares), webhooks (`_closed_first`, both the `requires_action` and the
  still-`processing` holds) and checkout (`_hold`). The alert is kept.
* The daily self-check first resolves held items whose attempt is no longer
  `requires_action` or `processing` (`selfcheck.release_held`), then counts every item set
  aside (`item_set_aside`, subject `held_attempt:<attempt id>`), which is an alarming finding:
  one `self_check_failed` alert a day until the payment is final. The officers' "Items that
  need a person" screen lists them (kind, attempt id, `cancel_not_confirmed`).
* Tests: `tests/integration/test_migration_0005.py`, the checkout file above, and an added
  assertion in the scheduler and webhooks hold tests.

### Item 5. A deposit from fewer givers than the threshold

**Decided:** when a payout's charge lines (those with a fund) come from fewer than the
church's `small_group_threshold` distinct givers in all, including none, officers and the
bookkeeper see it **total only** (`DepositView.total_only`): the arrival date and the payout
amount, which the bank statement shows anyway. No fund rows (merging leaves one row, the one
gift's gross), and no fees, corrections or unexplained amount (`None`): with the amount, any
of these gives the gross of the gift or of one correction. Lines with no giver count as one
between them, so the count is never above the truth. Counted are givers, not gifts (three
gifts from one giver is one giver).

Why sums and differences across deposits add nothing: a gift is in exactly one payout; a
shown deposit's fund rows split its gifts with no overlap, each from at least k givers; a
total-only deposit adds only its bank amount. So no sum or difference of deposit figures
isolates fewer than k givers beyond a bank amount.

**What an officer can still infer from a one-gift deposit (inherent; for the lead):**

1. Its **amount**: the payout is that gift's gross less the processor fee (plus or minus any
   correction in the same payout). With the published fee formula the officer can work out
   the gross, whether the fee was covered, and the method kind (card and bank fees differ).
   The bank statement shows the same amount to the bookkeeper; this cannot be hidden.
2. Its **date**: the arrival date puts the gift within the processor's payout delay (about
   two business days for cards, about four for bank debits).
3. That it came from **fewer than k givers**: withholding the split says so. With amounts
   that only one person in the congregation gives, or a day when only one gift was likely
   (a special event), a person may guess who it was.
4. Possibly its **fund**, by difference with the totals screen: if every other gift of that
   fund and month sits in deposits shown by fund, the month's published fund total minus
   those rows leaves roughly that gift (gross by payout versus net by recorded date, and
   month edges, blur it, but not reliably). Closing this needs a decision across decisions
   12 and 13 (for example, showing deposit fund rows only for months whose totals are ended
   and checked together, or not splitting any deposit whose month has a small fund cell).
5. Anyone with the processor's dashboard sees every payment anyway (outside this program).

Also not covered (flag): in a deposit from k or more givers, `corrections_cents` can be a
single refund or return: its amount is shown (not who). Tests: four total-only cases, a
higher threshold, three givers shown again (`tests/integration/authz/test_authz_deposits.py`),
`deposit_givers` (unit), and the web blind walk with one, two and three givers for each
non-steward role (`tests/web/test_blind_and_plain.py`).

### Item 6. `archive_fund` refuses live repeating gifts

`LedgerApi.archive_fund` locks the fund row and raises `Conflict` while a `pending_setup`,
`active` or `paused` schedule names it; `LedgerApi.fund_has_live_schedules` is new and the
fund screen asks it first (words instead of an error page), so the web's refusal is kept.
A schedule being written for the fund holds a key-share lock on the fund row (its foreign
key), which the archive's `for update` waits for, so it is seen. One ledger test archived a
fund under a live schedule to test gifts on an archived fund; it now sets the status directly
(that state can still exist from before decision 34). Tests: ledger (`pending_setup`, then
cancelled), scheduler (`active`, `paused`, cancelled), web (unchanged).

### Item 7. Reads through the owners' APIs

`web/reads.py` is gone. New read methods (contracts and implementations):

| Screen | Method | Owner |
|---|---|---|
| Manage My Giving | `SchedulerApi.schedules_for_giver(conn, giver_id)` -> `GiverSchedule` | P06 |
| Deposits list | `ReconcileApi.list_payouts(conn, limit=)` -> `PayoutListing` | P08 |
| Explain | `ReconcileApi.lines_to_explain`, `changes_to_explain` (`NOT_A_GIFT` moved to the contract) | P08 |
| Checklist, settings | `ProviderAccountsApi.account_statuses(conn)` -> `AccountStatus` | P04 |
| People, checklist | `RolesApi.church_users(conn, at=)` -> `ChurchUserRoles` (ids, status, roles, pending) | P10 |
| People | `AuthApi.user_names(conn, decision=, vault=)` -> names | P09 |
| Fund screen | `LedgerApi.fund_has_live_schedules` | P03 |

Each is called only after `decide` (as before). **The people screen now shows church
users' names** (never their email): `Guard.require` decides `MANAGE_USERS` (a refusal is
logged) and writes `manage_users {change: listed}` before `AuthApi.user_names` checks that very
decision with `require_decision_for` (this church, `MANAGE_USERS`, kind `user`) and opens the
names. No method returns a sealed value. Tests: `tests/integration/test_api_reads.py` (wrong
action, wrong kind, another church refused), the people, manage, deposits and explain screens.

### Item 8. Web pieces that waited on ops

* **Readiness:** `/ready` answers from `ops.health.is_ready` (new, the cheap part of
  `Health.ready`: the database answers and its migrations match), never naming a church or
  job. Test: a database whose migrations differ is "not ready".
* **Off switches:** `GET /c/<slug>/church/switches` (`OPERATE_SWITCHES`): the service-wide
  switches shown only (they stay command-line only), the church's giving, repeating-gift and
  **mail** switches turned there (`ChurchAdmin.set_church_switches` decides and audits
  `switch.church`), with decision 35's wording. The settings page shows the state and links
  to it; the home menu lists it. A post without the mail field leaves mail as it is.
* **Webhook limits:** `RateLimiter.allows` (new; counts nothing). The hook looks at both
  limits first (a full one is 429 before anything is opened or verified), verifies, and
  counts only posts that were not correctly signed (400, 404). Correctly signed posts never
  count. While a flood keeps a limit full, signed posts get 429 too (retried by the
  processor; catch-up covers gaps): the price of not verifying during a flood.

### Item 9. Paid twice: charge lines with no gift id

**The test world was wrong, not reconcile.** The web test started a gift, had the Fake pay
it twice, and pulled the payout without the giver coming back and without delivering any
event, so the gift stayed `pending` and had no payment recorded; reconcile rightly linked no
line to it. With the return page visited, the gift's own line is linked and only the second
payment's line is no gift's. The test now does that and checks both lines. (Without the
webhook, the second payment is not recorded as unmatched; it shows only as a line the books
cannot explain, which is the screen this test checks.)

### Item 10. Docs

`docs/dev/package-contracts.md` (P05 rule and the new `complete_from_return`, I1 reads and
composition, webhook limits), `docs/build-notes/checkout.md`, `CHANGELOG.md` (both builders'
entries and the join's), `docs/self-host/{install,configure,run}.md` and `docs/dev/setup.md`.
**The documented `python -m giving` did not work**: nothing is installed as a package, so it
answered "No module named giving". The docs now say to run from `giving/` with
`PYTHONPATH=src`. The commands in `setup.md` ("Run the app on your machine") were run as
written against a throwaway cluster: `setup-database` (applied 0001 to 0005), `health`
(ready), `create-church`, `invite-officer`, `uvicorn 'giving.web.app:main' --factory`
(`/ready` answered `ready`) and `run-due`.

## 4. Removal proofs (R7)

Runner `/tmp/claude-0/s/782697927357/scratchpad/join/mut/run.py` on a scratch copy of
`giving/` (`/tmp/claude-0/s/782697927357/scratchpad/join/copy/giving`), one textual change
at a time, the named tests, the file restored. Results:
`/tmp/claude-0/s/782697927357/scratchpad/join/mut/proofs-run1.txt`.

**30 removals, all caught on the first run.**

| # | Protection removed | Result |
|---|---|---|
| 1 | checkout: the return page and sweep do not cancel a failed payment | caught |
| 2 | checkout: a failed payment closes its attempt as failed again | caught |
| 3 | checkout: an unconfirmed cancel taken as a cancel | caught |
| 4 | checkout: money taken at the cancel not recorded | caught |
| 5 | checkout: a held attempt not alerted | caught |
| 6 | webhooks: the page's failed payment not canceled before checkout closes it | caught |
| 7 | checkout: a held attempt not listed as set aside | caught |
| 8 | scheduler: a held attempt not listed as set aside | caught |
| 9 | webhooks: a held attempt not listed as set aside | caught |
| 10 | self-check: a held attempt resolved while still blocking | caught |
| 11 | self-check: a final attempt still counted as held | caught |
| 12 | self-check: held attempts never released before counting | caught |
| 13 | stuck: set_aside_now reports an item already set aside as new | caught |
| 14 | db: held_attempt not an allowed stuck kind | caught |
| 15 | deposits: a small deposit shown by fund again | caught |
| 16 | deposits: gifts counted instead of givers | caught |
| 17 | deposits: a small deposit shows its fees | caught |
| 18 | ledger: a fund with live schedules archived | caught |
| 19 | ledger: a paused schedule not live | caught |
| 20 | web: the fund screen no longer asks first | caught |
| 21 | auth: names opened without a decision for this church's users | caught |
| 22 | people: the listing of names not audited | caught |
| 23 | ready: migrations not compared | caught |
| 24 | switches: the screen shown without the switch right | caught |
| 25 | switches: the church's mail switch ignored | caught |
| 26 | hooks: correctly signed posts counted | caught |
| 27 | hooks: no look before verifying | caught |
| 28 | ratelimit: the look lets one more through | caught |
| 29 | settings: a public address with a path accepted | caught |
| 30 | settings: a web thread count of 0 accepted | caught |

Not proved by removal: the single composition root and settings module are structural (the web's own files are deleted; a test asserts the web process's services are `ops.compose.Services`); the paid-twice test world (item 9) is a test fix, not a protection.

## 5. Not done, and why

* Out of scope (another builder): the second-officer step for sensitive policy changes,
  settling an unknown gift, resending a statement, the past-alerts list, the church data
  export, the authenticator QR code, end-to-end journey tests.
* Nothing retries the cancel of a held payment: officers cancel it in the processor's
  dashboard (the stuck item and the daily alert tell them). A job that retries the cancel
  would release most held attempts on its own.
* A held item is released by the next daily self-check after its payment becomes final,
  not at once.
* `docs/dev/verify-with-stripe.md` item 26 (cancel) already covers the cancel call; using it
  on the PaymentIntent of a **completed Checkout Session** is an extra assumption to check
  in Stripe test mode (not added as item 27 because the item count is asserted by a test of
  the providers package; the lead may want it listed).
* The runbooks (DRAFT) were not walked against the new switch screen.

## 6. Checks

`bash scripts/check.sh` at `af73748` (code identical to this note's commit), against a
fresh throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format (459 files),
`mypy --strict src` (149 files), bandit and pip-audit (no known vulnerabilities) clean;
**4936 passed** (4724 passed and 4 failed on the merged text before any change), line and
branch coverage **100.00%** (14669 statements, 3324 branches, none missed); `core/` and
`db/` 100% on their own; "All checks passed.", exit 0. No xfail or skip in `tests/`.
Removal proofs and day-to-day runs used a cluster on port 5571.

## 7. For the lead to decide

1. The fund of a lone gift by difference between deposits and totals (item 5, point 4).
2. Corrections in a large deposit can be one giver's refund amount (item 5).
3. A completed page whose debit already failed is refused `METHOD_NOT_READY` by checkout and
   set aside by the sweep after its tries, until the payment event closes it (item 3). It
   could instead follow the cancel-first rule directly.
4. Church users' names on the people screen to anyone with `MANAGE_USERS`, each showing
   audited (item 7): confirm.
5. Signed webhook posts refused while a flood fills a limit (item 8).
6. R6 gap seen, not changed: `tests/unit/checkout/fakes.py` and the webhooks tests'
   `FakeCheckout` are hand-made stand-ins, not from `tests/fixtures/strict.py`. The new money
   tests here run on the real stack.
7. A schedule written in the instant after a fund is archived (its creator read the fund as
   active before the archive committed) is not refused by the database; a trigger in a
   later migration would close it.
