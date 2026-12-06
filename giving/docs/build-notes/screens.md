# The remaining screens (hand-back)

Builder: the remaining-screens builder, 2026-12-06, in its own worktree, starting from
integration head `8ad789d` (not pushed, no pull request, no merge). No real Stripe account
was touched and no email was sent. `CHANGELOG.md` untouched (entry in section 8). No
migration (section 3, decision 1).

Inputs: BUILD.md sections 2 and 4; ENGINEERING-STANDARDS; PLAN (parts 4, 5, 7.2);
`DECISIONS-AFTER-REVIEW.md` (R1 to R7, decisions 2, 11, 14, 15, 16, 18, 19);
`contract-gaps.md` (items 49, 77, 82, D-6, D-7); `i1-web.md` (section 7.8, 7.9);
`join-web-ops.md`.

## 1. Routes added

Every one is private (not found without a session of this church; the route-enumerated
tests in `tests/web/test_protections.py` cover them), every form carries the anti-forgery
field, every page extends `base.html` (DRAFT line), money goes through `web.money`.

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/c/{slug}/church/settings/policy` (changed) | `MANAGE_SETTINGS`, fresh code | a change needing a second officer is now **proposed**, not refused |
| POST | `/c/{slug}/church/settings/proposals/{seq}/{approve,withdraw}` | `MANAGE_SETTINGS`, fresh code | approve: a different officer only; withdraw: any officer |
| GET | `/c/{slug}/church/settle` | `SETTLE_UNKNOWN` (officers), fresh code | unknown and held attempts: id, kind, day started, checks; no giver, amount or fund |
| POST | `/c/{slug}/church/settle/{attempt}` | same | "Ask the processor now": the only action; limited `SETTLE_CHECK_PER_USER` |
| POST | `/c/{slug}/manage/statements/{statement}/resend` | that giver | limited `STATEMENT_RESEND_PER_GIVER` |
| POST | `/c/{slug}/church/look-up/{giver}/statements/{statement}/resend` | steward, reason, fresh code | from the logged look-up page; limited per steward and per giver |
| GET | `/c/{slug}/church/alerts` | `VIEW_ALERTS` (officers) | what, the day, when sent, copies, state; logged first |
| GET/POST | `/c/{slug}/church/export` | `EXPORT_CHURCH_DATA` (nobody by default), reason, fresh code | zip of CSV; logged first; limited `CHURCH_EXPORT_PER_USER` |
| POST | `/c/{slug}/church/enrol` (changed) | pending user | now also a QR code (inline SVG drawn by `templates/qr.html`) and the key in groups of four |

The church home menu links the new screens. The look-up page lists the giver's statements
with an "Email a copy" button each.

## 2. APIs added, per package

| Package | Added |
|---|---|
| contracts | `Action.VIEW_ALERTS`, `ResourceKind.ALERTS` (officer default); `AlertCode.POLICY_PROPOSED`, `POLICY_APPROVED`; `AlertState`, `PastAlert`; `LimitPurpose.STATEMENT_RESEND_PER_GIVER` (3/h), `STATEMENT_RESEND_PER_USER` (20/h), `CHURCH_EXPORT_PER_USER` (5/h), `SETTLE_CHECK_PER_USER` (30/h); audit actions `view_alerts`, `policy.proposed`, `policy.approved`, `policy.withdrawn`; `LedgerApi.unknown_attempts`, `all_gifts` |
| authz | `describe_policy_change` (what `check_policy_change` checks, refusing nothing); `Guard.check` (decide, log a refusal, write nothing), `view_alerts`, `resend_statement` (returns the entry's seq), `export_church_data`, `export_identities`; `Totals.export_cells`; `KINDS_BY_ACTION[EXPORT_CHURCH_DATA]` also `GIVER_RECORD` (one decision per giver in the steward's export) |
| givers | `read_identity` accepts an `EXPORT_CHURCH_DATA` decision (still bound to that giver, unredacted: only the steward's) |
| ledger | `unknown_attempts(conn, limit=)`, `all_gifts(conn)` |
| scheduler | `scheduler.settle`: `settle_items`, `settle` (also on `Scheduler`), `ItemKind`, `SettleOutcome` |
| tenancy | `ChurchAdmin.propose_policy`, `policy_proposals`, `pending_policy`, `approve_policy`, `withdraw_policy`; `PolicyProposal`, `PROPOSAL_LIFETIME` (72 h), `PROPOSER_CANNOT_APPROVE`, `policy_hash` |
| notify | `notify.alerts.officer_alerts(conn, decision=, limit=)`; two alert wordings (DRAFT) |
| web | `web.qr` (`encode`, `drawing`, `Drawing`); routes `alerts`, `settle`, `export`; wording |

## 3. Decisions made here (inside the rules; please confirm)

1. **Proposals live in the audit record, not a table.** A proposal is the
   `policy.proposed` entry (the whole new policy as codes, the SHA-256 of the policy it
   changes, when it lapses); approval and withdrawal are entries naming its seq. Reason: the
   migration runner refuses a gap in the numbers, so a `0007` on this branch (with `0006`
   only on the follow-ups branch) would not run and `check.sh` could not pass here; and the
   record is already append-only and hash-chained, which is what a proposal needs.
   Concurrency: an advisory transaction lock per church for propose/approve/withdraw, and
   the settings row locked on approval. **If the lead prefers a table**, it is a small
   `0007` after the follow-ups' `0006`, with a database check that the approver is not the
   proposer.
2. **What is sensitive** is exactly `check_policy_change`'s rule (unchanged): any role newly
   holding a `SENSITIVE_ACTIONS` action (identity actions including the export, the audit
   export, managing users), turning the reviewer on, or lowering the small-group threshold.
   "Lowering the steward protections" is covered by the first: giving anyone a
   steward-only action. The steward's 24-hour delay is not a policy setting and is
   untouched.
3. **Proposals lapse after 72 hours**; one may be pending at a time; any officer may
   withdraw it; a proposal is refused once the policy changed since it was made (stale).
   No extra delay after approval (the decisions name none for policies).
4. **The approver** must hold `MANAGE_SETTINGS` with a fresh code and be a different user;
   `check_policy_change` then also requires the approver to hold the **officer** role (a
   church that lets another role manage settings still needs an officer as second).
5. **Settling** handles unknown attempts and held attempts. It only reads at the processor
   (`fetch_payment` by the attempt's payment, else `find_payment_for_attempt` with
   `LOOKUP_SLACK`); it never charges, cancels or retries. Recorded: *taken* and exactly this
   gift's payment (gift, attempt, amount) through `settle_unknown` (`person_decided`) or the
   held attempt's late success; *canceled* closes the attempt failed (an unknown gift
   becomes failed with no retry and the giver gets `gift_not_confirmed`). Everything else
   (cannot tell, not found, not final, does not match, settled meanwhile) changes nothing,
   and the officer is told which, in words. A held payment that is `failed` but not canceled
   is "not final": the officer cancels it in the processor's site, then asks again (an
   automatic retry of the cancel is the follow-ups builder's job, not built here).
6. **"Outcome never confirmed" gifts** (failed, attempt `not_sent` after decision 2) are not
   on the settle list: their attempt is final in the database, so a payment that appears
   later cannot be recorded through it. See section 7.
7. **Resend:** the giver's own resend is decided as `VIEW_OWN_STATEMENTS` on that statement
   and recorded as `resend_statement` with reason `resend_statement`; the steward's needs
   `RESEND_STATEMENT` (reason, fresh code) on that statement of that giver. Both through
   `StatementsApi.resend_statement` (keyed by the entry), so each press is one email. The
   per-giver limit counts both paths.
8. **Past alerts** need a new action (`VIEW_ALERTS`, officers) rather than borrowing
   `VIEW_DEPOSITS` (which the bookkeeper holds). Read from outbox keys and statuses only;
   the subject id is not shown.
9. **Export contents.** Every holder: `church.csv`, `funds.csv`, `totals.csv` (exactly the
   published snapshot cells; hidden cells blank), `deposits.csv` (each bank deposit's date,
   amount and states; no fund split). The steward only (decision 19): `gifts.csv` (gift by
   gift, random giver id) and `givers.csv` (name and email, each opened under its own
   decision). Not included: schedules, payment methods, adjustments, sign-offs, deposit fund
   rows, the audit log (it has its own export, which follows decision 19: giver ids, never
   names). Formula-looking text is written with a leading `'`.
