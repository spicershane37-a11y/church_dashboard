# Hardening review R2: the security test list, item by item

Reviewer R2, 2026-12-06, on commit `0cf711b2` (branch `claude/inspiring-gates-79ar6p`). A
reviewer's note: it finds faults and reports them; it changes nothing in `src/`.

**Method.** Every rule S1-S27 and M1-M10 of `docs/giving/ENGINEERING-STANDARDS.md`, its
section 4 test list, rules R1-R7 and decisions 1-39 of `DECISIONS-AFTER-REVIEW.md`, and every
protection claimed in `docs/security-model.md`, was looked up in the code and its tests. Each
protection that code or the database enforces was then **broken in a copy of the tree**
(`/tmp/r2-scratch/m/<id>`, never in the repository) and the relevant tests run against the
copy: first a targeted set (the package's tests plus the separation, security and catalog
tests), and, when nothing failed, **the whole suite** (`pytest -x tests`). Breaks were chosen
independently of the builders' own removal proofs and include subtle ones: off-by-one
(`<` for `<=`, `k - 1`, `+ 1 hour`), the wrong church, a check present but its result
ignored, a check moved after the action, a layer dropped while its twin stays. The harness
(`/tmp/r2-scratch/mut.py`, the mutation lists `/tmp/r2-scratch/muts*.py`, every run's log
and `results.jsonl`) is outside the repository; each row below names the mutation id.

Independently of the lists: the catalog was queried after all seven migrations (every
table's RLS flags and policies, every function's owner, `SECURITY DEFINER`, `search_path` and
grants, every table and column grant of `giving_app`, role attributes and memberships),
`pg_dump` was run as the documented backup login, the CI workflow's action pins were checked
against the tags with `git ls-remote`, and every SQL statement built with `sql.SQL`/f-strings
and every log call in `src/` was read.

Postgres 16.15 of my own on port 5612 (`/tmp/r2-pg`), Python 3.13 with the two lock files
installed by hash. Baseline: the whole suite, **5350 passed in 15 min 23 s** on the real code.

## Counts

| | Count |
|---|---|
| Items checked (rows below: 27 S rules, 10 M rules, 12 section-4 kinds, 7 R rules, 39 decisions, 18 security-model claims, 13 independent checks) | 126 |
| Protections broken in a copy (distinct mutations) | 112 |
| Caught by the builders' tests | 105 (102 by the targeted set, 3 more only by the whole suite) |
| Not caught by any of the builders' tests | 7 (one, the clock rule, is caught by ruff; two are redundant layers) |
| Items with no enforcement at all | 4 (S7 process split, S9 key address restriction, S16 page, S26 automatic restore) |
| Bypasses by another route | 4 (F1 the command line; F2 and F3 direct SQL by the program login; F11 static scans defeated by an alias) |
| Findings | 2 HIGH (F1, F4), 3 MEDIUM (F2, F5, F6), 6 LOW (F3, F7-F11); no BLOCKER |
| Tests added | 11 collected (all pass on the real code, each fails on its mutation) and 6 `defect_*` tests (all fail on the real code) |

Harness noise, disclosed: one targeted run failed with "tuple concurrently updated" (two
sessions altering the shared roles at once) and was rerun (D16-steward-24h-R2TEST2); every
whole-suite run after the first ones deselects the load-sensitive test of F7 (two earlier
whole-suite "catches" by it were discarded and rerun); whole-suite runs exclude
`tests/hardening_r2`, so that only the builders' tests are judged.

## The table

"Caught" means at least one test failed against the broken copy; the test named is the first
one that failed. **NO** means no test failed (targeted set and then the whole suite).
"n/a" marks a rule with nothing a mutation can break (a process, a document, a choice), with
the check done instead. Paths are relative to `giving/`.

### Security rules S1-S27

