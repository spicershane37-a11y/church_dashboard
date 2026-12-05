# Phase 0 fixes: the answer to each review finding

Builder: one Claude Opus session, 2026-12-05, on `claude/inspiring-gates-79ar6p` (not
pushed; no pull request). Answers `phase0-review.md` finding by finding, following the
project lead's decisions (BUILD.md D24 to D37). Migration 0001 and `contracts/` were edited
in place, once, before the freeze; nothing was deployed.

**How each fix was proved.** Every fix that closes a demonstrated hole has a test. Each such
test was run against the fixed code (passes) and against a scratch copy of `giving/` with
just that protection removed or put back as it was (fails). The scratch runs are listed in
"Removal experiments" below; the script was `remove.sh` (copy, one textual replacement,
run the named tests) in the session scratchpad.

Commits (oldest first): `426ee11` Python 3.13 and tool pins; `25f76ea` typed settings;
`c535f47` church directory and pool; `42392df` gift integrity; `1b98cad` no plain text;
`0775f8f` sign-off race, TOTP, statements, stewards; `cc5fe86` cross-package contracts;
`83e2ec7` clock scan; `1da806d` processor accounts contract; `877bc8f` documents.

## Findings

| ID | Answer |
|---|---|
| B1 | FIXED `cc5fe86`, `1da806d`, `877bc8f`: a Protocol for every cross-package call (`TenancyApi`, `GiversApi`, `LedgerApi`, `ProviderFactory`, `ProviderAccountsApi`, `CheckoutApi`, `SchedulerApi`, `WebhookApi`, `ReconcileApi`, `AuthApi`, `RateLimiter`, `RolesApi`, `enqueue_email`), FakeProvider vocabulary (`contracts/fake_provider.py`), `docs/dev/package-contracts.md`. Tests: `tests/unit/test_contracts_apis.py` (29), incl. `test_every_contract_module_is_listed_in_the_package_docstring`. |
| B2 | FIXED `25f76ea`, `c535f47`: `contracts/settings.py`; database checks on version, limits, floor, time zone. Tests: `test_the_nonprofit_card_rate_is_used_only_once_verified` (24 cases), `test_bad_settings_json_is_refused`, `test_the_database_checks_the_settings_it_can`. |
| B3 | FIXED `42392df`, `1b98cad`: `authorizations.text_sealed` + `text_key_version` (checked against the sealed bytes) + `text_sha256` + wording version; bank name sealed. Tests: `test_no_text_column_holds_identity_or_free_words`, `test_an_authorization_records_the_key_version_inside_its_sealed_text`. |
| B4 | FIXED `1b98cad`: reason codes (`contracts/reasons.py`) on audit, gift events, revocations, switches; sealed reason note; actor/subject/data patterns. Tests: `test_the_audit_log_refuses_free_text` (5), `test_other_needs_a_sealed_note_and_a_note_needs_a_code`, `test_canonical_json_refuses_floats_odd_keys_and_deep_nesting` (new cases), the guard test above. |
| B5 | FIXED `42392df`: `pending_setup`, nullable method/authorization while pending, first gift `due_date = start_date`, authorization `schedule_id` and method set once. Tests: `test_a_recurring_gift_is_recorded_in_the_order_the_flow_happens`, `test_a_schedule_cannot_be_active_without_its_method_and_authorization`, `test_cancelled_is_final_and_takes_no_gift`. |
| B6 | FIXED `42392df`: `gift_attempts_one_open`, `amount_cents` = gift total, money frozen after `created`. Tests: `test_a_gift_has_at_most_one_open_attempt`, `test_an_attempt_asks_for_exactly_the_gifts_total`, `test_a_gifts_money_fund_and_giver_are_frozen_once_it_leaves_created` (16). |
| B7 | FIXED `42392df`: `(tenant_id, giver_id, id)` keys; gift fund = schedule fund; method kind = method's kind. Tests: `test_a_schedule_cannot_use_another_givers_card`, `test_a_gift_cannot_sit_on_another_givers_schedule`, `test_an_authorization_cannot_name_another_givers_card`, `test_a_gift_cannot_use_another_givers_card_or_contradict_its_kind`, `test_every_reference_between_church_tables_carries_the_church`. |
| B8 | FIXED `c535f47`: own-row read, switches readable, `create_tenant`/`set_tenant_status` (SECURITY DEFINER, owner, fixed `search_path`, EXECUTE to `giving_app` only). Tests: `tests/tenancy/test_church_directory.py` (15), `test_a_church_transaction_sees_only_its_own_church_row_and_the_switches`, `test_no_function_is_callable_by_public_and_only_two_run_as_the_owner`. |
| B9 | FIXED `cc5fe86`: `find_payment_for_attempt` (found / not found / cannot tell), `resolver_action`, `resolve_lookup`, 20-hour window (max 23), attempt id in metadata, method frozen while in flight. Tests: `test_the_resolver_replays_only_within_the_window_and_only_a_wanted_gift`, `test_not_found_means_never_sent_only_after_the_window`, `test_the_method_of_a_charge_in_flight_never_changes`. Rests on Stripe's documented behaviour: to verify in test mode. |
| H1 | FIXED `0775f8f`: `users.totp_last_step`, only goes up. Test: `test_the_last_accepted_authenticator_step_only_goes_up`. |
| H2 | FIXED `0775f8f`: `statements.delivery` and `outbox_email_id`, set once with `sent_at`. Test: `test_a_statement_is_kept_as_sent`. |
| H3 | FIXED `42392df`: unique `(tenant_id, kind, processor_ref)`, `refund_reversal`. Test: `test_a_dispute_and_its_reversal_share_the_dispute_id_and_each_is_recorded_once`. The optional per-gift sum bound is NOT FIXED: overlapping processor corrections can arrive in either order; P08's self-check owns it. |
| H4 | FIXED `0775f8f`: shared per-church lock, signed month frozen, payout facts immutable. Tests: `test_a_payout_being_written_holds_off_the_sign_off_of_its_month`, `test_nothing_about_a_signed_months_payouts_changes`, `test_a_payouts_reference_amount_and_date_never_change`. |
| H5 | FIXED `42392df`: `gifts.funding`, `gifts.card_brand`. Test: `test_gift_columns_that_go_together`. |
| H6 | FIXED `cc5fe86`: `contracts.ledger.effective_date_for` (card: success date; bank: initiation date, placeholder for the CPA), P03 calls it. Test: `test_a_card_gift_counts_on_the_day_it_succeeded_and_a_bank_gift_on_the_day_it_began`. |
| H7 | FIXED `42392df`, `cc5fe86`: `CheckoutRequest.covers_fee` allows one method; `gifts.fee_rate_*`. Tests: `test_bad_checkout_requests_are_refused`, `test_gift_columns_that_go_together`. |
| H8 | FIXED `42392df`, `cc5fe86`: checkout gifts get an attempt and pass its key to `create_checkout`; no de-duplication promise; `unmatched_payments`. Tests: `test_an_unmatched_payment_is_resolved_completely`, `test_bad_checkout_requests_are_refused`. |
| H9 | FIXED `42392df`, `0775f8f`: M2 `test_concurrent_audit_writers_never_fork_or_gap_the_chain`; M3b `test_every_reference_between_church_tables_carries_the_church`; M11 `test_a_gifts_church_schedule_date_and_account_never_change_even_for_the_owner`; M4 owner-level case in `test_an_authorization_can_be_revoked_once_and_otherwise_never_changes`; M12 owner-level case in `test_a_statement_is_kept_as_sent`. Each re-run with the reviewer's removal: now fails. |
| M1 | FIXED `c535f47`: pool refuses role members, CREATEROLE/CREATEDB, owners of any object. Test: `test_the_pool_refuses_a_login_that_could_change_its_own_powers`. |
| M2 | FIXED `42392df`: events numbered and chained; deferred check gift status = latest event; insert only as `created`. Tests: `test_a_gift_without_its_creation_event_is_refused_at_commit`, `test_a_status_change_without_its_event_is_refused_at_commit`, `test_events_follow_one_another`. |
| M3 | FIXED `42392df`: attempt status machine, sequential numbers, none on final gifts, event attempt of the same gift. Tests: `test_attempt_numbers_run_in_order_and_final_gifts_take_none`, `test_a_finished_attempt_never_changes`, `test_an_event_names_only_an_attempt_of_its_own_gift`, `test_the_database_status_machines_are_exactly_the_contract`. |
| M4 | FIXED `42392df`: `gifts.next_attempt_on`; `gift_attempts.next_check_at`, `check_count`, `needs_person`. Test: `test_gift_columns_that_go_together`. |
| M5 | FIXED `0775f8f`: `provider_accounts.events_cursor`, `events_caught_up_at`; `provider_events.created_at`. (Columns; P07 uses them.) |
| M6 | FIXED `0775f8f`, `cc5fe86`: `scheduler_runs_one_running`; `LockName`, `ADVISORY_TRY_LOCK`, `lock_text`. Tests: `test_a_church_has_one_running_scheduler_at_a_time`, `test_job_locks_are_per_church_and_never_the_databases_own`. |
| M7 | FIXED `0775f8f`, `cc5fe86`: `rate_buckets_global` (service scope), `KeyVault.service_mac`, `contracts/ratelimit.py`. Test: `test_rate_limit_windows_are_fixed`; grants and separation tests cover the table. |
| M8 | FIXED `cc5fe86`: `/hooks/<tenant uuid>/<provider_account uuid>`, `provider_for_account` (`contracts/webhooks.py`). Contract only. |
| M9 | FIXED `cc5fe86`: the provider creates the customer; P05 stores it once (`CheckoutRequest` docstring, `GiversApi.set_customer_ref`). Contract only. |
| M10 | FIXED `42392df`: `pending_verification`. Test: `test_a_bank_account_awaiting_verification_needs_no_mandate_yet`. |
| M11 | FIXED `42392df`, `cc5fe86`: schedule `fee_cover_cents <= amount_cents`, fixed at set-up with its rate (`NewSchedule` docstring). Test: `test_schedule_columns_that_go_together`. |
| M12 | FIXED by decision `877bc8f` (D36, note 0030): one restricted key per account. No schema change. |
| M13 | FIXED `42392df`. Test: `test_how_a_succeeded_gift_was_paid_never_changes` (5). |
| M14 | FIXED `42392df`, `0775f8f`: `provider_account_id` on gifts, attempts, payouts (and unmatched payments). Covered by the integrity and grants tests. |
| L1 | FIXED `42392df`: `(tenant_id, schedule_id, due_date)`, `(tenant_id, idempotency_key)`, `(tenant_id, gift_id, attempt_no)`. Test: `test_another_churchs_ids_are_not_revealed_by_a_uniqueness_error`. Primary-key leaks accepted, as the review said. |
| L2 | FIXED `c535f47`: pool refuses stored per-role settings. Test: `test_the_pool_refuses_a_login_that_could_change_its_own_powers[...row_security...]`. |
| L3 | FIXED `c535f47`: `bootstrap.harden_database`. Test: `test_large_objects_cannot_be_made`. Deployments must run it (setup and self-host notes; I1's command line). |
| L4 | NOT FIXED (accepted): row counts in PostgreSQL statistics are visible across churches; no rows or values. Documented in `docs/security-model.md`. |
| L5 | FIXED `c535f47`: active needs `can_create_payments`; `fake` only in test mode. Covered by `test_a_church_becomes_active_only_with_a_safe_account` and the provider CHECK tests. |
| L6 | FIXED `c535f47`: `alter default privileges ... revoke execute on functions from public`. Test: `test_no_function_is_callable_by_public_and_only_two_run_as_the_owner`. |
| L7 | FIXED in the contract `cc5fe86`, `1b98cad`: the monthly summary email carries the chain head (`head_seq`, `head_hash`); `AuditFunction` says the chain relies on READ COMMITTED. Sending it is P11's; the outside anchor exists only once P11 sends it. |
| L8 | FIXED `83e2ec7`: scan for `time_ns`, `gmtime`, `localtime`, and SQL `now()`/`current_date`/... Tests: `test_no_query_in_the_program_reads_the_database_clock`, `test_the_sql_clock_scan_would_notice_one`. |
| L9 | FIXED `25f76ea`, `1b98cad`: `ChurchProfile` is church-level only; `funds.description` stays plain on the allow-list (public text about a fund). |
| L10 | FIXED `c535f47`, `42392df`: `valid_time_zone`; weekly anchor = start date's weekday. Tests: `test_the_database_checks_the_settings_it_can`, `test_schedule_columns_that_go_together`. |
| L11 | FIXED in part `42392df`: only a succeeded gift, never more than its total. Test: `test_only_a_succeeded_gift_is_adjusted_and_never_by_more_than_its_total`. The sum bound is NOT FIXED (see H3); P08's self-check. |
| L12 | FIXED `426ee11`: pip-tools 7.7.0 and pre-commit 4.7.0 pinned in `docs/dev/setup.md`; CI is the reference. |

Departures and questions from `phase0.md`: Q1 ADR 0020 accepted with changes (marked in the
note). Q2 answered by B8. Q3 (index-key rotation): no schema change, as the review said;
P02's plan. Q4 floor 3, no exception (D26; the review's "1 with an officer decision" was
not taken). Q5 D34. Q6 still the church's. Q7 D35. Q8 D24. Q9 D35: FastAPI 0.165.2
requires `opentelemetry-api` unconditionally; avoiding it means an older FastAPI, so it
stays. Q10 (licence text vs gnu.org): NOT DONE, gnu.org still unreachable from here; whoever
publishes the code compares the SHA-256 once.