10. **The policy form** gains two choices: officers may export (totals level), and the
    steward may export with names. Both are widenings, so both need a second officer.
11. **Rate-limit windows are one hour**, not a day: the limiter keeps every bucket for twice
    the longest window of its scope, so a day window kept all church buckets two days (two
    purge tests caught it). Three copies of a statement an hour per giver is weaker than a
    daily cap: see section 7.
12. **QR code:** a pure-Python encoder (byte mode, level M, versions 1 to 40, standard mask
    penalty), no new dependency. The SVG is written by a template from numbers only (no
    `Markup`; bandit B704); the content policy is unchanged. Checked against published
    values (the tutorial's Reed-Solomon codewords, the 8 format strings of level M, the
    version-7 bits, capacities, alignment positions) and by a reader written in the test.
    The reference encoder `segno` was installed into the scratchpad for a cross-check, but
    running it was refused by the sandbox (third-party code), so no comparison against
    another encoder was made.

## 4. Removal proofs (R7)

Runner `/tmp/claude-0/s/782697927357/scratchpad/screens/mut/run.py` on a scratch copy of
`giving/` (`/tmp/claude-0/s/782697927357/scratchpad/screens/copy/giving`), one textual change
at a time, the named tests, restored. Results:
`/tmp/claude-0/s/782697927357/scratchpad/screens/mut/proofs-run1.txt` and `proofs-run2.txt`.