| Rule | Enforcing code | Proving test | How R2 broke it (mutation id) | Caught |
|---|---|---|---|---|
| S1 every church table ENABLE+FORCE RLS, one tenant policy | `migrations/0001_initial.sql:1833-1852` (loop), 0002:690-696, 0003:194, 0004:254, 0006:110, 0007 per table | `tests/tenancy/test_separation.py::test_every_table_with_tenant_id_has_rls_enabled_forced_and_one_policy` | `NO FORCE` on `statements` (S1-noforce); `DISABLE` on `givers` (S1-disable); an extra permissive `using (true)` select policy on `payment_methods` (S1-permissive) | yes / yes / yes |
| S1 a new church table cannot slip in without RLS | catalog tests | `tests/tenancy/test_grants.py::test_giving_app_has_exactly_the_expected_privileges` (and `test_the_schema_has_exactly_the_tables_of_build_md_section_5`) | new `r2_leak(tenant_id ...)` table, no RLS, granted to `giving_app` (S1-newtable) | yes |
| S1 runtime login owns nothing, no BYPASSRLS, no membership | `src/giving/db/pool.py:47-79` (`assert_safe_role`); `src/giving/db/bootstrap.py:31-44` | `tests/tenancy/test_separation.py::test_the_pool_refuses_the_owner`, `...refuses_a_login_that_could_change_its_own_powers` | ownership check `if owns:` -> `if False:` (S1-pool-owns); membership check off (S1-pool-member) | yes / yes |
| S1 the program cannot switch RLS off or change a church's status | grants 0001:1859-1907, 0002:711-712; `set_tenant_status` 0004:141 | `tests/tenancy/test_church_directory.py::test_the_program_cannot_insert_a_church_or_set_its_status_directly`, `::test_a_church_can_set_only_its_own_status` | `grant update (status) on tenants` (S1-tenants-status); `set_tenant_status` with its church check deleted (SD-status-tenant) | yes / yes |
| S2 no church set -> nothing (fails closed) | `app_tenant_id()` 0001:49-51 (`nullif(...)::uuid`), policies | `test_separation.py::test_with_no_church_set_every_church_table_returns_nothing` and the policy-text test | `users` policy `... or app_tenant_id() is null` (S2-failopen) | yes |
| S2 the church setting ends with the transaction | `src/giving/db/tx.py:30-35` (`set_config(..., true)`) **and** `src/giving/db/pool.py:81-83` (`RESET ALL` on return) | `tests/tenancy/ledger/test_ledger_separation.py::test_the_ledger_refuses_to_run_outside_a_churchs_transaction` (only when both are removed) | `set_config(..., false)` alone (S2-tx-session); `RESET ALL` alone replaced (S1-pool-reset); both together (S2-tx-and-reset) | **NO** (whole suite: 5362 passed) / yes, whole suite only, and only indirectly (`tests/integration/vault/test_vault_keys_and_sealing.py::test_two_workers_making_a_churchs_first_keys_do_not_collide` hit a `lock_timeout` leaked from `test_reconcile_signoff.py:253`) / yes (both). Finding F8 |
| S3 every route tried from another church; list read from the app | `src/giving/web/app.py` `route_table`; RLS; `authz/decide.py:186` | `tests/separation/test_cross_church_routes.py` (route list compared both ways), `tests/unit/authz/test_authz_decide_rules.py::test_another_churchs_records_are_denied_first` | `decide` wrong-church test dropped (S3-decide-church); own-record owner check dropped, same church (S3-own-record); `principal_for` church check dropped (S3-sessions-church) | yes / yes / **NO** (whole suite; redundant with RLS) |
| S3 other entry points (CLI, jobs) | `ops/cli.py`, `ops/jobs.py`: every church step in its own `tenant_tx` | read; `tests/ops/test_jobs.py` | read only: no path found that runs one church's work in another's transaction. The CLI is not cross-church-tested (S3 lists "pages"); see F1 for what the CLI can do inside a church | n/a |
| S4 who may see gifts decided in one place | `src/giving/authz/decide.py:181-219` (`_redactions`, `IDENTITY_ACTIONS`) | `tests/unit/authz/test_authz_decide_rules.py::test_view_deposits_never_shows_one_persons_amount`; `tests/separation/test_blindness_walk.py` | steward gets identity on every action, not only `IDENTITY_ACTIONS` (S4-steward-redact) | yes |
| S5 only restricted keys; refused at entry and at every open | `src/giving/providers/keys.py:26-40`, `providers/accounts.py:121`, `providers/factory.py:200` | `tests/unit/providers/test_providers_keys.py::test_anything_else_is_refused`; `tests/integration/providers/test_providers_accounts.py::test_a_key_that_slipped_into_the_database_is_refused_when_opened` | `sk_` accepted by `check_api_key` (S5-sk-accepted); mode mismatch ignored (S5-mode); the re-check at open removed (S5-bind-check) | yes / yes / yes |
| S5 database refuses an unsafe active account | CHECKs `provider_accounts_active_key_is_safe`, `..._active_refused_every_route`, `..._mode_matches_probe` | `tests/integration/test_schema_rules.py::test_an_account_cannot_be_active_with_a_key_that_can_move_money`, `::test_an_account_is_active_only_when_every_money_route_was_refused` | each CHECK dropped (S5-db-safe, S5-db-routes) | yes / yes; **bypass: the program login writes `capabilities` itself (F3)** |
| S6 per-church key, wrapped by a separate vault, bound to the church | `src/giving/vault/local.py:63-64,130-145` (wrap AAD names the church); `vault/keys.py` | `tests/unit/vault`, `tests/integration/vault` | wrap AAD without the church (WRAP-tenant) | yes |
| S6 rotation built in | `vault/rotation.py`, `ops/commands.py:145-170` | `tests/ops/test_cli.py::test_a_seal_key_rotation_reseals_everything_and_can_be_resumed`, `tests/integration/vault/test_vault_rotation.py` | bank-name resealer removed (ROT-bank); processor-key resealers removed from the wiring (ROT-provider) | yes (a test that indexes the resealer list fails at collection) / yes |
| S7 every key opening written to the church's log | `src/giving/providers/factory.py:181-199` (`KEY_OPENED`) | `tests/integration/providers/test_providers_accounts.py::test_a_safe_account_is_probed_activated_and_the_opening_logged_by_the_real_writer` | the audit call made a no-op (S7-audit) | yes |
| S7 "only the worker that talks to Stripe can unlock a key" | none: one process (web and jobs) holds the master key | none | n/a: architecture, not enforced; the web process opens keys (checkout, webhook) | **no enforcement** (F10) |
| S8 names and emails sealed per church; email look-up by blind index | `vault/crypto.py:49-74`, `contracts/vault.py:139-153`; `tests/security/test_no_free_text_columns.py` | `tests/security/test_no_free_text_columns.py::test_no_text_column_holds_identity_or_free_words`; vault property tests | a plain `givers.email text` column added (S8-plain-column); sealed-value AAD without the church (AAD-tenant) or without the purpose (AAD-purpose) | yes / yes / yes |
| S9 Stripe accepts each key only from our addresses | none in code; `docs/dev/verify-with-stripe.md` item 24 | none | n/a | **no enforcement, no church-facing instruction** (F9) |
| S10 nothing secret or personal in logs; a whole-journey log search | `web/middleware.py:131-140` (route pattern, not path), `providers/stripe_api.py:49-61`, every `log.` call read | `tests/e2e/test_log_leak.py::test_a_whole_journey_and_every_job_leave_nothing_personal_or_secret_anywhere` | `log.warning("... %s", address)` added to `request_link` (S10-log-email); the `stripe` logger left at DEBUG (D30-logger) | yes / yes |
| S11 officers need an authenticator; a link alone is not enough | `src/giving/auth/service.py:649` (`code_confirmed_at is None` -> no principal) | `tests/auth/test_auth_totp.py::test_a_link_alone_is_not_enough_even_for_an_enrolled_active_user` | the `code_confirmed_at` condition dropped (S11-email-only) | yes |
| S12 giver links single-use, short, limited, same answer | `auth/repo.py:352-369` (`used_at is null`, `expires_at > at`), `auth/service.py:259-293` (limits, queue) | `tests/auth/test_auth_links.py::test_a_link_gives_a_giver_session_once`, `::test_an_expired_link_fails` | `used_at is null` removed (S12-reuse); expiry `+ interval '1 hour'` (S12-expiry) | yes / yes |
| S13 sensitive actions need a fresh code (and a reason) | `authz/decide.py:212-219`, `contracts/authz.py:88-119`; `auth/service.py:662` | `test_authz_decide_rules.py::test_identity_is_never_shown_without_a_reason_and_a_fresh_code`, `::test_actions_that_need_a_reason_are_refused_without_one`; `tests/auth/test_auth_totp.py::test_step_up_needs_its_own_code_and_lasts_its_time` | step-up only for listed actions (S13-stepup-shows); reason likewise (S13-reason-shows); reason length `- 1` (S13-reason-len); step-up window `<=` at its end (S13-stepup-age) | yes x4 |
| S14 tamper-evident per-church log the program cannot change | `audit_log_append_only` trigger, grants (0002:712), `append_audit` 0002:77-112 | `tests/integration/test_schema_rules.py::test_append_only_tables_refuse_update_and_delete_even_for_the_owner[audit_log]`; `test_grants.py` | trigger dropped (S14-trigger-only); trigger dropped plus `update, delete` granted (S14-append-only) | yes / yes; **forward-dated entry locks the log (F6)** |
| S15 no standing operator access; access logged **and the church told** | `ops/commands.py:66-77` (`operator.access`), `auth/service.py:794-802` (reset notice) | `tests/ops/test_cli.py::test_a_church_is_created_and_its_first_officer_invited` (audit only) | read; R2 test `defect_operator_invite_is_silent.py` | **NO: `invite-officer` on a running church makes an officer and tells nobody (F1)** |
| S16 public page of what the operator could hand over | `docs/security-model.md:68-69` "Not yet written" | none | n/a | **missing (F11)** |
| S17 few libraries, pinned with hashes | `requirements*.in`, `requirements*.txt` (every line `--hash=sha256`), CI `--require-hashes` | `pip install --require-hashes` in CI | read: 30 runtime packages, every one hashed | n/a (holds) |
| S18 scans on every change | `scripts/check.sh` (ruff, mypy, bandit, pip-audit, coverage); `tests/security/test_fixtures_look_fake.py` (secrets) | CI | read; the secret scan covers `giving/` files only, not the rest of the repository or its history | n/a (holds, narrow: F11) |
| S19 no test back doors; no switch that skips signatures | `providers/signature.py:81-112` (no flag); `providers/factory.py:217-219` (fake refused without a registry) | `tests/unit/providers/test_providers_signature.py` | any signature accepted (SIG-any); future timestamps accepted (SIG-future) | yes / yes; `FakeProvider` ships in `src/` (F11) |
| S20 no live secrets in CI; actions pinned; releases signed | `.github/workflows/giving.yml` | read; `git ls-remote` | both action SHAs equal their tags (`actions/checkout` v6.0.2, `actions/setup-python` v6.2.0); `permissions: contents: read`; `persist-credentials: false`; `pull_request` (not `_target`); no secrets; postgres image pinned by digest | n/a (holds); **no release signing exists yet (F11)** |
| S21 an off switch for all giving and per church | `tenancy/rules.py:182-204` (`block_reason`), `ops/switches.py` | `tests/unit/test_tenancy_rules.py`, `tests/ops/test_switches.py` | global switch ignored (S21-global); church switch ignored (S21-church) | yes / yes |
| S22 security policy file | `SECURITY.md` | read | 3 working days, 90 days, "revealing who gave what" rated high | n/a (holds) |
| S23 public write-up per flaw | process | none | n/a | n/a (nothing fixed yet) |
| S24 self-hosters warned before a security release | process; `docs/support-policy.md` | read | n/a | n/a |
| S25 no bounty; reports need a demonstration | `SECURITY.md:17-50` | read | n/a | n/a (holds) |
| S26 weekly automatic restore; backups cannot be deleted | `docs/self-host/backup-restore.md` | R2 test `defect_backup_as_owner.py` | ran the documented backup command | **NO: the documented backup fails (F4); restore is a manual weekly procedure, not automatic (F11)** |
| S27 master-key protection and recovery written and rehearsed | `docs/self-host/keys.md` | read | n/a | n/a (written; rehearsal is a process) |

