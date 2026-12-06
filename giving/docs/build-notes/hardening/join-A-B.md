# Join of hardening fixes A and B (DRAFT)

Join builder, 2026-12-06, on `claude/inspiring-gates-79ar6p` (fix A merged before; fix B
merged here, merge commit `a434acb`). Scope: the lead's items 1 to 6 of the join brief.
Removal proofs and mutants were run in copies under `/tmp/hjoin-scratch/` (never in the
repository) against a PostgreSQL 16 of its own (port 5631, data under `/tmp/hjoin-pg`).

Outcome by item: **1 done**, **2 done** (R3 F6), **3 done** (R3 F5, with the residual written
in T23), **4 done in part** (all MEDIUM gaps closed; the harness built; 4 of the 26 race
gaps closed or shown masked, the rest listed; the LOW gaps left open, counted below),
**5 done** (plain words), **6 done** (both redundant-layer pairs, each way). Final check:
see the end.

## Item 1: the merge

### Conflicts and how each was resolved

| File | Fix A | Fix B | Resolution |
|---|---|---|---|
| `docs/security-model.md` | "What the operator of a shared service can do" | a marked place for A's section and the S16 hand-over paragraph | A's section in B's place; B's S16 paragraph after it, saying it follows from A's list; `list-users` added to the commands and a bullet for the backup login |
| `notify/templates.py` (`officer_alert`) | the cancel link of an operator-added officer | the switch alert's own sentence (which, which way, who) | both: B's sentence and "About" line, then A's cancel lines |
| `ops/cli.py` (`checks`) | `record_checks` writes `operator.access` first | each church on its own, one error never hides the rest | A's record inside B's per-church `try`: a church whose access cannot be recorded is reported as an error and not checked unrecorded |
| `ops/commands.py` (`reset_authenticator`) | `operator.access` written | returns whether the contact address was told | both, in that order, in one transaction |
| `web/routes/church.py` (imports) | invite cancel, principals | live-key refusal, practice key | union |
| `tests/tenancy/test_grants.py` | `audit_macs`, `church_changes` | `master_key_checks`, `installation` | all four, and both in the append-only list |
| migrations | `0009_fix_a.sql` | `0009_placeholder_builder_a.sql` (`select 1`), `0010` | placeholder deleted; A's 0009 then B's 0010 |

One semantic conflict after the merge: B's test of a reset with no contact address emptied
the address through the program, which A's `tenant_settings_contact_guard` now refuses. The
test takes the address away as the owner instead (a church that never had one); the rule
itself is unchanged.

The merge commit's own suite: 5774 passed (no coverage), before any later change.

### Interaction tests (where A and B meet)

* **Live keys inside A's account changes** (`tests/web/test_join_interactions.py`): a live
  `rk_live_`/`sk_live_` key, or live mode asked for, is refused at once when the officer adds
  it (no account row, no change proposed, no alert); a test key whose probe says the account
  is live is never proposed; a key that turns live during the 72 hours is dropped by the job
  before it takes effect.
* **Practice mode and A's rules** (`tests/ops/test_trial.py::test_the_pretend_account_follows_the_first_account_and_second_officer_rules`):
  the church's first pretend account was its `first` change; a second pretend account is only
  proposed (another pretend account is another processor account), the proposer cannot
  approve it, and after three days of the practice jobs it is still not in use.
* **Backup and restore with A's tables** (`tests/ops/test_backup.py`): `audit_macs` and
  `church_changes` travel in the dump; `restore-check` now checks the keyed MACs (it called
  `verify_chain` without the vault) and reports a MAC that does not check
  (`test_the_restore_check_checks_the_keyed_macs_of_the_record`).
