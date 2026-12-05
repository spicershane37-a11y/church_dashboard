# Review: P01 Churches and settings (`tenancy/`)

Reviewer: adversarial review session, 2026-12-05, merged tree `claude/inspiring-gates-79ar6p`.
Experiments ran in a scratch copy (`/tmp/claude-0/s/782697927357/scratchpad/review-tenancy/giving`)
against a throwaway PostgreSQL 16 on port 55401. Nothing in the repository was changed except this file.

## Findings

| ID | Sev | What | Evidence | Fix | |
|---|---|---|---|---|---|
| T1 | HIGH | `ChurchAdmin` writes audit actions that the real audit writer refuses. Every settings-screen action fails with `InvalidInput` and rolls back: change settings, the church's own off switch (S21), activation, connecting a processor. | `admin.py:122,146,158-167,197-205` write `settings.update`, `switch.church`, `church.status`, `processor.connect`. `audit/actions.py:29-56` knows only `manage_settings` {changed}, `operate_switches` {switch,is_off}, `manage_processor` {provider_account_id,change,key_version}. The scratch test `test_zz_review_real_audit.py` (real `authz.decide` + real `audit.audit`) gave `InvalidInput: not an action the audit log knows` for both `change_settings` and `set_church_switches`. | Use the `Action` values and the keys P10 lists. For example, `operate_switches` with `{switch: "giving_enabled", is_off: ...}` once per switch, `manage_settings` with `{changed}`, and `manage_processor` with `{provider_account_id, change}`. You can also route through `authz.guard.require`. Status needs a key that P10 adds (`changed:["status"]` or a new key). Add one integration test that uses the real `decide` and `audit`. | Demonstrated |
| T2 | MEDIUM | The ten `test_tenancy_service.py` failures in the full suite are a slug collision between test counters (see the "Extra" section). This is a test-isolation fault, not a product fault. | `pytest tests` gives exactly the ten tests that call `new_church` failing with `Conflict: that church address is already taken` (`UniqueViolation tenants_slug_key`). | `new_church` takes its number from the shared factory counter. See below. | Demonstrated |
| T3 | MEDIUM | Fee rates have no plausibility bound. An officer can store a card rate of 99.99% + $10,000. "Cover the fee" on a $10 gift then computes $100,099,940.01. The database refuses that particular gift (`fee_cover_cents <= amount_cents`), but any rate up to about 50% passes, so a giver who ticks "cover the fee" can be asked to pay close to double. BUILD P01 says "every setting validated". | Scratch `test_zz_review_settings.py`: `update_settings(fee_rates=FeeRates(card=FeeRate(9999, 1_000_000)))` succeeds, and `fee_cover_cents(1000, …) == 10009994001`. `contracts/settings.py` FeeRate checks only `>= 0`. | In `Tenancy.update_settings`/`create_church`, refuse card `pct` > about 500 bp, `fixed` > about 100 c and bank cap > about 1,000 c, or require the value to equal `STANDARD_*` unless the operator sets it. Better still, tighten `FeeRate` in the contract. | Demonstrated |
| T4 | MEDIUM | A policy can remove every role's `operate_switches` and `manage_settings`. The church then has no off switch of its own (S21) and can never undo it: no screen and no operator path can rewrite the policy. | Scratch test: `ChurchPolicy(narrow={every role: {MANAGE_SETTINGS, OPERATE_SWITCHES}})` is stored, and afterwards no role holds either action. `ChurchPolicy.__post_init__` (contracts/authz.py:320-326) only guards giver widening. | Refuse in `checked_json` (or the contract) any policy under which the officer role loses `manage_settings` or `operate_switches`. | Demonstrated |
| T5 | MEDIUM | `active_tenants` is the only list of churches that the jobs get. A suspended or pending church with money in flight therefore stops being visited by the resolver look-ups, the event catch-up and the payout pull. Unknown charges, bank returns, refunds and disputes for it go unresolved until it is active again, and for ever once it is closed. | `repository.py:67-71` (`status = 'active'`). The scheduler.md:243 and webhooks.md:212 build notes both loop over `active_tenants`. | Add a service function `tenants_with_open_work` (or `active_tenants(include_suspended=True)`) for resolver lookup, catch-up and payouts. Keep `active_tenants` for charging. This needs a contract change. | Suspected |
| T6 | MEDIUM | A church can still lift its own suspension, or close itself, by calling the database function `set_tenant_status` directly in its `tenant_tx`. P01 blocks this only in Python (`service.py:167-174`). Any other package's code, or a later route, that calls the function bypasses it. The builder discloses this (hand-back 3.3). | migrations/0001_initial.sql `set_tenant_status`: the church-scope branch checks only `p_tenant = app_tenant_id()`. | Add a migration so that, outside service scope, only pending↔active is allowed. | Suspected (disclosed) |
| T7 | LOW | The gate does not lock what it reads. A church or global switch that commits after a charge's transaction passed `require_giving_enabled` does not stop that charge (disclosed, 3.7). The builder says `FOR SHARE` is impossible. It is impossible on `tenants`, but the gate could take `select … from tenant_settings for share` (the church's own row; `giving_app` has UPDATE on it). For the global switch it could take a shared advisory lock, with `set_global_switch` taking the exclusive one. Then "switch off" returns only after every in-flight checked transaction has ended. | `service.py:95-109`, `repository.py:74-89`. | As described. This helps only if the callers hold the gate's transaction until the charge row is written. | Suspected |
| T8 | LOW | The audit entry for a settings change records only the setting names, not what changed. A policy widening, such as letting `leader` see individual gifts, or a fee-rate change, leaves "policy changed" and nothing else. | `admin.py:109,122`. | Add codes-only before/after for the policy (role → actions) and the fee rates (bp and cents are allowed by D27). P10 must list the keys. | Demonstrated (by reading) |
| T9 | LOW | The time zone can be changed at any time with no guard. Changing it moves the "which day" and "which year" of existing gifts, so totals and statements already issued can disagree with re-issued ones. | `service.py:127-128`. PLAN 1.7 and line 578. | Refuse a change once the church has any succeeded gift, or make it an operator step. | Suspected |
| T10 | LOW | Bad enum values from the operator's command line raise `ValueError`, not `InvalidInput` as the contract's error list says. | `service.py:164` `TenantStatus(status)`, `:253` `GlobalSwitch(switch), SwitchReason(reason)`. | Wrap them and re-raise as `InvalidInput`. | Demonstrated (by reading) |
| T11 | LOW | Dead and redundant protections: `checked_json`'s policy key check can never fire, because `to_json` always writes exactly those keys. `require_giving_enabled`'s `status is None` branch is covered by `get_settings`. `tenant_by_slug`'s "no query is made" claim is untested. | Removal experiments M9, M11 and M13 below all survived. | Delete the dead check, or test the claim (count queries). | Demonstrated |
| T12 | LOW | The `ChurchAdmin` tests assert on a recording fake of `audit` that accepts any action name. That is why T1 was not caught. | `tests/integration/test_tenancy_admin.py:69-93` `Recorder.audit`. | Make the fake check `audit.actions.ACTION_DATA_KEYS`, or use the real writer. | Demonstrated |