### Money rules M1-M10

| Rule | Enforcing code | Proving test | How R2 broke it (mutation id) | Caught |
|---|---|---|---|---|
| M1 whole cents, never a decimal | `bigint` cents columns; `core/money.py`; `tests/security/test_no_floats.py` | `tests/security/test_no_floats.py`, `tests/property/test_money_properties.py` | read: no `float`/`Decimal` in money paths; gift amount CHECK `> 0` loosened to `> -1000000` (M3-positive, below) | n/a |
| M2 a succeeded gift never edited; history append-only | `gifts_guard` 0001:624-720; `gift_events_append_only` trigger | `tests/integration/test_schema_rules.py::test_append_only_tables_refuse_update_and_delete_even_for_the_owner[gift_events]` | `gift_events_append_only` dropped (M2-events) | yes |
| M3 one gift per schedule and date | `gifts_one_per_schedule_and_date` 0001:580 | `test_schema_rules.py::test_the_second_gift_for_the_same_schedule_and_date_is_refused` | constraint dropped (M3-unique) | yes |
| M3 amounts positive | `gifts.amount_cents check (> 0)` 0001:552 | **none before R2**; now `tests/hardening_r2/test_r2_database_rules.py::test_the_database_refuses_a_gift_that_is_not_positive` | CHECK loosened (M3-positive) | **NO** (whole suite); R2 test: fails (caught) |
| M3 a succeeded gift's amount never changes | `gifts_guard` 0001:670-681 | `test_schema_rules.py::test_a_succeeded_gift_never_changes_its_money_facts` | amount comparison replaced by `false` (M3-succ-amount) | yes |
| M4 our row first, then ask, label from that row | `gift_attempts_guard` 0007:75-95 (`status = 'started'` on insert); `scheduler/runner.py:552-579`; idempotency key from attempt (0001 CHECK) | **none for the insert rule before R2**; now `test_r2_database_rules.py::test_the_database_refuses_an_attempt_not_written_as_started` | `if new.status <> 'started'` -> `if false` (M4-started) | **NO** (whole suite); R2 test: fails (caught) |
| M5 unknown never retried blindly; a job asks; then a person | `scheduler/resolver.py`, `contracts/provider.py:833-864` (`resolver_action`), 0007 transitions | `tests/integration/scheduler/test_scheduler_resolver.py` | replay window 40 h past Stripe's 24 h key life (D2-window); lookup slack 1 h (D2-slack); replay for a switched-off church (D28-resolver-switch) | yes x3 |
| M6 one scheduler worker, by a database lock | `scheduler/runner.py:160-171` (advisory lock) + `scheduler_runs_one_running` unique index | `tests/integration/scheduler/test_scheduler_concurrency.py::test_the_advisory_lock_held_elsewhere_stops_a_run` | the lock's answer ignored (M6-lock) | yes |
| M7 self-check; payouts matched; mismatch blocks sign-off | `month_signoffs_guard` 0001:1205-1227; `reconcile/selfcheck.py` | `test_schema_rules.py::test_a_month_cannot_be_signed_while_a_payout_is_unmatched` | trigger dropped (M7-signoff-trigger); last day of the month left out (M7-month-edge) | yes / yes |
| M8 one clock tests can move | `core/clock.py`; ruff `TID251` banned APIs (`pyproject.toml`); `tests/security/test_clock_discipline.py` | ruff in `scripts/check.sh` | `import datetime as _dt; _R2 = _dt.datetime.now` in `scheduler/charging.py` (M8-clock) | **pytest: NO**; ruff `TID251`: yes (CI fails). The pytest scan matches only `datetime.now(` text |
| M9 re-check at charge time | `scheduler/charging.py:181-208` (`check_wanted`), called under the schedule lock | `tests/integration/scheduler/test_scheduler_failures.py::test_a_schedule_whose_method_became_unusable_is_blocked_not_charged`, `::test_a_retry_is_not_charged_once_the_schedule_is_paused`, `::test_a_giver_who_cannot_be_charged_has_the_date_skipped` | method status ignored (M9-method); schedule status ignored (M9-schedule); giver status ignored (M9-giver) | yes x3 |
| M10 the software never routes money | `providers/stripe_provider.py` (no destination, fee or account params); `providers/probe.py` | `tests/e2e/test_zero_dollar.py` | `transfer_data: {destination: acct_R2}` added to the saved-charge request (M10-destination) | yes |

### Section 4: the test standard

| Kind of test | Where | R2 check | Result |
|---|---|---|---|
| Crash at every step | `tests/crash/scheduler/test_scheduler_crash.py`, `test_scheduler_chaos.py` | ran in every scheduler mutation set; R5 break (processor called inside the transaction, R5-tx-open) | yes |
| Every way Stripe can fail | `tests/unit/providers/test_providers_stripe*.py`, `tests/integration/scheduler/test_scheduler_failures.py`, `..._resolver.py` | D2-window, D2-slack, D28-resolver-switch caught | holds |
| Tests that check the tests (mutation) | `mutmut` is in `requirements-dev.in`; no mutation run is wired into `scripts/check.sh` or CI | this review is a manual one; six protections were not caught by any test before R2, one more only by ruff (see counts) | **not automated (F11)** |
| Tests over all inputs | `tests/property/**` (Hypothesis; CI profile 2000 examples) | D12/D13 small-group off-by-one caught by unit tests first | holds |
| Two workers at once | `tests/integration/scheduler/test_scheduler_concurrency.py`, `tests/integration/test_concurrency_and_signin.py` | M6-lock caught | holds |
| Several items in every loop | e.g. `test_scheduler_failures.py::test_one_bad_schedule_does_not_stop_the_others` (3 schedules) | R2 `defect_one_bug_blocks_the_day.py`: 3 schedules, one with a persistent non-`GivingError` | **fails on the real code (F5)** |
| Church separation (S3 + no church set + two churches on one connection) | `tests/separation/*`, `tests/tenancy/test_separation.py::test_two_churches_on_one_pooled_connection_never_see_each_other` | S1/S2 rows above | holds, except the redundant pair (F8) |
| Blindness | `tests/separation/test_blindness_walk.py`, `tests/web/test_blind_and_plain.py` | S4-steward-redact, D12, D13 caught | holds |
| Recorded Stripe conversations | `tests/fixtures/` hand-written shapes; no recordings from Stripe's test mode exist yet | read | **not yet possible** (needs a Stripe test account; `docs/dev/verify-with-stripe.md`) |
| Nightly against Stripe's test mode | none | read | **absent** (same reason) |
| Upgrade | `tests/integration/test_migration_000*.py` | read | holds for 0002-0006 data; no test of 0007 on a 0006 database with data |
| Restore | none automated | `pg_dump` as the documented login | **the documented backup does not run (F4)** |

### Rules R1-R7

