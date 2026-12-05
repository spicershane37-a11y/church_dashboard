# Contract gaps: consolidated from the eleven Phase 1 hand-backs

Written 2026-12-05 from the merged tree (`f164f9d`). Sources: `docs/giving/BUILD.md` sections
1, 4 to 6; `giving/docs/dev/package-contracts.md`; `giving/src/giving/contracts/`;
`giving/migrations/0001_initial.sql`; the eleven hand-backs in this folder; the three
`CONTRACT GAP:` markers (`audit/writer.py:67`, `checkout/service.py:573`,
`checkout/service.py:831`); and the package code where a claim needed checking. Nothing was
run; every "verified" below means read in both packages' code.

Abbreviations. Notes: `ten` tenancy.md, `vg` vault-givers.md, `led` ledger.md, `prov`
providers.md, `co` checkout.md, `sch` scheduler.md, `wh` webhooks.md, `rec` reconcile.md,
`auth` auth.md, `az` authz-audit.md, `nt` notify.md; `§3.4` = section 3 item 4. Paths in
code references are under `giving/src/giving/`.

Resolution types: **(a)** contract change, **(b)** schema change for migration 0002, **(c)**
code change in named packages, **(d)** wiring instruction for the integrator, **(e)** accept
as is and document. Priority: **BLOCKS-INTEGRATION**, **NEEDED-BEFORE-REAL-MONEY**,
**LATER**. "Lead" items are listed again in section 6.

---

## 1. Master list

### A. Wiring and the audit log (break the first end-to-end run)

**1. P01's audit actions are not in P10's list.** BLOCKS-INTEGRATION. (c)
- Sources: ten §4 (table of actions), az §4 ("audit actions and keys are those in `audit/actions.py`").
- Problem: `ChurchAdmin` writes `settings.update`, `switch.church`, `church.status`,
  `processor.connect` (`tenancy/admin.py:122,146,161,200`). `audit/actions.py:29-57` knows
  none of them; `audit/writer.py` `_check` raises `InvalidInput("not an action the audit log
  knows")`. Every settings change, switch, status change and processor connection made
  through `ChurchAdmin` rolls back.
- Packages: P01, P10, I1.
- Builders: P01 asked P10 to allow them; P10 published a closed list without them. Both
  tested with fakes of the other.
- Recommendation: P10 adds to `EVENT_KEYS`: `settings.update: {changed}`, `switch.church:
  {giving_enabled, recurring_paused}`, `church.status: {from_status, to_status}`,
  `processor.connect: {usable}`. (Not the decided-action names: P01 audits every allowed
  change itself, so `require` must not also be used, or there are two entries.)

**2. P04's `provider.key_opened` entry is refused by P10.** BLOCKS-INTEGRATION. (c)
- Sources: prov §3.2, §7; az §4.
- Problem: `providers/factory.py:127-135` writes data `{"processor", "mode"}`;
  `audit/actions.py:50` allows only `{"provider_account_id", "key_version", "purpose"}`.
  Every `provider_for` / `provider_for_account` raises `InvalidInput`: no checkout, no
  charge, no webhook, no payout pull, no probe.
- Packages: P04, P10; transitively P01, P05 to P08.
- Builders: each picked its own key set; both tested against stand-ins.
- Recommendation: P10 widens the entry to `{"processor", "mode", "provider_account_id",
  "key_version", "purpose"}` (the subject already carries the account id; P04 unchanged).

**3. Nobody creates a church's first data keys.** BLOCKS-INTEGRATION. (d)
- Sources: vg §3.1, §7; auth §7 ("index key must exist before `invite_user`").
- Problem: `create_tenant` makes no `tenant_keys` rows; `create_church` runs in service scope,
  which cannot write them. Without keys, `seal` raises `NoDataKey`: P04 `add_account`, P09
  `invite_user` (`Conflict`), P10 sealed notes, P11 outbox all fail. `GiversApi` methods with
  `at` call `ensure_church_keys` themselves; nobody else does.
- Recommendation: I1's create-church command: `create_church` in `service_tx`, commit, then
  in `tenant_tx(new id)` `vault.ensure_church_keys(conn, tid, vault=, at=)` before anything
  else. Idempotent; run it again at start of every operator command touching a church.

**4. `notify.enqueue_email` does not exist.** BLOCKS-INTEGRATION. (d), doc in (a)
- Sources: nt §3.1, §7; co §7, sch §8, wh §7, rec §7 (`enqueue_email=notify.enqueue_email`);
  auth §7 (`from giving.notify import enqueue_email`).
- Problem: `notify/__init__.py` exports `Outbox`, no function. P05 to P09's wiring snippets
  fail on import.
- Recommendation: build one `Outbox(NotifyDeps(...))` and pass that instance as
  `enqueue_email` everywhere. `contracts/email.py` docstring: "``EnqueueEmail`` is an object
  P11 builds at start-up; there is no module-level function".

**5. Session cookie path disagrees with every page address.** BLOCKS-INTEGRATION. (d)
- Sources: auth §7 (`Path=/<church slug>`); `TenantRecord` docstring, co §7, `notify/deps.py:69`
  (`/c/<slug>/...`).
- Problem: a cookie with `Path=/<slug>` is never sent to `/c/<slug>/...`: nobody stays signed in.
- Recommendation: `Path=/c/<slug>`. I1 owns the cookie.

**6. Email links need a slug from a tenant id; no contract gives it.** BLOCKS-INTEGRATION. (a) + (d)
- Sources: nt §3.7, §7.
- Problem: `BaseUrlLinks(base_url, slugs)` needs a `SlugLookup.slug_for(tenant_id)`
  (`notify/deps.py:56`); nothing implements it; `TenancyApi` has `tenant_by_slug` but no
  `tenant_by_id` in service scope. `Delivery` cannot render any email without links.
- Recommendation: (d) I1 implements `SlugLookup` with `tenant_tx(pool, tid)` +
  `TenancyApi.get_tenant(conn).slug`. (a) later: `TenancyApi.tenant_by_id(conn, tid)` (service).

**7. First officer of a church: no contract path.** BLOCKS-INTEGRATION. (d), (a) in item 9
- Sources: auth §3.1; az §4 ("operator may grant church roles ... `granted_by` empty").
- Problem: `users` writers (`invite_user`) exist only on `AuthService`; granting needs
  `Roles.grant_role(by=operator principal)`; nothing documents the sequence.
- Recommendation: operator command, in one `tenant_tx`: `ensure_church_keys` →
  `AuthService.invite_user` → `Roles(audit, vault).grant_role(uid, OFFICER,
  by=Principal(OPERATOR, tid, label=...))` → operator audit entry (`operator.access`) →
  `request_user_link`. Steward can only be granted later by a second officer (D34).

**8. `AuditFunction` cannot reach P02's `seal`.** LATER. (d)
- Sources: az §3.1; marker `audit/writer.py:67`.
- Problem/what was done: P10 looks up `giving.vault.seal` by name at call time. P02 exports
  it (`vault/__init__.py`), so it works.
- Recommendation: wire `AuditWriter(seal=vault.seal)` explicitly and pass that instance as
  `audit` everywhere; remove the by-name lookup later.

**9. `AuthApi` lacks the functions I1 needs.** BLOCKS-INTEGRATION. (a); interim (d)
- Sources: auth §3.1, §3.4, §3.5, §3.9, §7.
- Problem: `invite_user`, `disable_user`, `pending_user_for`, `redeem_link(previous_token=)`,
  `purge_expired` exist only on `AuthService`.
- Recommendation: add them to `AuthApi` as built; until then I1 types against `AuthService`.