Run 1 had 40 removals: 34 caught, 6 survived, all closed (four by new or corrected tests, two by deleting a redundant guard; run 2 has 39 because one deleted guard has nothing left to remove):

* *settle: not looked at again under the lock* (the status comparison): redundant, every
  move out of unknown or held is final, so the kind check says it. **Deleted**; the
  removal of the kind check itself is proved in run 2.
* *settle: the processor asked inside a transaction*: the test's baseline was taken while
  the pool was still taking back an earlier connection. The baseline is now measured once
  the pool has settled.
* *settle: the officer's decision not asked first / again when recording*: the route's own
  check hid them. New test calls `Scheduler.settle` with a check that refuses first, then
  second: nothing recorded, the processor not asked in the first case.
* *policy: the approver's second-officer check skipped*: hidden by `_allow` and the
  own-proposal check. New test: a church lets the bookkeeper manage settings; the
  bookkeeper still cannot approve.
* *export: the download may be stored*: the route's own `no-store` header duplicated
  `SafeEdges`. **Deleted** (the middleware's header is proved by I1-web).

Run 2: **39 removals, all caught.**

| # | Protection removed | Result |
|---|---|---|
| 1  qr: error correction codewords left out | caught |
| 2  qr: the format bits not masked | caught |
| 3  qr: the page shows no picture | caught |
| 4  qr: the key no longer shown as text | caught |
| 5  alerts: the viewing not logged | caught |
| 6  alerts: a refusal not raised | caught |
| 7  alerts: any decision opens the list | caught |
| 8  alerts: copies of one alert listed apart | caught |
| 9  resend: a giver may resend another giver's statement | caught |
| 10  resend: the giver's copies not limited | caught |
| 11  resend: the steward's statement of another giver | caught |
| 12  resend: the steward's copies not limited | caught |
| 13  resend: the per-giver limit not applied to the steward | caught |
| 14  resend: the steward's decision not asked | caught |
| 15  settle: not looked at again under the lock | caught |
| 16  settle: a payment that is not this gift's applied | caught |
| 17  settle: the processor asked inside a transaction | caught |
| 18  settle: a failed payment taken as canceled | caught |
| 19  settle: a processor error taken as not found | caught |
| 20  settle: asking not limited | caught |
| 21  settle: the officer's decision not asked first | caught |
| 22  settle: the officer's decision not asked again when recording | caught |
| 23  settle: the list shows the amount | caught |
| 24  policy: the proposer may approve (own check) | caught |
| 25  policy: a lapsed proposal still pending | caught |
| 26  policy: a stale proposal approved | caught |
| 27  policy: two proposals at once | caught |
| 28  policy: officers not alerted on proposing | caught |
| 29  policy: officers not alerted on approving | caught |
| 30  policy: a withdrawn proposal still pending | caught |
| 31  policy: the screen makes a sensitive change at once | caught |
| 32  policy: lowering protections not sensitive | caught |
| 33  policy: the approver's second-officer check skipped | caught |
| 34  export: officers get gifts and names | caught |
| 35  export: not logged first | caught |
| 36  export: a refusal not raised | caught |
| 37  export: downloads not limited | caught |
| 38  export: spreadsheet formulas written as they are | caught |
| 39  export: cells read with any decision | caught |

Not proved by removal: the QR encoder's correctness beyond the listed values (tested, not a
protection); blind giving on the settle list and the alerts list is proved by tests that
look for names, addresses, amounts and subject ids, not by removing a line (nothing removes
them; one removal adds an amount to the settle list and is caught).

