# P10 fix phase: hand-back (`authz/`, `audit/`)

Builder: one Claude Opus 5.5 session, 2026-12-05/06, worktree branch
`worktree-agent-a2eedeacd3dd599d1` (not pushed, no pull request), reset to `9433a1f` (the
foundations hand-back) before any work. Inputs, in order: the brief's P10 section,
`DECISIONS-AFTER-REVIEW.md`, ADR 0035, `reviews/authz-audit.md`, `fix-foundations.md`,
`docs/dev/package-contracts.md`, `contract-gaps.md` (items 1, 2, 8, 47-53), ENGINEERING-STANDARDS
3.3. Nothing outside `src/giving/authz/`, `src/giving/audit/`, my test folders and this note
was changed. Scratch work (removal runs, the throwaway Postgres on port 55510) stayed in
`/tmp/claude-0/s/782697927357/scratchpad/fix-authz-audit/` and `/tmp/fix-authz-audit-pg`.

Run the package's tests:

```
cd giving
.venv/bin/pytest -q tests/unit/authz tests/unit/audit tests/property/authz \
  tests/property/audit tests/integration/authz tests/integration/audit
```

## 1. Check results

`bash scripts/check.sh` at the end (against the throwaway PostgreSQL 16 on port 55510):
**All checks passed.** ruff, ruff format (354 files), mypy --strict (119 source files), bandit,
pip-audit (no known vulnerabilities): clean. **3447 passed, 2 xfailed** (the two real-stack
tests waiting for P03's `breakdown` and P08's `deposit_lines`), 0 failed; coverage **100% line
and branch** (9643 statements, 2274 branches); core/ and db/ alone 100%. (An earlier run on
the same server showed `db/bootstrap.py` line 37 uncovered because the two roles already
existed there; with them dropped the run is 100%: shared problem 8.)

The package's own tests: 289 (unit, integration and property, authz and audit), with the
totals oracle at 2,500 derandomized examples (about 35-55 s on this busy machine).
The full suite took about 3.5 minutes.

FIX-PHASE markers for authz-audit: none left (`grep -rn "FIX-PHASE(authz" src tests`).

## 2. The work list, item by item

Commits (oldest first): `3aaff23` audit, `dc2abb2` decide, `e253194` committed read log,
`3d81766` totals, `ced3cb3` deposits, `c3ddde9` roles, `3178871` policy check, `2d15d45` last removal survivors, and
this note.

### Findings of `reviews/authz-audit.md`

