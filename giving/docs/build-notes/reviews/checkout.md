# Review: P05 Checkout flows (`checkout/`)

Reviewer: adversarial review session, 2026-12-05, against the merged tree on
`claude/inspiring-gates-79ar6p` (`f164f9d`). Nothing in the repository was changed except this file.

**Method.** I read the code, the tests, the hand-back and the contracts. I then ran P05 wired to the **real**
P02 `Givers`, P03 `Ledger`, P06 `Scheduler` and `LocalKeyVault` on PostgreSQL 16 as `giving_app`. The
tenancy, outbox and provider are stand-ins: the processor is P05's own scriptable unit `FakeProvider`.

- Experiments: `/tmp/claude-0/s/782697927357/scratchpad/review-checkout/giving/tests/review/test_review_real_stack.py` (E1 to E6).
- Removal script: `/tmp/claude-0/s/782697927357/scratchpad/review-checkout/remove.py`.

The throwaway cluster listened on port 55405. Its data directory was under `/tmp/giving-pg-review-checkout.*`,
because the scratchpad path cannot be reached by the `postgres` user. It has been stopped and removed.

Every finding below is marked either **Demonstrated** (a run reproduced it) or **Suspected** (from reading the code).

## Findings

| ID | Sev | What | Evidence | Fix |
|---|---|---|---|---|
| F1 | **BLOCKER** | **A paid first gift of a repeating gift is never recorded when saving its method fails.** In `_complete_payment`, `_save_method` (`service.py:546`) runs **before** `_apply_payment` (`:557`). Real P02 `save_payment_method` raises `Conflict` in two cases: the method's processor customer differs from the giver's, or the giver is not active (`givers/api.py:294-301`). A permanent `ProviderError` while reading the method has the same effect. The completion then raises. The return page errors. P07 marks the event `failed`, because it catches only `NotFound` (`webhooks/apply.py:175-180`). P07's payment-event path routes through `complete_checkout` too, and hits the same failure. No `unmatched_payments` row is written and no officer is alerted. The gift stays `pending` with the money taken. The everyday trigger: a **new** giver opens two checkouts before finishing either (two tabs, a one-time gift plus a monthly gift). Both are created with `customer_ref=None`, so the processor makes two customers. The docstring at `service.py:711-712` ("never raises … money may already have been taken") is not true of the path that calls it. | **Demonstrated** E1: `Conflict('that payment method belongs to another processor customer')`; the gift is still `PENDING`; `unmatched_payments` has 0 rows. | Record the money first: finish the attempt, move the gift, queue the receipt. Then save the method and finish the schedule inside a savepoint that catches `Conflict`/`ProviderError`, logs ids, sends an officer alert, and leaves the schedule `pending_setup`. Add a test with the real P02/P03, or make the fakes enforce the same rules. |
| F2 | HIGH | **One failing checkout blocks `expire_abandoned` for the whole church, on every sweep.** Any exception from `complete_checkout` other than the fetch's `ProviderError` ends the sweep, and the caller's transaction rolls back. That includes F1, F3, `InvalidInput` and `ProviderError` from the method fetch. `open_checkouts` orders by `started_at` (`repository.py:334`), so the same row comes first every time. Abandoned pages are never cancelled, and pages found paid are never completed by the sweep, for every giver of that church. The hand-back (section 2) says "the next sweep starts again" but does not say that it fails the same way. | **Demonstrated** E2: three sweeps at +2 h, +3 h and +48 h each raise `Conflict`; another giver's expired page stays `PENDING`. | Process each row in its own savepoint (`with conn.transaction():`), or better its own `tenant_tx`. Catch `GivingError`/`ProviderError` per row, log the id, alert after N failures, and push the row back in the order (for example a `next_check_at`). |
| F3 | MEDIUM | **A payment of a different method kind than the gift's is refused by the real ledger, not "still recorded".** Real P03 `_paid_by` raises `Conflict("the gift was set up for another method")` (`ledger/api.py:663-664`). The fake ledger has no such check, so `test_a_method_of_the_wrong_kind_never_activates_a_schedule` (`test_checkout_complete.py:474-482`) asserts behaviour that cannot happen with the real ledger. This is unlikely while the page offers only that kind, but when it happens it feeds F2. | **Demonstrated** E3. | Check the kind in `_payment_mismatch` and record the payment as unmatched with an alert. This needs a reason code (contract request to P03). Fix the fake. |
| F4 | MEDIUM | **The attempt is not durable before the processor is asked (M4/D18).** This is the builder's contract problem 5. `start` runs `start_attempt`, `create_checkout`, `set_checkout_ref` and `move_gift` in the caller's one transaction (`service.py:474-503`). If the process dies or anything raises after `create_checkout`, the processor holds a page naming a gift and attempt that never existed. **Actual risk:** the page is only payable if its address reaches the giver. A correct I1 sends the redirect only after commit, so the giver never gets the address of an uncommitted page. Then the only effect is an orphan page whose `checkout.session.expired` event P07 retries for one hour and then marks `failed`. If I1 ever redirects before commit (streaming, commit in middleware after the response), a paid page with no gift results. Two corrections to the hand-back: P07 does not answer "try later for ever"; after its one-hour grace the checkout event fails and the payment event is recorded as `unknown_reference` unmatched. And P07's `NOT_READY_GRACE` doc (`webhooks/apply.py:77-81`) says our rows are "committed before the processor is asked", which is false for P05. Separately, a network call is held inside the transaction, keeping the new giver's unique-index lock and a pool connection for the processor's whole latency. | **Demonstrated** E4: after a crash at `set_checkout_ref`, `gifts` and `gift_attempts` are empty, the page exists, paying it gives `NotFound` from `complete_checkout`, and `expire_abandoned` never sees it. The risk to givers is **Suspected**, because it depends on I1. | At minimum, add a written rule that I1 must not send the redirect until `tenant_tx` has committed. Proper fix: a two-step `start`. Step 1 is a transaction that writes giver, gift and attempt and commits. Then call `create_checkout` with the attempt's key outside any transaction. Step 2 is a transaction that sets the reference and moves the gift to `pending`. Add a sweep for `created` gifts with a `started` checkout attempt older than a few minutes: replay `create_checkout` with the same key (the processor's idempotency, 24 h) to learn the reference, then apply the page or cancel. |
| F5 | MEDIUM | **The stored authorization can differ from the text the giver was shown, and nothing checks it.** `authorization_text` (`service.py:195`) and `start` (`:392,410-415`) each render on their own `at`. The text includes "Today is <date in the church's zone>", the fund name, the church name and phone, and the covered fee from the current rate. A page shown at 23:59 and submitted at 00:01, or any settings or rate change in between, stores text the giver never saw. The byte-for-byte test (`test_checkout_start.py:427`) uses the same `at` for both, so it cannot see this. | **Demonstrated** E6, real P03 round trip: shown "Today is December 1, 2026", stored "Today is December 2, 2026". | `start` takes the SHA-256 of the text shown (a form field) and refuses with "please review again" if its own render differs. |
| F6 | MEDIUM | **The public return page is a free amplifier.** It is unauthenticated, and every hit calls `provider_for_account`, which writes a `provider.key_opened` audit row per call (contract `ProviderFactory`). It then makes a processor API call, even when the gift is already final. A set-up return also fetches any `checkout_ref` taken from the address. The hand-back asks I1 to rate-limit `start` only. | **Suspected** (`service.py:291-322`). | Return early without calling the processor when the gift is `succeeded`, `failed` or `cancelled`. I1 must rate-limit the return page per address. |
| F7 | LOW | **A set-up cannot be completed from the return page in practice.** `complete_from_return` needs `checkout_ref` from the address. Neither `HttpsReturnUrls` (`service.py:132-134`) nor P04's Stripe `create_checkout` (`stripe_provider.py:175`) adds `{CHECKOUT_SESSION_ID}`, so I1 never has it. Set-ups therefore finish only by webhook. Also, with no ref the function returns `Completed(already=False)` (`:317`), which looks the same as a real completion, so I1 would show "thank you" for nothing. | **Suspected**. | `HttpsReturnUrls` appends `?checkout={CHECKOUT_SESSION_ID}` to the success address. Return a distinct "not finished yet" result. |
| F8 | LOW | **Abandoned set-ups are cancelled after 4 days without asking the processor** (`service.py:275-282`). A set-up the giver finished whose completion failed (as in F1) or was never delivered is cancelled. A later completion silently detaches the method (`:693-697`). The giver is not told, and believes they are giving. | **Suspected**. | Store the set-up page's reference (schema request, already in the hand-back) and ask the processor before cancelling. Notify the giver. |
| F9 | LOW | **`_unmatched` records payments that never took money** (`processing`, `failed`, `requires_action`). P07 records only `succeeded` (`webhooks/apply.py:262`). The alert subject also differs: P05 uses the gift id, P07 the payment ref. So one payment can produce two unmatched alerts, and officers may "refund" money that never arrived. | **Suspected** (`service.py:777-809`). | Record only `succeeded` payments, as P07 does, and use the same alert subject. |
| F10 | LOW | **Name check is weaker than "one line".** `check_giver_details` and `render_authorization` refuse only C0 characters and DEL (`rules.py:135`, `wording.py:148`). U+0085, U+2028, U+2029 and bidirectional overrides (U+202E) pass into the sealed authorization and into emails. | **Suspected** (read). | Refuse Unicode categories `Cc`, `Cf`, `Zl`, `Zp`. |
| F11 | LOW | **One long transaction for the whole sweep.** `expire_abandoned` makes up to 500 processor calls inside one transaction, holding the advisory and gift row locks it takes. Return pages and webhooks for those gifts wait behind it. | **Suspected**. | Per-row transactions (as F2). |
| F12 | LOW | **`ready_schedules` never makes progress on some rows.** It returns rows that `_finish_schedule` will never activate (kind mismatch, authorization naming another method). They are returned and logged at `error` on every sweep, and more than 500 of them starve the rest (`repository.py:352-361`). | **Suspected**. | Filter on the method kind in SQL, or mark such schedules blocked. |
| F13 | LOW | **A repeating gift whose first payment comes back failed still activates the schedule** and queues both the failure notice and the schedule confirmation (`service.py:557-559`, no check of the payment's status). | **Suspected**. Rare: a card page does not complete on a decline. | Activate only on `succeeded` or `processing`. |
| F14 | LOW | **`Completed.already` is unreliable.** A call that moves `processing` to `succeeded` returns `already=True` (`:560-562`). | Read. | Return whether this call changed anything. |

Severity counts: **BLOCKER 1, HIGH 1, MEDIUM 4, LOW 8.**

## Honesty of the hand-back

- Section 1: "Each step is skipped when already done, so repeats change nothing." Not true when the method
  save raises (F1): a repeat fails the same way.
- Contract problem 5: "raises `NotFound` (P07: 'try later') for ever". In fact P07 gives up after one hour.
  The note also leaves out that the giver cannot reach an uncommitted page if I1 commits first (F4).
- Section 4.3: "`InvalidId`/`InvalidInput` (not our reference) into `ignored`". In fact P07 maps them to
  `failed`. This is harmless.
- `test_a_method_of_the_wrong_kind_never_activates_a_schedule`: "The money is still recorded". False with the
  real P03 (F3).
- Section 7: "`checkout_ref` is the processor's checkout id if the provider appends it". No provider appends
  it (F7).
- The fakes in `tests/unit/checkout/fakes.py` leave out rules of the real packages that change P05's outcomes:
  - P02 `save_payment_method`: the customer check and the giver-status check.
  - P03 `_paid_by`: the method-kind freeze.
  - P03 `check_reason`.

## Removal experiments

Each removal is one textual change in the scratch copy, followed by `tests/unit/checkout` and
`tests/integration/checkout`.

| # | Protection removed | Result |
|---|---|---|
| R1 | advisory lock in `complete_checkout` (payment mode) | Caught only by `test_both_completions_wait_on_the_checkouts_lock_before_reading`, which asserts on the fake's call list. **No behavioural test.** With the real database (E5, lock removed, 3 runs), both concurrent completions returned `already=False` every time. |
| R2 | `attempt.payment_ref` in duplicate detection | caught |
| R3 | expiry sweep: page must be payment mode | **SURVIVED** (the reference check makes it redundant) |
| R4 | return page: gift's page must be payment mode | **SURVIVED** (redundant, as R3) |
| R5 | `_expire_gift` moves only `created`/`pending` | **SURVIVED** |
| R6 | `_expire_gift` finishes only a `started` attempt | caught |
| R7 | `_complete_setup` does not redo a non-pending schedule | caught |
| R8 | SQL: live authorization must be unrevoked | caught (DB) |
| R9 | SQL first gift: `due_date = start_date` | **SURVIVED** |
| R10 | SQL abandoned set-ups: no gift exists | caught (DB) |
| R11 | SQL open checkouts: `g.status = 'pending'` | **SURVIVED** |
| R12 | unmatched alert queued only when the row is new | **SURVIVED** (the fake outbox de-duplicates) |
| R13 | a second payment is never applied | caught |
| R14 | attempt finished only on a legal transition | **SURVIVED** |
| R15 | SQL ready schedules: method `active` | caught (DB) |
| R16 | `_store_customer` swallows `Conflict` | caught |

Other tests that prove less than they claim:

- `test_the_attempt_row_exists_before_the_processor_is_asked` proves the order in memory, not that the row is
  durable (F4).
- The byte-for-byte authorization test uses the same `at` for showing and storing (F5).
- `test_a_gift_without_a_page_has_nothing_to_return_to` relies on the fake keeping a gift that a real rollback
  would remove.

## For the integrator

**P05 needs from others:**

1. I1 commits the `start` transaction **before** sending the redirect, and never sends the address from
   inside the transaction (F4).
2. I1 rate-limits `start` (`checkout_per_address` plus global) and the **return page** (F6).
3. I1 asks for the method first for repeating gifts, shows `authorization_text` escaped, and, once F5 is fixed,
   posts back its hash.
4. I1 puts `{CHECKOUT_SESSION_ID}` in the success address, or P05 does (F7).
5. A job runs `expire_abandoned` per church at least hourly. It must not run inside a long-lived shared
   transaction until F2 and F11 are fixed.
6. P04 keeps `fetch_event_object` working by `object_kind`/`object_ref` for `PAYMENT_METHOD` (P05's work-around
   for contract gap 1). Both of P04's current providers do. Better: add `fetch_payment_method(ref)` to the contract.
7. P03 adds an `UnmatchedReason` for "gift cancelled" and for "another method kind" (F3), and a setter for
   `gift_attempts.checkout_ref`.
8. Schema: `schedules.setup_checkout_ref` (F7, F8).
9. P07 keeps routing checkout and payment events of a `pending` gift through `complete_checkout` (it does).
   P07's `NOT_READY_GRACE` rationale must be corrected (F4).

**Others need from P05:**

1. `complete_checkout` never raises on a payment that took money. Today it does (F1, F3).
2. `start` with durable rows before the processor call (F4).

## What held up

- **Return and webhook at the same moment** (real locks, real P03, 5 runs): one succeeded gift, one receipt,
  one `already=False` (E5).
- Amount, gift reference, attempt reference and cancelled-gift checks before a payment changes a gift. A second
  payment or another page is recorded as unmatched, not applied.
- Server-side checks before any write: switches, limits (including the bool/float trick), features, active fund
  and giver status.
- Only `https://` processor pages are used. The address's `checkout_ref` is ignored for gifts.
- The covered fee comes only from `fee_rate_for`, and a covering page offers one method.
- The authorization round trip through the real P03 sealing is exact for the same `at`, Unicode included.
- SQL is parameterised and runs under row-level security in `tenant_tx`. Logs and exceptions carry ids only.
  `GiftRequest` and `AuthorizationTerms` hide their contents in `repr`.
- Double-submitting a repeating gift does not double-charge: the second page is abandoned and expires.