| Rule | Enforcing code | Proving test | How R2 broke it (mutation id) | Caught |
|---|---|---|---|---|
| R1 nothing fails silently | `scheduler/charging.py:452-454` (`final_failure` alerts), `stuck_items`, alerts throughout | `tests/integration/scheduler/test_scheduler_failures.py` | final-failure alert replaced by `pass` (R1-final) | yes |
| R2 one stuck item never blocks the rest | `scheduler/runner.py:285-307` (`_item`), `resolver.py:164`; `auth/service.py:316-321` | `test_scheduler_failures.py::test_one_bad_schedule_does_not_stop_the_others` | the item's failure not recorded in `stuck_items` (R2-record); R2 defect test with a persistent `ValueError` | yes; **defect: only `GivingError`/`DatabaseError` are isolated (F5)** |
| R3 a double charge is worse than a missed gift | `resolver.py` (never "not found -> charge again"), `MAX_REPLAY_WINDOW` 23 h | `test_scheduler_resolver.py` | D2-window caught | yes |
| R4 record the money first | `checkout/service.py` (completion records the payment before saving the method or mail) | `tests/unit/checkout/test_checkout_complete.py` | D6-checkout-amount, D5-method-kind caught (same path) | yes |
| R5 no transaction open across a processor call | `scheduler/runner.py:497-506` (`_send` after the `with`); checkout `start` two transactions | `tests/crash/scheduler/*`, `tests/integration/checkout/test_checkout_failed_page.py::test_the_return_page_cancels_with_no_connection_held` | `_send` moved inside the `tenant_tx` (R5-tx-open) | yes; the checkout R5 test is load-sensitive (F7) |
| R6 tests use the real neighbour; strict shared fakes | `tests/fixtures/real_stack.py`, `tests/fixtures/strict.py`, `tests/unit/test_strict_fixtures.py` | `tests/unit/test_strict_fixtures.py` | read | n/a (holds) |
| R7 every protection has a test that fails without it | - | this note | six protections had no failing test before R2, and one more was caught only by ruff (counts) | **not met (F8)** |

### Decisions 1-39