### B. Payment methods, banks, checkout

**10. Bank mandate is lost with Stripe: every recurring bank completion fails.** NEEDED-BEFORE-REAL-MONEY. (c)
- Sources: prov §3.4; co §3.1; marker `checkout/service.py:831`; vg §4 (`save_payment_method` refusals).
- Problem: Stripe's PaymentMethod has no mandate: `providers/stripe_shapes.py:361,373`
  return `mandate_ref=None`, `verified=True`. P02 refuses a verified bank with no mandate
  (`givers/api.py:127-128`). P05 passes the fetched state unchanged
  (`checkout/service.py:764-775`) although `CheckoutResult.mandate_ref` has it. Result with
  Stripe: `complete_checkout` raises `InvalidInput`; P07 records the event `failed` (final,
  `webhooks/service.py:154-156`); a first gift whose money was taken stays `pending`.
  `FakeProvider` carries the mandate on the method (`providers/fake.py:176`), so every test passes.
- Recommendation: P05 `_save_method` uses `dataclasses.replace(state,
  mandate_ref=state.mandate_ref or result.mandate_ref)`; P04 makes the Fake's
  `PaymentMethodState` carry `mandate_ref=None` like Stripe so tests see the real shape.

**11. Unverified bank accounts (micro-deposits) are treated as verified; nothing ever verifies them.** NEEDED-BEFORE-REAL-MONEY. Lead (D-5). (c)
- Sources: prov §2, §3.4; co §2 ("bank account that never verifies"), §1 expire; wh §2, §3.3.
- Problem: neither provider ever sets `PaymentMethodState.verified=False`; a Stripe set-up
  awaiting micro-deposits reads `complete` with a method. P05 activates the schedule; nothing
  moves a `pending_verification` method to `active` (P07 ignores payment-method events,
  `webhooks/apply.py:156-158`); P05's `expire_abandoned` "activate when active" path is dead.
- Builders: P04 left `verified=True`; P05 trusts `method.status`; P07 ignores; P02 supports
  the state but nobody feeds it.
- Recommendation: instant verification only in this build: P04 sets
  `payment_method_options[us_bank_account][verification_method]=instant` on every Checkout
  Session; P05 refuses a completed checkout whose intent is not `succeeded`/`processing`
  (payment) or whose SetupIntent is not `succeeded` (set-up), via a new
  `CheckoutResult.method_ready: bool` (a). Micro-deposits come back only with items 13 and a
  give-up rule.

**12. No `fetch_payment_method`; P05 fakes an event to read a method.** LATER. (a)
- Sources: co §3.1; marker `checkout/service.py:831`.
- What was done: `ProviderEvent(event_id="giving-checkout-read-<ref>")` passed to
  `fetch_event_object`; both providers fetch by kind and ref only, so it works.
- Recommendation: `PaymentProvider.fetch_payment_method(ref) -> PaymentMethodState`.

**13. `GiversApi` cannot find a method by processor reference; payment-method events are ignored.** LATER (NEEDED-BEFORE-REAL-MONEY if micro-deposits are allowed). (a) + (c)
- Sources: wh §2, §3.3.
- Problem: detached or expired cards, verified banks: never applied.
- Recommendation: `GiversApi.payment_method_by_ref(conn, ref) -> PaymentMethodRecord | None`;
  P07 applies `payment_method.*`/`mandate.*` (status only, through
  `set_payment_method_status`, then `SchedulerApi.block_schedules_using`).

**14. The webhook secret cannot exist when the account is added.** NEEDED-BEFORE-REAL-MONEY. (a) + (b) + (c)
- Sources: prov §3 (implicit), contracts/webhooks.py (`WEBHOOK_PATH` contains the account id).
- Problem: `ProviderAccountsApi.add_account` requires `webhook_secret`
  (`providers/accounts.py:59-70`); Stripe issues the secret only when the endpoint is
  registered; the endpoint URL contains `provider_accounts.id`, which exists only after
  `add_account`. `ChurchAdmin.connect_processor` adds and activates in one call
  (`tenancy/admin.py:186-193`). With the Fake any string works, so tests pass.
- Recommendation: (a) `add_account(webhook_secret: str | None = None)`, new
  `ProviderAccountsApi.set_webhook_secret(conn, account_id, secret, *, at)` (pending accounts
  only, once). (b) `provider_accounts` CHECK: `status <> 'active' or webhook_secret_sealed is
  not null`. (c) P01 splits `connect_processor` into add (shows the endpoint URL), set secret,
  probe-and-activate.

**15. A set-up checkout's page, account and return are not recorded.** LATER. (b) + (a) + (c)
- Sources: co §3.2, §7.
- Problem: no `schedules` column for the set-up page; neither P04
  (`providers/stripe_provider.py:175` passes `success_url` unchanged) nor P05 appends
  `{CHECKOUT_SESSION_ID}`, so the set-up return page never completes (webhook only);
  `_complete_setup` and the return path use `provider_for` (the active account,
  `checkout/service.py:318,692`), not the account the page was made on; abandoned set-ups
  are cancelled after 4 days without asking the processor.
- Recommendation: (b) `schedules.setup_checkout_ref`, `schedules.setup_provider_account_id`;
  (a) `SchedulerApi.set_setup_checkout(conn, schedule_id, *, checkout_ref, account_id, at)`;
  (c) P05 stores it, uses `provider_for_account`, and `HttpsReturnUrls` appends
  `?session_id={CHECKOUT_SESSION_ID}` for Stripe.

**16. P05 and P07 record unmatched payments by different rules.** NEEDED-BEFORE-REAL-MONEY. (c)
- Sources: co §1, §3.4; wh §1, §3.5; led §4 ("caller records an unmatched payment").
- Problem: P05 records any completed checkout payment that does not fit, whatever its status
  (`checkout/service.py:520-533`, `778-806`): a still-`processing` bank debit becomes an
  unmatched row and an officer alert to refund money that may never arrive. P07 records only
  `succeeded` payments (`webhooks/apply.py:262`). Second rule difference (suspected, not
  run): P07's `_cannot_take` (`apply.py:242`) flags a duplicate only when the gift is
  `succeeded`; a second payment for a `processing` gift reaches `move_gift`, P03 refuses
  (`Conflict`), the event ends `failed`, and the payment is recorded nowhere.
- Recommendation: one rule in both: record an unmatched payment only when the payment is
  `succeeded`; a payment is a duplicate when the gift already has a different
  `payment_ref` (any status). P05 returns without recording for a non-succeeded mismatch
  (P07 will record it on success).

**17. The unmatched-payment alert has two different subjects and a length trap.** LATER. (a) + (c)
- Sources: wh §3.6; co §1.
- Problem: P05 uses the gift id (`checkout/service.py:804`), P07 the payment reference
  (`webhooks/apply.py:281`). The same payment seen by both paths gives two alerts; two
  payments for one gift via P05 on one day give one. A reference over 64 characters or with
  other characters fails the event (dedupe pattern).
- Recommendation: (a) `record_unmatched_payment` returns `UnmatchedPaymentId | None`
  (instead of `bool`); (c) P05 and P07 use that id as `subject_id`.

**18. No reason code for "paid for a cancelled gift".** LATER. (a) + (b)
- Sources: co §3.4; wh §3.5; marker `checkout/service.py:573`.
- Builders: both use `unknown_reference` (consistent).
- Recommendation: `UnmatchedReason.GIFT_CANCELLED`; 0002 extends the CHECK.

