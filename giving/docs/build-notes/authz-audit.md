# P10 hand-back: who may see what, and the record of it (`authz/`, `audit/`)

> **Replaced in part by the fix phase** (`fix-authz-audit.md`): totals are now published
> snapshots (`authz.Totals`; `protect_totals`, `TotalsNode` and the caller-built tree are
> gone), deposits are by fund (`authz.Deposits`), the flows are methods of `authz.Guard` whose
> showing reads and refusals are logged in their own committed transaction, `decide` checks
> resource kinds, and `Roles` follows decision 16. The Phase 1 notes below describe the
> earlier design and are kept as history.

Builder: one Claude Opus 5.5 session, 2026-12-05, branch `worktree-agent-afb2d199c4f983f0f`
(not pushed, no pull request). The worktree started at `c629936`, a commit with no `giving/`
folder; it was fast-forwarded to `77ed73f` (the Phase 1 brief) before any work. No other
change outside `giving/src/giving/authz/`, `giving/src/giving/audit/`, the test folders named
below and this note.

Run the package's tests:

```
cd giving
.venv/bin/pytest -q tests/unit/authz tests/unit/audit tests/property/authz \
  tests/property/audit tests/integration/authz tests/integration/audit
```

## 1. What was built, file by file

| File | What it is |
|---|---|
| `src/giving/authz/decide.py` | `decide()`, pure, the rules of `DecideFunction` in order; `effective_roles`, `roles_holding`; the redaction tables. |
| `src/giving/authz/totals.py` | `protect_totals()`: small-group hiding over one tree of totals, with complementary hiding so no sum or difference of shown figures reveals a small group. |
| `src/giving/authz/roles.py` | `Roles`, the `RolesApi` (only writer of `user_roles`): grant, remove, `roles_of`; logged; D34; last-officer guard; per-church lock. |
| `src/giving/authz/guard.py` | `require()` (decide + error + audit entry), `raise_for`, `with_reason`, the steward's `look_up_giver`, `view_totals`, `view_audit_log`, `export_audit_log`. |
| `src/giving/authz/__init__.py` | Exports. |
| `src/giving/audit/actions.py` | The list of loggable actions and the `data` keys each may carry. |
| `src/giving/audit/writer.py` | `audit` (`AuditFunction`) and `AuditWriter(seal=...)`: checks, seals the note, inserts, re-checks the database's hash. |
| `src/giving/audit/log.py` | `AuditRow` (row as stored, `payload()`), `read_rows`, `iter_rows`, `AuditEntry` and `entry_for` (redacted view for the log screen). |
| `src/giving/audit/verify.py` | `verify_rows`, `verify_chain` (with an outside anchor), `chain_head`, `ChainHead`, `Problem`, `Verification`. |
| `src/giving/audit/export.py` | `export_lines` (JSON Lines download), `parse_row`, `verify_export` (checks a download from the file alone). |
| `src/giving/audit/__init__.py` | Exports. |
| `tests/unit/authz/test_authz_decide_table.py` | Every role against every action and field, from a table written by hand; system, operator, anonymous. |
| `tests/unit/authz/test_authz_decide_rules.py` | Each rule in order, policy widen/narrow, redaction cases, small totals; a Hypothesis property over all principals, actions, resources and policies. |
| `tests/unit/authz/test_authz_totals.py` | Worked examples of small-group hiding; refused tables. |
| `tests/property/authz/test_authz_totals_properties.py` | No combination of shown totals reveals a small group: exact rational-arithmetic oracle over random trees with real giver sets. |
| `tests/unit/audit/test_audit_entry_redaction.py` | The log screen hides giver ids from the blind. |
| `tests/property/audit/test_audit_tamper_properties.py` | Any change to any entry, removal or reordering is found at that entry. |
| `tests/integration/audit/test_audit_writer.py` | Writing, sealing, refusals, rollback, wrong church; the program's login cannot update, delete or truncate; an administrator past row security is refused by the triggers. |
| `tests/integration/audit/test_audit_verify.py` | Tampering with every column as a database administrator is detected; cut and rewritten history caught by the anchor. |
| `tests/integration/audit/test_audit_export.py` | Export round trip, tamper, header mismatch, malformed files. |
| `tests/integration/authz/test_authz_roles.py` | Roles: logging, D34, refusals, last officer, two officers at once. |
| `tests/integration/authz/test_authz_guard.py` | `require`, the steward's flow, totals, log screen, download. |
| `tests/integration/audit/fakes.py` | In-test fakes for P02 (`seal`, `KeyVault`, `read_identity`) and principals. |