| Item | Sev | Status | Commit | Test(s) |
|---|---|---|---|---|
| F1 totals across calls | BLOCKER | FIXED: `authz.Totals` (`TotalsApi`) shows only published snapshots of one breakdown; `view_totals(conn, principal, *, year, policy, at)` takes no range, root or tree; the old caller-built `TotalsNode`/`protect_totals`/`view_totals` are removed (the protection is the private `_protect` inside `totals.py`) | `3d81766` | `tests/property/authz/test_authz_totals_properties.py` (oracle, 2,500 derandomized examples, the review's E2/E3/E4 as explicit examples); `tests/integration/authz/test_authz_totals.py::test_a_snapshot_waits_for_enough_new_givers_and_one_more_gift_is_never_shown_alone`, `::test_a_screen_can_ask_for_a_year_and_nothing_else` |
| F2 deposits gift by gift | BLOCKER | FIXED: `view_deposits` withholds individual amounts from everyone; `authz.Deposits.view_deposit` shows fund rows (small funds merged into "other funds", then the smallest fund while "other" is small), fees, corrections, unexplained; lines only through `deposit_lines` (`VIEW_DEPOSIT_LINES`: steward, reason, fresh code, logged first); decide table updated | `dc2abb2`, `ced3cb3` | `tests/unit/authz/test_authz_decide_table.py`, `test_authz_decide_rules.py::test_view_deposits_never_shows_one_persons_amount`, `tests/integration/authz/test_authz_deposits.py` (3), `tests/unit/authz/test_authz_policy_and_deposit_rows.py` (fund rows) |
| F3 lower-bound counts | HIGH | FIXED: no counts at all; every region's givers are the union of exact per-month giver sets from `LedgerApi.breakdown` | `3d81766` | the oracle property test (review's falsifying case `REVIEW_F3` is an explicit example); `tests/unit/authz/test_authz_totals.py::test_a_fund_from_one_giver_takes_another_fund_with_it` |
| F4 read audit rolls back | HIGH | FIXED: `authz.readlog.CommittedLog` writes the entry of every showing read (look-up, log screen, export, totals view, deposit view, deposit lines) in its own `tenant_tx`, committed before anything is read | `e253194` (+ `3d81766`, `ced3cb3`) | `test_authz_guard.py::test_the_look_is_committed_before_the_name_is_opened_and_survives_a_rollback`, `::test_the_log_screen_hides_giver_ids_from_officers_and_logs_the_viewing_first`, `test_authz_totals.py::test_totals_come_only_from_a_published_snapshot_and_the_viewing_is_logged_first` |
| F5 sock-puppet steward | HIGH | FIXED as D16 decides: 24 h wait (SQL `role_grant`; Python passes `at + STEWARD_GRANT_DELAY`), `STEWARD_GRANTED` officer alert to every active officer in the same transaction, any officer cancels (`role.grant_cancelled`), `pending_grants` lists them. Also: the granter must be an effective, active officer and the grantee must not appear in the chain of who made the granter an officer | `c3ddde9` | `test_authz_roles.py::test_a_grant_and_a_removal_take_effect_and_are_logged`, `::test_a_pending_steward_grant_is_listed_and_any_officer_can_cancel_it`, `::test_an_officer_cannot_be_made_steward_by_an_officer_they_made`, `::test_a_steward_grant_alerts_every_active_officer_through_the_real_outbox` (real `Outbox`) |
| F6 role writes without audit | HIGH | FIXED (migration 0002 did the SQL); `roles_of(conn, user_id, *, at)` counts only effective rows; `pending_grants` built | `c3ddde9` | `test_authz_roles.py` (the two above) |
| F7 forged/backdated entries | MEDIUM | FIXED as far as it can be: `append_audit` refuses an entry more than 5 minutes before the church's latest and stamps `recorded_at` (migration 0002); the verifier lists every entry whose `occurred_at` is more than 5 minutes from `recorded_at`, either way (`Verification.time_skewed`). What the program's login can still forge: section 5 | `3aaff23` | `test_audit_writer.py::test_the_database_refuses_a_backdated_entry_and_stamps_its_own_time`; `test_audit_tamper_properties.py::test_an_entry_dated_away_from_when_it_was_recorded_is_listed` |
| F8 tail truncation window | MEDIUM | FIXED on P10's side: `chain_head(conn)` and `ChainHead.short_hash` (first 16 hex characters, as `contracts.email` says officer emails print). P11 prints it in every officer email and the weekly `AUDIT_DIGEST`; I1 schedules the digest | `3aaff23` | `test_audit_verify.py` (anchor), short hash covered by the export/verify tests |
| F9 resource kind unchecked | MEDIUM | FIXED: `KINDS_BY_ACTION`; any other kind is `not_permitted`; `total_figure` on every `view_totals` | `dc2abb2` | `test_authz_decide_rules.py::test_an_action_on_a_kind_of_thing_it_is_not_about_is_refused`, `::test_every_totals_decision_withholds_small_figures_whatever_the_group_size` |
| F10 widened steward sees identity | MEDIUM | FIXED: identity only on `IDENTITY_ACTIONS` (look-up, resend statement, deposit lines, church export) and only to the steward; and whenever anything naming a giver would be shown for a non-own-record action, a reason and a fresh code are required whatever the action | `dc2abb2` | `::test_a_steward_widened_with_another_action_is_as_blind_as_anyone`, `::test_identity_is_never_shown_without_a_reason_and_a_fresh_code` (by removal of the table that keeps it true today), the Hypothesis property |
| F11 one officer rewrites policy | MEDIUM | FIXED on P10's side: `authz.check_policy_change(old, new, *, by, second=None)` refuses a change that widens any role with `SENSITIVE_ACTIONS` (identity actions, audit export, `manage_users`; a reviewer counts as holding nothing while off) or lowers the threshold, unless `second` is a different, stepped-up officer of the same church; returns `PolicyChange(changed, widened, threshold_lowered)` for every change. **P01 must call it from `ChurchAdmin.change_settings`** (section 4) | `3178871` | `tests/unit/authz/test_authz_policy_and_deposit_rows.py` (3) |
| F12 decisions unbound | MEDIUM | FIXED in the contract (D14); P10 passes the decision minted for that one giver; my `FakeGivers` now enforces `require_decision_for` exactly | foundations, `c3ddde9` (fake) | `test_authz_guard.py` (all look-ups go through the enforcing fake), `::test_the_real_steward_flow_through_the_real_neighbours` |
| F13 several figures per node | MEDIUM | FIXED: `TotalsCell.net_cents` only | `3d81766` | `test_authz_totals_properties.py::test_every_shown_figure_is_the_true_sum_of_what_it_covers` |
| F14 probing leaves no trace | MEDIUM | FIXED: every refusal of an audited action by a principal of this church is logged in its own committed transaction (action, actor, reason code if any, subject `denied` / `<deny reason>:<resource kind>:<id>`); an allowed look-up of a missing giver keeps its entry (logged before the read) | `e253194`, `3aaff23` | `test_authz_guard.py::test_no_look_up_without_the_role_a_reason_and_a_fresh_code_and_each_try_is_logged` (7 cases), `::test_a_look_up_of_a_giver_who_does_not_exist_still_leaves_its_entry`, `::test_another_churchs_record_is_not_found_and_an_insiders_refusal_is_logged`; refusals in totals and deposits tests |
| F15 threshold untested | LOW | FIXED: removals M12 and M28 closed (section 3, T5 and D2) | `3d81766`, `dc2abb2` | `test_authz_totals.py::test_the_churchs_threshold_is_the_one_used`, `test_authz_totals.py` (unit) `::test_the_churchs_raised_threshold_is_the_one_used`, `test_authz_decide_rules.py::test_every_totals_decision_withholds_small_figures_whatever_the_group_size` |
| F16 last active officer | LOW | FIXED: Python counts other officers that are effective and whose user is `active` (as `role_remove` does) | `c3ddde9` | `test_authz_roles.py::test_a_church_always_keeps_an_active_officer` |
| F17 export ids | LOW | NOT CHANGED, by decision 19 (the audit export keeps giver ids; it is the verifiable chain). Asserted | - | `test_authz_guard.py::test_the_church_can_download_its_log_with_a_reason_and_check_it` |
| F18 value types per key | LOW | NOT FIXED: the registry is final for this phase (brief). Values stay "ids and codes" by `canonical_json`'s rule (no space, no `@`) | - | - |