**19. `start` writes the attempt in the same transaction as `create_checkout`.** NEEDED-BEFORE-REAL-MONEY (wiring only). (e) + (d)
- Sources: co §3.5.
- What happens: a crash after the page exists and before commit leaves a page naming a gift
  that never existed. P07 already covers the money: a payment event naming nothing visible
  becomes `unknown_reference` unmatched after `NOT_READY_GRACE` (`webhooks/apply.py:213-224`,
  `516-520`); the `checkout.session.completed` event ends `failed`.
- Recommendation: accept. I1 registers the endpoint for `payment_intent.*` and `charge.*`
  as well as `checkout.session.*` (otherwise the orphan is never recorded).

**20. Two first checkouts by a new giver create two processor customers.** LATER (suspected). (c)
- Sources: co §1 (`_store_customer`), vg §4 (`set_customer_ref` set once; method of another customer refused).
- Problem: the second completion logs `Conflict` on the customer, then
  `save_payment_method` refuses the method (other customer): a recurring completion fails
  after money moved.
- Recommendation: P05 records the second payment as unmatched (`duplicate_payment`) when the
  customer conflicts, instead of raising.

**21. Unauthenticated requests open the church's key and write audit rows.** NEEDED-BEFORE-REAL-MONEY. (c) + (a) + (d)
- Sources: prov §3.2 ("one audit row per webhook"); wh §2 (timing).
- Problem: `WebhookService.receive` calls `provider_for_account` (which opens the key,
  writes `provider.key_opened`) before verifying, and returns 400/404 by leaving the
  `tenant_tx` normally, so the row commits (`webhooks/service.py:116-125`,
  `providers/factory.py:127`). The return page does the same (`checkout/service.py:308`).
  Anyone can grow a church's audit chain and contend for its per-church audit lock.
- Recommendation: (c) P07 raises inside the transaction on refusal so the audit row rolls
  back; (a) new `LimitPurpose.WEBHOOK_PER_ADDRESS` (global) and
  `RETURN_PAGE_PER_ADDRESS` (church); (d) I1 applies both before calling P07/P05.

### C. Recurring gifts

**22. A late failure of a recurring charge is handled twice, differently.** NEEDED-BEFORE-REAL-MONEY. (a) + (c) + (d)
- Sources: sch §4.2, §5; wh §3.2.
- Problem: P06 built `Scheduler.record_failure` (`scheduler/service.py:82-95`) and assumes P07
  calls it. P07 cannot (SchedulerApi not on its list) and implements its own
  (`webhooks/apply.py:366-386`). Differences: failure count is `attempt.attempt_no` in P07
  (counts `not_sent`) and failed+requires_action attempts in P06 (`charging.py:321`); P07
  blocks the method but not its schedules, revokes no authorization, sends no
  `payment_method_blocked`; P07 skips a schedule's first gift (checkout attempt), P06 retries
  it. P06's next run blocks the schedule at its M9 re-check, so the gap is a day, but the
  email and retry count differ.
- Recommendation: (a) add `record_failure` and `block_schedules_using` to P07's may-call,
  `record_failure` to `SchedulerApi`; (c) P07 replaces `_after_recurring_failure` with
  `scheduler.record_failure` (after moving the gift); (d) `WebhookService` gets `scheduler=`.

**23. Changing a schedule is not in the contract; nobody owns the new wording.** NEEDED-BEFORE-REAL-MONEY. (a) + (d)
- Sources: sch §4.1.
- Problem: `Scheduler.change_schedule(conn, id, ScheduleChange, at=)` exists only on the
  class; it needs a new authorization recorded first, rendered by P05's
  `render_authorization`, which takes a `GiftRequest`, not a change.
- Recommendation: add `change_schedule` to `SchedulerApi`; add
  `CheckoutApi.authorization_text_for_change(conn, schedule_id, change, at=)` and
  `record_change_authorization(...)` (P05 renders and records); I1 calls those then
  `change_schedule`.

**24. `finish_attempt(UNKNOWN)` and the first resolver check are not described.** LATER. (a)
- Sources: sch §4.3; led §4 (due rule).
- Builders: P06 finishes `started -> unknown` then `record_unknown_check(next_check_at=+10
  min)`; P03 accepts both and counts that as check 1. Compatible.
- Recommendation: write it into the `LedgerApi` docstrings.

**25. No `LedgerApi` read of one attempt; three packages read `gift_attempts` themselves.** LATER. (a)
- Sources: sch §4.4; wh §3.4; co §3.7.
- Builders: P05 `latest_checkout_attempt`, P06 resolver lock, P07 `repository.attempt_state`.
  All read only; all depend on frozen column names.
- Recommendation: `LedgerApi.get_attempt(conn, attempt_id, *, for_update=False)` and
  `latest_attempt(conn, gift_id, kind)`; packages switch at Phase 3.

**26. `ChargeResult` has no payment time, brand or funding.** LATER. (e)
- Sources: sch §4.5.
- What was done: P06 uses the saved method's brand/funding and `answer.created_at or at`
  (`scheduler/charging.py:235-243`). Effective date differs by seconds; P08's rate check
  reads `PaymentState` from P07, not the gift.
- Recommendation: accept; document in `ChargeResult`.

**27. An off switch skips that day's recurring gifts for good.** LATER. (e); Lead (D-11)
- Sources: sch §2, §4.10.
- What was done: no gift created, next date advanced; `GiftEventReason.SWITCHED_OFF` unused.
- Recommendation: accept (PLAN 4.2 "no silent catching up"); tell officers on the switch page.

**28. The daily ceiling's meaning.** LATER. (a)
- Sources: sch §4.9. P06: sum of the day's `scheduler_runs.total_cents` asked, retries included.
- Recommendation: write that into `Limits.daily_run_ceiling_cents`.

**29. Advisory locks: the contract says the pool releases them; P06 saw otherwise.** LATER. (d) + (a)
- Sources: sch §8; rec §5 (unlock "double"); `contracts/scheduler.py` `ADVISORY_TRY_LOCK`
  docstring; `db/pool.py:69-71` (`pg_advisory_unlock_all` on reset).
- Recommendation: every session-level lock holder unlocks explicitly (P06, P07, P08 already
  do); no transaction-mode pgbouncer; docstring says "do not rely on the pool".

**30. Lock names used but not in `LockName`.** LATER. (a)
- Sources: ten §3.4; vg §3.5; az §3.5; co (code).
- Names: `giving.tenant_status` (P01), `giving.vault.keys` (P02, exclusive and shared),
  `giving.user_roles` (P10), `giving.checkout:<checkout ref>` (P05; not church-scoped,
  `checkout/repository.py:39,179`).
- Recommendation: add all four to `LockName` (`lock_text` refuses the trigger-owned ones; add
  an `xact` note).

**31. The resolver acts only on saved charges; `unknown_attempts_due` returns every kind.** LATER. (e)
- Sources: sch §5. Checkout attempts never become `unknown` today. Document.

### D. Deposits and the rate check

**32. The rate check cannot say which payments it counted.** LATER. (b)
- Sources: rec §3.1; wh §4 (P08 must be idempotent per payment).
- What was done: P08 counts a match only if the payment is newer than
  `rate_check.updated_at`. Safe; can delay verification.
- Recommendation: (b) table `rate_check_payments (tenant_id, payment_ref, counted_at,
  primary key (tenant_id, payment_ref))`; P08 inserts `on conflict do nothing` and counts only
  new rows.

**33. A failed refund's payout line.** LATER. (a)
- Sources: rec §3.2; prov §4.
- Builders: P04 maps `refund_failure` to a positive `refund` line with the same `re_` id;
  P08 matches it to `refund_reversal`. Compatible.
- Recommendation: write it into `PayoutLineCategory.REFUND`.

