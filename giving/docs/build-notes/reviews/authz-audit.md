# Review: P10 Who may see what, and the record of it (`authz/`, `audit/`)

Reviewer: adversarial review session, 2026-12-05, tree `claude/inspiring-gates-79ar6p`.
Scratch: `/tmp/claude-0/s/782697927357/scratchpad/review-authz-audit/` (copy of `giving/`,
experiment scripts `exp/totals_leaks.py`, `exp/decide_probe.py`,
`giving/tests/integration/authz/test_review_exp.py`, `giving/tests/property/authz/test_review_lower.py`,
mutation runner `mut.py`). Throwaway Postgres 16 on port 55410, stopped and removed.

Package tests: `213 passed` (repo tree). With coverage, a random Hypothesis run **failed**
`test_no_combination_of_shown_totals_reveals_a_small_group` (F3).

## Findings

| ID | Sev | What | Evidence | Fix | D/S |
|---|---|---|---|---|---|
| F1 | BLOCKER | Totals protection covers one tree in one call only. `view_totals` accepts any caller-built tree, so two reads of different or overlapping periods, the same period read twice (month-to-date), or fund×month vs month×fund trees reveal one giver by subtraction. BUILD.md P10 requires "no working it out by subtracting totals" and a property test over "totals **queries**"; the hand-back moves it to I1 with nothing enforcing it. | `authz/guard.py:150-177` takes `root` from the caller; `totals.py:203-210` only advises. `exp/totals_leaks.py`: E2 day10 `{'y':10000}`, day11 `{'y':10777}`, difference 777 = one giver; E3 Jan1–Mar31 34242 minus Jan1–Mar30 30000 = 4242 (one giver); E4 tree1 shows `F`=1299, tree2 shows `jan.F`=300, so feb.F = 999 (one giver). | P10 owns the canonical tree: `view_totals(conn, principal, year, policy, ledger=...)` builds year→fund→month itself from the ledger, only for ended months (or only signed-off months), and there is no way to pass a root or a free date range. Make `protect_totals` private. Put the cross-query property test over a sequence of allowed calls. | D |
| F2 | BLOCKER | `view_deposits` shows **individual amounts** (to the officer by default, and to the bookkeeper) with fund and payout, with no small-group rule. That cancels small-group hiding: a fund-month hidden for having 1 giver is visible gift by gift in the deposit lines. PLAN 5.3 says the bookkeeper sees "each deposit broken down **by fund**, fees and corrections", not lines. The contract note ("deposit lines with amounts") conflicts with PLAN; the builder chose the leakier reading and also gave it to officers through the default table. | `authz/decide.py:77-80` `SHOWN_BY_ACTION[VIEW_DEPOSITS]={INDIVIDUAL_AMOUNT}`; `exp/decide_probe.py`: officer default `view_deposits` redact = {payment_method, giver_name, giver_email, giver_id}, so **individual_amount is not redacted**. | Fable to decide. The default should be: `VIEW_DEPOSITS` redacts `INDIVIDUAL_AMOUNT`, and the deposit is shown as per-fund sums with the same small-group rule (fund in a payout with fewer than the threshold of givers merged into "other"). Gift-level lines only for a role the church names explicitly, and logged as such. | D |
| F3 | HIGH | `protect_totals` is unsafe when any **non-root** node's `giver_count` is a lower bound, which the module docstring, the `TotalsNode` docstring and hand-back section 4 all allow. `region_lower_bound` subtracts the shown parts' counts, so under-counted parts *over*-estimate the region. The builder's own property test finds it: a random run failed. | `totals.py:186,237-239,319-325`. Demonstrated: `R(6)=[A(3, true 6)=[{0,1,2},{3,4,5}], B={0}]` shows R=5615 and A=615, and B (giver 0 alone) = 5000 (`exp/totals_leaks.py` E1). The builder's oracle flags it: `test_review_lower.py` gives `AssertionError: assert frozenset({0}) is None`. Hypothesis falsifying example in the package's own test: `shape=(((frozenset([0,1,2]), frozenset([5,3])), (frozenset([4]),)),)`, draws 3,1,6,6. The test passes only by luck of the seed. | Require exact counts for every node except the root (or carry `count_is_exact` and use an *upper* bound for subtracted parts). Fix the docstrings and the generator (`build` must lower only the root). Make the property test derandomized with a larger budget, and add this case as an explicit example. | D |
| F4 | HIGH | Read audit entries roll back with the caller's transaction. `look_up_giver` returns the name and email, and if anything later in the transaction fails (rendering, another query, a client disconnect handled as an error), the "every look is logged" entry vanishes while the identity has already been handed out. The same applies to `view_totals`, `view_audit_log` and `export_audit_log`. | `guard.py:135-147`; `test_review_exp.py::test_x1_look_up_then_rollback_leaves_no_entry` **passes**: identity returned, `read_rows == []`. | Write read-type audit entries (look-up, export, views) in their own committed transaction *before* opening the data (an autonomous `tenant_tx`, commit, then read), or have I1 commit before the response body is produced and never render identity inside a transaction that can still roll back. Document this as a must for I1. | D |
| F5 | HIGH | D34 is defeated by one officer. An officer (MANAGE_USERS) invites a second account they control, grants it `officer`, signs in as it and grants `steward` back to themselves. Neither Python nor the database stops it. Each step is logged but nothing flags it. It breaks "must never let anyone grant themselves steward" (package-contracts.md P10). | `roles.py:343-355` checks only `by.user_id == user_id`; `test_review_exp.py::test_x3b_sock_puppet_officer_grants_steward` **passes**. | Steward grants need two distinct officers who held `officer` before the grantee's account was created or for N days (or the operator plus an officer). Refuse a steward grant by an officer whose own officer grant was made by the grantee. Send a P11 alert to all officers on every steward or officer grant. | D |
| F6 | HIGH | With database access as `giving_app` (the program's login), anyone can make themselves steward with no audit entry: `insert into user_roles(... 'steward', granted_by=<any other user>)`. The DB check only forbids `granted_by = user_id`, and audit is an app-level call. `giving_app` can also `delete` any role without trace. | `migrations/0001_initial.sql:1291-1292,1890`; `test_review_exp.py::test_x3_app_role_inserts_steward_for_itself_naming_another_granter` **passes** (role held, audit log empty, chain verifies). | Add a trigger on `user_roles` insert and delete that appends a `role.granted`/`role.removed` audit row itself (in a new migration), and have the verifier cross-check `user_roles` against the log (every current role has a matching grant entry). | D |
| F7 | MEDIUM | `giving_app` can append forged entries naming any actor, with any `occurred_at` (including backdated), and the chain verifies, even against a fresh anchor. Entries carry no authenticity, and time order is not checked. | `test_review_exp.py::test_x4_app_role_forges_entry_for_another_actor_and_backdates_it` **passes**: second row's `occurred_at` is one year before the first, `verify_chain(anchor=head).ok`. | In a new migration, the trigger refuses `occurred_at` earlier than the previous entry minus a small skew, or later than `now()` plus skew, and adds a database-set `recorded_at` (from `now()`) to the hashed payload. Accept that forging by the program's own login is inherent and say so in the hand-back and the S16 page. | D |
| F8 | MEDIUM | Tail truncation or rewriting by `giving_owner` (or anyone who can disable triggers) is caught only against an external anchor, and the only planned anchor is the **monthly** summary, so up to a month of entries can be removed undetected. | `test_review_exp.py::test_x6_owner_can_cut_the_tail_and_unanchored_verify_passes` **passes**. | Anchor daily, outside the database (an officer email digest, or a head published to a separate store), and keep the anchors received. | D |
| F9 | MEDIUM | `decide` never checks that the resource kind fits the action. `VIEW_TOTALS` on any kind other than `TOTALS` skips the small-group check entirely (fails open), and `VIEW_DEPOSITS` on a `GIFT` resource with an owner is allowed with amounts shown. | `decide.py:127-130`; `exp/decide_probe.py`: `view_totals on kind=fund (no group_size)` gives allow without `total_figure`; `view_deposits on kind=gift` gives allow. | Add a table of allowed resource kinds per action and deny anything else; apply `TOTAL_FIGURE` to every `VIEW_TOTALS` decision whatever the kind. | D |
| F10 | MEDIUM | A steward given any extra action by policy sees identity on it **with no reason and no fresh code**, because `REASON_REQUIRED` is per action, not per "identity shown". For example, if the policy widens steward with `view_deposits`, redact = ∅, and deposit lines can then carry giver ids or names, logged only as `view_deposits`/`payout_id`. | `decide.py:122-126`; `exp/decide_probe.py`: "steward widened view_deposits, no reason, no step-up" gives `redact=frozenset()`. | When identity fields are unredacted for a non-own-record action, require a reason and a fresh code, and log `shown_fields`. Or refuse policy widening of the steward role. | D |
| F11 | MEDIUM | A single officer can rewrite the whole privacy policy (MANAGE_SETTINGS): widen leaders with `view_deposits`, widen anyone with `manage_users`, narrow other officers' `manage_users`, enable reviewers. P10 has no checks on policy changes (no second person, no alert, no floor such as "nobody but steward sees identity"). | `contracts/authz.py:302-332`; the only validation is the giver widen and the threshold. | Give P10 a `check_policy_change(old, new)`: it refuses widening any role with identity-bearing or `manage_users` actions without a second officer, and sends an officer alert on any change. | S |
| F12 | MEDIUM | `GiversApi.read_identity` accepts **any** allowing `Decision`. A decision is not bound to the action, the giver or the principal, and is trivially constructed. A `SEND_MESSAGE` decision (`must_audit=False`) or a steward's decision for giver X opens giver Y with no entry for Y. | `givers/api.py:200`; `contracts/authz.py:279-298`. | Bind decisions: include `action`, `resource.ref` / `owner_giver_id` and a private token from `decide`; `read_identity` checks that `ref == giver_id` and that the action is `LOOK_UP_GIVER` or `SEND_MESSAGE`. | S |
| F13 | MEDIUM | `protect_totals` protects one figure per node, but `FundTotal` carries `gifts_cents`, `adjustments_cents`, `net_cents` and `gift_count`. Showing gifts and adjustments separately leaks a single giver's refund. A refund from a giver outside the period's givers is not counted unless the caller remembers to. | `contracts/ledger.py:430-441` against `totals.py:241-244`. | Show `net_cents` only (state it in `view_totals`), or protect each figure series as its own tree with its own counts. | S |
| F14 | MEDIUM | Probing a giver with no trace: refusals are not logged (acknowledged), and an allowed look-up of a giver id that does not exist raises `NotFound`, which rolls back the entry. A steward can test ids freely. | `test_review_exp.py::test_x5_look_up_of_missing_giver_leaves_no_trace` **passes**. | Log refusals and failed look-ups in a separate committed transaction (same mechanism as F4). | D |
| F15 | LOW | `view_totals` ignores the decision's `redact` (the root group-size check is dead code; `protect_totals` covers it). The church's raised threshold is untested: mutating `view_totals` to use 3 instead of `policy.small_group_threshold` passes all 213 tests. | Mutations M12 and M28 below. | Add a guard test with threshold 5 and a group of 4. | D |
| F16 | LOW | The last-officer guard counts `user_roles` rows including **disabled** users, so the last *active* officer can be removed. | `roles.py:277,365-368`. | Join `users` with `status = 'active'`. | S |
| F17 | LOW | `export_audit_log` shows giver ids to reviewers (choice 4 in the hand-back), which links all steward look-ups, statement resends and so on per giver. | `decide.py:79`. | Pseudonymise per export (HMAC of the id with an export-specific key), or keep ids redacted and export hashes only for verification. | S |
| F18 | LOW | Values in audit `data` are free strings without spaces or `@` (for example under `changed` or `change`), so "JohnSmith" passes. | `audit/actions.py:39-43`; `contracts/audit.py:107-116`. | Give the value types per key (uuid, code from enum, int, bool). | S |

D = demonstrated, S = suspected (from reading).

## Specification check (BUILD.md P10)

| Must do / test | Status |
|---|---|
| `decide()` with role table and church policy | Done (`decide.py:134-172`), but it does not check resource kinds (F9). |
| Redaction of individual amounts and names | Partly. `view_deposits` shows individual amounts (F2); the steward widened gets identity on any action (F10). |
| Small-group hiding, no working it out by subtracting | **Partly / done wrongly.** One tree only (F1), and unsafe with lower-bound counts (F3). |
| Steward "give a reason" flow | Done (`guard.py:110-147`), but its entry can roll back (F4). |
| Hash-chained audit log, verifier, per-church export | Done (`writer.py`, `verify.py`, `export.py`). Forgeable and backdatable by `giving_app` (F7); the monthly anchor leaves a window (F8). |
| Test: every role × action × field table walked | Done (`tests/unit/authz/test_authz_decide_table.py`). |
| Test: no combination of totals **queries** reveals a small group | **Not done** for more than one query (F1). Flaky and wrong for one tree (F3). |
| Test: tampering with any row detected | Done for UPDATE-style tampering; insertion of forged rows is not detectable (F7). |
| Test: program's DB role cannot update or delete audit rows | Done (`test_audit_writer.py`). The role *can* rewrite `user_roles` without a log entry (F6). |
| 100% coverage | True (561 stmts, 178 branches, 100%). |

## Removal experiments

Scratch copy; one textual change each; ran the P10 test set (`-x`).

| # | Protection removed | Result |
|---|---|---|
| M1 | totals: "all hidden parts are zero" changed to "any zero" | killed (totals property) |
| M2 | totals: `MAX_NODES` bound | killed |
| M3 | totals: child count ≤ parent check | killed |
| M4 | decide: fail-closed on missing `group_size` | killed |
| M5 | decide: identity only when *steward holds the action* changed to *principal has steward* | killed |
| M6 | log screen: data with giver keys withheld | killed |
| M7 | export: stop at header head | killed |
| M8 | verify: wrong-church check | killed (tamper property) |
| M9 | writer: actor without church | killed |
| M10 | roles: disabled user check | killed |
| M11 | roles: operator may grant steward (Python) | killed |
| **M12** | **guard: `view_totals` uses 3 instead of the church's threshold** | **SURVIVED (213 passed)** |
| M13 | read_rows limit cap | killed |
| M14 | guard: look-up redaction check | killed |
| M15 | decide: `reviewer_enabled` ignored | killed |
| M16 | verify: anchor compare | killed |
| M17 | log screen: giver actor redaction | killed |
| M18 | writer: `other` without words | killed |
| M25 | export: header entry-count compare | killed |
| M26 | export: exact field set | killed |
| **M28** | **guard: `view_totals` passes `group_size=10**9` to decide** | **SURVIVED (213 passed)**; harmless today (F15) |
| M30 | log screen: `gift` subject kind redaction | killed |
| M31 | guard: look-up entry subject and data | killed |

The builder's own removal list (hand-back section 5) was not re-run item by item; M1–M31 overlap
several and agree with it. There are no tests with no assertion. `pytest.raises` uses `match=` or
exact types in the files read.

## Contract gaps and work-arounds

1. `vault_seal()` looks up `giving.vault.seal` by name (`writer.py:123-135`). This is safe; if it is
   missing, it fails closed (`InvalidInput`). **P02 must export `giving.vault.seal`**; I1 should use
   `AuditWriter(seal=giving.vault.seal)` explicitly.
2. No church-wide giver count: root lower bound only. That is safe for the root, and **only** for the root (F3).
3. `RolesApi` takes no policy, so the caller must run `decide(MANAGE_USERS)`. `grant_role` does not
   re-check it. If any I1 route forgets, anyone can grant any role but steward.
4. The advisory-lock key `giving.user_roles:<tenant>` must be reserved in `contracts.scheduler.LockName`.
5. Redaction wording and `view_deposits` / `export_audit_log`: Fable must decide (F2, F17).

## For the integrator

P10 needs from others:
- P02: `giving.vault.seal` exported. `read_identity` should check that the decision is for that giver and that action (F12).
- P03: an exact church-wide distinct-giver count per range, and exact per-node counts for any non-root node (F3).
- P01: route policy changes through a P10 check, and alert officers (F11).
- P11: send the chain head **daily**, not monthly (F8), and send alerts on officer and steward grants (F5).
- I1: build the totals tree only one way, for ended periods only, show `net_cents` only, and expose no free date ranges (F1, F13) until P10 owns the tree. Commit read-audit entries before rendering identity (F4). Always call `decide(MANAGE_USERS)` before `Roles`.

Others need from P10: `audit`, `require`, `look_up_giver`, `view_totals`, `view_audit_log`, `export_audit_log`,
`chain_head`, `verify_chain`, and the action/key list in `audit/actions.py` (new actions are added there).

## What held up

- `decide` rule order, church check, system-only `send_message`, own-record owner check, the reviewer
  switch, reason and step-up checks: all killed by tests under mutation.
- The audit trigger computes seq/prev/hash itself under a per-church lock. `giving_app` cannot
  update, delete or truncate. The writer re-verifies the DB hash. Cross-church insert fails the RLS check.
- The verifier detects field edits, link breaks, gaps, wrong church and anchor mismatch. The export
  round-trips and refuses malformed or cut files.
- The log screen withholds giver ids in actor, subject and data from the blind.
- Sealed reason notes never appear in plain text; refusal paths do not echo free text.
