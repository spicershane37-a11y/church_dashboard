# Fix phase P01 tenancy: hand-back

Builder: the P01 fix session, 2026-12-06, in its own worktree branch
`worktree-agent-a1382db776a9670d6`, started from `9433a1f` (foundations hand-back). Not
pushed, merged or rebased. Inputs: `fix-phase-brief-per-package.md` (P01 section),
`DECISIONS-AFTER-REVIEW.md`, `reviews/tenancy.md`, `fix-foundations.md`,
`docs/dev/package-contracts.md`, `contract-gaps.md`, ENGINEERING-STANDARDS 3.3.

Commits: `526a5b1` (service, repository, rules), `e484a70` (ChurchAdmin), `9bd9eda`
(real-stack tests), `7865915` (registry-scan fix), and this note.

Changed files: `src/giving/tenancy/{__init__,admin,repository,rules,service}.py`;
`tests/integration/test_tenancy_{admin,service,real_stack}.py` (the last is new);
`tests/unit/test_tenancy_rules.py`. Nothing outside P01 was edited.

## 1. The work list

### Review findings

| Item | Sev | Status | Commit | Test(s) |
|---|---|---|---|---|
| T1 audit actions refused | HIGH | FIXED. Registry (foundations) plus `provider_account_id` in `processor.connect` data | `e484a70` | `test_tenancy_admin.py::test_connecting_a_safe_key_in_three_steps_then_activating_the_church`; `test_tenancy_real_stack.py` (real `AuditWriter`); `tests/integration/test_real_stack.py` still passes |
| T2 counter clash | MEDIUM | FIXED in foundations; the tenancy tests use `next_church_number` throughout (new helpers too) | - | whole suite, no clash |
| T3 fee-rate bound | MEDIUM | FIXED: the contract's refusal reaches the screen as `InvalidInput` with its plain words; nothing stored, nothing logged | `e484a70` | `test_a_fee_rate_above_the_limits_is_refused_with_a_plain_message`; `test_lock_outs_and_greedy_fee_rates_are_refused_and_nothing_is_logged` (real stack); `test_fee_rates_forced_above_the_limits_are_refused` |
| T4 policy lock-out | MEDIUM | FIXED: `change_settings` returns `InvalidInput`, changes nothing, logs nothing, for each of the three floor actions | `e484a70` | `test_a_policy_that_locks_officers_out_is_refused_and_changes_nothing`; real-stack test above; `test_a_policy_forced_to_lock_officers_out_is_refused` |
| T5 jobs skip suspended churches | MEDIUM | FIXED: `churches_for_jobs(conn, *, charging)`; `active_tenants` is `charging=True` | `526a5b1` | `test_the_jobs_visit_every_church_with_money_that_could_be_in_flight`; `test_service_functions_refuse_a_churchs_transaction[churches_for_jobs]` |
| T6 church lifts its own suspension in SQL | MEDIUM | FIXED (migration 0002) and mapped: `InsufficientPrivilege` -> `PermissionDenied`; the Python check kept, tested on its own | `526a5b1` | `test_the_database_refuses_a_churchs_own_operator_move_as_permission_denied` (5 moves, Python check removed by monkeypatch); `test_the_church_is_refused_before_the_database_is_asked` |
| T7 gate does not lock | LOW | FIXED: `require_giving_enabled` reads settings and status in one statement, `for share of` the settings row; global switches documented as point-in-time (`service.py` docstring) | `526a5b1` | `test_the_church_switch_waits_for_a_transaction_that_passed_the_gate` (a second connection blocks until the gift's transaction ends) |
| T8 audit records names only | LOW | FIXED within the registered key `changed`: `policy.widen.leader+view_deposits`, `policy.narrow.leader-view_totals`, `policy.small_group_threshold:3>5`, `fee_rates.card.pct_bp:290>220`, `fee_rates.bank.cap_cents:500>none`; other settings by name, only when they differ; nothing written or logged when nothing differs | `e484a70` | `test_a_policy_change_is_listed_action_by_action`, `test_a_fee_rate_change_is_listed_in_basis_points_and_cents`, `test_the_change_codes_are_audit_data`, `test_a_policy_and_fee_rate_change_records_what_changed`, `test_settings_given_unchanged_are_neither_written_nor_recorded`, real-stack `test_a_policy_and_fee_rate_change_is_logged_as_codes_by_the_real_writer` |
| T9 time zone changeable | LOW | FIXED: `update_settings` refuses a different zone (`Conflict`) once any gift is `succeeded`; the same zone is no change | `526a5b1` | `test_the_time_zone_is_fixed_once_the_church_has_a_succeeded_gift`; `test_the_time_zone_is_fixed_once_a_gift_has_succeeded` (screen) |
| T10 bad enum values raise `ValueError` | LOW | FIXED: `rules.known` -> `InvalidInput` in `set_status`, `set_global_switch` (switch and reason) and `ChurchAdmin.set_church_status` | `526a5b1` | `test_bad_status_values_are_invalid_input`, `test_bad_global_switch_values_are_invalid_input`, `test_an_unknown_value_is_invalid_input`, `test_a_church_cannot_suspend_or_close_itself_through_the_screen` |
| T11 dead/redundant M9, M11, M13 | LOW | FIXED by deletion. M9: the gate now reads settings and status in one row, so there is one `NotFound` branch (tested by `test_church_readers_and_writers_find_nothing_in_service_scope`). M11: `POLICY_KEYS`, `check_policy_keys`, `read_policy` deleted; `ChurchPolicy.from_json` is strict in the contract now (gap 56), tested by `test_a_setting_stored_badly_is_refused_when_read`. M13: the slug pre-check in `tenant_by_slug` deleted: the database finds no row for any non-slug (`test_finding_a_church_by_its_address` still asserts `None` for `"Not A Slug"` and a trailing newline) | `526a5b1` | as named |
| T12 recording audit fake | LOW | FIXED: the admin tests use `StrictAudit` directly and the real `decide`; the processor-accounts stand-in (`StrictAccounts`) obeys the contract and writes real rows; real-stack file added | `e484a70`, `9bd9eda` | all of `test_tenancy_admin.py`, `test_tenancy_real_stack.py` |

### Gaps and decisions

| Item | Status | Commit | Test(s) |
|---|---|---|---|
| Gap 3 / D26 first keys in `create_church` | FIXED: `Tenancy(first_keys)`; `add_first_church_keys` in the same `service_tx`; a failure leaves no church | `526a5b1` | `test_a_new_church_has_its_first_keys_from_the_same_transaction` (real `LocalKeyVault`, `seal`/`open_sealed`, `ensure_church_keys` is then a no-op), `test_no_church_is_left_without_its_keys_when_making_them_fails`, real-stack `test_a_church_set_up_with_its_first_keys_from_create_church_goes_live` |
| Gap 6 `tenant_by_id` | FIXED (service scope, any status) | `526a5b1` | `test_finding_a_church_by_its_id_whatever_its_status`, refuse test |
| Gap 14 split `connect_processor` | FIXED: `add_processor` (returns `ProcessorAdded.webhook_path`), `set_processor_webhook_secret`, `activate_processor`; activation before the secret is `Conflict` (savepoint, transaction goes on) | `e484a70` | `test_connecting_a_safe_key_in_three_steps_then_activating_the_church`, `test_an_account_cannot_be_activated_before_its_webhook_secret`, `test_a_second_webhook_secret_is_refused_and_not_recorded`, `test_an_unsafe_key_is_recorded_and_the_church_cannot_activate`, `test_only_a_restricted_key_is_passed_on`; real P04: `test_connecting_a_processor_in_three_steps_through_the_real_accounts` **xfail(strict), "needs providers fix"** |
| Gap 55 church-scope refusals through `set_status` | FIXED (see T6) | `526a5b1` | as T6 |
| Gap 57 `PermissionDenied` in errors | FIXED (class docstring; it is raised for scope and status) | `526a5b1` | refuse tests |
| Gap 60 / `ACTIVATION_ACTION` | FIXED: `set_church_status` asks `decide` for `ACTIVATION_ACTION` (step-up required by `decide`) | `e484a70` | `test_activation_needs_a_fresh_code` |
| D27 activation needs an active officer and both keys | FIXED: the SQL refusal is `Conflict` with the plain message `NOT_READY_TO_ACTIVATE` (names profile, account, keys, active officer) | `526a5b1` | `test_activation_without_an_officer_or_keys_gives_the_plain_reason[officer,keys]` |
| D35 switch wording | FIXED: `tenancy.SWITCH_OFF_WORDING` (DRAFT) says recurring gifts due while off are skipped, not made up; `set_global_switch` docstring says the same and that I1 logs `switch.global` to every non-closed church | `e484a70` | `test_the_switch_screen_says_that_days_recurring_gifts_are_skipped` |
| FIX-PHASE marker `service.py` (class `Tenancy`) | REMOVED (done) | `526a5b1` | - |
| FIX-PHASE marker `tests/fixtures/real_stack.py:ready_church` | NOT FIXED by me (shared file; see section 4) | - | - |

## 2. Removal proofs (R7)

Scratch copy `/tmp/claude-0/s/782697927357/scratchpad/fix-tenancy/giving`, script
`.../fix-tenancy/mut.py`: one textual change, the named test files run, the file restored.
All 32 were killed:

first keys made in `create_church`; `tenant_by_id` needs service scope; `churches_for_jobs`
needs service scope; `charging` is a bool; jobs visit a pending church that has moved; jobs
skip a never-moved pending church; charging lists only active churches; SQL refusal mapped
to `PermissionDenied`; church refused before the database is asked; gate locks settings
`for share`; time zone fixed after a succeeded gift; same zone is no change; bad status,
bad switch, bad reason are `InvalidInput`; the not-ready message; policy change codes;
fee-rate change codes; only changed settings listed; nothing changed means nothing written;
`processor.connect` carries `provider_account_id`; activation guarded by
`ACTIVATION_ACTION`; restricted key checked before P04 is called (the stand-in now records
every key handed over, so P04's own refusal no longer hides the removal); `add_processor`,
`set_processor_webhook_secret` and `activate_processor` each ask `decide`; both
`manage_processor` entries written; the activation refusal mapped in a savepoint; fee rates
pass `checked_json` before storing; `known` raises `InvalidInput`; removed policy actions
listed.

The review's survivors M9, M11 and M13 are closed by deleting the redundant code (T11).
The earlier removals M1-M8, M10, M12, M14-M18 still have their tests (unchanged or moved).

## 3. Shared problems (not edited; for the contract owner or integrator)

1. **`churches_for_jobs(charging=False)` versus the jobs table.** The contract excludes a
   "pending church with no history", but `package-contracts.md` sends the outbox, the
   sign-in queue, sessions and the audit chain to "all, pending too", and `TenancyApi` has no
   member that lists all churches. A brand-new church's first officer invitation would not
   be delivered by a job built on `churches_for_jobs`. Either the contract gains a member for
   every church, or I1 reads `tenants` itself for those jobs.
2. **"History" is read from `tenants` only.** Service scope sees no church rows of other
   tables, so "pending with history" is `updated_at <> created_at` (only `set_tenant_status`
   moves `updated_at`). A church activated and stepped back at the same instant it was
   created would be missed; impossible with a real clock, possible with a frozen test clock.
   A stored `activated_at` (or a security-definer list) would make it exact.
3. **`ProviderAccountsApi.probe_and_activate` takes a connection but must probe with no
   transaction open (R5).** `ChurchAdmin.activate_processor` wraps the call in a savepoint
   to turn the database's "no webhook secret" refusal into `Conflict`; it cannot keep R5
   itself while the contract hands P04 the caller's connection.
4. **`tests/fixtures/real_stack.py:ready_church`** keeps its FIX-PHASE marker: `create_church`
   now makes the first keys when `Tenancy` is built with them, and `connect_processor` is
   split. The integrator should build `Tenancy(first_keys=<P02's vault.first_church_keys
   bound to the stack's vault>)` in `build_real_stack` (the **same** vault as the stack, or
   sealing fails), drop the `ensure_church_keys` step, and use `add_processor`,
   `set_processor_webhook_secret`, `activate_processor` once P04 implements
   `set_webhook_secret`. `ChurchAdmin` is built from `Tenancy` and is unaffected.
5. **`vault.first_church_keys` does not exist yet** (P02). The tests use a local
   `FirstChurchKeys` that wraps two `new_data_key()` with the real `LocalKeyVault`.
6. **T9 reads `gifts`** (P03's table, SELECT granted to `giving_app`): no `LedgerApi` member
   answers "has this church any succeeded gift". Harmless, but the package map lists no such
   read for P01.
7. **CHANGELOG.** ENGINEERING-STANDARDS 3.3 item 10 asks for an entry; `CHANGELOG.md` is
   shared by eleven builders, so I left it to the integrator: "Churches: a new church gets
   its data keys when it is made; jobs keep visiting suspended and closed churches; the
   settings log shows what a policy or fee change did; the time zone is fixed once a gift
   has succeeded; connecting a processor is three steps."

## 4. What other packages must now know

- **Everyone:** `Tenancy(first_keys=None)` still works (tests); the program must pass P02's.
  `ChurchAdmin.connect_processor` is gone: use `add_processor` -> register the endpoint at
  `ProcessorAdded.webhook_path` -> `set_processor_webhook_secret` -> `activate_processor`.
- **P04:** `add_account` must accept `webhook_secret=None` (P01 never passes one) and
  implement `set_webhook_secret`; the strict xfail in `test_tenancy_real_stack.py` turns
  green then (remove the mark). P01 maps a `CheckViolation` from `probe_and_activate` to
  `Conflict`, inside a savepoint.
- **P05, P06 (callers of the gate):** `require_giving_enabled` now takes a share lock on the
  church's settings row until your transaction ends: call it in the transaction that writes
  the gift row and commit promptly; a church switch waits for you. Do not update
  `tenant_settings` yourself in that transaction (only P01 writes it anyway).
- **I1:** jobs: `churches_for_jobs(charging=True)` for the daily run, `charging=False` for the
  others (see shared problem 1 for "all"); `tenant_by_id` for `SlugLookup`; the switch
  screen shows `SWITCH_OFF_WORDING`; the operator's global switch command writes
  `switch.global` to every non-closed church.
- **P08 (reconcile):** the review's note stands: read the policy through
  `TenancyApi.get_policy`, not straight from `tenant_settings`.

## 5. Check results

`bash scripts/check.sh` at the end, on commit `7865915` plus this note (own PostgreSQL 16 on
port 55501, a fresh cluster): ruff, ruff format, mypy --strict (116 files), bandit,
pip-audit (no known vulnerabilities): clean. **3414 passed, 1 xfailed** (the strict P04
xfail above), 0 failed; coverage **100% line and branch** (9465 statements, 2250 branches);
core/ and db/ alone 100%. "All checks passed."

An earlier run on a re-used cluster showed `db/bootstrap.py:38` uncovered: that line creates
the database roles, which only happens on a cluster that has never had them. Not a P01
matter; a fresh cluster covers it.
