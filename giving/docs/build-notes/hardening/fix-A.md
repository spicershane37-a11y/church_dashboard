# Hardening fix A (DRAFT)

Builder A, 2026-12-06, on branch `worktree-agent-ad2a5b56ebe9a9cbc` from `4fcae4ba`. Scope: the
lead's items 1 to 10 (reviews R2 and R3). Builder B's items (backup and restore, live keys,
trial mode, master-key checks, job reporting, runbooks, README, the `reset-authenticator`
procedure, health, mail file permissions, wording mismatches) are not touched here.

Status of each item: **done** (1, 2, 3, 4, 7, 8, 10), **done in part** (9: four lows done, two of
the four redundant-layer pairs tested), **not done** (5, 6).

## Item 1: where the money goes (R3 F1, F12; R2 F3)

Rules as built (migration 0009 section 6, `tenancy/admin.py`, `tenancy/changes.py`,
`providers/accounts.py`):

* A church's **first** processor account is used at once (a change of mode `first`, proposed
  and applied by the program in one transaction). Every officer and the church's contact
  address get the `account_connected` alert.
* A **new key for the account already in use** (the probe reports the same processor account
  id) is ordinary: used at once (mode `same_account`); everyone gets `account_key_replaced`.
* **Any other account** is proposed (`account_change_proposed` to every officer and the
  contact address). The old account keeps taking gifts. A **different, eligible** officer
  approves it (`account_change_approved`, everyone told); it then waits **72 hours**. With no
  eligible officer in the church it waits **7 days** from the proposal instead (the screen
  says so). Any active officer can cancel until it takes effect (`change_cancelled`, everyone
  told). Eligible: an active officer whose officer role took effect at least 7 days ago, who
  is not the proposer, and whom the proposer did not invite or give a role in the last 30
  days. A proposal not approved lapses after 7 days; one approved or waiting lapses 30 days
  after its time.
* The hourly job `apply_changes` applies a change whose time has come: it probes the key
  again first and drops the change (`change.cancelled` with a reason code) if the account is
  no longer pending, the key is no longer safe, or the key now reaches another account. On
  apply: the old account is disabled and the new one made active; repeating gifts are paused
  and each giver gets the `schedule_paused` email; saved payment methods of the old account
  are blocked; processor customer references are forgotten; everyone gets `account_changed`.
* **Database enforcement:** `provider_accounts_activation_guard` refuses, for any login but
  the owner, a row becoming `active` or a change of `activated_at` unless made inside
  `church_change_apply` (which runs as the owner); an active account's processor id never
  changes. `church_change_propose`, `_decide`, `_drop`, `_apply` check every rule above
  themselves (mode, eligibility, times, one open change per kind, probed-safe key, same
  account for `same_account`). This closes R3 F12 and R2 F3: `giving_app` can no longer make
  an account active by writing JSON.

## Item 2: officers, the second person, the contact address, the policy (R3 F2; R2 F2)

* The church's first officer ever takes effect at once. After that only an active officer
  makes an officer, effective **24 hours** later; every officer and the contact address are
  told (`officer_granted`); any officer can cancel meanwhile, and so can the contact address's
  cancel route for an operator-added officer (item 3). Enforced in `role_grant`.
* A **steward** is made only by an active officer of at least 7 days, who did not invite or
  give a role to the grantee in the last 30 days, and who was not invited or given a role by
  the grantee in the last 30 days (both directions); 24 hours as before.