**34. Lines the ledger cannot explain block the month for ever.** NEEDED-BEFORE-REAL-MONEY. (b) + (a) + (c); Lead (D-2)
- Sources: rec §2, §3.4.
- Problem: processor `adjustment`/`other` lines and failed payouts stay `mismatch`; the
  trigger refuses sign-off.
- Recommendation (if the lead agrees): (b) acknowledgement columns on `payout_lines` and
  `payouts`; (a) `ReconcileApi.acknowledge_line(conn, line_id, *, code, by, at)`; (c) P08
  treats acknowledged lines as explained and re-checks; I1 requires step-up and audits.

**35. No method sets the rate check to `applied`.** LATER. (a)
- Sources: rec §2, §3.5.
- Recommendation: `ReconcileApi.record_rate_applied(conn, *, applied_on, at)`.

**36. The database lets a month be signed before it ends.** LATER. (e)
- Sources: rec §3.6. P08 refuses in code in the church's zone. Accept.

**37. Payouts on a replaced account are never pulled.** NEEDED-BEFORE-REAL-MONEY. (c) + (a)
- Sources: rec §2; contracts/provider.py `provider_for` docstring ("a payout pull").
- Problem: after an account is replaced, its remaining payouts (and their gifts) are never
  matched; the self-check compares only the active account.
- Recommendation: (a) docstring: payout pulls and the self-check use `provider_for_account`
  for every non-pending account; (c) P08 loops over them. Also document `pull_payouts`'s
  return (rec §3.7: payouts recorded or re-checked).

**38. 1099-K tie and the fees-report fallback.** LATER. (e)
- Sources: rec §2; prov §2. No contract reads either. Payments with fees billed separately
  are not judged for the rate check.

### E. Sign-in

**39. `BlindIndexFunction` returns no key version.** LATER. (a) + (c)
- Sources: auth §3.2; vg §1 (`blind_index_versioned`).
- Builders: P09 reads `max(version)` from `tenant_keys` (`auth/repo.py:54-60`), racing
  rotation; P02 already offers `blind_index_versioned`.
- Recommendation: `BlindIndexVersionedFunction` in `contracts.vault`; P09 uses it.

**40. Key rotation is incomplete: P04, P09, P11 supply no re-sealers; index rotation is refused for any church with users.** LATER. (a) + (c)
- Sources: vg §2, §3.3, §3.7.
- Problem: `vault.rotation` needs `Resealer`/`Reindexer` from each owner; only P02's exist
  (grep). `rotate_index_key` refuses every church with a user (all active churches).
- Recommendation: move both protocols to `contracts.vault`; P04 (`provider_accounts`), P09
  (`users` sealed columns and `email_bidx`), P11 (`outbox_emails.params_sealed`) implement them.

**41. "Code confirmed" is `stepped_up_at IS NOT NULL`.** LATER. (e)
- Sources: auth §3.3. Safe (a code was just entered). Document in `confirm_totp`.

**42. Per-address limits on redeeming links and on checkout are I1's.** NEEDED-BEFORE-REAL-MONEY. (d)
- Sources: auth §3.6; co §2, §7.
- Recommendation: I1 calls `RateLimiter.hit` for `SIGN_IN_ATTEMPT_PER_ADDRESS` in its own
  committed `tenant_tx` before `redeem_link`; `CHECKOUT_PER_ADDRESS` (church) and
  `CHECKOUT_PER_ADDRESS_ALL_CHURCHES` (`service_tx`) before `start`.

**43. A user's sealed identity shape is fixed nowhere.** LATER. (a) + (e)
- Sources: auth §3.8; nt §3.2.
- Builders: P09 seals `{"name","email"}` unsorted, ASCII-escaped (`auth/service.py:425`); P02
  sorted, UTF-8 (`givers/identity.py:63-67`); P11 parses JSON (`notify/outbox.py:315`).
  Compatible.
- Recommendation: `SealPurpose.USER_IDENTITY` comment: JSON object with `name` and `email`.

**44. A lost authenticator cannot be replaced.** NEEDED-BEFORE-REAL-MONEY. (a); Lead (D-3)
- Sources: auth §2.
- Recommendation: `AuthApi.reset_authenticator(conn, user_id, *, at)` (user back to
  `invited`, TOTP secret cleared, every session revoked; `totp_last_step` kept), called by
  I1 after `decide(MANAGE_USERS)` with step-up, by another officer, audited.

**45. Five ways of finding "this church" in a transaction.** LATER. (a) / (c)
- Sources: led §3.1; vg §3.8; prov §3.1; auth §3.7.
- Builders: P02, P03, P04 `select id from tenants`; P09 `select app_tenant_id()`; P05
  `TenancyApi.get_tenant`. All correct in a `tenant_tx`.
- Recommendation: `giving.db.current_tenant(conn)` and use it everywhere at Phase 3.

### F. Who may see what, and the log

**46. "May call" lists are short.** LATER. (a: package-contracts.md)
- Sources: wh §3.1 (TenancyApi); rec §3.3 (reads `gifts`, `adjustments`,
  `unmatched_payments`, `tenant_settings`, `users`); nt §3.3 (TenancyApi `get_policy`,
  `get_settings`; GiversApi `get_giver`, `get_payment_method`; reads of `tenants`, `users`,
  `user_roles`, `schedules`, `login_tokens`, `givers`, `audit_log`); item 22 (P07 →
  SchedulerApi).
- Recommendation: update `package-contracts.md` to what was built.

**47. A `Decision` does not name what it was made for.** LATER. (a) + (c)
- Sources: vg §3.4.
- Recommendation: `Decision.resource: Resource | None` set by `decide`; P02 `read_identity`
  refuses unless `kind is GIVER_RECORD and owner_giver_id == giver_id`.

**48. No church-wide distinct-giver count.** LATER. (a) + (c)
- Sources: az §3.2, §7. P10 uses the largest fund's count as a lower bound (hides more).
- Recommendation: `LedgerApi.giver_count(conn, *, start, end) -> int`.

**49. Who sees names in the church export.** LATER. (e); Lead (D-6)
- Sources: az §3.3. `Action.EXPORT_CHURCH_DATA` comment says "names included";
  `DecideFunction` says identity only for the steward. P10 followed `DecideFunction`.

**50. Deposit lines show amounts; the audit export shows giver ids.** LATER. (e); Lead (D-7)
- Sources: az §3.4.

**51. Totals screens: one tree, ended periods only.** NEEDED-BEFORE-REAL-MONEY. (d); Lead (D-8)
- Sources: az §2, §7.
- Recommendation: I1 shows only subsets of one protected tree per church and year (year → fund
  → month), for ended periods only.

**52. Denied attempts are not logged.** LATER. (e)
- Sources: az §2.

**53. Global switches and operator commands: which log.** LATER. (c) + (d)
- Sources: ten §2, §3.6; D22.
- Recommendation: P10 adds `switch.global {switch, is_off, reason}`; I1's command writes it to
  every non-closed church's chain; every other operator command writes `operator.access` to
  the affected church and queues `operator_access_notice`.

**54. `RolesApi` takes no policy.** LATER. (e)
- Sources: az §3.6. Caller decides `MANAGE_USERS` first (az §7).

### G. Churches and settings

**55. A church can move itself along any allowed status move.** NEEDED-BEFORE-REAL-MONEY. (b)
- Sources: ten §3.3, §3.4.
- What was done: P01 allows a church only `pending <-> active` and takes a status lock; the
  database function allows `suspended -> active` from the church's own transaction.
- Recommendation: 0002 replaces `set_tenant_status`: outside service scope only
  `pending -> active` and `active -> pending`.