| # | Decision (short) | Enforcing code | Proving test | How R2 broke it (mutation id) | Caught |
|---|---|---|---|---|---|
| 1 | gift dated by the processor's clock | `providers/stripe_shapes.py:286-292` (charge `created`) | `tests/unit/providers/test_providers_stripe*.py` | card gift dated by the intent's creation (yes-succeeded-at) | yes |
| 2 | timed-out charge: replay < 20 h; lookup with 48 h slack; never charge again | `contracts/provider.py:793-864`, `scheduler/resolver.py` | `test_scheduler_resolver.py::test_a_lookup_finds_the_payment_whatever_the_clock_skew`, `::test_a_gift_no_longer_wanted_is_never_replayed_only_looked_up_later` | window 40 h / cap 48 h (D2-window); slack 1 h (D2-slack) | yes / yes |
| 3 | today only; at most 3 days late | `scheduler/runner.py:204` (today), `:472` (`MAX_DAYS_LATE`) | `test_scheduler_run.py::test_a_run_is_for_the_churchs_today_only` | past date accepted (D3-today); 4 days late charged (`<= MAX_DAYS_LATE + 1`, D3-late) | yes / **NO** (whole suite); R2 test `tests/hardening_r2/test_r2_scheduler_boundaries.py` fails on it (D3-late-R2TEST) |
| 4 | a waiting retry expires after 10 days | `contracts/scheduler.py:111`, `runner.py:248` | `tests/integration/scheduler/*` | 11 days (yes-expiry) | yes |
| 5 | one customer per giver under a lock; `start` two transactions; money first; other method kind unmatched | `checkout/service.py` (`_fits` :1518-1543) | `tests/unit/checkout/test_checkout_complete.py::test_a_payment_of_another_method_kind_is_unmatched_not_dropped` | method-kind check off (D5-method-kind) | yes |
| 6 | amount taken must equal the gift's total | `checkout/service.py:1542`; `gift_attempts_guard` 0007:97 | `test_checkout_complete.py::test_a_payment_that_does_not_fit_the_gift_never_changes_it`; `tests/integration/test_gift_integrity.py::test_an_attempt_asks_for_exactly_the_gifts_total` | `!=` -> `>` (a smaller payment accepted, D6-checkout-amount); DB attempt-total check off (D6-attempt-total) | yes / yes |
| 7 | late bank failures only through `record_failure` | `webhooks/apply.py:662-680` | `tests/integration/scheduler/test_scheduler_late_failure.py` | read: one call site, no retry rules in webhooks | n/a (holds) |
| 8 | deposit matching rules; acknowledged lines | `reconcile/matching.py`, `reconcile/service.py:524-620`, `payout_lines_ack_guard` 0003:66 | `tests/integration/reconcile/*`, `tests/property/reconcile/*` | M7-month-edge caught; rest read | holds (not mutated line by line) |
| 9 | rate check locks its row; < 500 cents never clean | `reconcile/repository.py:625-640` (`for update`), `reconcile/rate.py:101-110` | `tests/integration/reconcile/test_reconcile_rate_db.py::test_a_match_and_a_mismatch_at_the_same_time_never_lose_the_alarm`; `tests/unit/reconcile/test_reconcile_rate.py::test_an_unclean_gift_is_never_judged[under-500]` | `for update` removed (D9-lock); `>= 499` (D9-min) | yes / yes |
| 10 | fee-rate limits | `contracts/settings.py:139-145`; CHECK `tenant_settings_fee_rates_within_limits` | `tests/integration/test_migration_0002.py::test_fee_rates_and_the_entered_rate_stay_within_the_limits` | code limit `+ 1` bp (D10-card-pct); DB CHECK dropped (D10-db-limit) | yes, whole suite only (`tests/unit/test_contracts_after_review.py::test_fee_rates_above_the_limits_are_refused`) / yes |
| 11 | no statements while a gift of the year is unsettled | `notify/statements.py:275` | `tests/integration/notify/test_notify_real_stack.py::test_statements_wait_for_a_bank_gift_still_processing_on_the_real_ledger` | check off (D11-unsettled) | yes |
| 12 | totals: one breakdown, small-group hiding, exact counts | `authz/totals.py:187-232` | `tests/unit/authz/test_authz_totals.py::test_the_churchs_raised_threshold_is_the_one_used` | `< k - 1` (D12-small-group) | yes |
| 13 | deposits by fund only; lines for the steward | `authz/deposits.py:166-201`, `authz/decide.py` | `tests/unit/authz/test_authz_policy_and_deposit_rows.py::test_lines_with_no_giver_count_as_one_giver_between_them` | `>= k - 1` (D13-deposit-k) | yes |
| 14 | `Decision` bound and minted only by authz | `contracts/authz.py:337-459` | `tests/integration/givers/test_givers_api.py::test_a_hand_made_or_re_pointed_decision_cannot_exist`, `::test_identity_stays_shut_without_a_decision_made_for_this_giver`; `test_givers_after_review.py::test_a_real_decision_for_one_giver_never_opens_another`; `tests/security/test_decisions_are_minted_by_authz.py` | proof not checked (D14-proof); church binding dropped (D14-tenant-bind); giver binding dropped (D14-owner-bind) | yes x3 |
| 15 | steward look-up logged and committed first | `authz/readlog.py:62-95` | `tests/integration/authz/test_authz_deposits.py::test_a_deposit_is_shown_by_fund_never_gift_by_gift` | the entry written then rolled back (D15-committed) | yes |
| 16 | steward: other officer, 24 h, officers emailed, roles only through DB functions | `authz/roles.py:170-208`; `role_grant`/`role_remove` 0002:135-205; CHECKs `user_roles_steward_waits_a_day`, `user_roles_no_self_granted_steward` | `tests/integration/authz/test_authz_roles.py::test_nobody_makes_themselves_a_steward`, `::test_an_officer_cannot_be_made_steward_by_an_officer_they_made`, `::test_a_grant_and_a_removal_take_effect_and_are_logged`; `tests/integration/test_migration_0002.py::test_the_last_active_officer_stays`; `test_grants.py` | Python self-grant (D16-self-py); chain (D16-chain); alert off (D16-alert); `role_grant` self check (D16-self-steward); 24 h CHECK -> 1 h (D16-steward-24h); last-officer check off (D16-last-officer); direct insert granted (D16-roles-insert) | yes / yes / yes / yes (full suite) / **NO** (whole suite); R2 test fails on it / yes / yes |
| 17 | audit only through `append_audit`; no backdating; head in officer mail | `append_audit` 0002:77-112; `notify/delivery.py:454-456`, `notify/repository.py:486-488` | `tests/integration/audit/test_audit_writer.py::test_the_database_refuses_a_backdated_entry_and_stamps_its_own_time`; `test_notify_real_stack.py::test_an_alert_reaches_the_real_officer_with_the_real_chain_head` | allowance 100 years (D17-backdate); direct insert granted (D17-audit-insert); head = first entry (D17-head) | yes x3; **forward-dating not bounded (F6)** |
| 18 | policy cannot take settings, switch or roles from officers | `tenancy/admin.py:165-237` -> `authz/policy.py` (Python only); `settings_policy_ok` checks the threshold only | `tests/integration/test_tenancy_admin.py` | read; R2 `defect_direct_sql_paths.py` | **Python only; the program login can write the policy directly (F2)** |
| 19 | exports: names only to the steward; audit export shows ids | `authz/decide.py` (`IDENTITY_ACTIONS`, `SHOWN_BY_ACTION`), `web/routes/export.py` | `tests/web/test_screens_export.py`, `tests/integration/audit/test_audit_export.py` | S4-steward-redact covers the same table | yes |
| 20 | session replaced at code confirmation; own column | `auth/service.py:569-597`; `sessions.code_confirmed_at` 0002:18 | `tests/auth/test_auth_sessions.py::test_sign_out_everywhere_for_a_church_user` | old session not revoked (D20-rotate) | yes |
| 21 | five wrong codes lock 15 min, recorded, alerted | `auth/service.py:556-557, 599-626`, `auth/repo.py:148-174` | `tests/auth/test_auth_totp.py::test_five_wrong_codes_in_a_row_lock_the_user_and_tell_the_officers` | lock ignored (D21-locked); `>` for `>=` (D21-threshold); also TOTP step reuse `<` (TOTP-replay) | yes x3 |
| 22 | link request same work known or not; queued | `auth/service.py:259-293, 307-352` | `tests/auth/test_auth_queue.py` | read: both limits always counted, index always computed, a row always queued | n/a (holds) |
| 23 | lost authenticator: another officer; only officer by the operator, with notice | `auth/service.py:751-802`; notice falls back to the contact address (`notify/outbox.py:357-399`) | `tests/auth/test_auth_reset.py`, `tests/ops/test_cli.py::test_the_operator_resets_a_churchs_only_officer` | read | holds (the CLI test does not check the notice) |
| 24 | auth supplies re-indexer and re-sealer | `auth/service.py:823-845` | `tests/auth/test_auth_rotation.py` | ROT rows | see S6 |
| 25 | cookie path `/c/<slug>` | `web/context.py:176-198` | `tests/web/test_protections.py::test_a_session_of_one_church_opens_nothing_at_another` | path `/` (D25-cookie-path) | yes |
| 26 | first data keys in the same transaction as the church | `tenancy/service.py:257-268`, `add_first_church_keys` 0002:209-235 | `tests/integration/test_tenancy_service.py` | the key call made a no-op (yes-keys) | yes |
| 27 | no activation without an active officer | `church_ready_to_activate` 0002:238-262 | `tests/integration/test_migration_0002.py` | officer condition removed (yes-officer-db) | yes |
| 28 | suspended/closed churches visited, never charged | `tenancy/rules.py:196-197`, `resolver.py:247-250` | `test_scheduler_resolver.py::...[True-switched_off]` | status check removed (D28-status); resolver switch check removed (D28-resolver-switch) | yes / yes |
| 29 | probe tries every money route; only "permission missing" counts | `providers/probe.py` | `tests/unit/providers/test_providers_probe.py` | any 403 (D29-any403); `any` for `all` (D29-any-route); `can_refund` ignores charge refunds (D29-refund-flag) | yes x3; routes beyond the decided list untried (F9) |
| 30 | processor logger WARNING, with a test | `providers/stripe_api.py:49-61` | `tests/unit/providers/test_providers_stripe_review.py::test_the_librarys_logger_is_fixed_at_warning_and_kept_to_itself` | DEBUG (D30-logger) | yes |
| 31 | events without an id or of other kinds skipped, never block | `webhooks/service.py:105, 233-236` | `tests/integration/webhooks/test_webhooks_payments.py::test_payouts_and_objects_without_an_id_are_skipped_without_a_fetch` | payouts not skipped (D31-skip) | yes |
| 32 | signature before any audit; unsigned posts rate-limited | `webhooks/service.py:191-212`, `web/routes/hooks.py:53-76` | `tests/integration/webhooks/test_webhooks_receive.py::test_an_event_we_do_not_act_on_is_recorded_skipped_without_opening_the_key` | key opened (and audited) before verifying (D32-key-before-verify) | yes; duplicate signature headers merged before the ambiguity check (F11) |
| 33 | bank: instant verification only | `providers/stripe_provider.py:251-253`, `stripe_shapes.py:410-420` | `tests/unit/providers` | `verification_method: automatic` (yes-instant) | yes |
| 34 | no archiving a fund with active schedules | `funds_archive_guard` 0006:61 | `tests/integration/test_migration_0006_funds.py::test_a_fund_with_a_live_schedule_is_not_archived` | trigger dropped (D34-archive) | yes |
| 35 | switch off skips that day's gifts; global switch audited everywhere | `scheduler/runner.py:352-372`; `ops/switches.py` | `tests/ops/test_switches.py` | S21 rows | see S21 |
| 36 | "kept as new gift" removed | grep | none needed | read: no such code path remains | n/a (holds) |
| 37 | one-time bank gifts use the processor's mandate wording | `checkout/wording.py` (DRAFT) | read | n/a | n/a (attorney) |
| 38 | card wording matches retry rules, DRAFT | `checkout/wording.py:42` | `tests/unit/checkout/test_checkout_wording.py` | read | n/a |
| 39 | audit actions in one registry, checked by a test | `contracts/audit.py`; `tests/security/test_audit_registry.py` | `tests/security/test_audit_registry.py` | an action renamed outside the registry (yes-registry) | yes |

### `docs/security-model.md`