## 5. Checks

`bash scripts/check.sh` at `25646f1` (code identical to the commit of this note), against
a fresh throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format,
`mypy --strict src` (155 files), bandit and pip-audit clean; **5071 passed** (4936 at the
start), line and branch coverage 100.00% (15517 statements, 3538 branches); `core/` and
`db/` 100% on their own; "All checks passed.", exit 0. The run before it, at the same
commit, failed one existing checkout test that is flaky (section 6, item 5); the run after
passed in full. Day-to-day runs and the removal proofs used a cluster on port 5582
(`/tmp/screens-pg`).

## 6. Shared problems (not worked round silently)

1. **Contract changes** (new action, resource kind, alert codes, limit purposes, audit
   actions, two `LedgerApi` methods, `KINDS_BY_ACTION` for the export, `read_identity`
   accepting the export's decision): all additive; the decide table test and
   `package-contracts.md` updated.
2. **Two existing web tests changed meaning**: `test_church_settings.py` asserted that a
   sensitive privacy change is refused with words; it is now proposed. Both tests still
   assert nothing changed, and now that it was proposed.
3. **`tests/web/test_blind_and_plain.py`**: `qr.html` added to the template partials.
4. Possible overlap with the follow-ups builder: settling a held attempt (canceled or
   taken) resolves its `held_attempt` stuck item, as their webhook release will. Both go
   through the ledger's own rules (late success, `finish_attempt` with
   `expect=requires_action`), so whichever comes second finds it settled
   (`already_settled`). `ops/compose.py`, `ops/jobs.py`, checkout and webhooks were not
   touched.
5. **A flaky existing test**: `tests/integration/checkout/test_checkout_flows.py::
   test_the_return_page_holds_no_connection_while_the_processor_is_asked[True]` failed once
   in four full runs here (`[1, 1, 1] == [2, 2, 2]`): it takes its baseline of connections
   in use while the pool is still taking back a connection from its worker thread, so the
   baseline is one too high. The code is right; the measurement is not. The same flake hit
   the new settle test and was fixed there by measuring the baseline once the pool has
   settled (`tests/web/test_screens_settle.py`); the checkout test is not this builder's and
   was left as it is.

## 7. Not done, and for the lead to decide

1. **A "never confirmed" gift whose payment appears later** cannot be recorded: its attempt
   is `not_sent` (final in the database) and `person_decided` moves only from `unknown`.
   Recording it needs a decision (a migration allowing `not_sent -> succeeded` for a person
   with the processor's proof, or an unmatched-payment reason with the money on no
   statement). Today the webhook path meets the same wall. Flagged, not built.
2. **Daily rate limits** need the limiter to keep buckets per purpose window (it keeps
   twice the longest window per scope). Hourly limits shipped.
3. **The export** has no deposit fund rows, schedules, adjustments or sign-offs; a church
   leaving the platform may want them (PLAN 7.2). Each needs the same blind rules as its
   screen.
4. **Proposal storage** (decision 1): a table would let the database refuse a self-approval;
   today code refuses it twice (`approve_policy`, then `check_policy_change`).
5. **The proposer's role is not re-read** on approval (they count as the first officer even
   if their role was removed since); approval still needs a current second officer.
6. The QR code was not scanned with a phone (no device here); it is checked only by the
   reader written in the tests.

## 8. Suggested CHANGELOG entry

"Web: the remaining screens. A change that lets more people see who gave, or hides fewer
totals, is now proposed by one officer and approved by a different one within three days,
and every officer is emailed at each step. Officers can ask the payment processor about a
gift whose outcome was never confirmed, and what the processor says is recorded exactly;
nothing is ever charged from that page. Givers can have a copy of a statement emailed, and
the giving steward can send one from a giver's record. Officers can see past alerts. The
church can download its own data, with names only for the steward. Setting up an
authenticator app now shows a QR code made on our own server. All wording is a draft."