**56. `ChurchPolicy` is looser and mutable.** LATER. (a)
- Sources: ten §3.1, §3.2.
- Recommendation: `from_json` refuses unknown keys, missing keys and missing `version` (like
  the other settings types); `widen`/`narrow` frozen (`MappingProxyType`).

**57. `TenancyApi` error list omits `PermissionDenied`.** LATER. (a)
- Sources: ten §3.5.

**58. The gate does not lock what it reads.** LATER. (e) + (d)
- Sources: ten §3.7. Callers call `require_giving_enabled` in the same transaction,
  immediately before each charge (P05 `start`, P06 step 1 and replays).

**59. Time zones Python knows and the database refuses.** LATER. (e)
- Sources: ten §3.8. P01 requires both.

**60. Activation: steps and guarding action.** LATER. (d) + (e)
- Sources: ten §3.6, §4, §7.
- Recommendation: I1's checklist: complete profile, processor account active (item 14 split),
  `set_church_status(active)` (guarded by `manage_settings`, step-up), then
  `set_church_switches(giving_enabled=True)` (default false). Accept `manage_settings`.

### H. Keys and the ledger schema

**61. Append-only sealed columns can never be re-sealed; data keys can never be re-wrapped.** LATER. (b)
- Sources: vg §3.2. Retired keys must be kept for ever.
- Recommendation: 0002 grants `update (wrapped_key, kek_id, kek_version)` on `tenant_keys`
  with a trigger allowing only those three columns to change. Append-only columns stay under
  old keys (accept).

**62. `tenant_keys` has no guard.** LATER. (b)
- Sources: vg §3.6. Trigger: `retired_at` set once, never on the newest version of a kind.

**63. `set_checkout_ref` and `set_next_attempt` take no time.** LATER. (a)
- Sources: led §3.3. `gifts.updated_at` stays stale. Add `at`.

**64. `authorizations.schedule_id` foreign key.** LATER. (e)
- Sources: led §3.4. The note is wrong: 0001 adds `foreign key (tenant_id, giver_id,
  schedule_id) references schedules` (after `create table schedules`). P03's own check is
  harmless.

**65. An unmatched payment can be decided twice in the database.** LATER. (b)
- Sources: led §3.5. Trigger: once `status = 'resolved'`, nothing changes.

**66. `Funding` says banks are `unknown`; `gifts` needs NULL.** LATER. (a)
- Sources: led §3.6. Docstring: `payment_methods.funding = unknown`, `gifts.funding = NULL`
  for banks.

**67. Reason-to-move pairing lives only in P03.** LATER. (a)
- Sources: led §3.7. Move `REASON_TARGETS`/`REASON_SOURCES` into `contracts.reasons`. (P06's
  `giver_cancelled` for a changed schedule is allowed by it.)

**68. Test factory dates gifts in UTC.** LATER. (c, Phase 0 fixtures)
- Sources: led §3.9.

**69. No setter for the attempt's `checkout_ref`.** LATER. (e)
- Sources: co §3.3. Already done: `Ledger.set_checkout_ref` also names the gift's open
  checkout attempt (`ledger/api.py:185`). Document in the contract.

### I. Providers

**70. `ProviderAccountsApi` does not take the church id.** LATER. (e)
- Sources: prov §3.1. Read from the transaction (item 45).

**71. Fake vocabulary gaps and Fake/Stripe differences.** LATER. (a) + (c)
- Sources: prov §3.3; item 10.
- Recommendation: scenarios for failing `create_checkout`, partial lookup, unverified bank,
  revoked key (401); Fake method state without mandate (item 10).

**72. `credential_version` and `account_ref` have no defined use.** LATER. (a) + (c)
- Sources: prov §2, §3.5, §3.6.
- Recommendation: `credential_version` stays 1 (one key per account, D36; doc);
  `probe_and_activate` stores `account_ref` from the probe.

**73. Stripe behaviour assumed, not verified.** NEEDED-BEFORE-REAL-MONEY. (d)
- Sources: prov §8 (19 items, D32 above all); sch §5; contracts/provider.py `resolver_action`.
- Recommendation: the live-sandbox pass runs prov §8 in full before any real money.

**74. The Stripe library sends platform details and `ai_agent` in its headers.** LATER. (e)
- Sources: prov §7.

### J. Messages and statements

**75. Officer alerts with no active officer vanish.** NEEDED-BEFORE-REAL-MONEY. (c); Lead (D-1)
- Sources: nt §3.4.

**76. Which corrections count on a statement.** NEEDED-BEFORE-REAL-MONEY. (e); Lead (D-4)
- Sources: nt §3.5; led §4. P03 and P11 agree: total plus every adjustment, whatever its date.