## Removal experiments

| Protection removed (in a scratch copy) | Test that then fails |
|---|---|
| pool: `pg_advisory_unlock_all()` on reset | test_a_pooled_connection_gives_back_any_advisory_lock |
| pool: membership check | test_the_pool_refuses_a_login_that_could_change_its_own_powers[grant giving_owner...] |
| pool: per-role settings check | ...[alter role ... set row_security = off] |
| pool: CREATEROLE/CREATEDB check | ...[createrole], [createdb] |
| bootstrap: large-object revokes | test_large_objects_cannot_be_made |
| giving_app given back INSERT and UPDATE(status) on tenants | test_the_program_cannot_insert_a_church_or_set_its_status_directly |
| set_tenant_status without the account/profile check | test_a_church_becomes_active_only_with_a_safe_account, test_a_church_needs_a_complete_profile_to_become_active |
| tenants read policy back to service-only | test_a_church_transaction_sees_only_its_own_church_row_and_the_switches |
| service_switches read policy back to service-only | same |
| default privileges revoke removed | test_no_function_is_callable_by_public_and_only_two_run_as_the_owner |
| deferred account trigger fires on insert only | test_an_active_church_keeps_an_active_account |
| create_tenant scope check removed | test_a_church_cannot_create_another_church |
| gifts_guard: any gift allowed on a pending_setup schedule (B5) | test_a_recurring_gift_is_recorded_in_the_order_the_flow_happens |
| authorizations_guard: payment_method_id changeable at will (B5) | same |
| index gift_attempts_one_open dropped (B6a) | test_a_gift_has_at_most_one_open_attempt |
| attempt amount = gift total check removed (B6b) | test_an_attempt_asks_for_exactly_the_gifts_total |
| money frozen only after success, as before (B6c) | test_a_gifts_money_fund_and_giver_are_frozen_once_it_leaves_created (16 cases) |
| schedules -> payment_methods FK without giver_id (B7, H9 M3b) | test_a_schedule_cannot_use_another_givers_card, test_every_reference_between_church_tables_carries_the_church |
| deferred gift/event consistency trigger removed (M2) | test_a_gift_without_its_creation_event_is_refused_at_commit, test_a_status_change_without_its_event_is_refused_at_commit |
| event -> attempt FK without gift_id (M3) | test_an_event_names_only_an_attempt_of_its_own_gift |
| freeze-at-success removed (M13) | test_how_a_succeeded_gift_was_paid_never_changes (5 cases) |
| schedule-and-date unique without tenant_id (L1) | test_another_churchs_ids_are_not_revealed_by_a_uniqueness_error |
| adjustments unique on (tenant_id, processor_ref) as before (H3) | test_a_dispute_and_its_reversal_share_the_dispute_id_and_each_is_recorded_once |
| adjustments_guard removed (L11) | test_only_a_succeeded_gift_is_adjusted_and_never_by_more_than_its_total |
| schedules_guard activation check removed (M9 in the database) | test_a_schedule_is_active_only_with_a_live_authorization_and_method (2), test_another_schedules_authorization_cannot_be_borrowed |
| gift schedule_id/due_date immutability removed (H9 M11) | test_a_gifts_church_schedule_date_and_account_never_change_even_for_the_owner (2 cases) |
| a plain `text_shown text` column put back on authorizations (B3) | test_no_text_column_holds_identity_or_free_words |
| a plain `reason text` column put back on audit_log (B4) | same |
| audit_log.data check without "no spaces, no @" (B4) | test_the_audit_log_refuses_free_text[data-...] (2) |
| audit_log.actor_id back to any 1-200 characters (B4) | test_the_audit_log_refuses_free_text[actor_id-...] |
| canonical_json accepting any string (B4) | test_canonical_json_refuses_floats_odd_keys_and_deep_nesting[Test Giver 001], [giver001@example.test] |
| month_signoffs_guard without the shared payouts lock (H4) | test_a_payout_being_written_holds_off_the_sign_off_of_its_month |
| payouts_guard: signed-month freeze removed (H4) | test_nothing_about_a_signed_months_payouts_changes |
| payouts_guard: amount/date immutability removed (H4) | test_a_payouts_reference_amount_and_date_never_change (2) |
| audit chain trigger without its advisory lock (H9 M2) | test_concurrent_audit_writers_never_fork_or_gap_the_chain |
| scheduler_runs_one_running index dropped (M6) | test_a_church_has_one_running_scheduler_at_a_time |
| users_guard (TOTP step only goes up) disabled (H1) | test_the_last_accepted_authenticator_step_only_goes_up |
| user_roles self-granted steward CHECK made true (D34) | test_an_officer_cannot_make_themselves_a_steward |
| statements_guard: "any update while sending" (H9 M12) | test_a_statement_is_kept_as_sent |
| authorizations_guard: "any update while revoking" (H9 M4) | test_an_authorization_can_be_revoked_once_and_otherwise_never_changes |
| gifts_guard: payment method changeable while processing/unknown (D32) | test_the_method_of_a_charge_in_flight_never_changes (2) |
| resolve_lookup: NOT_FOUND means not_sent at any age (B9) | test_not_found_means_never_sent_only_after_the_window[not_found-1h] |
| resolver_action: replay even when the gift is no longer wanted (B9) | test_the_resolver_replays_only_within_the_window_and_only_a_wanted_gift[1h-False] |