* The **second person** on any change (policy, account, contact address) must be eligible
  (item 1's rule). With no eligible officer, a sensitive change waits **7 days** after the
  alert, cancellable, and the screen says so (`PROPOSED_WAITS`).
* The **contact address** is sensitive: changing it is a change of kind `contact_email`
  (second eligible officer, or 7 days); the current address is told at proposal and at the
  change. `tenant_settings_contact_guard` refuses any other change of a set address. It cannot
  be emptied.
* The **privacy policy** is written only through `policy_set` (changes that show less, or
  that need no second officer) and `policy_decide` / `policy_apply` (a second eligible
  officer's approval, or the 7-day wait); `update (policy)` is revoked from `giving_app`, and
  a CHECK keeps the officers' floor. Closes R2 F2.

## Item 3: the operator and officers (R3 F3; R2 F1)

* `invite-officer` is refused for a church with an active officer (in `ops/commands.py` and in
  `role_grant`: "officers invite officers").
* For a church with none, the operator's officer takes effect after **72 hours**; the contact
  address and every officer get `officer_added_by_operator` with a link
  (`/c/{slug}/church/invite/{person}/{proof}`, an HMAC of the church and person under the
  service MAC key) that shows a page and, on POST, cancels the grant.
* Every operator command that touches a church writes `operator.access` first, including
  `verify-audit`, `checks`, `reset-authenticator` and the new `unmatched`.
* `docs/security-model.md` now lists what the operator of a shared service can do.

## Item 4: unmatched payments (R3 F4)

* When the processor shows an unmatched payment refunded in full (a later payout line), it is
  resolved automatically as `refund_seen` (`unmatched.refund_seen` in the record; the
  `money_held` item set aside for it is resolved), so it no longer blocks the month.
* Otherwise the steward explains it on the new screen `/c/{slug}/church/unmatched` (linked
  from the home page); the command `unmatched <slug>` lists them for the operator (no
  amounts). `refund_seen` is never offered as a person's choice. End to end in
  `tests/hardening_r3/test_r3_unmatched_dead_end.py`.

## Item 5: invented givers against the small-group rule (R3 F5): **not done**

No change. Deposits and totals still count addresses. `threat-model.md` T23 says so.

## Item 6: gifts in someone else's name (R3 F6): **not done**

No change. `threat-model.md` T24 says so.

## Item 7: the audit chain (R3 F7; R2 F6)

* `append_audit` refuses an entry dated more than `audit_future_allowance()` (5 minutes) after
  the database's clock. The backdating check ignores entries that were themselves dated
  beyond the allowance, so one bad entry cannot lock a church's log (R2 F6).
* Each entry written through `AuditWriter` gets a row in `audit_macs`: HMAC-SHA256 of the
  church, the entry's number and its hash under the church's `audit` data key
  (`tenant_keys` kind `audit`, made on first use under the key lock, wrapped by the vault).
  A right MAC on entry n vouches for 1 to n through the chain. Entries written inside
  database functions are covered by the next MAC.
* `verify-audit` and the daily self-check (`verify_audit_chain`) check the MACs as well:
  `Problem.MAC` (a MAC that does not check, or under a key the church never had) and
  `Problem.MAC_BEYOND_END` (a MAC for an entry the chain no longer has: entries cut off the
  end). `verify-audit` prints "keyed MACs right through entry n".
* The record's page shows the newest entry (number and short code) and the entry the last
  weekly digest named, read back from `audit.head_sent`, to compare with that email.
* Residual (stated in T25 and the security model): the newest entries until the next MAC;
  the MAC table emptied together with a rebuilt chain (the emailed head still shows it);
  someone with both the database and the master key.

## Item 8: one error does not stop the run (R2 F5)

The scheduler's per-item loop and the resolver's per-attempt loop catch any `Exception` for
that one item, record it, and go on; the run reports the failure (`resolve_unknown` raises
`StepFailed` when its report has errors). A charge already sent is never retried by this:
the item keeps its attempt row and is resolved by asking the processor, so no double charge.

## Item 9: lows

* R3 F9: a new sign-in link retires the person's older unused links.
* R3 F10: a refused fund close (it still has repeating gifts) is written to the record
  (`manage_funds`, change `close_refused`), in both the page's check and the ledger's.
* R3 F13: only wrong authenticator codes count toward `TOTP_PER_USER`, checked and counted
  under a per-user lock (`LockName.TOTP_CHECK`). The sign-in code also counts as a fresh code
  for `SIGN_IN_CODE_STEP_UP` (1 minute), so a step-up asked for straight after signing in no
  longer needs a second code that cannot be given (the same step is refused). Review auth M6
  holds after that minute. Not changed: whoever holds an officer's mailbox can still lock their
  codes by guessing.
* R2 F11: a webhook post with `Stripe-Signature` twice is refused as unsigned (400, counted
  against the limits) before it is read.
* R2 F8 redundant layers, **in part**: both layers are kept everywhere.
  `tests/hardening_r2/test_r2_redundant_layers.py` tests the database CHECK alone for the
  self-steward rule and for the fee-rate limits (writing past the code as the owner); the code
  layer of each already had a test. **Not done:** the other two pairs (the transaction-local
  church setting with the pool's `RESET ALL`; `principal_for`'s church check with row
  security) have no test that removes one layer and keeps the other.

## Item 10: threat model

Rows T19 to T28 added to `docs/threat-model.md` with their defences and tests; T23 and T24 are
marked open. Decisions recorded there: the held-money block is permanent (a deliberate
re-charge is a new gift by the giver); a change to a gift is confirmed in the signed-in
session plus a notice email, with no extra confirmation link; the web offers changes of day
only.

## Migration 0009 (`migrations/0009_fix_a.sql`)

0. `audit_codes_json` (codes-only data for entries written by database functions).
1. `audit_future_allowance()`; `append_audit` replaced (future refusal; backdating compared
   only with entries not themselves dated in the future).
2. `tenant_keys.kind` adds `audit`; table `audit_macs` (append-only triggers, RLS ENABLE and
   FORCE, `select, insert` to `giving_app`; no foreign key, so the log's own truncate trigger
   answers first).
3. `made_by_within`, `officer_eligible`, `has_eligible_officer`, `church_had_officer`.
4. `role_grant` replaced (officer and steward rules above).
5. Policy: CHECK `tenant_settings_policy_keeps_officer_floor`; `revoke update (policy)`;
   `policy_default_sensitive`, `policy_sensitive_held`, `policy_needs_second`, `policy_set`;
   `policy_proposals` gains `mode`, `effective_at`, `applied_at`, status `applied` and their
   checks; `policy_propose` recreated with `p_mode`; `policy_decide` replaced (eligibility,
   applies the policy); `policy_apply` (the wait).
6. `provider_accounts.activated_at` (backfilled); table `church_changes` (RLS ENABLE and
   FORCE; one open change per kind); triggers `provider_accounts_activation_guard` and
   `tenant_settings_contact_guard`; `account_probed_safe`, `church_current_account_ref`,
   `church_changes_lapse`, `church_change_propose`, `_decide`, `_drop`, `_apply`. Every
   privileged write is a SECURITY DEFINER function owned by `giving_owner` with
   `search_path = pg_catalog, public, pg_temp`.
7. `unmatched_payments.resolution_code` adds `refund_seen`; the CHECK that a person resolved it
   (`unmatched_payments_resolved_by_a_person`) replaces `unmatched_payments_check2`.
8. `outbox_emails.kind` adds `schedule_paused`.

## Removal proofs (R7)

Run from copies under `/tmp/hfa-scratch/` (script `run.sh`, list `mutations.txt`, results
`results.txt`; nothing in the repository). Each line: the protection removed, and whether the
named tests failed.

| Protection removed (the copy's change) | Tests run | Result |
|---|---|---|
| activation guard: `if false` for becoming active | `tests/web/test_account_change.py` | caught (1 failed) after the test was made to step the old account down first; the first run was NOT CAUGHT (the one-active-account rule refused on its own) |
| an officer starts 24 hours later (`role_grant`) | `test_r3_officer_grants.py`, `test_authz_roles.py` | caught |
| second person eligible on an account change (`church_change_decide`) | `test_account_change.py` | caught after a direct SQL call was added; first run NOT CAUGHT (the page checks too) |
| account change applied only when its time has come (`church_change_apply`) | `test_account_change.py` | caught after the direct call matched the function's message; before, NOT CAUGHT (the table's CHECK refuses an early apply too) |
| steward eligibility both ways (`role_grant`) | `test_authz_roles.py`, `test_r3_officer_grants.py` | caught |
| contact address guard trigger | `test_account_change.py`, `test_church_settings.py`, `test_tenancy_service.py` | caught after a direct SQL update was added; first run NOT CAUGHT (the code refuses first) |
| operator refused for a church with an officer, in the database | `test_r3_officer_grants.py`, `test_r2_operator_invite.py`, `test_authz_roles.py` | caught |
| the same, in `ops/commands.py` | `test_r2_operator_invite.py`, `tests/ops` | caught |
| no audit entry dated in the future (`append_audit`) | `test_r2_forward_dated_audit.py` | caught |
| a MAC that does not check | `test_r3_audit_mac.py` | caught |
| a MAC naming an entry past the end | `test_r3_audit_mac.py` | caught |
| the writer writes MACs | `test_r3_audit_mac.py` | caught |
| a new link retires older ones | `tests/auth/test_auth_links.py` | caught |
| right codes not counted (`allows` back to `hit`) | `tests/auth/test_auth_totp.py` | caught |
| the sign-in code counts for one minute | `test_auth_totp.py`, `test_church_settings.py` | caught |
| duplicate signature header refused | `tests/web/test_hooks_and_site.py` | caught |
| a refused fund close is written down | `test_church_settings.py` | caught |
| `refund_seen` settles a payout line | `test_r3_unmatched_dead_end.py` | caught |
| scheduler isolates any error of one item | `test_r2_one_bug_blocks_the_day.py`, `test_scheduler_after_review.py` | caught |
| resolver isolates any error of one attempt | `test_r2_one_bug_blocks_the_day.py`, `tests/integration/scheduler` | caught |
| CHECK `user_roles_no_self_granted_steward` | `test_r2_redundant_layers.py` | caught |
| CHECK `tenant_settings_fee_rates_within_limits` (bank cap) | `test_r2_redundant_layers.py` | caught |

## Check

`bash scripts/check.sh` on a freshly made PostgreSQL 16 cluster (port 5621): ruff, format,
mypy strict, bandit, pip-audit clean; **5565 passed**, coverage 100% line and branch overall
and for `core/` and `db/`; "All checks passed." (run on commit `3718d88`; this note is the only
change after it).

## CHANGELOG entry (for the lead to place)

```
### Security (hardening fix A, DRAFT)
- Changing the processor account that receives a church's gifts now needs a second officer
  and a 72-hour wait (or 7 days when no other officer can approve), with every officer and
  the church's contact address told at each step; repeating gifts are paused and their givers
  told when it takes effect. The database refuses any other way.
- New officers start after 24 hours and everyone is told; the second person on a change must
  have been an officer for a week and not been brought in by the proposer in the last 30
  days. The contact address and the privacy policy follow the same rules.
- The operator can add an officer only to a church that has none, after 72 hours, with a
  cancel link sent to the contact address; every operator command is written to the
  church's record.
- A double payment refunded at the processor settles by itself; stewards explain the rest
  on a new "Payments to explain" screen.
- Audit entries carry a keyed MAC under a per-church key; verify-audit checks it; entries
  dated in the future are refused.
- One failing item no longer stops a scheduler or resolver run.
- A new sign-in link retires older ones; only wrong authenticator codes count toward the
  limit; a webhook with two signature headers is refused.
```

## For the lead

* Items 5 and 6, and two of the four redundant-layer pairs of item 9, are not done (above).
* `tests/web/test_church_people.py`: a steward export test can collide when a person number
  equals the church number (`user_email(n)`); order-dependent, seen once, left as it was.
* `FakeVault` in `tests/integration/audit/fakes.py` says P10 never wraps keys; the module
  writer `giving.audit.audit` now does (the audit key), so two audit test modules use a real
  `LocalKeyVault`. Writers built with `AuditWriter(seal=...)` and no `mac` write no MACs:
  production wiring (`ops/compose.py`, `auth/service.py`'s default, the module `audit`) passes
  `mac=seal_entry`.
* The sign-in code counting as a fresh code for one minute is a small change to review auth
  M6; the alternative (accept the same code for the step-up) was not chosen because it reuses
  a code.