### Gaps and decisions

| Item | Status |
|---|---|
| Gap 1, 2 (registry) | Done by the foundations; `audit/actions.py` derives from `AUDIT_ACTIONS`; `tests/security/test_audit_registry.py` passes (D39). Every new audit call of mine goes through `action=<Action>.value`, which the scan treats as decided and the writer checks at run time. |
| Gap 8 (seal) | FIXED (`3aaff23`): `AuditWriter(*, seal)` is required; `giving.audit.audit = AuditWriter(seal=giving.vault.seal)`; the by-name lookup `vault_seal()` is gone. Test: `test_audit_writer.py::test_the_default_writer_seals_with_the_vault_package_on_the_real_stack`. |
| Gap 47 | Done by the foundations. |
| Gap 48 (`breakdown`) | Used by `Totals` exactly as its docstring says. P03 has not built it yet: real-stack test `test_published_totals_from_the_real_ledger` is `xfail(strict=True, reason="needs ledger fix: LedgerApi.breakdown")`. |
| Gap 49 / D19 (names in church export) | `decide`: `export_church_data` shows identity only to the steward (an identity action), with a reason and a fresh code. `test_a_church_export_includes_names_only_when_given_to_the_steward`. The export itself is I1's. |
| Gap 52 (denials) | FIXED with F14. |
| Gap 53 (`switch.global`) | Registered by the foundations; I1 writes it. Nothing for P10. |
| D12, ADR 0035 | Built (F1, F3). One choice the ADR leaves open: all funds together is shown **for the year only** (section 5). |
| D13 | Built (F2). |
| D14 | Contract; P10 is the only caller of `mint_decision` (`tests/security/test_decisions_are_minted_by_authz.py` passes). |
| D15 | Built (F4) for every read that shows something, not just the look-up. |
| D16 | Built (F5, F6). |
| D17 | P10 side built (F7, F8). |
| D18 | Contract (`POLICY_FLOOR`); untouched. |
| D39 | Scan passes. |
| New contract members for P10 | `TotalsApi` (`Totals`), `DepositsApi` (`Deposits`), `RolesApi.roles_of(at=)`, `RolesApi.pending_grants`, the steward alert in `grant_role`, the new actions in `decide` (`VIEW_DEPOSIT_LINES`, `SETTLE_UNKNOWN`, `ACKNOWLEDGE_DEPOSIT_LINE`, all in the table test). |

