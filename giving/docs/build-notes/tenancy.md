# P01 Churches and settings (`tenancy/`): hand-back

Builder: one Claude Opus 5.5 session, 2026-12-05, branch `worktree-agent-ab8b899f562bef957`
(cut from `77ed73f`, the Phase 1 brief). Not pushed; no pull request.

The worktree was first created on an old commit without `giving/`; before any work it was
moved to `77ed73f` (`git reset --hard` of the empty worktree branch to the integration
branch's head, the same commit the coordinator then fast-forwarded it to). Nothing outside
the worktree was written.

## 1. What was built

| File | One line |
|---|---|
| `src/giving/tenancy/__init__.py` | Exports `Tenancy`, `ChurchAdmin`, `ProcessorConnected`, `BlockReason`, `CHURCH_STATUS_MOVES`. |
| `src/giving/tenancy/rules.py` | Pure checks: slug, church name, operator label, aware time, time zone known here, `checked_json` (a setting is stored only as the JSON of its own `from_json` read-back), strict policy keys, global switches fail closed, `block_reason` (the gate's order), `CHURCH_STATUS_MOVES`, switch reasons. |
| `src/giving/tenancy/repository.py` | Every SQL statement of P01 (explicit SQL, `psycopg.sql` for column names), with savepoints around statements the database may refuse and the per-church status lock. |
| `src/giving/tenancy/service.py` | `Tenancy`, the `TenancyApi` implementation: reads, `require_giving_enabled`, settings and church switches, `set_status`, and the service-scope `create_church`, `tenant_by_slug`, `active_tenants`, `set_global_switch`. |
| `src/giving/tenancy/admin.py` | `ChurchAdmin`: the settings screen's actions (settings, church switches, status, processor step), each behind `decide` and written to the audit log in the same transaction. |
| `tests/unit/test_tenancy_rules.py` | 195 tests of the pure rules, including the full 128-case table of the gate and Hypothesis over addresses, limits and the policy floor. |
| `tests/integration/test_tenancy_service.py` | 36 tests of `Tenancy` against the real schema: creation, scopes, settings, status, the race with an operator's suspension, the gate, the global switches. |
| `tests/integration/test_tenancy_admin.py` | 15 tests of `ChurchAdmin` with in-test fakes of `decide`, `audit` and `ProviderAccountsApi`. |
| `tests/property/test_tenancy_properties.py` | 2 Hypothesis tests against the database: this program and the `tenants.slug` CHECK (read from the catalogue) agree on every address; every valid limits/fee-rates/policy setting comes back exactly. |

## 2. What was not built, and why

- **No web routes, templates or command line.** I1 owns them; `ChurchAdmin` is what the
  settings routes call, `Tenancy`'s service functions are what the operator's command line
  calls.
- **No audit entry for the global switches or for operator status changes.** D22 puts
  operator actions in the affected church's log from the command line (I1). Which church's
  log records a *global* switch is not decided anywhere (see 3.6).
- **No real `decide`, `audit` or processor accounts.** Coded against `DecideFunction`,
  `AuditFunction` and `ProviderAccountsApi`; tested with fakes.
- **The settings-page wording** ("church-level data only" beside each profile field) is I1's.

## 3. Contract problems

1. **`ChurchPolicy.from_json` is looser than every other settings type.** It accepts missing
   keys (defaults), unknown keys and a missing `version`, while `FeeRates`, `Features`,
   `ChurchProfile` and `Limits` refuse all three. P01 reads policy strictly
   (`rules.read_policy`: exactly the keys `to_json` writes, then `from_json`). Suggest the
   contract tighten `from_json` itself, since P10 may read policy too.
2. **The settings types can be changed after their checks ran.** `ChurchPolicy.widen` /
   `narrow` are plain dicts, so `policy.widen[Role.GIVER] = {...}` gets past
   `__post_init__`; the database does not look inside `widen`. P01 stores only the JSON of
   `type(v).from_json(v.to_json())`, so this is refused (tested). Suggest the contract freeze
   these mappings (`MappingProxyType`) in a later version.
3. **`set_tenant_status` lets a church move itself along every allowed transition**,
   including `suspended -> active` (lifting its own suspension) and `active -> closed`. The
   contract says only "in a `tenant_tx` only for that church", while `TenantStatus` says
   suspension is the operator's. P01's `Tenancy.set_status` allows a church only
   `pending <-> active` (`CHURCH_STATUS_MOVES`) and refuses the rest with
   `PermissionDenied`; the database does not, so any code calling the function directly
   could. **Request:** a later migration should make `set_tenant_status` refuse other moves
   outside service scope.
4. **The race behind 3.** The church's check reads the status before the database function
   locks the row; an operator transaction that activates then suspends the church could
   commit in between. Row locks (`FOR SHARE`) are not usable from a church's transaction
   (row security hides `tenants` from it for locking). P01 takes a transaction advisory lock
   `hashtextextended('giving.tenant_status:<tenant uuid>', 0)` in every `set_status`, church
   or operator, and re-reads under it. **Request:** add `TENANT_STATUS =
   "giving.tenant_status"` to `contracts.scheduler.LockName` so no job reuses the name.
5. **`TenancyApi`'s error list omits `PermissionDenied`.** P01 raises it for a service-scope
   call made in a church's transaction (instead of quietly answering for that one church,
   or changing no switch) and for a status move a church may not make.
6. **Undecided:** which action guards activating the church (P01 uses `manage_settings`),
   and which church's audit log records a global switch.
7. **The gate does not lock what it reads.** `require_giving_enabled` reads the switches with
   plain `SELECT`; `FOR SHARE` is impossible for the same row-security reason as 4. A switch
   therefore stops every transaction that checks *after* it commits, not one already past
   its check. Callers must call it immediately before each charge (M9), as the contract says.
8. **Time zones:** Python's `zoneinfo` knows names the database's `valid_time_zone` pattern
   refuses (`EST5EDT`, `CST6CDT`, `MST7MDT`, `PST8PDT`). P01 requires both to know the zone.

## 4. Assumptions other packages must share

- `require_giving_enabled` checks, in this order: global `all_giving`, church `active`,
  `giving_enabled`; with `recurring=True` also global `recurring_runs`, then
  `recurring_paused`. It raises `SwitchedOff` whose message is a `BlockReason` code. It does
  **not** consult `Features`: P05 must refuse a kind of gift the church has turned off; P06
  keeps charging existing schedules when `features.recurring` is off (Features docstring).
- A new church has `giving_enabled = false` (database default): after activation an officer
  must also switch giving on.
- A global switch row that is missing counts as **off**.
- `Tenancy` holds no state; every time it writes is the caller's `at`, which must be aware.
- `TenancyApi` service functions (`create_church`, `tenant_by_slug`, `active_tenants`,
  `set_global_switch`) raise `PermissionDenied` in a church's transaction.
- `tenant_by_slug` returns `None` for anything that is not a valid slug (no query is made).
- Audit entries written by `ChurchAdmin` (P10 must allow these actions and keys):

  | action | subject kind / id | data keys |
  |---|---|---|
  | `settings.update` | `settings` / church id | `changed` (list of setting names) |
  | `switch.church` | `switch` / church id | `giving_enabled`, `recurring_paused` (those given) |
  | `church.status` | `church` / church id | `from_status`, `to_status` |
  | `processor.connect` | `processor_account` / account id | `usable` |

- `ChurchAdmin` maps a `wrong_church` denial to `NotFound` and every other denial to
  `PermissionDenied`; it audits every allowed change, whatever `must_audit` says, and writes
  nothing when nothing was asked to change.
- `ChurchAdmin.connect_processor` refuses any key `classify_key` does not call restricted
  before P04 sees it, and leaves activating the church to `set_church_status`.

## 5. The proofs

Each protection was taken out in a scratch copy of `giving/` (one textual replacement,
script `remove.py` in the session scratchpad) and the named tests run: every one **failed**
with the protection removed and passes with it in place.

| Protection removed | Test that then fails |
|---|---|
| settings re-read through `from_json` before storing | `test_a_policy_changed_in_place_to_widen_the_giver_is_refused` (+2) |
| read-back must equal the value | `test_a_setting_that_reads_back_different_is_refused` |
| stored policy must have exactly its keys | `test_a_stored_policy_must_have_exactly_its_keys` |
| a missing global switch counts as off | `test_the_global_switches_fail_closed_when_a_row_is_missing` |
| gate: `all_giving` | `test_giving_goes_ahead_only_when_every_switch_allows_it` |
| gate: church must be active | same |
| gate: church `giving_enabled` | `test_giving_needs_an_active_church_with_giving_switched_on` |
| gate: `recurring_runs` | `test_the_global_switches_stop_every_church` |
| gate: `recurring_paused` | `test_giving_needs_an_active_church_with_giving_switched_on` |
| a church moves itself only pending/active | `test_a_church_moves_itself_only_between_pending_and_active` |
| the per-church status lock | `test_a_church_cannot_slip_past_a_suspension_in_flight` |
| `set_status` in a church's transaction names only that church | `test_a_church_cannot_change_another_churchs_status` (the database refuses too; without the check the error is `PermissionDenied`, not `NotFound`) |
| service-scope check | `test_service_functions_refuse_a_churchs_transaction` |
| a global switch change must touch exactly one row | `test_a_switch_change_outside_service_scope_never_quietly_does_nothing` |
| `resolved` is never a reason to switch off | `test_bad_switch_changes_are_refused` |
| slug checked with `fullmatch` (trailing newline) | `test_bad_church_addresses_are_refused` |
| label checked with `fullmatch` | `test_labels_that_could_be_a_name_are_refused` |
| no control characters in a church name | `test_bad_church_names_are_refused` |
| times must be aware | `test_a_time_must_be_aware` |
| `create_tenant` in a savepoint | `test_a_taken_address_is_a_conflict_and_the_transaction_goes_on` |
| only settings columns can be written | `test_only_settings_columns_can_be_written` |
| `ChurchAdmin`: decide must allow | `test_a_refused_change_changes_nothing_and_records_nothing` |
| `ChurchAdmin`: another church reads as not found | same |
| `ChurchAdmin`: only restricted keys passed on | `test_only_a_restricted_key_is_passed_on` |
| `ChurchAdmin`: the change is audited | `test_an_officer_changes_settings_and_it_is_recorded` |

Not provable by removal (stated honestly): the `valid_time_zone` pre-check in `Tenancy`
(removing it still passes, because the `tenant_settings` CHECK refuses the same zones and
the refusal is mapped to `InvalidInput`); the `zoneinfo` check (no zone was found that the
database accepts and Python does not). Both are kept as defence in depth.

The database's own protections this package relies on (activation needs a safe, active
account and a complete profile; an unsafe account cannot be made active; the small-group
floor; limits) are exercised through `Tenancy` in
`test_a_church_cannot_be_activated_with_an_unsafe_key` (every unsafe capability and both
scopes), `test_a_church_needs_a_complete_profile_to_be_activated` and
`test_the_databases_own_check_is_the_last_word`.