* **B's docs test covers A** (`tests/security/test_docs_match_the_program.py`): every command
  of the program is named in the guides (A's `unmatched` was not), and A's screens and rules
  are described in the screens' own words (the operator's cancel page, "Payments waiting for
  a decision", the record page's two chain heads, the proposed account change, 24 hours, 72
  hours, "at least 7 days", and the join's "Is this yours?" and "This was not me").
* **Guides**: `runbooks/officer-changing.md` (officers start after 24 hours, who can be the
  second person, the operator's recovery), new `runbooks/change-the-account.md`,
  `runbooks/monthly-check.md` (payments to explain; the record page's two lines, in its own
  words), `runbooks/giver-stop-or-change.md` (gifts in someone's name),
  `self-host/run.md` (`invite-officer`'s rule, `unmatched`, `verify-audit` checks MACs).
* `tests/separation/`: the claim routes (signed-in answer, the receipt's link page and post)
  are in both route tables; church A's data now includes a confirmed and an unconfirmed claim.
* CHANGELOG: A's and B's entries placed, and the join's.

## Item 2: gifts in someone else's name (R3 F6)

Built (`givers/claims.py`, `web/routes/claims.py`, migration 0011 section 1):

* `start` records, in the same transaction as the gift, a claim on the gift (one-time) or on
  the schedule (repeating; its gifts follow it): `unconfirmed`, unless the page was given in a
  signed-in session of that address's giver (`GiftRequest.signed_in_giver`).
* The receipt (and a repeating gift's confirmation) of an unconfirmed gift adds a link to
  confirm and a plain "This was not me: <link>". Each link is a page with one button (a mail
  scanner answers nothing) and carries the service key's MAC over church, claim and answer.
* Manage My Giving shows unconfirmed gifts only under "Is this yours?" with the two answers;
  they are not in the lists, their card is not offered, and the change, pause, resume and stop
  routes answer "not found" for them.
* `STATEMENT_LINES` takes only gifts whose claim is confirmed (`gift_claim_status`); a
  confirmation re-issues the giver's statements.
* "This was not me": the claim becomes `not_mine` for good (a trigger keeps each answer once),
  a repeating gift is cancelled, a card used only by gifts not confirmed is blocked, the
  officers get `gift_not_mine` (the claim's id only, no amount, no name), and the deposit lines
  name no giver for that gift. Both answers are in the record (`gift.claim_confirmed`,
  `gift.claim_not_mine`).
* Tests on the real stack, end to end (`tests/web/test_gifts_in_another_name.py`): the R3
  scenario (an outsider sets up a monthly gift with Alice's address and their own card; Alice
  cannot raise, move, pause or stop it, the $900 post is "not found" and the schedule is
  unchanged; it is not on her statement; "This was not me" stops it, blocks the card, alerts
  without an amount), confirming signed in and from the receipt, a signed-in gift under one's
  own address confirmed at once (and under someone else's, not), links answering only their
  own claim and answer, another giver's question "not found", one answer only (page and
  database), the claim written with the gift. Unit: `start` records each claim
  (`tests/unit/checkout/test_checkout_start.py`).
* Existing tests that gave signed out and then managed the gift now have the giver confirm it
  first, through the receipt's link (`World.confirm_from_receipt`, `Site.confirm_by_link`):
  that is the new behaviour, not a weakened test.

Decision flagged: a legitimate giver who never confirms a gift given signed out does not see
it on their statement. That is the brief's rule; the statement does not yet say "N gifts are
waiting for you to confirm" (not built; suggested for the lead).

## Item 3: invented givers and the small-group rule (R3 F5)

Built (`authz/people.py`, migration 0011 section 2):

* The processor's card or bank fingerprint (`PaymentState.fingerprint`, read from the charge's
  `payment_method_details`; the fake reports one per saved method, or the one a test scripts)
  is stored only as `gifts.payer_key`: the blind index under the church's index key, purpose
  `payer.fingerprint`, with its key version; set once with the move to succeeded.
* Every church user's address is indexed as a giver's address would be
  (`users.giver_email_bidx`, at invitation, re-indexed with the user's own index, and filled
  for older users by the totals and deposit jobs).
* `person_tokens` joins givers through every card they share (connected components); a group
  holding a giver whose address is an officer's, steward's or bookkeeper's is `STAFF`, counted
  as nobody. The count of people of any set is therefore at most the smaller of its distinct
  givers and distinct cards. Money only staff gave is treated as small (hidden), never as
  "from nobody".
* Applied in `Totals.publish_snapshot` (window threshold, region rule) and in
  `deposits.read_entries` (every split rule, corrections included); the export shows only
  what those decided.
* Oracles: the totals property test gains worlds where people give under up to three
  addresses with one card and a church person gives under their own address (and invented
  ones); the oracle counts true people and treats the church person's giving as known. The
  deposits oracle gains card worlds and the reviewer's case. Integration
  (`tests/web/test_people_not_addresses.py`): an officer's own address and two invented ones
  on one card with one real giver publish nothing; the same gifts on four cards do; one card
  under three addresses is one person; only the keyed hash is kept.
* **Residual, in T23 plainly:** bank amounts; an officer with several cards; an officer who
  never gives under their own address counts as one person (a test records the leak); gifts
  with no fingerprint; index key rotation splits a card; church users are not protected from
  each other; Stripe's fingerprint behaviour is assumed (`verify-with-stripe.md` item 28).

## Item 4: mutation gaps

**MEDIUM gaps (all closed).** Each test passes on the real code and failed on its mutant in a
scratch copy (`/tmp/hjoin-scratch/mutants1*.json`):

| R1 id | Site | Test | Result |
|---|---|---|---|
| 1537 | settle: a person-settled payment's time | `test_join_medium_gaps.py` | caught |
| 1535, 1539 (LOW) | settle: card funding and brand | same | caught (1535) |
| 2182 | change wording: the church's phone | same | caught |
| 100055, 100057 | month totals: `< end` | `test_join_sql_money.py` | caught |
| 100056 | month totals: the payout line | same | caught |
| 100052 | status change seen twice | same | caught |
| 100071 (LOW-MEDIUM) | time zone fixed by any gift | same | caught |
| 100067 | undecided lines filter | `test_join_medium_gaps.py` (the planner reads decided deposits apart) | caught; the plan alone is unchanged by it |
| 3862, 3863 | deposits planner: unsettled key | `test_join_authz_planners.py` | caught |
| 4262 | totals planner: previous funds | same | caught |

**The three authz planner survivors.** Neither can change what is shown: `unsettled` is
empty for every set of books (an entry's cell comes from a payout the planner is given), so
the deposits mutants change nothing real; the totals mutant adds empty subtrees named 1 to 4,
which hide nothing and show only zeros, and storing them fails on the fund column (no
snapshot). Not a blind-giving defect. Both are now killed by pure planner tests.

**Race-only gaps.** `tests/fixtures/races.py` (`while_held`) holds transaction A at the point
a first actor holds its lock, runs the contender through the program's own entry point, and
lets A go on only once PostgreSQL shows the contender blocked on a lock (or finished): no
sleep decides the order. Used by `tests/mutation_found/test_join_races.py`:

| R1 id | Race | Result |
|---|---|---|
| 4730 | two officers propose a privacy change at once | **caught** (one proposal, the second refused) |
| 100026, 1156 | a pause or stop committed while the run reaches the schedule | tests pass; both mutants **not caught: masked** (the pause's own row update blocks the run, and `gifts_guard` refuses a gift on a paused schedule); counted equivalent by masking |
| 100035 | running-run lock | not tested: masked by the row update the stale-run closing makes (reasoned, not run) |
| 958, 961, 1136, 1140, 1217, 1223, 1226, 1263 (scheduler), 1773, 1778, 1862, 1951, 2121, 2123 (checkout), 3434 (rate check), 4587, 4661 (vault key locks), 4748, 4842 (tenancy), 100029, 100032, 100072 | **open** (the harness is ready; not written for lack of time) |

Count: 26 race gaps; 1 closed, 3 shown masked, 22 open.

**Hand-made SQL mutants (78).** R1: 47 + 2 killed, 12 equivalent, 2 closed by R1's tests, 15
open (5 race). Now closed: 100052, 100055, 100056, 100057, 100067, 100071 (6). Caught: 57 of
78 (73%); with the 12 equivalents and 100026 (masked, above) set aside, 57 of 65 (88%). The 90%
asked for is **not reached**. The remaining open ones, each: 100017 (PAID_BREAKDOWN at
exactly 1 January midnight, LOW), 100021 (never-confirmed attempts after the gift moved on,
LOW), 100033 (orphan cut-off at the instant, LOW), 100058 (oldest open arrival on
`not_before`, LOW), and the race ones 100029, 100032, 100035, 100072 (above).

**Other open LOW gaps.** R1 listed 102 open gaps (26 race). Of the 76 not race, this join
closed 14: the table above (1535 included) and three LOW boundaries in
`test_join_low_boundaries.py` (2791 an id of exactly 200 characters, 4404 reading one audit
entry, 4144 a role held from the very moment it takes effect; each caught in a scratch copy).
62 LOW gaps stay open as R1 described them (boundaries of limits and defaults, logging-only
read-aheads, column swaps not asserted).

**Test-suite defects.**
* `pytest tests/ops` alone failed at collection: the client is imported through one helper,
  `tests/fixtures/client.py`, everywhere; `tests/security/test_one_test_client.py` keeps it so.
* The scheduler test that called 2027-12-01 "the last day allowed" now says what it tests
  (the edge itself is R1's test).
* The steward test that could collide with the church's own officer: church numbers now start
  at 100001, far above any person number a test uses (`user_email(n)`), so a church's first
  officer and a test's person never share an address. The one test that read a church's
  number as three digits reads it whole.
* R2's flaky `test_the_return_page_cancels_with_no_connection_held` counts connections at the
  program's own `getconn`/`putconn` (`tests/fixtures/pool.py`), not from the pool's
  statistics; removal proof: with the processor calls moved inside the transaction, it fails.

## Item 5: plain words (R4 finding 26)

`giving/web/plain.py`: one table for every enumeration a church screen shows (deposit line
categories, set-aside kinds, actors, reasons, payment reasons, fund, user, account and church
statuses, processors, modes, alert states, settle kinds), the record's actions (every action
of `AUDIT_ACTIONS`) and subjects. Templates print codes only through the `plain`, `action`,
`subject`, `actor`, `reason` and other code filters. The settings page says "The church is
now: Not open yet" instead of "not open for giving (pending)"; the rate page shows a percent;
"cancelled" is spelled one way. `tests/web/test_plain_words.py` fails if any value has no
wording, if a wording is not plain (capital first, no underscore, no em or en dash), if any
subject the program writes has none, or if a template prints a raw code; and the record page
is read back in plain words.

## Item 6: the two remaining redundant-layer pairs

`tests/hardening_r2/test_join_redundant_layers.py`. Scratch runs
(`/tmp/hjoin-scratch/removals2-results.txt`):

| Removed | Its own test | The other layer's test |
|---|---|---|
| the pool's `RESET ALL` | reset-alone test **fails** | transaction-local and combined tests pass (the local setting alone holds) |
| the setting made session-wide | transaction-local test **fails** | reset-alone and combined tests pass (the reset alone holds) |
| `principal_for`'s church check | church-check test (superuser, row security not binding) **fails** | row-security test passes (row security alone holds) |
| row security on `sessions` | row-security test **fails** | church-check test passes (the code's check alone holds) |

## Removal proofs (R7), all

| Protection removed | Test | Result |
|---|---|---|
| `restore-check` checks the MACs | `test_backup.py::test_the_restore_check_checks_the_keyed_macs_of_the_record` | caught |
| R5 on the return page (calls moved into the transaction) | `test_checkout_failed_page.py::test_the_return_page_cancels_with_no_connection_held` | caught |
| the four redundant layers | above | each caught by its own test, held by the other |
| MEDIUM mutants | above | caught |

## Not done, and why

* 22 of the 26 race gaps (listed above) and the 65 LOW gaps: time. The harness makes each a
  short test.
* SQL mutants: 88% of the non-equivalent caught, not 90% of all 78.
* A statement line telling a giver that gifts wait for their confirmation.
* Fix B's other "not built" items are unchanged (`fix-B.md`).

## For the lead

* Migration 0011 is new and unmerged elsewhere; 0001 to 0010 untouched.
* `contracts` changed: `PaymentState.fingerprint`, `PaymentFacts.fingerprint`,
  `GiftRequest.signed_in_giver`, `ClaimStatus`, `ClaimAnswer`, `AlertCode.GIFT_NOT_MINE`,
  `IndexPurpose.PAYER_FINGERPRINT`, `ChargeScript.fingerprint`, `GiversApi.record_claim`,
  `claim_mac`, two audit actions. All additive.
* `Ledger(payer_key=...)`: without it (stand-alone tests) no payer is recorded and the rule
  counts givers only; the program and the real stack pass it.
* A Stripe assumption added: `verify-with-stripe.md` item 28 (fingerprints).

## Check

`bash scripts/check.sh` in full on commit `cf91d0d` (a `git archive` copy) against a newly
initialised PostgreSQL 16 cluster (port 5631, data under `/tmp/hjoin-pg`): ruff, format,
`mypy --strict`, bandit and pip-audit clean; **5908 passed in 24 min 37 s**; coverage 100%
line and branch overall and for `core/` and `db/`; "All checks passed." Only this note
changed after it. (An earlier run on the session's long-lived cluster missed `db/bootstrap.py`
lines 55 and 71, which only a cluster without the roles runs; the fresh cluster covers them.)
Log: `/tmp/hjoin-scratch/final.log`.