### FIX-PHASE markers

All four removed: `src/giving/authz/__init__.py` (TotalsApi, DepositsApi, D15),
`src/giving/authz/decide.py` (deposits, resource kinds), `src/giving/authz/roles.py` (two).
`grep -rn "FIX-PHASE(authz" src tests` finds nothing.

## 3. Removal proofs (R7)

Script: `/tmp/claude-0/s/782697927357/scratchpad/fix-authz-audit/mut.py` (one textual
change at a time in a scratch copy of `giving/`, the named tests run with `-x`, the file
restored). 45 removals; every one is caught now. Two survived the first run and were closed:

| # | Protection removed | Result |
|---|---|---|
| T1 | totals: the change tree (rule 2) not checked | killed (oracle property) |
| T2 | totals: a hidden cell may come back (rule 3) | killed (oracle property) |
| T3 | totals: no complementary hiding | killed (oracle property) |
| T4 | totals: snapshot without `k` new givers | killed (integration, unit) |
| T5 | totals: threshold 3 instead of the church's (**old M12**) | killed (`test_the_churchs_threshold_is_the_one_used`) |
| T6 | totals: no `TOTALS_SNAPSHOT` lock | killed (two publishers at once) |
| T7 | totals: region from a hidden part's own count (the F3 lower bound) | killed (oracle property) |
| T8 | totals: refuse a watermark at or before the last | **survived; deleted as redundant** (its window is empty, so the publication rule refuses it; comment in `publish_snapshot`) |
| T9 | totals: the view not logged first | killed |
| D1 | decide: resource kind not checked (F9) | killed |
| D2 | decide: `view_totals` without `total_figure` (**old M28**) | killed |
| D3 | decide: steward sees identity on any action (F10) | killed |
| D4, D5 | decide: identity shown without a reason / a fresh code (F10) | killed (the test widens the table by monkeypatch, since no action shows identity without them today) |
| D6 | decide: `view_deposits` shows individual amounts (F2) | killed (table) |
| G1 | look-up logged in the caller's transaction (F4) | killed (rollback test) |
| G2 | refusals not logged (F14) | killed |
| G3 | no wait limit on the committed log | killed (the test hangs; stopped at 240 s) |
| G4 | "other" with no words kept on a refusal entry | killed (database check) |
| G5 | a widened role's redacted look-up not refused | killed |
| G6 | an outsider's refusal written into this church | killed |
| R1 | no steward alert (D16, F5) | killed |
| R2 | steward grant with no outbox | killed |
| R3 | steward by a non-officer (Python check) | killed (the database's raw error is not `PermissionDenied`) |
| R4 | sock-puppet chain not checked (F5) | killed |
| R5 | `roles_of` counts pending grants (D16) | killed |
| R6 | last officer (Python check) | killed |
| R7 | a disabled officer counted (F16) | killed |
| R8 | self-made steward (Python check) | **survived first** (the test's user was no officer, so R3 refused instead); test now uses an officer: killed |
| P1-P7 | policy: no second officer; the same person; not fresh; another church; not an officer; a disabled reviewer counted; a lower threshold not sensitive | all killed |
| E1-E5 | deposits: small funds not merged; small "other" left alone; giverless lines counted apart; lines to a redacted decision; payout read before it is logged | all killed |
| A1 | writer: refusal entries need a reason | killed |
| A2 | verifier: time skew not reported (F7) | killed |
| A3, A4 | log screen: a refusal's giver id, a `giver_record` subject shown | killed |

The review's survivors **M12 and M28 are closed** (T5, D2; and their old code is gone).

## 4. What other packages and the integrator must now know

* **Wiring (I1, and `real_stack.py` / `package-contracts.md`, which I may not edit):**

  ```python
  audit = AuditWriter(seal=seal)            # seal is now keyword-only and required
  guard = Guard(pool=pool, audit=audit, vault=vault, givers=givers)
  totals = Totals(pool=pool, ledger=ledger, audit=audit, vault=vault)
  deposits = Deposits(pool=pool, reconcile=reconciler, audit=audit, vault=vault)
  roles = Roles(audit=audit, vault=vault, enqueue_email=enqueue_email)
  ```

  `Roles` built without `enqueue_email` (as `real_stack.py` and the wiring map still do)
  **refuses every steward grant** (`ConfigError`) rather than make one no officer hears of.
* **Showing reads use a second connection.** `Guard.look_up_giver`, `view_audit_log`,
  `export_audit_log`, `Totals.view_totals`, `Deposits.view_deposit` and `deposit_lines`, and
  every refusal, write their entry in a `tenant_tx` of their own and commit it before reading.
  I1 must (a) size the pool for two connections per such request, and (b) not call them
  after the request's own transaction has written an audit entry: that transaction holds the
  church's audit lock until it commits, so the second transaction would wait; it waits at most
  5 seconds and then refuses with `Conflict`, showing nothing.
* **The church of every call is the `tenant_tx` it runs in** (`select id from tenants`), not
  a `tenant_id` argument: the old flows' `tenant_id=` parameter is gone.
* **P01:** call `authz.check_policy_change(old, new, by=actor, second=...)` from
  `ChurchAdmin.change_settings` before storing a policy, and tell the officers on every
  `changed` (there is no `AlertCode` for it yet; shared problem 2). A second officer needs a UI
  step I1 builds.
* **P03:** `breakdown` must return a cell for every fund-month with **anything** recorded in the
  window, even when its net is zero (a gift and its refund in the same month), with the exact
  giver set; otherwise a net-zero group can be left out of the region rule. The contract's
  "Only cells with money" should read that way.
* **P08:** `deposit_lines` must give each charge line its fund and giver; a line without a giver
  is counted, conservatively, as one giver with every other such line.
* **P11:** read `audit.chain_head(conn)` when rendering each officer email and the weekly
  digest; print `head.seq` and `head.short_hash`.
* **Contract docstrings now slightly behind the code** (shared files, not mine to edit):
  `TotalsApi` names `authz.totals.protect_totals`, which no longer exists (the rule lives in
  the private `_protect`); `Decision`'s "the caller writes the audit entry in the same
  transaction" is replaced, for reads that show something, by D15's committed entry.

## 5. What the totals protection does and does not guarantee

**Guaranteed** (proved in `authz/totals.py`'s docstring and checked by the oracle): take every
cell ever shown by every published snapshot of one church-year, as `Totals.view_totals`
returns them. No linear combination of those figures, with any coefficients (so every sum and
every difference), is a quantity that depends on the gifts and corrections of a group of
fewer than `k` givers and on nothing else, where `k` is the threshold in force at each
publication. This holds across snapshots and whichever cells were shown in which snapshot,
because (a) the shown figures form one tree (all funds by year; each fund by year, quarter,
month), (b) every shown node's region has no giver or at least `k`, with exact giver sets, in
the snapshot itself and in its change since the previous snapshot, (c) a cell once hidden
stays hidden for the year, and (d) each window's entries are disjoint. Figures are always the
true net of what they cover (hiding never alters a shown figure).

The oracle (`tests/property/authz/test_authz_totals_properties.py`) is independent of
`authz.totals`: it treats each giver's money in each fund-month of each publishing window as
an unknown, builds the matrix of every shown figure, and for every group of `k-1` givers
compares exact rational ranks with and without that group's unknowns (a drop means some
combination depends only on that group). It is checked against brute-force enumeration of
every sum and difference (coefficients -1, 0, 1) on small worlds, and against the Phase 1
design, where it finds the review's three leaks. 2,500 derandomized examples per run: up to 6
givers, 3 funds, 4 publisher runs, up to 8 entries per run, thresholds 3 and 4; about 1,000 of
the worlds publish two or more snapshots.

**Not guaranteed:**

* Anything combined with figures from **outside the totals screens**: deposits by fund
  (gross, by payout and arrival date; their own within-payout rule only), statements, the
  processor's dashboard, the bank statement, or what a giver tells others.
* **All funds by month or quarter** is not shown at all: with fund-by-month it would form a
  second hierarchy over the same gifts, and the region proof is for one tree only. A screen
  that wants it needs a different design (an ADR change for the integrator).
* **Timing and existence.** When a snapshot is published says that at least `k` givers gave
  since the last; a hidden cell says (roughly) that a few people gave there. The number of
  funds is visible.
* **Gifts never published.** Entries recorded after the year's last snapshot, if fewer than
  `k` givers make them before the year ends, are never shown in that year's totals.
* **Lowering the threshold** later in a year protects earlier windows only at the threshold
  in force when they were published (raising it is always safe); lowering it needs a second
  officer (`check_policy_change`).
* It relies on `LedgerApi.breakdown` being exact (giver sets, recording dates) and on the
  snapshot tables being append-only (migration 0002).

## 6. Shared problems (not mine to fix)

1. **`tests/fixtures/real_stack.py` and the wiring map** build `Roles(audit=, vault=)` with no
   `enqueue_email`: steward grants are then refused (`ConfigError`). Add
   `enqueue_email=outbox`, and build `Guard`, `Totals`, `Deposits` as in section 4 (I1 /
   foundations). `AuditWriter`'s `seal` is now keyword-only and required (both callers already
   pass it by keyword).
2. **No `AlertCode` for a policy change** (review F11 asks for an alert on any change). The
   registry and the alert codes are final for this phase; `check_policy_change` reports
   `changed` and P01 records `settings.update`. A `POLICY_CHANGED` code is needed (contracts).
3. **No audit action for a refusal** (F14). Refusals are written under the refused action's own
   name with subject kind `denied` and data `{}`, which the registry allows; a dedicated
   `access.denied {action, deny_reason}` entry would read better (contracts, a later phase).
   Refusals of own-record actions (not in the registry) and outsiders' refusals are not logged.
4. **`ready_church`'s first officer has a fake sealed identity**, so the real `Outbox` cannot
   send it an officer alert; my real-stack steward-alert test disables that user and makes its
   own officers with real sealed addresses (tenancy / auth fixes).
5. **`LedgerApi.breakdown` (P03) and `ReconcileApi.deposit_lines` (P08) are not built**: the
   real-stack tests are `xfail(strict=True)`; the integrator removes the marks. P03 must
   return cells with anything recorded even at net zero (section 4).
6. **ADR 0035 and `contracts.authz.TotalsApi`** name `protect_totals`, which is gone, and do not
   say that all funds together is shown for the year only; both are shared files.
7. **CHANGELOG** (ENGINEERING-STANDARDS 3.3 item 10) is a shared file: the integrator should add
   "Totals come only from published snapshots; deposits by fund; every showing read and every
   refusal is logged before anything is shown; steward grants wait a day and alert officers."
8. **Coverage of `src/giving/db/bootstrap.py` line 37** (`create role` when a role is missing)
   depends on whether the test server already has the two roles; on a server reused across runs
   it is not reached. Not my file; it is 100% on a fresh server (the foundations' run).
