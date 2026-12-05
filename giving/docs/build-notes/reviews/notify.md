# Review of P11 Messages and statements (`notify/`)

Reviewer: adversarial review session, 2026-12-05, tree at `claude/inspiring-gates-79ar6p`.
Experiments ran in a scratch copy (`/tmp/claude-0/s/782697927357/scratchpad/review-notify/g`)
against a throwaway PostgreSQL 16 on port 55411. The experiment file is
`.../review-notify/g/tests/integration/notify/test_review_attacks.py`; the removal script is
`.../review-notify/mutate.py`. Package tests on the merged tree: 118 passed.

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| N1 | HIGH | **A refund or return while a statement is queued but not yet sent is never corrected.** `correct_for_giver` only re-makes years whose statement has `sent_at` set, so the queued version goes out later with the old total and no corrected version follows. Most likely when `issue_year` is run with `send_after` for the steward's dry run (PLAN 6.7). Demonstrated. | `statements.py:193-195`. E2: gifts $20 + $30, `issue_year(send_after=+7d)`, $20 refunded, `correct_for_giver` returns `[]`, the email sent on day 8 reads `Total: $50.00 (2 gifts).` when the ledger says $30.00. A second call, with no new adjustment, would then make v2. | In `correct_for_giver`, re-make every year that has any version (drop `if s.sent_at is not None`). Removal M16 shows no test relies on the filter. Add E2 as a test. |
| N2 | HIGH | **Statements can be issued at 00:00 on January 1, before bank gifts dated in the old year have succeeded. When they succeed, nothing corrects the statement.** A bank gift's `effective_date` is its start date (`contracts/ledger.py:303-308`), so a Dec 30 debit that succeeds on Jan 5 belongs to 2026. `issue_year` checks only that the year has ended. `correct_for_giver` runs only "when an adjustment is recorded" (hand-back 7), and a gift succeeding late is not an adjustment. Demonstrated. | `statements.py:167-169`. E3: `issue_year` at 00:05 Jan 1 New York while a $22.22 bank gift is processing. The statement says $10.00 and is sent. The gift then succeeds with `effective_date` 2026-12-30. The versions stay `[(1, 1000, sent)]`. | Refuse `issue_year` while any of the church's gifts are `processing`/`unknown` with an attempt started in the year, or add a settle period (for example no earlier than Jan 10 in the church's zone). Also call `correct_for_giver` whenever a gift moves to `succeeded` with an `effective_date` in a year that already has a statement. |
| N3 | MEDIUM | **Race between a rerun of `issue_year` and delivery: the giver gets two statements, both titled "Giving statement for 2026", with different totals.** The second is not marked corrected. The rerun inserts v2 with `corrected=False` because v1 has not been sent yet. Delivery's `statement_versions ... for update` waits on v1's lock, then under READ COMMITTED it does not see the newly inserted v2, so it sends v1. Delivery then sends v2 as well. Demonstrated. | `delivery.py:391-396`, `statements.py:83,98-100`. E9 output: `[('year_end_statement', 'Total: $50.00 (2 gifts).'), ('year_end_statement', 'Total: $45.00 (2 gifts).')]`. | Take a per-giver-and-year advisory lock (`pg_advisory_xact_lock(hash(giver, year))`) in both `prepare` and `_statement`, and re-read versions after taking it. Alternatively, when rendering, check whether an earlier version has gone out and send as corrected. |
| N4 | MEDIUM | **A statement whose email was given up is never sent again.** After 5 sender failures the row is `failed`. The statement stays `sent_at is null`. A rerun of `issue_year` sees unchanged content, so `created=False` and nothing is queued, and the de-duplication key (statement id) blocks a new row in any case. There is no resend path. Demonstrated. | `delivery.py:239-241`, `statements.py:135`. E10: statuses `[failed]`, rerun `queued=0`, `sent_at None`, 0 emails. | `issue_year` should re-queue the latest unsent version when its outbox row is `failed` (key including a try number), or a resend operation should be added (hand-back 3.6). At minimum, report unsent statements to officers. |
| N5 | MEDIUM | **An email queued before a giver changes address goes to the old address.** For a statement or receipt, this is a name plus amounts. The address is sealed at queue time and never re-checked. The hand-back claim "a changed email gets the statement at the new address" holds only when the change comes before queueing. Demonstrated. | `outbox.py:294-295`, `delivery.py:133-135`. E5: identity changed after `issue_year`, then sent to `giver001@example.test`, the old address. | When sending a giver email, re-open the giver's current address and compare it. If it changed, cancel and re-queue, or send to the current one and record that. |
| N6 | MEDIUM | **An erased giver's queued emails are still sent, and the address stays in `outbox_emails.recipient_sealed` after erasure.** P02 `erase` touches only `givers` and `payment_methods`. Demonstrated. | `delivery.py:125-169` (no status check). `givers/api.py:245-275`. E4: receipt queued, giver erased, `sent 1 ['giver001@example.test']`. | When sending, check `get_giver(...).status` and cancel if erased. P02/P11 must decide what happens to the sealed outbox addresses of an erased giver (wipe `recipient_sealed` for unsent rows at least). |
| N7 | MEDIUM | **One row that raises anything other than `GivingError`/`OSError` stops all mail for that church for good.** The transaction rolls back, the row stays first in `send_after, id` order, and `deliver_due` raises before reaching later rows. Possible sources include a psycopg error, `KeyError`, `UnicodeDecodeError` from `authorization_text`, `ValueError` and `TypeError`. Demonstrated with an injected `RuntimeError`. | `delivery.py:132-162`. E6: two receipts, the first raises, 3 runs, `sent: 0`, both still `queued`. | Catch `Exception` around render and send, give the row up with `render_error`/`send_failed` in a savepoint, and log only the row id and the exception class. |
| N8 | MEDIUM | **The de-duplication key is built from the caller's spelling of an id.** `parse_id` accepts upper case, so `gift_id` in upper case makes a second receipt. Demonstrated. Today's callers use `str(uuid)`, so a real occurrence is suspected only. | `outbox.py:131,189`. `core/ids.py:57`. E1: same gift, lower and upper case, gives two rows and `sent 2`. | Canonicalize every id parameter (`str(parse_id(v))`) before `dedupe_key_for` and before sealing. |
| N9 | MEDIUM | **"All statements for a year equal the year" means something different here than in the ledger's totals.** A statement takes a refund back to the gift's year (all adjustments, whatever their date). `totals_by_fund` dates corrections by the adjustment's date (`ledger/api.py:606-608`). After a March 2027 refund, the 2026 statements no longer add up to the ledger's 2026 totals. The test uses its own SQL that matches notify's meaning. Suspected (by reading). | `test_notify_statements.py:41-55` against `ledger/repository.py:277-281`. | Fable/the CPA should pick one meaning. Then test statements against `LedgerApi.totals_by_fund`, not against hand-written SQL. |
| N10 | LOW | **Print and email race:** `_statement` reads `sent_at` from an unlocked `get_statement` before it locks the versions, so a `mark_printed` that commits in between leads to the statement being both printed and emailed. The `mark_statement_sent` result is then ignored (`delivery.py:164-167`). Demonstrated with an injected interleaving. | `delivery.py:391-396`. E7: `emailed: 1`, `statement delivery: print`. | Check `sent_at` on the row from the locked `versions` list, and treat a `False` from `mark_statement_sent` as a conflict. |
| N11 | LOW | `subject_id` accepts `:` (`_CODE`), but the de-duplication pattern does not. An officer alert about `po:123` raises `InvalidInput` from `dedupe_key_for`, which aborts the caller's transaction (reconcile or webhooks). Demonstrated. | `outbox.py:100,137` against `contracts/email.py:186`. E8: `InvalidInput de-duplication parts are ids and codes`. | Drop `:` from `_CODE`. |
| N12 | LOW | A schedule confirmation is rendered from the **current** schedule row, but with the authorization id queued earlier. If the schedule changed in between, the email shows the new amount above the old authorization. The "authorization is the schedule's own" check runs only when queueing. Suspected. | `delivery.py:356-380`, `outbox.py:241-246`. | Repeat the `schedule.authorization_id == params.authorization_id` check when sending. On a mismatch, cancel with `authorization_replaced`. |
| N13 | LOW | `mark_printed` never calls `current_church`, so in a `service_tx` it can mark any church's statement as printed. | `statements.py:206-216`. | Call `repo.current_church(conn)` first, as `open_statement` does. |
| N14 | LOW | `issue_year` runs every giver of a church in one transaction. One bad ledger line (`InvalidInput`), or one giver whose identity does not open, aborts the whole church's year-end. It also holds row locks for the whole run, which widens N3. | `statements.py:171-185`. | One transaction per giver (a pool plus `tenant_tx` per giver), with a report of failures. |
| N15 | LOW | Receipt wording differs from PLAN 4.4. It prints `Paid by: online` when `method_kind` is None (PLAN: "[bank or card]"). It uses the legal name in the opening line where PLAN uses the church's common name. | `templates.py:182-183,359`. | Give up the receipt (or wait) when `method_kind` is None. Add a display name to the profile. |
| N16 | LOW | Notify supplies no `Resealer` for `outbox_emails.params_sealed`, which it rewrites (wipes tokens), so the column is not append-only. Old seal keys stay needed for queued rows. | `vault/rotation.py:57-59`. | Add a notify resealer for `params_sealed`. |

**Outside P11, found while checking the December 31 rule (for the integrator).** A card gift's
`effective_date` is the time the success is **recorded** (`move_gift(at=ctx.now)`,
`webhooks/apply.py:271,285,307`; `contracts/ledger.py:502`), not the processor's charge time.
A card charged at 11:59 p.m. on December 31 whose webhook is handled after midnight is dated
the next year, on the receipt and on the statement. Suspected HIGH, owned by P03 and P08. The
notify test proves the rule only through the test helper, which passes the charge instant
itself (`conftest.py:96-104`).

**Authorization wording against PLAN 4.4 (owned by P07, carried by notify's confirmation).**
`checkout/wording.py:160-195`:

- The bank permission says "the bank account I choose on the next page" where PLAN says
  "my [bank] account ending in [last four]".
- The card permission omits the church's [address] and "[brand] card ending in [last four]".
- Both add a fund sentence and a DRAFT line.

Notify's confirmation email does not name the account or card either. So the copy the giver
keeps never says which account it covers.

## Line by line against BUILD.md P11

| Must do | Verdict |
|---|---|
| Outbox with de-duplication | Done. The weak spot is the id spelling (N8). |
| Templates versioned, in one place, every one DRAFT | Done (`templates.py:34-37`, unit test over every kind). No em or en dash in the source or the output. The wording is plain. The receipt matches PLAN 4.4 except N15. |
| Receipts | Done. Rendered from current rows; refused for a gift that has not succeeded. |
| Failure and decline notices | Done (words for every `FailureCode`). |
| Schedule confirmations with the authorization copy | Done, with a verbatim copy. See N12, and the P07 wording gap above. |
| Year-end statements: one per giver per year, date, amount, fund, required sentence | Done. |
| Corrected versions after a refund or return | **Partly** (N1, N2, N3). It also needs I1 to call `correct_for_giver`, which nothing does today. |
| Sealed copy kept | Done (sealed, SHA-256, guard trigger). |
| Test: late on Dec 31 | Partly. It goes through the contract function in the test helper, not through P03/P08's real timing (see "Outside P11"). |
| Test: bank gift across year end | Partly. It passes only because the gift has succeeded before `issue_year` runs (N2). |
| Test: refund in the following year | Done, for a statement that was **already sent** only (N1). |
| Test: 104 weekly gifts | Done. |
| Test: total equals ledger; all statements equal the year | Done against the test's own SQL and the fake ledger, not against `LedgerApi` (N9). Not checked against the processor ("and in Stripe", PLAN 6.7). |
| Test: X contains only X's gifts | Done. Notify itself trusts `statement_lines` to filter by giver; `StatementLine` has no giver id to check. |
| Test: nothing sent twice | Done for the paths tested. Holes: N3, N8, N10. |

## Removal experiments

| Protection removed | Test run | Result |
|---|---|---|
| M1 owner check (`outbox.py:231`) | outbox + statements | caught |
| **M2 `issue_year` year in the church's zone becomes the UTC year** (`statements.py:168`) | statements | **all pass** (no test runs between 7 p.m. New York and midnight on Dec 31) |
| M3 statement line year check | statements | caught |
| M4 superseded version not sent | integration | caught |
| M5 already-sent statement not sent | integration | caught |
| M6 corrected flag never set | integration + unit | caught |
| **M7 receipt status check (`delivery.py:337`)** | integration | **all pass**. The template's `day is None` check covers a gift that never succeeded, but a refunded or disputed gift keeps its `effective_date` and is untested |
| M8 disabled user gets a sign-in link | integration | caught |
| M9 inactive officers included | integration | caught |
| M10 erased giver check (outbox) | integration | caught |
| **M11 giver name not cleaned on the statement** (`templates.py:603`) | integration + unit | **all pass** (only the fund name is tested; a name holding a line break could forge a `Total:` line) |
| M12 zero-total first statement sent | integration | caught |
| M13 older version may be printed | integration | caught |
| M14 the confirmation's authorization must be the schedule's own | integration | caught |
| M15 lines not sorted | integration | caught |
| **M16 `correct_for_giver` re-makes every year** | integration | **all pass** (this change is the fix for N1) |
| M17 `open_statement` ignores redaction | integration | caught |
| M18 sign-in link lifetime made 100 times longer | integration | caught |

Other test quality points:

- The PLAN 6.7 tests run on notify's own `FakeLedger` (`fakes.py:233-243`), whose
  `statement_lines` the builder wrote to match notify's assumption. P03's real
  `STATEMENT_LINES` (`ledger/repository.py:295-304`) agrees today, but no test ties them
  together.
- `RecordingSender` raises only `GivingError`, so N7 is never exercised.

## For the integrator

What P11 needs from others:

1. **I1 jobs.**
   - `Delivery.deliver_due` for every church.
   - `queue_monthly_summary` each month.
   - `issue_year`: not before the settle rule in N2 is decided.
   - `correct_for_giver(giver)` after **every** refund, return or lost dispute (P08 `_record_adjustment`), **and** after a gift moves to succeeded with an `effective_date` in a year that already has a statement (N2).
   - Nothing calls any of these today.
2. **Hand `Outbox(deps)` to P05, P06, P07, P08 and P09** as `enqueue_email`. There is no module-level `notify.enqueue_email`.
3. **P02.**
   - Confirm that `users.identity_sealed` is `{"name","email"}` (notify opens it itself).
   - Decide on outbox addresses after `erase` (N6).
4. **P03 and P08.** Fix card `effective_date` to the processor's charge time ("Outside P11").
5. **P05 and P06.** Queue confirmations only after `authorization_id` is set. Queue a failure notice in the same transaction as `next_attempt_on`.
6. **P07.** Bring the authorization text up to PLAN 4.4 (account or card ending, the church's address on the card permission).
7. **P09.** Tokens are URL-safe, 20 to 200 characters. Queue the link in the same transaction as the `login_tokens` row.
8. **P10.** `decide(SYSTEM "notify", SEND_MESSAGE, GIVER_RECORD or USER)` allows with no redaction.
9. **Every caller.**
   - Ids are lower-case canonical text until N8 is fixed.
   - `subject_id` has no `:` until N11 is fixed.
10. **Fable.**
    - The fallback when a church has no active officer (alerts are dropped silently).
    - Statement resend.
    - The meaning of "the year's giving" (N9).

What others need from P11: `Outbox`, `Delivery`, `Statements`, `queue_monthly_summary`, and `LinkBuilder`, which I1 supplies.

## What held up

- Owner checks for every giver kind. Recipient kind per template.
- A plain allow is required before any address is opened.
- `current_church` refuses a `service_tx` for queueing and sending.
- `on conflict do nothing`, plus `skip locked`, for one row per key and one sender per row (the builder's threaded tests pass).
- A superseded version is cancelled when sending.
- Sign-in tokens are wiped and expired links are cancelled.
- Statements are kept sealed with a hash, and the guard trigger allows only `sent_at` to be set, once.
- Statement content is byte-identical to the email. The required sentence and the DRAFT line are on every statement.
- No logging anywhere in `notify/`. Exception texts carry no names, addresses or amounts.
- All SQL is parameterized. `deliver_due` is bounded by `limit`.
- Hand-back honesty: the claims checked are true, except the changed-email claim (N5, true only before queueing) and "corrected versions after a refund" (N1, N2).