## 6. Check results

`bash scripts/check.sh`, local PostgreSQL 16, Python 3.13.18:

```
== ruff check                  All checks passed!
== ruff format --check         145 files already formatted
== mypy --strict src           Success: no issues found in 51 source files
== bandit -q -r src            (no output)
== pip-audit                   No known vulnerabilities found
== pytest --cov --cov-branch   1041 passed; TOTAL 2415 statements, 0 missed, 406 branches, 0 partial: 100%
== core/ and db/ alone         TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

P01 alone (its four test files, `--cov=src/giving/tenancy --cov-branch`): 248 passed;
368 statements, 0 missed, 88 branches, 0 partial: **100%**. No `# pragma: no cover`, no
`noqa` in `src/giving/tenancy/`, no new dependency.

## 7. For the integrator

- `Tenancy()` takes no arguments and holds no state; one instance serves every package.
- `ChurchAdmin(tenancy=Tenancy(), decide=authz.decide, audit=audit.audit, vault=<KeyVault>,
  accounts=<P04 ProviderAccountsApi>)`. The settings routes call only `ChurchAdmin`, in the
  church's `tenant_tx`, with the request's `Principal`.
- The operator's command line: `create_church` in `service_tx` (pending, settings defaulted
  where not given, `giving_enabled` false); suspend, re-activate and close with
  `Tenancy.set_status` in `service_tx`; `set_global_switch` in `service_tx` with an operator
  label. It writes the operator's audit entry itself (D22).
- To take gifts a church needs: a complete profile, an active processor account
  (`ChurchAdmin.connect_processor`), `set_church_status(active)`, then
  `set_church_switches(giving_enabled=True)`.
- At start-up both `service_switches` rows must exist (migration 0001 makes them); if one is
  missing, that switch reads as off and no gift is taken.
- Every package that can take money calls `require_giving_enabled` in the same `tenant_tx`
  as the work, immediately before the charge; the scheduler and the resolver's replays pass
  `recurring=True`.
- Requests to other owners: add `giving.tenant_status` to `LockName` (3.4); tighten
  `set_tenant_status` for church scope in a later migration (3.3); P10 to allow the four
  audit actions above.