## Final checks

`bash scripts/check.sh` with a fresh local PostgreSQL 16 cluster, Python 3.13:

```
== ruff check                     All checks passed!
== ruff format --check            135 files already formatted
== mypy --strict src              Success: no issues found in 47 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      775 passed
                                  TOTAL 2047 statements, 0 missed, 318 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

No new dependency. One `# pragma: no cover` (unchanged, `db/pool.py`).

## What a Phase 1 builder must now know that differs from phase0.md

`phase0.md` section 6 is rewritten and is right; the short list of what changed:

- Read `docs/dev/package-contracts.md` and code against the Protocols. Each table has one
  writer.
- A `tenant_tx` reads its own `tenants` row and the switches. Churches are made with
  `create_tenant()` and change status with `set_tenant_status()` only.
- Settings are typed JSON with a version; the small-group floor is 3.
- No plain-text identity or free words: reasons are codes, notes and authorization text are
  sealed, audit data has no spaces or `@`.
- Gifts are inserted as `created` with their first event; every status change writes an
  event first and the database checks at commit. One open attempt per gift; attempts carry
  amount, kind and processor account; numbers run 1, 2, 3.
- Schedules start `pending_setup`; the first gift is `due_date = start_date`.
- References between giver-owned rows carry `giver_id`.
- `find_payment_by_idempotency_key` is gone: `find_payment_for_attempt` plus
  `resolver_action`/`resolve_lookup`. `create_checkout` takes the idempotency key.
- `PaymentState.idempotency_key` is now `attempt_reference`; `PaymentMethodState.brand` is
  `card_brand` plus a sealed-only `bank_name`.
- `Principal.stated_reason` is now `reason_code` + `reason_note`; `audit()` returns the seq
  and takes the vault.
- Payouts in a signed month are frozen; payouts record their processor account.
- Python 3.13.

## Not done, and who should pick it up

- Comparing `LICENSE` with gnu.org (network): whoever publishes.
- The per-gift sum bound on adjustments: P08 self-check.
- Everything marked "to verify in Stripe's test mode" (D32 above all): the live-sandbox pass
  after P04.
- The GitHub workflow has still not been run (no push).