| Claim | Enforcing code | Proving test | R2 check | Holds |
|---|---|---|---|---|
| Money never passes through the program; church is the merchant | no transfer/payout/fee/destination code (grep of `src/` for `transfer_data`, `application_fee`, `destination`, `on_behalf_of`, `/v1/transfers`, `/v1/payouts` POST, `Stripe-Account`: only the probe and reads) | `tests/e2e/test_zero_dollar.py` | M10-destination caught | yes |
| A full-power key is refused; only a restricted key | S5 rows | S5 rows | S5 rows | yes |
| "proves that the key cannot refund, pay out, transfer or change the bank account before a church can go live. **The database refuses to mark an account active otherwise.**" | probe + CHECKs | S5 rows | the CHECKs test only the `capabilities` JSON the program itself writes; `giving_app` can insert an `active` account with a made-up, safe-looking `capabilities` (R2 `defect_direct_sql_paths.py`) | **over-claimed (F3)** |
| Refunds only by an officer in Stripe's dashboard | no refund code; probe requires refunds refused | `test_zero_dollar.py` | read | yes |
| The database keeps churches apart; nothing shown with no church set | S1, S2 rows | S1, S2 rows | S1, S2 rows | yes (but see F8) |
| Statistics visible, per-column statistics hidden (review L4) | Postgres's own `pg_stats` filter | read | the PG 16 `pg_stats` definition leaves out every table where `row_security_active` is true; `giving_app` cannot read `pg_statistic` or `pg_statistic_ext_data` | yes |
| Staff see totals; small groups (< 3) hidden; church can change it | `authz/totals.py`, `settings_policy_ok` (3..100) | D12 row | D12 caught | yes |
| Steward look-ups need a reason, are logged in a log the program cannot change | D15, S13, S14 rows | rows | caught | yes (F6 is an availability gap) |
| Card and bank numbers never stored; only reference, brand, last four, funding | `payment_methods` columns (`processor_ref, kind, card_brand, last4, funding, mandate_ref, bank_name_sealed`) | `tests/security/test_no_free_text_columns.py` | catalog read | yes |
| Names and emails sealed with a per-church key wrapped by a master key outside the database; copy to another church will not open | S6, S8 rows | rows | AAD/WRAP mutations | yes |
| Stripe keys and webhook secrets sealed the same way | `providers/accounts.py`, `factory.py:216-244` (purpose-bound) | `tests/security/vault/test_vault_provider_key_purpose.py` | read | yes |
| Webhook messages: event id, type and object only, never the body | `provider_events` columns (`event_id, type, object_kind, object_ref, livemode, ...`) | `tests/integration/webhooks/test_webhooks_receive.py` | catalog read | yes |
| Sign-in links and sessions stored only as a hash; codes work once | `auth/tokens.py:35-37`, `auth/totp.py:54-75` | `tests/auth/test_auth_pure.py::test_a_step_at_or_before_the_last_accepted_one_never_matches` | TOTP-replay caught | yes |
| Wording sealed with its fingerprint; bank name sealed | `authorizations.text_sealed`, `payment_methods.bank_name_sealed`; `ledger/api.py:751` (`compare_digest`) | `tests/integration/test_schema_rules.py::test_an_authorization_records_the_key_version_inside_its_sealed_text` | ROT-bank | yes (a test that indexes the resealer list fails at collection) |
| Reasons are codes; typed words sealed; the log holds ids and codes | `audit_log` CHECKs (`data !~ '[[:space:]@]'`, reason codes) | `tests/unit/audit/test_audit_entry_redaction.py` | read | yes |
| A stolen database shows no usable keys and no names | wrapped keys; sealed identities | vault tests | **the documented backup fails (F4)**, so "a stolen backup" is moot today; master key also reused for the service MAC (F11) | yes, with F11 |
| No standing operator access; every emergency access in the church's log and the church told | S15 row | S15 row | `invite-officer` silent | **no (F1)** |
| What the operator could hand over: "Not yet written" | - | - | - | missing (F11) |

### Independent checks