Counts: BLOCKER 0, HIGH 1, MEDIUM 5, LOW 6.

## Extra: why ten `test_tenancy_service.py` tests fail in the full suite

**Cause (demonstrated).** `tests/integration/test_tenancy_service.py:43` has `_numbers = itertools.count(500)`, and `new_church` (`:46-56`) makes slugs `test-church-500`, `-501`, and so on. The shared factory `tests/fixtures/factories.py:46` (`_church_numbers = itertools.count(1)`), used by `make_church` (`:153-161`), writes into the **same** `test-church-NNN` namespace. It is one counter for the whole session, and every package's tests call it.

Before the merge, P01's suite alone never pushed the factory past 500. In the merged suite the factory had already issued 882 numbers by the time `test_tenancy_service.py` ran. I instrumented it with a plugin: the counter crosses 500 inside `tests/integration/notify/test_notify_outbox.py` (488 → 515). Numbers 516 and up come from `tests/integration/providers/test_providers_accounts.py` and the files after it.

So `test-church-500` and the next numbers already exist, and every test that goes through `new_church` gets `Conflict: that church address is already taken`. The failing tests are exactly those ten: pending_with_default_settings, keeps_the_settings, only_active_churches, unsafe_key, complete_profile, moves_itself, slip_past_a_suspension, needs_an_active_church, global_switches_stop_every_church, times_come_from_the_caller.

No single test or fixture is at fault; it is the 500th `make_church` call, wherever that falls. `tests/auth/conftest.py:53` (`count(500)`) looks like the culprit but is used only for emails.

**Proof.**
1. Full `pytest tests` in scratch: `10 failed, 3225 passed`. The ten listed above are the only failures.
2. Scratch test pre-creating `test-church-500..519` through `make_church`, then `test_tenancy_service.py`: `10 failed, 27 passed`.
3. Same, with the fix below applied: `37 passed`.