## 2. What was not built, and why

- **Totals from two differently shaped trees.** `protect_totals` is proved safe for one tree
  (a laminar family). Fund-by-month *and* month-by-fund over the same gifts are not a tree;
  together they can leak even if each is protected. I1 must show totals only from one
  protected tree per church and year (section 7).
- **A period compared with itself later.** A figure that is still changing (the current
  month, or a past month a late bank gift moves) can be read twice and the difference taken.
  Not covered; I1 should show totals only for ended periods, and accept that late changes
  are a residual risk (or show a period only once it is signed off).
- **What blindness cannot do.** A viewer who is one of a group of three, and knows their own
  gift, learns the other two's sum (PLAN 5.4 spirit); bounds from "gifts are never negative"
  are not considered. The guarantee is: no exact sum of a group below the threshold.
- **Denied attempts are not logged.** A denial raises, and the caller's transaction rolls
  back, so an entry written there would vanish anyway. Logging refusals needs a separate
  transaction; left for I1 if wanted.
- **Opening a sealed reason note** (for a reviewer reading the log) is not offered. Notes stay
  sealed everywhere, in the screen and the export.
- **The monthly summary email** is P11's; P10 gives `chain_head()` for its `head_seq` /
  `head_hash` and `verify_chain(..., anchor=...)` to check against it.
- **Operator emergency access** (S15): only the action name `operator.access` exists; the
  command-line flow and the notice to the church are I1/P11.
- **A builder for the canonical totals tree** from the ledger: left to I1, because
  `LedgerApi.totals_by_fund` gives no church-wide giver count (section 3).

## 3. Contract problems

1. **`AuditFunction` cannot reach P02's `seal`.** It receives the `KeyVault`, but sealing needs
   P02's `seal` (which finds the church's current data key in `tenant_keys`); the contract
   gives no way to pass it. `package-contracts.md` lets P10 call it, so `audit.writer.vault_seal()`
   looks up `giving.vault.seal` by name, only when a note must be sealed (marked
   `CONTRACT GAP:`). `AuditWriter(seal=...)` takes it explicitly. **P02 must export `seal` at
   `giving.vault.seal`.** Until then, `audit` with a note raises `InvalidInput`.
2. **No church-wide giver count.** `LedgerApi.totals_by_fund` gives `giver_count` per fund for
   one range. A tree's root (all funds) then has only a lower bound (the largest fund's
   count), which hides more than needed. Request to P03: a distinct-giver count for the whole
   church for a range (or per (fund, month) and per fund-year, exact).
3. **Redaction wording.** `DecideFunction` says identity is redacted "for everyone but the
   steward and the record's own giver"; the `Action.EXPORT_CHURCH_DATA` comment says the
   export has "names included". I followed `DecideFunction`: names appear only when the
   church gives that action to the steward role. If the church gives it to officers, names are
   redacted. Fable should say which was meant.