| Check | What R2 did | Result |
|---|---|---|
| Runtime role owns nothing, cannot bypass RLS | catalog after 0001-0007: `giving_app` and `giving_owner` both `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOINHERIT`, no memberships; no object in `public` owned by anyone but `giving_owner`; `giving_app` has no `CREATE` on the database or schema and no `TEMP` | holds |
| Every table ENABLE + FORCE + a tenant policy | catalog: all 42 tables have RLS enabled; 41 forced; the one not forced is `schema_migrations` (global, `service_only` policy, `giving_app` has `SELECT` only); church tables have exactly `tenant_isolation` (`tenant_id = app_tenant_id()` both ways); `tenants`, `service_switches`, `rate_buckets_global`, `job_state` have service-scope policies | holds. Note: `app.tenant_id` and `app.scope` are settings `giving_app` itself sets, so RLS protects against the program forgetting a church, not against SQL the program runs (documented; the source scan `tests/security/test_db_boundary.py` is the only guard, and a string split defeats it) |
| `SECURITY DEFINER` functions: owner, `search_path`, tenant check, grants | catalog: 8 definer functions (`append_audit`, `role_grant`, `role_remove`, `add_first_church_keys`, `create_tenant`, `set_tenant_status`, `policy_propose`, `policy_decide`), all owned by `giving_owner`, all `search_path = pg_catalog, public, pg_temp`, none executable by PUBLIC; each checks `app_tenant_id()` or `app_is_service()`. Default privileges revoke `EXECUTE` from PUBLIC | holds. `role_grant`/`policy_*` take `p_actor_kind`/`p_actor_id`/`p_granted_by`/`p_at` from the caller (the program can name any actor); `append_audit` bounds the past only (F6) |
| No SQL built from user input by string formatting | every `sql.SQL(...).format`, f-string query and `+` concatenation in `src/` read: identifiers via `sql.Identifier`, fixed fragments, or values as parameters; Stripe search query built from an attempt id checked `isalnum` (`stripe_provider.py:421-423`) | holds |
| No secret or giver data in logs, exceptions, reprs | every `log.*` call read (ids, codes and counts only); `GiverIdentity`, `NewSession`, `Principal` reason note, `DataKeyInfo.wrapped`, `LocalKeyVault`, `LibraryStripeApi` hide fields from `repr`; `ApiFailure` keeps codes only and is raised `from None`; `SafeEdges` logs the exception class name only; access log uses the route pattern | holds (S10 test caught R2's added log line). Test-side only: `tests/ops/conftest.py` `Ops` dataclass prints the generated master-key spec in assertion output |
| Constant-time comparisons | webhook signatures (`signature.py:104-107`), TOTP (`totp.py:70`), CSRF (`forms.py:110`), statement digest (`ledger/api.py:751`); tokens and sessions are looked up by SHA-256 in SQL | holds |
| Token entropy and expiry | links and sessions 32 random bytes; CSRF cookie 32 bytes; TOTP secret 160 bits; link 15 min, user session 12 h with 2 h idle, giver 30 days, step-up 10 min | holds |
| Key handling: AAD binding | seal AAD = church, purpose, key version (`contracts/vault.py:139-141`); wrap AAD = kek id, kek version, church (`vault/local.py:63-64`); wrap does not bind key kind/version (documented, review F8/F9) | holds (mutations AAD-tenant, AAD-purpose, WRAP-tenant: yes/yes/yes) |
| No key reuse across purposes | seal and index keys are separate families; index HMAC is domain-separated by purpose; **the master key is used directly as the AES-GCM wrapping key and also as the HKDF input for the service MAC** (`vault/local.py:96-100`) | LOW (F11) |
| Rotation leaves nothing under a retired key but documented append-only columns | `vault/rotation.py:65-80` lists 13 sealed columns; resealers wired in `ops/compose.py:115-121`; append-only: `authorizations.text_sealed`, `audit_log.reason_sealed`, `statements.content_sealed` | ROT row |
| Dependencies hash-locked | `requirements.txt` 739 and `requirements-dev.txt` 1122 `--hash` lines; every package pinned `==`; CI installs with `--require-hashes --no-deps` | holds |
| CI workflow | both actions pinned to the commit of their tag (checked with `git ls-remote`); `permissions: contents: read`; `persist-credentials: false`; triggers `push`/`pull_request` only; no secrets; service image pinned by digest; `timeout-minutes: 20` while the suite took 15 min here with the default Hypothesis profile and CI uses ten times the examples plus coverage | holds; the timeout may be too short (F11) |
| No money anywhere but the church's account | M10 row; probe paths POST only made-up ids or no parameters | holds. The restricted-key permission list is only in `docs/giving/PLAN.md` (not given to churches), lists "Payouts: None" while the program reads `/v1/payouts` and `/v1/balance_transactions` with the same key, and lists SetupIntents write, which the code never uses (F9) |

## Findings

Severity: **BLOCKER** stops the current stage; **HIGH** must be fixed before real money;
**MEDIUM** before the shared service; **LOW** when convenient. Every finding has a
reproduction that runs on the real code. The six `defect_*.py` files under
`tests/hardening_r2/` **fail today** and should pass once their finding is fixed; they are
named so that pytest does not collect them (run them by path).

### F1 (HIGH; owner: ops, with authz) The operator can make an officer in a running church and nobody in the church is told

S15: "The operator has no standing access to live data. Any emergency access is logged in the
affected church's log **and the church is told**." `python -m giving invite-officer <slug>
--name ... --email ...` (`src/giving/ops/cli.py:87-90,182-186`, `ops/commands.py:136-142`)
works on any church at any time ("first or another") and grants the full officer role through
`Roles.grant_role` (`authz/roles.py:170-208`), which alerts only for a steward. It writes
`operator.access` and `role.granted` to the church's log and queues **no email**, neither to
the officers nor to the contact address. The new officer enrols an authenticator from the
operator's own mailbox and can change settings, roles, the processor key and the off
switches, read the log and the deposits; with a second such officer and the 24-hour steward
wait (that grant does alert) they can open names. The weekly chain-head digest (decision 17)
shows a number and a hash, not who was added. `reset-authenticator` sends
`operator_access_notice`; `invite-officer` does not.

Reproduction: `pytest tests/hardening_r2/defect_operator_invite_is_silent.py` (a ready church
with an officer; `commands.invite_officer`; no `operator_access_notice` or `officer_alert` row
is queued). Fix direction: refuse `invite-officer` when the church has an active officer
(officers invite people themselves), or queue `operator_access_notice` to every officer and
the contact address as `reset-authenticator` does.

### F4 (HIGH; owner: ops, docs/self-host) The documented backup does not back anything up, and the documented restore cannot restore

`docs/self-host/backup-restore.md:10,20` says to back up with `pg_dump --format=custom ... as
giving_owner`. Every church table is `FORCE ROW LEVEL SECURITY` (S1), which binds the owner;
`pg_dump` runs with `row_security = off` and stops at the first church table:

    pg_dump: error: query failed: ERROR:  query would be affected by row-level security policy for table "adjustments"

With `--enable-row-security` it would finish and copy **no church rows** (no `app.tenant_id`
is set). The restore step (`pg_restore --role=giving_owner`) fails the same way: as the owner
with no church set, every row fails the policy's `WITH CHECK`. A self-hosting church that
follows the guide has no backup, and only the manual weekly restore test would show it.
Run-your-own is also every church's exit (ENGINEERING-STANDARDS section 11).

Reproduction: `pytest tests/hardening_r2/defect_backup_as_owner.py` (needs `pg_dump`), or
`pg_dump --format=custom --file=x.dump '<giving_owner url>'` on any migrated database. Fix
direction: back up and restore with a superuser or a dedicated `BYPASSRLS` role that has
`SELECT` only; add the section 4 "Restore" test (dump a populated database, restore it,
compare totals and the audit chain) and run it automatically.

### F2 (MEDIUM; owner: tenancy, migrations) The database half of the two-officer privacy rule guards nothing: the policy itself is writable by the program

Fix-round-2 C4 made "a privacy change needs a second officer" a database rule: proposals live
in `policy_proposals`, written only through `policy_propose`/`policy_decide`, and "the
database itself refuses an approval by the proposer" (migration 0007, section 4). But the
policy that decides is `tenant_settings.policy`, and migration 0001:1868 grants `giving_app`
`UPDATE (policy, ...)` on it. One `UPDATE tenant_settings SET policy = ...` in a church's own
transaction gives `look_up_giver` to `leader` or takes `manage_settings` from officers
(decision 18), with no proposal, no second officer and no audit entry. Decision 18 is checked
only in Python (`tenancy/admin.py:203` -> `authz/policy.py`); `settings_policy_ok` checks the
threshold only. Today every program path goes through `TenancyAdmin`, so this is a
defence-in-depth gap, not a live hole; but the C4 database rule protects a table that decides
nothing.

Reproduction: `pytest tests/hardening_r2/defect_direct_sql_paths.py -k policy`. Fix
direction: revoke `UPDATE (policy)` from `giving_app`; apply an approved proposal inside
`policy_decide`, and plain policy changes through a definer function that enforces decision 18
and writes `settings.update`.

### F5 (MEDIUM; owner: scheduler) One schedule with a persistent unexpected error stops every schedule behind it, run after run

R2: "One stuck item never blocks the ones behind it ... isolates each item's failure, records
it, alerts under R1, and continues. An item that stays stuck is set aside after a bounded
number of tries." `_Run._item` (`scheduler/runner.py:285-307`) and the resolver's loop
(`scheduler/resolver.py:164`) isolate only `GivingError` and `psycopg.Error`. Any other
exception from one item (a `ValueError` from data that does not parse, a `KeyError`, a
`TypeError` from a bug) ends the church's whole run as `failed`; the next run meets the same
item first and stops again. Every schedule after it is never charged and, after
`MAX_DAYS_LATE`, skipped; the bad item is never counted in `stuck_items` nor set aside.
`test_an_unexpected_error_marks_the_run_failed_and_is_raised` covers a transient error only.

Reproduction: `pytest tests/hardening_r2/defect_one_bug_blocks_the_day.py` (three schedules;
`check_wanted` raises `ValueError` for the first one processed; after four hourly runs the
other two have no gift). Fix direction: catch `Exception` per item (as
`auth/service.py:316-321` already does for sign-in requests), record, set aside, alert.

### F6 (MEDIUM; owner: audit, migration 0002) A forward-dated audit entry locks a church's whole audit log

`append_audit` (0002:77-112) refuses an entry dated more than five minutes before the church's
**latest** `occurred_at`, but accepts any future date. One entry dated in the future (a clock
that jumped ahead and was corrected, a bug) makes every later, correctly dated entry
"backdated": every audited action of that church fails (sign-in code confirmation, steward
look-ups, settings, roles, operator commands) until real time passes the bad entry. The
database's own `recorded_at` (`clock_timestamp()`) is there to bound it.

Reproduction: `pytest tests/hardening_r2/defect_forward_dated_audit_locks_the_log.py`. Fix
direction: refuse `p_occurred_at > clock_timestamp() + allowance` in `append_audit`.

### F3 (LOW; owner: providers, docs) "The database refuses to mark an account active otherwise" is an over-claim

`docs/security-model.md`: the program proves the key cannot move money before a church goes
live, and "the database refuses to mark an account active otherwise." The CHECKs
(`provider_accounts_active_key_is_safe`, `..._active_refused_every_route`,
`..._mode_matches_probe`) test only the `capabilities` JSON, which `giving_app` writes itself
(0001:1872 grants `INSERT` and full `UPDATE`). The program login can insert an `active`
account with made-up safe capabilities and no probe. The guard that actually stops a
full-power key is `check_api_key` on every key opening (`providers/factory.py:200`), proven by
R2's S5-bind-check. Reproduction: `pytest tests/hardening_r2/defect_direct_sql_paths.py -k
account`. Fix direction: reword the claim, or move activation into a definer function.

### F7 (LOW; owner: tests, checkout) A load-sensitive test

`tests/integration/checkout/test_checkout_failed_page.py::test_the_return_page_cancels_with_no_connection_held`
compares `pool_size - pool_available` before and during the cancel. In two whole-suite runs
on a loaded machine (load average about 10 on 4 cores) it failed (`assert [1] == [2]`) on
copies whose change could not affect it (the pool's `RESET ALL` replaced by `select 1`; the
card fee limit raised by one basis point), then passed 3 times on the first copy alone and 6
times on the real code. A returned connection is counted back asynchronously. The standard
treats a test that sometimes fails as a top-priority bug. R2 deselected it in all later
mutation runs so it could not count as a catch.

### F8 (LOW; owner: db, tests) R7 not met: protections with no test that fails without them

Before R2, no test of the builders' suite failed when these were removed (targeted set, then
the whole suite, `pytest -x tests --ignore tests/hardening_r2`):

| Protection | Mutation | Whole suite | Now |
|---|---|---|---|
| `user_roles_steward_waits_a_day` (decision 16: 24 h) | interval 1 hour (D16-steward-24h) | 5366 passed | R2 test fails on it |
| `gifts.amount_cents > 0` (M3) | CHECK loosened (M3-positive) | 5366 passed | R2 test fails on it |
| `gift_attempts_guard`: insert only as `started` (M4) | `if false` (M4-started) | 5366 passed | R2 test fails on it |
| `MAX_DAYS_LATE` boundary (decision 3) | `<= MAX_DAYS_LATE + 1` (D3-late) | 5366 passed | R2 test fails on it |
| `tenant_tx` sets the church transaction-local (S2) | `set_config(..., false)` (S2-tx-session) | 5362 passed | redundant with `RESET ALL`; removing both is caught |
| `principal_for`'s own church check (S3) | dropped (S3-sessions-church) | 5366 passed | redundant with row security |
| one clock (M8), pytest half | aliased `datetime.now` (M8-clock) | targeted `tests/security` passed | caught by ruff `TID251` in `scripts/check.sh` |

Three more were caught only by the whole suite, not by their own package's tests: the
`role_grant` self-steward check (by `tests/integration/test_concurrency_and_signin.py`,
through a third layer, the CHECK `user_roles_no_self_granted_steward`), the code half of the
fee-rate limit, and the pool's `RESET ALL` (only because another test,
`tests/integration/reconcile/test_reconcile_signoff.py:253`, leaks a session-level
`lock_timeout` into the shared pool, which is itself a test hygiene fault).

R7 asks for a test per protection, or for a redundant one to be deleted with a reason. R2 added
tests (`tests/hardening_r2/test_r2_database_rules.py`, `test_r2_scheduler_boundaries.py`),
each failing on its broken copy: D16-self-steward-R2TEST, D16-steward-24h-R2TEST2,
M3-positive-R2TEST, M4-started-R2TEST, D3-late-R2TEST. `tenant_tx`'s transaction-local setting and the pool's `RESET ALL` are
each redundant with the other (only removing both is caught): say so in `db/pool.py`, or test
each. The `_church(conn) != tenant_id` check in `AuthService.principal_for` is redundant with
row security (S3-sessions-church).

### F9 (LOW; owner: providers, docs) The restricted key: no church-facing permission list, the plan's list is not minimal, S9 not set up, the probe stops at the decided routes

* The key's permission list is only in `docs/giving/PLAN.md:135-146`; the settings page says
  only "A restricted key (it starts rk_)" (`web/templates/church_settings.html:118`), and no
  user or self-host document names the permissions.
* The plan's "Key 1" says Payouts: None and describes a separate read-only "Reconcile" key;
  the program uses one key and reads `/v1/payouts`, `/v1/balance_transactions`,
  `/v1/disputes/`, `/v1/refunds/`, `/v1/events` with it. The plan also grants SetupIntents:
  write, which no code uses. Minimal for this code: Checkout Sessions, PaymentIntents,
  Customers, PaymentMethods write; Events, Payouts, Balance transactions, Disputes, Refunds,
  Charges read; everything else none.
* S9 (Stripe accepts the key only from our addresses) is not set up or explained anywhere for
  a church (`verify-with-stripe.md` item 24).
* Decision 29's routes are all probed. Not probed: closing a dispute (`POST
  /v1/disputes/{id}/close` concedes the money), creating a connected account (`POST
  /v1/accounts`, the precondition for any `transfer_data` route), customer balance
  transactions. A key with those permissions passes the probe.

### F10 (LOW; owner: architecture) S7 "only the worker that talks to Stripe can unlock a key" is not enforced

One process holds the master key and the program login; the web process opens processor keys
(checkout, webhooks) and giver identities (outbox). Every opening is audited (S7's second
half, proven by S7-audit). Record the decision, or split the processes before the shared
service.

### F11 (LOW; several owners) Smaller gaps

* **S16**: the operator hand-over page is "Not yet written" (`docs/security-model.md:68`).
* **S26**: the restore test is a manual weekly procedure, not automatic (and see F4).
* **S20**: no release signing exists yet.
* **S18**: the secret scan (`tests/security/test_fixtures_look_fake.py`) covers `giving/` files
  only, not the rest of the repository or its history (gate 2).
* **S19**: `providers/fake.py` and `contracts/fake_provider.py` ship in `src/`; an officer can
  choose processor `fake` on the settings form; binding then raises `ConfigError` because the
  program passes no registry (`providers/factory.py:217-219`), and the database allows `fake`
  only in test mode. Test code in the release is what S19 forbids; move it under `tests/`.
* **Key reuse**: the master key is the AES-GCM wrapping key and also the HKDF input of the
  service MAC (`vault/local.py:96-100,128-133`). Derive both with HKDF and distinct labels.
* **Section 4 mutation testing** is not automated: `mutmut` is a dependency but nothing runs
  it; this review found protections no test proved (F8).
* **Static boundary scans** (`test_db_boundary.py`, `test_decisions_are_minted_by_authz.py`,
  `test_clock_discipline.py`) match source text; a split string or an alias passes them.
  R2's `_dt.datetime.now` alias passed `test_clock_discipline.py`; ruff's `TID251` caught it.
* **Webhook route**: `web/routes/hooks.py:82` lowercases the headers into a dict, so two
  `Stripe-Signature` headers become one and `signature.header_value`'s ambiguity refusal never
  fires on the real route.
* **CLI read commands** `verify-audit` and `checks` read church data without an
  `operator.access` entry, although `ops/commands.py`'s docstring says each command that
  touches a church writes one.
* **CI** `timeout-minutes: 20`: the suite took 15 min here with 200 Hypothesis examples; CI
  runs 2000 plus coverage.
* **Decision 23**: `tests/ops/test_cli.py::test_the_operator_resets_a_churchs_only_officer`
  does not check that the notice reaches the contact address (it does, via
  `notify/outbox.py:388-399`, because the reset officer is no longer active).

## Tests added

In `tests/hardening_r2/` (all pass `ruff check` and `ruff format --check`):

| File | Collected | On the real code | On the broken copy |
|---|---|---|---|
| `test_r2_database_rules.py` (10 tests: self-granted steward, steward within a day, gift not positive, attempt not written `started`) | yes | pass | fail (D16-self-steward-R2TEST, D16-steward-24h-R2TEST2, M3-positive-R2TEST, M4-started-R2TEST) |
| `test_r2_scheduler_boundaries.py` (exactly 3 days late charged, 4 days skipped) | yes | pass | fail (D3-late-R2TEST) |
| `defect_operator_invite_is_silent.py` | no | **fails** (F1) | - |
| `defect_backup_as_owner.py` | no | **fails** (F4) | - |
| `defect_direct_sql_paths.py` (2 tests) | no | **fail** (F2, F3) | - |
| `defect_one_bug_blocks_the_day.py` | no | **fails** (F5) | - |
| `defect_forward_dated_audit_locks_the_log.py` | no | **fails** (F6) | - |
| `conftest.py` | - | re-exports the `ops` fixture | - |

## What this review did not do

* Mutations were hand-chosen (about 110), not exhaustive; a protection caught by one break may
  still miss another. Decisions 7, 8 (beyond the sign-off edge), 22, 36-38 were read, not
  broken.
* Nothing was checked against a real Stripe account (none was touched); every
  `VERIFY-WITH-STRIPE` item stays open.
* The web layer's own checks were broken only where listed (CSRF, origin, headers, cookie
  path, own record); `authz/guard.py` per-route wiring was covered by the route-enumerated
  test, not mutated route by route.