**Fix.** In `test_tenancy_service.py`, take the number from the shared counter so that both sources can never overlap, whatever the order (also with `-k`, `-p randomly` or xdist per-process):

```python
from tests.fixtures import factories
...
def new_church(pool, clock, **settings):
    n = next(factories._church_numbers)   # was: next(_numbers), _numbers = itertools.count(500)
```

Better: add a public `next_church_number()` to `factories.py`, or give P01's churches their own prefix (`test-tenancy-{n:03d}`). Either way, remove the private `count(500)`.

## Removal experiments

Script: `/tmp/claude-0/s/782697927357/scratchpad/review-tenancy/mut.py`. Each run makes one textual change in the scratch `src/giving/tenancy/` and runs P01's four test files.

| # | Protection removed | Result |
|---|---|---|
| M1 | operator side of the status advisory lock | killed (`test_a_church_cannot_slip_past_a_suspension_in_flight`) |
| M2 | church re-reads its status under the lock | killed (same) |
| M3 | audit of church switches | killed (`test_the_church_switches_are_recorded`) |
| M4 | audit of church status | killed (`test_connecting_a_safe_key_then_activating_the_church`) |
| M5 | audit of processor connect | killed (same) |
| M6 | bool check on church switches | killed (`test_the_church_switches`) |
| M7 | `check_label` on `changed_by` | killed (`test_bad_switch_changes_are_refused`) |
| M8 | bool check on global `off` | killed (same) |
| M9 | `require_giving_enabled` `status is None` → NotFound | **survived** (redundant) |
| M10 | gate: `recurring_paused` | killed (128-case table) |
| M11 | `checked_json` policy key check | **survived** (dead code) |
| M12 | strict policy keys on read | killed |
| M13 | `tenant_by_slug` invalid slug → None without query | **survived** (the database returns no row anyway) |
| M14 | `check_display_name` in `create_church` | killed |
| M15 | `decide` gets the church's current policy | killed (`test_the_policy_before_the_change_decides`) |
| M16 | only restricted keys passed to P04 | killed |
| M17 | zone known to Python | killed |
| M18 | `create_church` requires service scope | killed |

The builder's own 25 removals (hand-back §5) were not repeated, except where they overlap the rows above.

## For the integrator

P01 needs from others:
- **P10:** see T1. Either rename P01's audit actions to `Action` values with P10's keys, or add the four P01 actions and their keys to `audit/actions.py`. One of the two packages must change before the settings screen works.
- **P10:** a policy guard against locking out the settings and the switches (T4), if this goes into the contract.
- **Phase 0 / contract owner:**
  - add `giving.tenant_status` to `contracts.scheduler.LockName`;
  - add a migration restricting church-scope `set_tenant_status` (T6);
  - bound `FeeRate` (T3);
  - add a job list that includes suspended churches with open work (T5).
- **P04:** the real `add_account` / `probe_and_activate` must refuse a mode/key mismatch (`rk_test_` with `live`). P01 checks only `classify_key == RESTRICTED`.
- **I1 (operator command line):**
  - write the audit entry for operator status changes and global switches (D22);
  - decide which church's log records a global switch;
  - `tenant_by_slug` returns suspended and closed churches too, so the routes must check the status.

Others need from P01:
- Every money path calls `require_giving_enabled` in the same transaction, immediately before the charge, with `recurring=True` for the scheduler and resolver. Today this happens in checkout `start` (`checkout/service.py:211`), scheduler runner `:204,318,367` and resolver `:160`.
- A new church has `giving_enabled = false`; activation does not switch it on.
- `reconcile/repository.py:46` reads `policy` straight from `tenant_settings` with the looser `ChurchPolicy.from_json`, bypassing P01's strict `read_policy`. Use `TenancyApi.get_policy`.

## What held up

- Every SQL statement is parameterized. Column names come only from a fixed allow-list (`repository.py:37-40, 98-100`).
- Every church read is inside `tenant_tx`, or keyed `id = app_tenant_id()`. Service functions refuse a church transaction.
- The global switches fail closed when a row is missing.
- The gate's order matches the contract (the 128-case table).
- Database refusals run in savepoints and are mapped to codes. A `CheckViolation` on `tenant_settings` reaches the caller with no row detail: `diag.message_detail` is `None` under row security, which I checked.
- The race between a church's activation and an operator's suspension is closed by the advisory lock plus the re-read (M1 and M2 killed).
- Settings are re-validated through `from_json` before storing, and policy tampering is refused.
- Hand-back test counts (195/36/15/2 = 248) match. The P01 suite passes alone (248 passed).