4. **Two per-action exceptions I had to choose** (in `SHOWN_BY_ACTION`): `view_deposits` shows
   individual amounts (the bookkeeper's deposit lines, "amounts but no names") with the giver
   id withheld; `export_audit_log` shows giver ids, because the export is the verifiable chain
   and the chain hashes them. Both are interpretations; please confirm.
5. **No `LockName` for role changes.** `giving_app` has no `UPDATE` on `user_roles`, so
   `SELECT ... FOR UPDATE` is unavailable; `Roles` takes `pg_advisory_xact_lock` on
   `hashtextextended('giving.user_roles:<tenant>', 0)`. It should be added to
   `contracts.scheduler.LockName` so no job reuses it.
6. **`RolesApi` takes no policy**, so it cannot re-run `decide`; it trusts that the caller did
   (as its docstring says). See section 7 for how to call it.

## 4. Assumptions other packages must share

- **Every principal passed to `decide` carries its church** (`tenant_id`), system principals
  included. A principal with no church is denied (`wrong_church`).
- **The flows take the church of the transaction** (`tenant_id=`), as the address named it,
  never from the principal.
- **`Resource.group_size` is required for `totals`**; without it the figure is withheld.
- **Totals trees:** each node is exactly the sum of its children; `giver_count` is exact or a
  lower bound, never more than the truth, and `0` only when nobody at all is behind it (then
  the amount is 0); a parent's count is at least each child's. Givers behind adjustments count.
- **Audit actions and keys** are those in `audit/actions.py`: the value of every audited
  `Action`, plus `role.granted`, `role.removed`, `provider.key_opened`
  (`provider_account_id`, `key_version`, `purpose`) and `operator.access`. A package that
  needs another adds it there (P10 reviews).
- **Subject kinds that belong to one giver** are `giver`, `gift`, `schedule`, `statement`,
  `payment_method`; data keys that lead to a giver are `giver_id`, `gift_id`, `schedule_id`,
  `statement_id`, `payment_method_id`. The log screen hides these from viewers who may not
  see giver ids. Use these names.
- **Errors:** another church's or another giver's record is `NotFound`; every other denial is
  `PermissionDenied` with the `DenyReason` code as its message.
- **The operator may grant church roles** (for the first officer of a new church; `granted_by`
  is then empty) but never `steward`.
- The audit export contains giver ids (random ids); never names, emails or amounts.

## 5. The proofs

Each protection was removed in a scratch copy of `giving/` (one textual change) and the named
tests run there; every one then failed, except the one marked.

| Protection removed | Test that then fails |
|---|---|
| decide: another church refused | `test_another_churchs_records_are_denied_first` (3), `test_a_principal_with_no_church_is_in_no_church` |
| decide: a principal with no church treated as any | `test_a_principal_with_no_church_is_in_no_church`, the Hypothesis property |
| decide: system principal limited to `send_message` | `test_the_program_itself_may_only_open_an_address_to_send_a_message` (18), property |
| decide: a policy can give a person `send_message` | `test_no_policy_can_give_a_person_the_programs_send_message` |
| decide: reviewer role off unless enabled | `test_the_reviewer_role_counts_only_once_the_church_turns_it_on`, the role table |
| decide: own-record check accepts a missing giver id | `test_a_church_user_given_an_own_record_action_owns_no_giving` (3) |
| decide: own-record owner not checked | `test_a_giver_sees_only_their_own_records` (3) and the above |
| decide: reason required | `test_actions_that_need_a_reason_are_refused_without_one` (4) |
| decide: words counted with surrounding spaces | same (4) |
| decide: fresh code required | `test_sensitive_actions_need_a_fresh_code` (8) |
| decide: any steward sees names whatever role holds the action | `test_only_the_steward_role_holding_the_action_sees_who_a_giver_is` |
| decide: nothing redacted for others | role table (2), redaction tests (2) |
| decide: a total with no group size shown | `test_a_total_from_a_small_group_is_withheld[None-3-True]` |
| decide: `must_audit` never set | role table (2), property |
| totals: complementary hiding disabled | `test_no_combination_of_shown_totals_reveals_a_small_group` |
| totals: region bound uses a hidden part's own count | same |
| totals: "empty region" loosened to 2 givers | same |
| totals: primary threshold lowered to 1 | same |
| roles: self-granted steward left to the database | `test_nobody_makes_themselves_a_steward` |
| roles: last officer removable | `test_a_church_always_keeps_an_officer`, `test_two_officers_removing_each_other_at_once_leave_one` |
| roles: per-church lock removed | `test_two_officers_removing_each_other_at_once_leave_one` |
| roles: grant not logged | `test_a_grant_and_a_removal_take_effect_and_are_logged` |
| roles: disabled user grantable | `test_grants_and_removals_that_make_no_sense_are_refused` |
| roles: system principal may change roles | `test_only_a_church_user_or_the_operator_changes_roles` (2) |
| guard: `must_audit` ignored | 5 guard tests |
| guard: look-up opens identity whatever the redaction (with a P02 fake that does not check) | `test_a_role_widened_to_look_up_still_never_opens_a_name` |
| guard: another church/giver reported as "not allowed" | 3 tests expecting `NotFound` |
| guard: look-up resource takes the principal's church | `test_no_look_up_without_the_role_a_reason_and_a_fresh_code[other-church]` |
| guard: totals not protected | `test_totals_are_shown_with_small_groups_hidden_and_the_viewing_logged` |
| guard: log screen not redacted | `test_the_log_screen_hides_giver_ids_from_officers_and_logs_the_viewing` |
| writer: database hash not re-checked | `test_a_hash_the_contract_would_not_compute_is_refused` |
| writer: data keys not checked | `...refuses_what_must_never_enter_the_log[key-not-listed]` |
| writer: unknown actions accepted | `...[unknown-action]` |
| writer: reason-required action logged without a reason | `...[look-up-without-reason]`, `...[export-without-reason]` |
| writer: `other` without words | `test_other_without_words_and_an_actor_without_a_church_are_refused` |
| writer: note stored plain instead of sealed | `test_the_persons_own_words_are_sealed_and_never_stored_plain` |
| writer: `canonical_json` not applied | 5 tests (names, emails, floats, chain) |
| writer: time without a zone, early check removed | **still passes**: the hash re-check after the insert calls `format_instant` and refuses it, so the transaction rolls back. Removing both makes the test fail; the early check is kept so the database never guesses a zone. |
| verify: hash not recomputed | 11 tamper tests |
| verify: link not checked | `...[prev_hash = hash-link]`, tamper property |
| verify: seq gaps not checked | 4 tests |
| verify: church not checked | tamper property |
| verify: anchor hash not compared | `test_rewriting_history_with_fresh_hashes_is_caught_by_the_anchor` |
| verify: missing anchor not reported | `test_removing_the_newest_entries_is_caught_by_the_anchor`, `test_an_empty_chain_verifies_and_has_no_head` |
| export: header not compared with entries | `test_an_export_with_entries_cut_off_or_added_does_not_match_its_header` |
| export: `occurred_at` form not checked | `test_a_malformed_export_is_refused[time-not-in-hashed-form]` |
| log view: giver subject ids / data / actor shown to the blind | `test_audit_entry_redaction.py` (5, 3, 1) |

Database protections from Phase 0 that these tests also exercise (not removed here):
`audit_log` grants (INSERT, SELECT only), the append-only triggers, row security, the
`user_roles_no_self_granted_steward` check.

## 6. Check results

`bash scripts/check.sh`, Python 3.13.18, throwaway PostgreSQL 16:

```
== ruff check                All checks passed!
== ruff format --check       164 files already formatted
== mypy --strict src         Success: no issues found in 56 source files
== bandit -q -r src          (no output)
== pip-audit                 No known vulnerabilities found
== pytest --cov --cov-branch TOTAL 2608 statements, 0 missed, 496 branches, 0 partial: 100%
                             1044 passed
== core/ and db/ alone       TOTAL 351, 0 missed, 84 branches: 100%
All checks passed.
```

P10 alone (`--cov=src/giving/authz --cov=src/giving/audit`): 561 statements, 178 branches,
100% line and branch, 213 tests. The property tests also pass under `HYPOTHESIS_PROFILE=ci`
(2000 examples, derandomized). No new dependency, no `# pragma: no cover`, no `# nosec`.

## 7. For the integrator

- **The audit writer:** `from giving.audit import audit` (the contract's `AuditFunction`).
  P02's `giving.vault.seal` must exist for notes to be sealed.
- **Asking for permission:** use `authz.require(conn, principal, action, resource, policy,
  audit=audit, vault=vault, at=clock.now(), subject=..., data=...)` inside the church's
  `tenant_tx`; honour `decision.redact`. Use `decide` alone only where nothing is shown or
  changed.
- **Granting roles:** `raise_for(decide(by, Action.MANAGE_USERS, Resource(USER, tid), policy))`
  then `Roles(audit=audit, vault=vault).grant_role(...)`; the role change is its own entry
  (`role.granted`), so `require` is not needed there (it would add a second entry).
  `AuthApi.principal_for` can read roles with `Roles.roles_of`.
- **Totals:** build **one** tree per church and calendar year (in the church's zone):
  root = the year, all funds; children = funds; grandchildren = that fund's months. Every
  totals screen shows a subset of `view_totals(...)` of that tree, for ended periods only.
  Counts: per (fund, month) and per fund-year from `totals_by_fund`; the root's count is the
  largest fund's (a lower bound) until P03 offers the church-wide count.
- **The steward:** `look_up_giver(conn, with_reason(principal, code, words), giver_id,
  policy, tenant_id=tid, givers=givers_api, audit=audit, vault=vault, at=...)`.
- **The log:** `view_audit_log` for the screen; `export_audit_log` for the download (reason
  and fresh code); P11's monthly summary uses `chain_head(conn)`; a periodic job can run
  `verify_chain(conn, tenant_id=tid, anchor=<last head sent>)` and alert on a problem.
- **At start-up:** nothing to configure. Migration 0001 must be applied (grants, triggers).