**77. A statement cannot be resent.** LATER. (a) + (b)
- Sources: nt §2, §3.6.
- Recommendation: `TemplateKind.STATEMENT_RESEND`, params `{statement_id, audit_seq}`,
  dedupe on both (the steward's audited `resend_statement` entry makes it unique).

**78. Nobody calls `correct_for_giver` after a correction.** NEEDED-BEFORE-REAL-MONEY. (d)
- Sources: nt §7; wh (P07 records adjustments only).
- Recommendation: I1 daily job per church: for each giver with an adjustment recorded since the
  last run whose gift's year is closed, `statements.correct_for_giver`.

**79. Opening a user's address.** LATER. (e)
- Sources: nt §3.2. P11 reads `users`/`user_roles` and opens after `decide(SEND_MESSAGE)`.
  Document.

**80. The console sender prints bodies.** LATER. (e)
- Sources: nt §3.8. Stream is a developer terminal, never the log.

**81. Monthly summary has no counts.** LATER. (e)
- Sources: nt §2.

### K. Responsibilities nobody owns

**82. A person settling an unknown gift.** NEEDED-BEFORE-REAL-MONEY. (a) + (d)
- Sources: sch §5 (`unknown_needs_person` alert); contracts/reasons.py `PERSON_DECIDED`.
- Problem: an alert is sent; no API finishes the attempt and moves the gift together.
- Recommendation: `LedgerApi.settle_unknown(conn, attempt_id, *, outcome, payment, by, at,
  zone)` (finishes the attempt, moves the gift with `person_decided`); I1 page behind a new
  `Action.SETTLE_UNKNOWN` (officer, step-up, audited).

**83. Deciding an unmatched payment; `kept_as_new_gift` changes no books.** NEEDED-BEFORE-REAL-MONEY. (e); Lead (D-9)
- Sources: contracts/reasons.py `UnmatchedResolution`; rec §1 (resolved explains the line).
- Problem: `resolve_unmatched_payment` exists; nothing calls it; "kept" money is in no gift,
  no total, no statement.

**84. Audit entries nobody writes.** NEEDED-BEFORE-REAL-MONEY. (d)
- Sources: sch §3; rec §2, §4; auth §3.1; ten §2.
- Recommendation: I1 writes them in the same transaction: schedule changes and cancels
  (`manage_own_giving` is not audited by `decide`; staff-initiated changes are), sign-off
  (`sign_off_month`), invite/disable (`manage_users`), operator commands (`operator.access`),
  processor changes outside `ChurchAdmin`.

**85. Jobs nobody runs.** BLOCKS-INTEGRATION. (d)
- Sources: every note's section 7. List in section 3.

**86. Alerts that nothing sends.** LATER. (e)
- `AlertCode.SWITCH_CHANGED`, `PROVIDER_KEY_UNSAFE`; `operator_access_notice` (S15) has a
  template but no flow.

**87. Archived funds and their schedules.** LATER. (e); Lead (D-10)
- Sources: led §4.

**88. One-time bank gifts record no authorization.** NEEDED-BEFORE-REAL-MONEY. (e); Lead (D-12)
- Sources: co §2.

**89. Card wording says "will not keep trying"; the rules retry three times.** NEEDED-BEFORE-REAL-MONEY. Lead (D-13)
- Sources: co §3.8.

**90. Twice-a-month anchors are P05's rule only.** LATER. (a)
- Sources: co §3.6, §4.4. Write the rule into `GiftRequest`/`NewSchedule`.

**91. `expire_abandoned` stops at the first unexpected error.** LATER. (c) + (d)
- Sources: co §2. P05 wraps each row in a savepoint; until then I1 runs it per church and logs.

**92. 404 and 400 do not take equal time on the webhook route.** LATER. (d)
- Sources: wh §2. I1 answers identical bodies; P07 does no dummy work.

---

## 2. Incompatible assumptions between packages

Each verified in both packages' code. "Breaks" = a call that raises, or money/data lost.

| # | Between | What each side assumes | Evidence | Effect |
|---|---|---|---|---|
| X1 | P01 / P10 | P01 audits under `settings.update`, `switch.church`, `church.status`, `processor.connect`; P10 accepts only its listed actions | `tenancy/admin.py:122,146,161,200`; `audit/actions.py:29-57`; `audit/writer.py` `_check` | Breaks: every `ChurchAdmin` change rolls back (item 1) |
| X2 | P04 / P10 | P04 `data={"processor","mode"}`; P10 allows `provider_account_id, key_version, purpose` | `providers/factory.py:132`; `audit/actions.py:50` | Breaks: every key opening raises; nothing reaches a processor (item 2) |
| X3 | P05,P06,P07,P08,P09 / P11 | callers expect a function `notify.enqueue_email`; P11 exports only `Outbox` | `notify/__init__.py`; co §7, sch §8, wh §7, rec §7, auth §7 | Breaks wiring as written (item 4) |
| X4 | P04 (Stripe) / P02 / P05 | Stripe method state has no mandate; P02 refuses a verified bank without one; P05 does not merge `CheckoutResult.mandate_ref`; the Fake carries it | `providers/stripe_shapes.py:361,373`; `givers/api.py:127-128`; `checkout/service.py:764-775`; `providers/fake.py:176` | Breaks with Stripe only: recurring bank completion fails, event `failed` (item 10) |
| X5 | P04 / P05 / P07 / P02 | P05 expects a later event to make a `pending_verification` bank `active`; P04 never reports unverified; P07 ignores method events; GiversApi has no lookup by ref | `checkout/service.py:740-742`; `webhooks/apply.py:156-158`; prov §3.4 | Unverified banks treated as verified; the activation path is dead (item 11) |
| X6 | P06 / P07 | P06 expects P07 to call `Scheduler.record_failure`; P07 applies its own retry rule (`attempt_no` count), blocks only the method | `scheduler/service.py:82-95`, `scheduler/charging.py:300-326`; `webhooks/apply.py:366-386` | Different retry dates and counts; no `payment_method_blocked` email; schedules blocked a day late (item 22) |
| X7 | P05 / P07 | P05 records any non-fitting completed payment as unmatched; P07 only succeeded ones | `checkout/service.py:520-533,778-794`; `webhooks/apply.py:262` | Officers told to refund a bank debit still processing (item 16) |
| X8 | P07 / P03 | P07 treats a payment as duplicate only for a succeeded gift; P03 refuses a second payment on a processing gift and expects the caller to record it unmatched | `webhooks/apply.py:242-250`; led §4 | Suspected: the second payment ends `failed`, recorded nowhere (item 16) |
| X9 | P05 / P07 | unmatched alert `subject_id` = gift id (P05) vs payment ref (P07) | `checkout/service.py:804`; `webhooks/apply.py:281` | Duplicate or merged alerts (item 17) |
| X10 | P05 / P07 | P05 expects `InvalidInput` from `complete_checkout` to become `ignored`; P07 makes every `GivingError` `failed` | co §4.3; `webhooks/service.py:154-156` | Both final; harmless; document |
| X11 | P04 / P07 / P10 | P04 audits each key opening in the caller's transaction; P07 opens before verifying and commits on 400/404 | `providers/factory.py:127`; `webhooks/service.py:116-125` | Unauthenticated POSTs write audit rows (item 21) |
| X12 | P04 / P01 / contracts.webhooks | `add_account` needs the webhook secret; the endpoint URL needs the account id that `add_account` creates; `ChurchAdmin` adds and activates in one call | `providers/accounts.py:59-70`; `contracts/webhooks.py` `WEBHOOK_PATH`; `tenancy/admin.py:186-193` | Cannot connect a real Stripe account (item 14) |
| X13 | P04 / P05 | P05 expects the provider to append the checkout id to the success URL; P04 passes it unchanged | co §7; `providers/stripe_provider.py:175` | Set-up return pages never complete (webhook only) (item 15) |
| X14 | P05 / P04 | set-up completion uses `provider_for` (active account) not the account the page was made on | `checkout/service.py:318,692` | Wrong account after a replacement (item 15) |
| X15 | P09 / I1 pages | cookie `Path=/<slug>`; pages at `/c/<slug>/...` | auth §7; `checkout/service.py:121,133`; `notify/deps.py:69` | Breaks sign-in if followed (item 5) |
| X16 | P11 / P01 | `BaseUrlLinks` needs `SlugLookup.slug_for(tenant_id)`; no implementation; `TenancyApi` has no `tenant_by_id` | `notify/deps.py:56-69`; `contracts/tenancy.py` | No email renders until I1 supplies it (item 6) |
| X17 | P02 / P04,P09,P11 | rotation needs every owner's `Resealer`/`Reindexer`; only P02's exist | `vault/rotation.py:48-66`; grep | Index rotation refused for every church with users (item 40) |
| X18 | P09 / P02 | P09 reads the index key version from `tenant_keys`; P02 offers `blind_index_versioned` | `auth/repo.py:54-60`; `vault/__init__.py` | Race with index rotation (item 39) |
| X19 | P05 / P03 | P05 thinks no call sets the attempt's `checkout_ref`; P03's `set_checkout_ref` does | co §3.3; `ledger/api.py:185` | Harmless (item 69) |
| X20 | P03 note / 0001 | P03 says `authorizations.schedule_id` has no FK; 0001 adds one | led §3.4; 0001 `alter table authorizations add foreign key (tenant_id, giver_id, schedule_id)` | Harmless (item 64) |
| X21 | contracts / P06 | `ADVISORY_TRY_LOCK` says the pool releases locks (it runs `pg_advisory_unlock_all`, `db/pool.py:69-71`); P06 observed a lock still held | sch §8 | Rely on explicit unlock (item 29) |
| X22 | P02,P03,P04 / P09 / P05 | church read by `select id from tenants` vs `app_tenant_id()` vs `TenancyApi.get_tenant` | vg §3.8; led §3.1; prov §3.1; auth §3.7 | Compatible inside `tenant_tx` (item 45) |
| X23 | P02 / P09 / P11 | identity JSON sorted UTF-8 (P02) vs unsorted ASCII-escaped (P09); P11 parses either | `givers/identity.py:63-67`; `auth/service.py:425`; `notify/outbox.py:315` | Compatible (item 43) |

Compatible pairings checked and found consistent: refund-failure line convention (P04/P08);
receipt queued only on `succeeded` (P05, P06, P07) and P11 refusing others; `schedule_confirmation`
queued by both P05 and P06 with one dedupe key; P06/P03 `finish_attempt(UNKNOWN)`; P07's
catch-up order versus P04's `list_events_since` (oldest first); P08's `list_payouts(since)`
filter; return adjustment keyed by the payment id (P07) and matched by `payment_ref` (P08).

---

## 3. Wiring map

Order works top to bottom; there is no cycle. Each line names the providing package.

```python
clock  = SystemClock()                                        # core
pool   = make_pool(config.database_url)                       # db
vault  = LocalKeyVault.from_spec(env["GIVING_MASTER_KEYS"])   # P02
from giving.vault import seal, open_sealed, blind_index        # P02 functions

audit  = AuditWriter(seal=seal)                               # P10 (item 8)
from giving.authz import decide                               # P10, pure
roles  = Roles(audit=audit, vault=vault)                      # P10

tenancy = Tenancy()                                           # P01, no deps
givers  = Givers()                                            # P02, no deps
ledger  = Ledger(seal=seal, open_sealed=open_sealed)          # P03

factory  = DefaultProviderFactory(vault=vault, open_sealed=open_sealed,
                                  audit=audit, clock=clock,
                                  fakes=None)                 # P04; tests: FakeProviderRegistry(clock)
accounts = ProviderAccounts(vault=vault, seal=seal, factory=factory)   # P04

church_admin = ChurchAdmin(tenancy=tenancy, decide=decide, audit=audit,
                           vault=vault, accounts=accounts)    # P01

links = BaseUrlLinks(config.public_base_url, slugs=I1SlugLookup(pool, tenancy))  # P11 + I1 (item 6)
notify_deps = NotifyDeps(givers=givers, ledger=ledger, tenancy=tenancy,
                         decide=decide, seal=seal, open_sealed=open_sealed, links=links)
enqueue_email = Outbox(notify_deps)                           # P11 (item 4)
delivery   = Delivery(notify_deps, ConsoleSender(dev_stream), clock=clock, vault=vault)
statements = Statements(notify_deps, enqueue_email)

limiter = DbRateLimiter(blind_index=blind_index)              # P09
auth = AuthService(givers=givers, enqueue_email=enqueue_email, seal=seal,
                   open_sealed=open_sealed, blind_index=blind_index,
                   rate_limiter=limiter)                      # P09

reconciler = Reconciler(pool=pool, clock=clock, providers=factory,
                        enqueue_email=enqueue_email, vault=vault)   # P08

scheduler = Scheduler(SchedulerDeps(pool=pool, clock=clock, vault=vault,
                                    tenancy=tenancy, ledger=ledger, givers=givers,
                                    providers=factory, enqueue_email=enqueue_email))  # P06

checkout = CheckoutService(tenancy=tenancy, givers=givers, ledger=ledger,
                           scheduler=scheduler, reconcile=reconciler,
                           providers=factory, enqueue_email=enqueue_email, vault=vault,
                           return_urls=HttpsReturnUrls(config.public_base_url),
                           reads=PgCheckoutReads())           # P05

webhooks = WebhookService(pool=pool, providers=factory, clock=clock, vault=vault,
                          ledger=ledger, checkout=checkout, givers=givers,
                          reconcile=reconciler, tenancy=tenancy,
                          enqueue_email=enqueue_email)        # P07 (+ scheduler=, item 22)
```

Dependency graph (edges = "needs"): P10 → P02; P01 → P10, P04; P03 → P02; P04 → P02, P10;
P11 → P01, P02, P03, P10, I1(links); P09 → P02, P11; P08 → P04, P11; P06 → P01, P02, P03,
P04, P11; P05 → P01, P02, P03, P04, P06, P08, P11; P07 → P01, P02, P03, P04, P05, P08, P11
(+ P06). No cycle. `ChurchAdmin` depends on P04, which depends on P10's `audit`; P10 does not
depend on P01 (`RolesApi` takes no policy), so no cycle there either.

Start-up conditions: migration 0001 applied; both `service_switches` rows present (missing =
off); `ConsoleSender` stream is not the program log; no transaction-mode pooler.

Per-church set-up (operator command, in order): `create_church` (`service_tx`) →
`ensure_church_keys` (`tenant_tx`) → invite first user and grant `officer` (item 7) →
officer: profile, `ChurchAdmin.connect_processor` (split per item 14), register webhook
`POST /hooks/<tenant uuid>/<account uuid>` for `checkout.session.*`, `payment_intent.*`,
`charge.*`, `charge.dispute.*`, `refund.*`, `payment_method.*`, `payout.*` →
`set_church_status(active)` → `set_church_switches(giving_enabled=True)`.

Jobs (I1), per church from `Tenancy.active_tenants` (`service_tx`):

| Job | Call | When |
|---|---|---|
| Daily run | `scheduler.run_day(tid, run_date=local_date(clock.now(), zone))` | early morning church time; again same day if `failed` |
| Resolver | `scheduler.resolve_unknown(tid)` | every 10 minutes |
| Catch-up | `webhooks.catch_up(tid)` | hourly and at start-up |
| Abandoned pages | `checkout.expire_abandoned(conn, at=)` in a `tenant_tx` | at least hourly |
| Payouts | `reconciler.pull_payouts(tid, since=local today - 40 days)`; skip on `SwitchedOff` | daily |
| Self-check | `reconciler.self_check(tid)` | daily, after payouts |
| Outbox | `delivery.deliver_due(pool, tid)` (pending churches too) | every few minutes |
| Sessions | `auth.purge_expired(conn, at=)` | daily |
| Audit chain | `verify_chain(conn, tenant_id=tid, anchor=<last head sent>)` | daily; alert on problem |
| Monthly summary | `queue_monthly_summary(enqueue_email, conn, "YYYY-MM", ...)` | monthly |
| Statements | `statements.issue_year(conn, year, ...)` | January (refused before year end) |
| Corrections | `statements.correct_for_giver(conn, giver_id, ...)` | daily (item 78) |
| Rotation | `rotate_seal_key` → `reseal_all(..., resealers=all owners)`; `rotate_index_key(..., reindexers=)` | on demand (item 40) |

Route-level (I1): webhook route reads raw bytes, parses ids with `parse_id`, caps body size,
no CSRF/session middleware, identical bodies for 400/404, rate limit (item 21). Return page
calls `checkout.complete_from_return`; show thanks only from the returned `Completed`.
Repeating-gift form asks the method first; show `authorization_text` and `cover_fee_offer`,
call `start` the same day. Sign-in link GET never redeems.

---

## 4. Migration 0002: proposed contents

Grouped by table. Every item names the master-list entry.

- **`provider_accounts`**: add CHECK `status <> 'active' or webhook_secret_sealed is not null`
  (14). (`account_ref` needs no schema change, 72.)
- **`schedules`**: add `setup_checkout_ref text check (length between 1 and 200)`,
  `setup_provider_account_id uuid`, FK `(tenant_id, setup_provider_account_id)` →
  `provider_accounts`, `unique (tenant_id, setup_checkout_ref)`; extend `schedules_guard`:
  both set once, together, only while `pending_setup` (15).
- **`unmatched_payments`**: `reason_code` CHECK adds `'gift_cancelled'` (18); trigger: once
  `status = 'resolved'`, no column changes (65).
- **`rate_check_payments`** (new): `tenant_id uuid not null references tenants`,
  `payment_ref text not null check (length between 1 and 200)`, `counted_at timestamptz not
  null`, primary key `(tenant_id, payment_ref)`; row security enabled, forced,
  `tenant_isolation` policy; `grant select, insert` to `giving_app` (32).
- **`payout_lines`** and **`payouts`**: add `ack_code text check (ack_code in (...))`
  (codes to be listed with the lead's decision), `ack_by uuid` FK `users`, `ack_at
  timestamptz`, `ack_note_sealed bytea`; CHECK all-or-none; extend `payouts_guard` /
  `payout_lines_guard`: set once, never in a signed month; grant update of those four columns
  (34; only if D-2 is yes).
- **`tenants` / `set_tenant_status()`**: `create or replace`: outside service scope allow only
  `('pending','active')` and `('active','pending')` (55).
- **`tenant_keys`**: trigger: `retired_at` set once; never on the newest version of a
  `(tenant_id, kind)` (62); later, `update (wrapped_key, kek_id, kek_version)` grant with a
  trigger allowing only those columns (61).
- **`outbox_emails`**: `kind` CHECK adds `'statement_resend'` (77).
- **`gift_events` / reasons**: no change unless the lead adds a settle-unknown action (82
  uses the existing `person_decided`).

---

## 5. Proposed contract-file changes

**`contracts/vault.py`**: move `Resealer`, `Reindexer` here (40); add
`BlindIndexVersionedFunction -> tuple[bytes, int]` (39); `SealPurpose.USER_IDENTITY` comment:
JSON `{"name","email"}` (43).

**`contracts/audit.py`**: docstring: wire `AuditWriter(seal=...)` (8). No signature change.

**`contracts/authz.py`**: `Decision.resource: Resource | None = None` set by `decide` (47);
`ChurchPolicy.from_json` strict, `widen`/`narrow` as `MappingProxyType` (56);
`EXPORT_CHURCH_DATA` comment per D-6 (49); `Action.SETTLE_UNKNOWN`, `Action.ACKNOWLEDGE_LINE`
if D-2/82 accepted (34, 82).

**`contracts/tenancy.py`**: errors include `PermissionDenied` (57); `tenant_by_id(conn, tid)`
(service) (6).

**`contracts/givers.py`**: `payment_method_by_ref(conn, ref) -> PaymentMethodRecord | None` (13).

**`contracts/ledger.py`**: `get_attempt`, `latest_attempt` (25); `at` on `set_checkout_ref`,
`set_next_attempt` (63); `record_unmatched_payment -> UnmatchedPaymentId | None` (17);
`giver_count(conn, *, start, end) -> int` (48); `settle_unknown(...)` (82); docstrings:
`finish_attempt(UNKNOWN)` from `started` and first check (24), `set_checkout_ref` names the
attempt (69); reason pairing table moved here or to `reasons` (67).

**`contracts/reasons.py`**: `UnmatchedReason.GIFT_CANCELLED` (18).

**`contracts/provider.py`**: `PaymentProvider.fetch_payment_method(ref)` (12);
`CheckoutResult.method_ready: bool` (11); `Funding` docstring for banks (66);
`PayoutLineCategory.REFUND` failed-refund convention (33);
`ProviderAccountsApi.add_account(webhook_secret: str | None = None)`, `set_webhook_secret`
(14); `probe_and_activate` stores `account_ref`; `credential_version` meaning (72);
`ProviderFactory` docstring: payout pulls and self-check use `provider_for_account` for every
non-pending account (37); `ChargeResult` docstring on missing time/brand (26).

**`contracts/scheduler.py`**: `SchedulerApi.change_schedule`, `record_failure`,
`set_setup_checkout` (22, 23, 15); `LockName` adds `TENANT_STATUS`, `VAULT_KEYS`,
`USER_ROLES`, `CHECKOUT` (30); `ADVISORY_TRY_LOCK` docstring: unlock explicitly (29);
`NewSchedule` docstring: semimonthly anchors rule (90).

**`contracts/checkout.py`**: `authorization_text_for_change`, `record_change_authorization`
(23); `GiftRequest` docstring: semimonthly anchors (90).

**`contracts/email.py`**: docstring: `EnqueueEmail` is the `Outbox` object (4);
`TemplateKind.STATEMENT_RESEND` with params `{statement_id, audit_seq}` and dedupe on both
(77); officer-alert fallback recipient per D-1 (75).

**`contracts/reconcile.py`**: `record_rate_applied` (35); `acknowledge_line` (34);
`pull_payouts` return documented (37).

**`contracts/auth.py`**: `invite_user`, `disable_user`, `pending_user_for`,
`redeem_link(previous_token=)`, `purge_expired`, `reset_authenticator` (9, 44); `confirm_totp`
docstring on the first code (41).

**`contracts/ratelimit.py`**: `WEBHOOK_PER_ADDRESS` (global), `RETURN_PAGE_PER_ADDRESS`
(church) (21).

**`contracts/settings.py`**: `Limits.daily_run_ceiling_cents` meaning (28).

**`contracts/fake_provider.py`**: scenarios for failing `create_checkout`, partial lookup,
unverified bank, revoked key (71).

**`docs/dev/package-contracts.md`**: may-call lists as built (46); P07 may call `SchedulerApi`
(22); `db.current_tenant` (45).

---

## 6. Decisions for the project lead

| # | Question | Recommendation |
|---|---|---|
| D-1 | A church has no active officer when an alert is due (nt §3.4) | Refuse church activation without at least one **active** officer (P10 already keeps one granted); if none at send time, send to the profile's `contact_email` and record it. Never drop silently. |
| D-2 | May an officer acknowledge a processor line or payout the ledger cannot explain (rec §3.4) | Yes, with a code, who, when and a sealed note, step-up, audited; the month can then be signed. The acknowledged amount must equal the unexplained amount to the cent. |
| D-3 | Recovering a lost authenticator (auth §2) | Another officer resets the user (back to `invited`, secret cleared, sessions revoked), with step-up and an audit entry; a sole officer is reset only by the operator command, with `operator_access_notice` to the church. No self-service by email. |
| D-4 | Which corrections count on a statement (nt §3.5) | As built: the gift's total minus every refund, lost dispute and return, whatever its date; a later correction issues a corrected statement for the gift's year. A dispute open at year end counts as taken; if won, another corrected statement. |
| D-5 | Bank accounts awaiting micro-deposits (prov §3.4, co §2, wh §2) | Instant verification only in this build (item 11). If micro-deposits are wanted later: `pending_verification` schedules give up after 10 days with an email. |
| D-6 | Does the church export include names (az §3.3) | Names only when the church's policy gives `export_church_data` to the **steward** role, with reason and step-up; redacted for any other role (as built). |
| D-7 | Deposit lines show individual amounts to the bookkeeper; the audit export shows giver ids (az §3.4) | Confirm both as built: amounts without ids for deposits; random giver ids in the export (needed for the chain). |
| D-8 | Which totals may be shown (az §2) | Only ended periods, from one tree per church and year; current month never. Simplest safe rule: a month's figures appear once it is signed off. |
| D-9 | What `kept_as_new_gift` means for an unmatched payment | Remove it from the officer's choices until a flow makes a real gift from it (otherwise the money is on no statement or total); officers refund or mark `not_a_gift`. |
| D-10 | What archiving a fund does to its schedules (led §4) | Refuse archiving a fund with active or paused schedules; the officer moves or ends them first (no silent change to what a giver authorized). |
| D-11 | An off switch skips that day's recurring gifts for good (sch §2) | Keep (PLAN 4.2); say so on the switch screen and in the officer alert. |
| D-12 | One-time bank gifts record no authorization of ours (co §2) | Accept the processor's hosted mandate for one-time debits; have the attorney confirm before real money. |
| D-13 | Card wording "It will not keep trying" vs three card retries (co §3.8) | Change the wording to say a declined card is tried up to three more times over five days, then stops; attorney and church approve. |
| D-14 | Global switch: which church's audit log (ten §3.6) | Every non-closed church's log gets a `switch.global` entry (item 53). |
