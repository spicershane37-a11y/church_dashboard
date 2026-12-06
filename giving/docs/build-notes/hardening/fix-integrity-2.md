# Hardening: the integrity leftovers, and CONFIRM-3 (DRAFT)

Builder, 2026-12-06, from `f0f31b9` on `claude/inspiring-gates-79ar6p` (main checkout, nothing
pushed, no pull request, no real processor account touched, no email sent; every processor call
is `FakeProvider`, every email goes to the outbox or a mail file). Work list: the "not done"
list of `fix-integrity.md` (items 1 to 7 of the brief), and, added by the lead while the work
ran, the findings Y1 to Y12 of the third confirming review (`CONFIRM-3.md`, copied into this
checkout with its tests). The lead's order: Y1, Y2/Y3/Y4 (a signed manifest and its version
anchor), Y6, item 1, Y8/item 2, Y7, Y5, then the rest.

The threat, as before: someone with the program's database login (`giving_app`), or the
database's owner or superuser, but **not** the master keys.

Commits and the final check: section 13.

## 1. Item 1: migration 0014 and the upgrade tier

**What was wrong** (found in 0012 last round, and two more found now by building real
upgrades). Row security binds the owner too (FORCE). Three statements of frozen migrations
ran with no church set, so on a database that already held churches they did less than
they meant:

| Migration | Meant | Did on an upgrade | Effect |
|---|---|---|---|
| 0009 | set `provider_accounts.activated_at` for accounts active or disabled before it | nothing (saw no account) | the church "never had an account": a new account could be made active at once (mode `first`); 0012 then did not list it |
| 0012 | list the accounts in use (`accounts_before_0012`) | nothing | an account in use before 0012 was refused: no gift could be taken |
| 0012 | record where each church's record starts to need MACs (`audit_rules_from`) | recorded **1** for every church (it saw the churches, not their entries) | every older entry without a MAC failed the record: every change held |

(The last round's note said 0012's second insert "inserts nothing"; it inserts the wrong
value. 0013's own per-church inserts set the church and were right; 0004's update of
`tenants` was right too, because the owner has a policy of its own on `tenants`.)

**0002 cannot run on a database with data at all**: its updates see no row, then `set not
null` finds the nulls (and the record is append-only anyway); the migration stops, rolled
back, nothing changed. An install made at 0001 alone cannot be upgraded. None exists: 0002
came before any install could be made. Tested (`test_an_install_made_at_0001_alone_is_refused_and_left_as_it_was`).

**Migration 0014** (`migrations/0014_upgrade_repairs.sql`) does, church by church with the
church set, what those statements meant, as of the moment each ran (`schema_migrations.applied_at`,
the program's clock), so a row a later program wrote is never taken for an older one: the
first activation time of an account active or disabled before 0009 (no later than 0009 ran);
the accounts activated before 0012 with no activation recorded by 0012 or later; the first
entry after 0012 for every church whose row says 1. It sets the deferred "an active church
keeps an active account" check to run at each statement (at commit it would run with no
church set and see no account). It changes nothing for a church made after them, nor on a
fresh install.

**`upgrade-integrity`** now also ends sessions and sign-in links that carry no MAC (they were
said to end, but stayed live and the daily check alerted on every one of them; found by the
tier), gives the lists of 0012 and 0013 their MACs (item 2), the policy and its proposals
theirs, and writes the church's first manifest (section 5). It runs once per church (Y6,
section 6).

**The upgrade tier** (`tests/upgrades/`, 11 tests): `migrate_to` applies only the first N
migration files; `seed_church` writes, through `giving_app` and the database functions of
that level, what that level's program wrote for one church in use: the church and its first
keys (wrapped by the vault), an officer with an authenticator and a session, the processor
account made active the way that level did it (a direct update before 0009, a `first` change
from 0009, and from 0012 the activation row with 0012's MAC), a fund, a giver and a
succeeded gift, entries in the record, every sealed value in format 1. Then the later
migrations, sometimes first only as far as an older release went, then the rest, then
`upgrade-integrity`. Ten paths: written at 2, 8, 11, 12; an older release took them to 12 or
13 first, or not. Each must end in **the same state** (the rows the migrations derive: the
accounts listed, the first-activation time, both starting points of the record, the sealed
values listed; a church made at 12 is like a fresh install's) and the program must work:
`upgrade-integrity` refuses nothing, `verify-audit` ok, the daily check finds nothing, the
account in use stays in use (`activation_confirmed`), the old session ends, the giver's
identity was sealed again bound to its row and opens, the officer signs in on the web with
the authenticator of before, a gift is taken on the old account through the web, and the
church counts as having had an account (a `first` change is refused). Not covered: data
written by the 0013 program itself (its rows carry MACs the tier would have to make the 0013
way; a 0013 database is the HEAD program's own minus 0014 to 0016, which the rest of the
suite covers).

No real install exists yet: all of this is about future upgrades.

## 2. Item 2 (and Y8): the privacy policy and its proposals; every table, classified

**The policy.** `tenant_settings.policy` decides who may see givers' names, export giver ids,
grant roles, and how small a group a total may show. `giving_app` could call `policy_propose`
and `policy_decide` itself, naming any two officers, and the policy changed in that
statement (Y8, seen by the reviewer); the owner could write it. Migration 0015 adds
`policy_set_by` and `policy_mac`; the program writes the MAC in the same transaction as each
place it sets the policy (`integrity/policy.py`): `created` (`create-church`), `officer:<user>:<session>`
(one officer's narrowing, signed in and stepped up), `approved:<seq>:<user>:<session>` (an
eligible second officer), `applied:<seq>` (the job after the 7 days), `upgrade`. Every use
goes through `Tenancy.get_policy` / `get_settings` (also `require_giving_enabled`), which use
the stored policy only when its MAC checks **and** it is the policy the church's manifest
signed (an older complete policy row put back fails the second). Otherwise the church runs
on `LOCKED_POLICY` (no church role holds an action that shows who gave, exports giver ids or
grants roles beyond what an officer always keeps; groups under 100 givers hidden; five
sign-offs), the row is recorded and everyone alerted (`Tenancy.on_hostile`, wired by
`ops.compose` and `real_stack`). Leaving it needs two officers to agree a policy again.
`Tenancy` built without a vault does not check (only older unit tests build it so; the
program's wiring is tested: `test_the_program_is_always_built_to_check_the_policy`).

**The proposals** (`policy_proposals`): a MAC per step through `policy_proposal_seal`, once
each: proposed (by whom, in which session, when, until when, the whole new policy, the hash
of the policy it changes, the mode, the database's own effective time read back), decided
(approved or withdrawn, by whom, in which session, when), applied (when). An approval is
refused unless the proposal's MAC checks; the job never applies a proposal whose MAC does not
check (recorded, alerted); a withdrawal is allowed whatever the MAC (it clears it), but not
while the church's manifest differs. A proposal made or decided round the program also
breaks the manifest (section 5).

**What migrations listed** (0015): `accounts_before_0012`, `sealed_before_0013`,
`audit_rules_from`, `audit_all_macs_from` each get a `row_mac` written once by
`upgrade-integrity` (as the rows stand then). A listing without one is not used: a listed
account is not confirmed (`activation_confirmed`), a listed format-1 value does not open
(`vault.sealing.check_place`), a starting point counts as 1, the strictest (`audit.macs`).
The reviewer's Y1 used `accounts_before_0012` exactly this way.

**Every table, classified** (59 tables after 0016). "MAC" = a row MAC checked where used and
by the daily check; "manifest" = also part of the church's signed manifest (section 5).

| Table | Protected? | How, or why not |
|---|---|---|
| `sessions`, `login_tokens`, `stop_tokens` | MAC | bound to token hash, subject, times (stop: change, recipient). Not in the manifest: a replay needs the cookie or link itself (stated in section 11) |
| `users` | MAC, manifest (status) | the identity is sealed bound to its row; counters (wrong codes, lock-out) are not security facts (an attacker can lock out: denial) |
| `user_roles` | MAC, manifest | |
| `tenant_settings` | MAC on the contact address and on the policy; manifest (both) | `time_zone`, `features`, `limits`, `fee_rates`, `giving_enabled`, `recurring_paused`, `mail_paused`: not protected. Fees and limits are money rules a giver sees on the review page and the processor charges as asked; the switches only stop giving or mail (denial) |
| `church_changes` | MAC per step, manifest (state, lifetime, approval, stops, hold) | |
| `policy_proposals` | MAC per step, manifest (state, lifetime, decision) | |
| `outbox_emails`, `outbox_deliveries` | MAC | insert-only or set once; a replayed row is the row itself. A delivery cannot outlive its email (foreign key) |
| `account_activations` | MAC | append-only; which account is in use is the manifest's (Y1) |
| `provider_accounts` | manifest (which account is active, its processor id); sealed key and secret bound to the row | capabilities, cursors: not protected (re-probed before a change takes effect; reconciliation) |
| `audit_log`, `audit_macs`, `audit_anchors` | hash chain, MAC per entry, anchor MAC | a whole record put back with its anchor: only the weekly digest |
| `integrity_events` | MAC | an earlier row silences an alert only if the program wrote it (Y7) |
| `church_manifests` | MAC (version and content) | a whole state put back with its manifest: only the weekly digest |
| `integrity_recoveries` | MAC | a request the owner writes is no request |
| `accounts_before_0012`, `sealed_before_0013`, `audit_rules_from`, `audit_all_macs_from` | MAC (0015) | above |
| `tenant_keys` | wrapped by the master key, bound to the church | a row the vault cannot open: that church's MACs stop (denial; Y11) |
| `master_key_checks`, `installation` | checked with the master key itself (`vault.keycheck`) | |
| `tenants` | not protected | status gates giving (denial, or giving resumed to the church's own signed account); `activated_at` only adds churches the jobs visit |
| `service_switches` | not protected | off switches: denial, or giving resumed to signed accounts |
| `givers`, `payment_methods`, `authorizations`, `schedules`, `gifts`, `gift_attempts`, `gift_events`, `gift_claims`, `adjustments` | not protected by MACs | money and ledger rows: guarded by the processor's own records and reconciliation, the giver's receipts and statements (unchanged this round). A `giving_app` attacker can, for example, make the program charge a saved card on a schedule the giver did not set up, into the church's own signed account; the giver is emailed a receipt. Stated |
| `provider_events`, `payouts`, `payout_lines`, `payout_status_changes`, `payout_pulls`, `unmatched_payments`, `deposit_splits`, `month_signoffs` | not protected | reconciliation records, checked against the processor; sign-offs are a record of people, not a gate any money passes |
| `statements`, `totals_snapshots`, `totals_snapshot_cells`, `totals_payouts` | not protected | what is shown; statements are sealed bound to their row |
| `funds` | not protected | names of funds |
| `rate_check`, `rate_check_payments`, `rate_buckets`, `rate_buckets_global` | not protected | limits against outsiders; the database login can lift them (it can also simply act) |
| `sign_in_requests` | not protected | a queue: a link always goes to the sealed address of the user or giver row found |
| `job_state`, `scheduler_runs`, `stuck_items` | not protected | operations; at worst a job runs again or not (idempotent; denial) |
| `schema_migrations` | not protected | the owner's |

## 3. Item 3: officer grants waiting from proven delivery

**Not done.** An officer granted by an officer still takes effect 24 hours after the grant
by the database's clock (`role_grant`, 0013); its alert is queued in the same transaction to
every officer and the contact address, but nothing proves it was delivered before the role
counts. Designed, not built: a "matured" row with a MAC, written by the job once every
officer and the contact address (re-derived) have a proven delivery of the grant's alert at
least 24 hours old, and `verified_roles` counting an officer granted by an officer only then.
It touches every test that grants an officer (the people helper and many more) and did not
fit after the lead's additions. What limits the gap today: the grant is in the record, in
the manifest and in the officer list every later alert reaches; a withheld alert email does
not hide the new officer from the next change's alerts.

## 4. Item 4: every protected table attacked, both logins

`tests/hardening_integrity_2/test_attack_matrix.py` (248 cases, 212 run, 36 skipped where a
church has one row of the table, so "another row" is "another church"). One church with a
row in every protected table and a second church. For each table, as `giving_app` and as the
owner (who switches its own tables' triggers off, as it may):

* **every bound field changed** (59 fields, `FIELDS`);
* **a MAC copied** from another row of the table, from another church, from another table;
* **a complete row copied under a new key** (the six tables `giving_app` may insert into);
* **the anchor** changed or given another MAC (the record's verifier).

Each attempt is either refused by the database (no grant, a guard, a foreign key: the login
cannot do it) or found failing by the daily check, recorded in `integrity_events` and alerted
(`INTEGRITY_FAILED`), asserted per case. The daily check now also covers queued emails,
deliveries, activations and integrity events (it covered sessions, links, users, roles,
changes and the contact address). Where the program uses the row it refuses it there too:
the named tests of `fix-integrity.md` and of this round.

**Replay** of a complete older row: section 5 (the manifest) for users, roles, the contact
address, the policy, changes and proposals, and the account in use; sessions, links and stop
links: needs the token too (section 11); outbox rows, deliveries, activations and events are
insert-only or set once, so a replay is the row as it is.

**Deletion**, table by table:

| Deleted | Found? |
|---|---|
| a user, a role, the contact change, a change, a proposal | yes: the manifest (`test_c3_owner.py::test_y2_*`; `test_state_anchor.py::test_restore_check_names_a_copy_whose_signed_list_differs`) |
| an email that has a delivery | refused: foreign key (`test_an_email_with_a_delivery_cannot_be_deleted`) |
| a queued email, a delivery | the job re-derives who must be told and queues again; a change waits (delay only) |
| an activation | the account is refused, `account_not_confirmed` alerted by the daily self-check (denial) |
| the anchor | `ANCHOR_LOST` (`test_a_deleted_anchor_fails_the_record`) |
| an integrity event | recorded and alerted again by the next check (`test_a_deleted_integrity_event_is_recorded_and_alerted_again`) |
| a starting point | counts as 1, the strictest (`test_a_deleted_starting_point_exempts_nothing`); an older church's record then fails (found) |
| a listed account or sealed value | stricter: that account or value is refused (denial) |
| a session, a link, a stop link | the person signs in again or uses the screens (denial); inherent |
| the manifest | every decision refuses and alerts (`_missing`), and `upgrade-integrity` refuses (Y6) |
| an older, consistent whole state with its manifest | **inherent**: only the weekly digest (section 5) |

## 5. Item 5 and CONFIRM-3 Y1 to Y4: the signed manifest

**Why.** A row MAC cannot show a missing row or a complete older row put back. Y1 to Y4 were
exactly that: an account the church left made active again (its activation still checks), a
role row deleted, a newer contact change deleted and the older contact row put back, a
disabled officer's earlier row replayed, a change made to lapse and revived 100 days later.

**What** (`integrity/manifest.py`; migration 0016 `church_manifests`). One row per church: a
version that only moves forward (guard: one step at a time, never deleted; the owner can
switch the guard off, so the MAC and the digest are what count) and the content, under a row
MAC over both (`RowPurpose.MANIFEST`, row id `<church>/<version>`). The content, flattened
by part (`state_now`, ids and codes and the one contact address): every user's status; every
role (granted when, by whom, from when); the contact address and the change that set it; the
policy's fingerprint and where it came from; **the account gifts go to** (its id and
processor account id: Y1's "current receiving account"); every change (kind, state, mode,
lifetime, approver, when it took effect, who stopped it, whether held, subject, account and
processor id, payload); every proposal (state, lifetime, decision, taking effect). A lapsed
change or proposal counts as pending (lapsing is the database's clock; reviving one
achieves nothing without moving its lifetime, which is signed).

**Keeping it.** Each program write of a protected MAC names its part (`rows.mac` calls
`manifest.touch`), and so do the program's changes that write no MAC (a change cancelled,
stopped, dropped; roles taken away by an applied removal; an account's status). Just before
the transaction commits (`db.tx.before_commit`, run by `tenant_tx`), the program compares
the rows with the stored manifest: every difference must be a part it named in this
transaction; then it writes the next version. A difference it did not make fails the
transaction: the program never signs what someone else changed. Before it changes a change or
a proposal, or takes a role away, it verifies the whole manifest first, so a difference
someone made to the very row it then changes is found too.

**Checked** in full before deciding who must be told of a change (`recipients.snapshot`,
`required`), before the job lets anything take effect (`ChangeApplier.apply_due`), before a
stop link decides whether the contact address's stop may hold (Y5), and by the daily check,
`verify-audit` and `restore-check`; in part on every request (the user's status and roles:
`AuthService.principal_for`, Y3), on every use of the policy, and every time a processor
account that is not pending is opened (`DefaultProviderFactory._bind`: the active account must
be the signed one; Y1). Any difference: the decision is refused, changes and giving are held,
recorded and alerted. **Who the alert reaches** does not depend on the damaged rows: the
officers the rows name **and** those the last manifest whose MAC checks names
(`last_known`), and the contact address the rows name or, if it fails, the signed one.

**Y4.** A change made to lapse (its lifetime moved) or revived differs from the manifest;
nothing takes effect; the reviewer's test passes. A revived change after a recovery: every
open change is cancelled (section 6, Y9), so proposed again it is announced again and waits
its full time.

**What remains, inherent and stated.** The owner putting back the church's **whole**
protected state together with an older manifest (and, for the record, an older chain with
its anchor), all consistent. Nothing on the server can tell. The weekly digest, kept outside
the server, carries the manifest's version and fingerprint ("Signed list of officers, contact
address and changes: 12:3f..."), and `verify-audit SLUG --expect-manifest 12:3f...` says
"the signed list is older than the digest's" (`test_a_whole_state_put_back_with_its_manifest_is_shown_only_by_the_digest`).
The manifest does not cover sessions, links, money rows or settings other than the contact
address and policy (section 2).

## 6. CONFIRM-3's other findings

| # | Now | How, tested by |
|---|---|---|
| Y1 BLOCKER | fixed | the account opened must be the manifest's; the lists need MACs. `test_c3_owner.py::test_y1_*` (giving is refused: no gift is started) |
| Y2 HIGH | fixed | manifest; alerts reach whom the last signed manifest names. `::test_y2_*` |
| Y3 HIGH | fixed | manifest checked on every request. `::test_y3_*` |
| Y4 HIGH | fixed | manifest; job holds. `::test_y4_*`, `test_state_anchor.py::test_a_revived_change_is_held_and_alerted` |
| Y5 MEDIUM | fixed | `church_change_stop(token, at, may_hold)` (0016): the program passes `may_hold` only when the manifest (which signs `override_from`, every earlier stop and approval) matches; otherwise the contact address's stop cancels. `::test_y5_*` |
| Y6 HIGH | fixed | `upgrade-integrity` refuses once the church has a manifest (the signed marker it writes last) or its record holds the command's entry, and refuses a church made after 0013. `::test_y6_*`, `tests/ops/test_upgrade_integrity.py`. `upgrade.md` corrected. Inherent: an owner who rolls the whole church back to before the upgrade (record, anchor, manifest) and gets the operator to run it again: only the digest |
| Y7 MEDIUM | fixed | `integrity.events.hostile`: an earlier row silences only if its own MAC checks and it is for the same purpose; otherwise the alert goes (once per transaction). `test_c3_db_login.py` |
| Y8 MEDIUM | fixed | section 2 |
| Y9 LOW | done | `alerts.md` now lists `integrity_failed`, `change_paused`, `change_overriding_stops`, `officer_reset_proposed`, the two recovery alerts; `something-looks-wrong.md` step 6. `giving recover-integrity SLUG` (`ops/recover.py`, 0016 `integrity_recoveries`): with the master keys; first run records it and tells every officer and the contact address (as the rows and the last signed manifest name them); 72 hours later by both clocks, the second run cancels every open change, signs the rows as they stand, records it and tells everyone. `test_state_anchor.py::test_recovery_*`, `::test_a_recovery_request_written_by_the_owner_is_no_request`, `::test_the_command_says_what_it_did` |
| Y10 LOW | **not done** | an outsider can still use up an officer's per-address sign-in limit for the hour |
| Y11 LOW | stated | one key row the vault cannot open stops that church's MACs, so giving and sign-in links too, not only changes (`security-model.md`); the newest-version-that-opens fallback was not built |
| Y12 LOW | runbook | `change-the-account.md` step 2 says it cannot be practised in practice mode, and why |

The reviewer's `defect_owner.py` and `defect_db_login.py` are now collected as
`tests/hardening_confirm3/test_c3_owner.py` and `test_c3_db_login.py` (10 tests, passing). Where
the fix refuses earlier than the reviewer's steps went, the test says so and checks the
refusal was alerted (giving refused, so no gift is started; the change refused, and the
deleted officer told; `upgrade-integrity` refuses). The CONFIRM-2 reruns stay uncollected, as
the reviewer left them.

## 7. Item 6: X8, X9, N5, stop links

* **X8 done.** `giving retire-master-key VERSION [--force]` (`ops/retire.py`): refuses the
  newest version and one the vault does not hold; refuses while any church's data keys are
  still wrapped under it (`rewrap-keys` first); when it is the lowest version, lists for each
  church the live sessions, sign-in links and stop links that will end and its open changes,
  and refuses while any change is open unless `--force`, which records `operator.access` and
  tells each such church's officers and contact address (`STOP_LINKS_ENDED`: earlier links no
  longer work; stop on the screens). It changes nothing itself. `test_leftovers.py::test_retiring_*`,
  `::test_a_master_key_still_wrapping_data_keys_is_not_retired`.
* **X9 not done, and partly inherent.** PostgreSQL lets every login change its own session
  settings (`statement_timeout`, `lock_timeout`, `default_transaction_read_only`); there is
  no role-level way to forbid it. What holds: `giving_backup` has no write grant, no advisory
  locks, a connection limit; `migrate` gives up after 60 seconds on a held table. A check in
  `backup` that its own connection is read only would not stop another session of the same
  login; it was not written.
* **N5 done.** `test_leftovers.py::test_the_statements_job_in_january_says_which_gifts_wait`:
  the real job (`ops.jobs.issue_statements`) with the clock in January; the statement email
  says "Waiting for you: 1 gift given using your email address".
* **Stop links done.** `test_leftovers.py::test_wrong_used_and_expired_stop_tokens_do_the_same_work`:
  for a wrong, a used and an expired token, the program's database statements (by text) and
  MAC operations are counted: equal (one token MAC, two row-MAC checks: the stop row's or a
  stand-in's, and the manifest's). Inside the database function the paths differ (it returns
  at different checks); not measured in time.

## 8. Migrations 0014 to 0016

* **0014** `upgrade_repairs` (section 1).
* **0015** `policy_integrity`: `tenant_settings.policy_set_by`, `policy_mac`;
  `policy_proposals` session and MAC columns and `policy_proposal_seal`; `row_mac` on the four
  lists, each set once; the integrity events' reference may hold digits.
* **0016** `church_manifest`: `church_manifests` (guarded), `church_change_stop(token, at,
  may_hold)`, `integrity_recoveries`.

New tables keep row security ENABLE and FORCE with the one tenant policy; grants follow the
rule "the program's login may do what the program does" (`tenancy/test_grants.py`,
`tenancy/test_separation.py` list them).

## 9. Removal proofs (R7)

Each protection removed in a copy under `/tmp/left-scratch/mut/<n>` (never in the
repository), its tests run there (`/tmp/left-scratch/mutate.py`, `-x`: the first failing
test is named). All 29 caught on the final code. On the first pass 13 to 17 were not: the
reviewer's tests pass by "the gift is refused **or** the daily check fails", so a second layer
hid each removal; one test per protection on its own was added for each
(`test_state_anchor.py`, the last six tests), and they were run again.

| n | Protection removed | Caught by (under `tests/`) |
|---|---|---|
| 1 | 0014: first activation time of an account active before 0009 | `upgrades/test_upgrade_tier.py` (every path from 2 and 8) |
| 2 | 0014: accounts in use before 0012 listed | `upgrades/test_upgrade_tier.py` |
| 3 | 0014: the record needs MACs from after 0012 | `upgrades/test_upgrade_tier.py` |
| 4 | 0014: the deferred account check runs while the church is set | `upgrades/test_upgrade_tier.py` (the migration fails) |
| 5 | `upgrade-integrity` ends sessions and links without a MAC | `upgrades/test_upgrade_tier.py` (the daily check finds them) |
| 6 | the policy used only when its MAC checks | `hardening_integrity_2/test_policy_rows.py::test_a_policy_set_by_calling_the_database_functions_is_never_used` |
| 7 | an approval needs the proposal's MAC | `...test_policy_rows.py::test_a_proposal_changed_by_the_owner_is_never_approved[policy]` |
| 8 | the job applies only a proposal whose MAC checks | `...test_policy_rows.py::test_a_waiting_proposal_changed_by_the_owner_is_never_applied` |
| 9 | a listed account needs its listing's MAC | `...test_listed_rows.py::test_an_account_the_owner_lists_as_in_use_before_0012_takes_no_gift[none]` |
| 10 | a listed sealed value needs its listing's MAC | `...test_listed_rows.py::test_a_value_the_owner_lists_as_sealed_before_0013_does_not_open[none]` |
| 11 | a starting point needs its MAC | `...test_listed_rows.py::test_a_starting_point_the_owner_writes_exempts_no_entry` |
| 12 | the daily check covers queued emails, deliveries, activations, events | `...test_attack_matrix.py` (outbox cases) |
| 13 | an earlier integrity event silences only if the program wrote it (Y7) | `...test_state_anchor.py::test_an_event_row_written_first_by_the_database_login_silences_nothing` |
| 14 | the account opened is the one the manifest signed (Y1) | `...test_state_anchor.py::test_a_gift_is_never_started_on_an_account_the_church_left` |
| 15 | a user's status and roles are what the manifest signed (Y3) | `...test_state_anchor.py::test_an_officer_disabled_by_a_change_and_replayed_is_refused_at_once` |
| 16 | who must be told is worked out only from signed rows | `...test_state_anchor.py::test_a_change_proposed_while_a_role_row_is_missing_is_refused_plainly` (without it the commit still refuses, but as an error, not a plain refusal) |
| 17 | the job verifies the manifest before anything else | `...test_state_anchor.py::test_the_change_job_reports_a_differing_manifest_before_anything_else` |
| 18 | a program change never signs what someone else changed | `...test_state_anchor.py::test_a_program_change_never_signs_what_someone_else_changed` |
| 19 | the policy is the one the manifest signed | `...test_state_anchor.py::test_an_older_policy_put_back_whole_is_not_used` |
| 20 | officers the last signed manifest names are told | `...test_state_anchor.py::test_recovery_tells_everyone_waits_72_hours_cancels_open_changes_and_signs` |
| 21 | the contact stop holds only on signed inputs (Y5) | `hardening_confirm3/test_c3_owner.py::test_y5_the_contact_addresss_stop_is_not_disarmed_by_a_bare_column` |
| 22 | `upgrade-integrity` runs once (Y6) | `hardening_confirm3/test_c3_owner.py::test_y6_upgrade_integrity_run_again_blesses_nothing_written_since` |
| 23 | recovery waits 72 hours | `...test_state_anchor.py::test_recovery_*` |
| 24 | a recovery request needs its MAC | `...test_state_anchor.py::test_recovery_*` (the owner's request then counts) |
| 25 | retiring the lowest key refuses while changes are open (X8) | `...test_leftovers.py::test_retiring_the_lowest_master_key_says_what_ends_and_refuses_while_changes_are_open` |
| 26 | `verify-audit` compares the manifest with the digest's | `...test_state_anchor.py::test_a_whole_state_put_back_with_its_manifest_is_shown_only_by_the_digest` |
| 27 | `restore-check` verifies the manifest | `...test_state_anchor.py::test_restore_check_names_a_copy_whose_signed_list_differs` |
| 28 | the approved policy gets its own MAC | `...test_policy_rows.py::test_a_proposal_the_program_made_is_approved_and_its_policy_used` |
| 29 | the signed contact address is told when the contact row fails | `...test_state_anchor.py::test_a_damaged_contact_row_still_lets_the_signed_contact_address_be_told` |

Not proven by a removal: the alert paths' recursion guard in `integrity.events` (a second
alert of the same row in one transaction; its loss only repeats an email), and the
manifest's lapse normalisation (without it every naturally lapsed change would be reported:
a false alarm, which the suite would show).

## 10. Tests changed to follow the program

Each says why in a comment. A role removed by calling the database function directly is now a
change the manifest did not sign, so `auth/test_auth_sessions.py` removes it through the
program; churches made by the test helpers get their policy MAC and manifest as
`create-church` does (`real_stack.ready_church`, `auth/conftest.py`,
`integration/notify/conftest.py`); `upgrade-integrity` runs once, so its tests set a church
back to before 0013 including the manifest and expect the refusal when run again; the one
listing test of the last round writes the listing's MAC as `upgrade-integrity` does;
`test_migrate.py` takes the next migration number from the files; `build_real_stack` takes a
vault (the upgrade tier).

The rest, where a test set a row up by hand in place of a step of the program or of two
officers, now also writes what the program would have written with the church's key (never
weakening what is asserted):

* `fixtures/factories.py`: `signed_state` and `resigned_state` (the first manifest, and the
  rows as they stand signed, as `recover-integrity` does); `agreed_policy` takes the vault and
  writes the policy's MAC and the manifest; `every_user_left` (the last officer left) writes
  each status's MAC and the manifest; `populate_church` puts a row in the two new tables.
  Used by `integration/providers/test_providers_accounts.py`,
  `integration/authz/test_authz_roles.py`, `integration/notify/conftest.py` (its `Env`),
  `web/test_church_people.py`, `web/test_screens_export.py`, `web/test_screens_policy.py`,
  `separation/test_blindness_walk.py`, `web/test_fix_a_edges.py`,
  `hardening_confirm/test_fixed_operator.py`, `hardening_r2/test_r2_operator_invite.py`,
  `integration/test_tenancy_real_stack.py` (what `create-church` adds), `ops/test_cli.py` (a
  church that never had a contact address).
* `integration/test_tenancy_admin.py`: a policy change needs a signed-in session, so its
  principals carry one; the three tests that write a policy use a real vault and a signed
  church (the others keep the stand-in vault that proves no key is used).
* `hardening_confirm/test_fixed_edges.py`: listings it adds by hand get their MAC as
  `upgrade-integrity` writes it.
* `tenancy/test_grants.py`, `tenancy/test_separation.py`: the new tables, columns and
  function are listed; `unit/notify/test_notify_params.py`: the digest's `manifest` parameter
  (and a bad one refused); `security/vault/test_vault_givers_errors_hold_no_secrets.py`:
  `check_place` takes the vault.
* `hardening_integrity/test_attacks_on_protected_rows.py`: the manifest now catches seven of
  these attacks first, so each of the seven runs twice: as it stands (the manifest's finding,
  the same outcome or a stricter one: an approval the owner wrote is held, not cancelled; the
  contact address told is the newest one the manifest names) and with the manifest signed
  again over the attack (`alone`), where the row's own check must catch it by itself, as
  before.
* `web/test_fix_a_edges.py::test_with_no_contact_address_the_officers_are_told_and_it_is_recorded`:
  now a church whose signed state has no contact address; the owner taking it away is the
  case of `test_a_damaged_contact_row_still_lets_the_signed_contact_address_be_told`.

Program fixes found this way: an officer leaving (`ChurchAdmin.leave`) now records their own
status and roles in the manifest (it was refused as an unexplained difference); `giving
status` reads each church's switches without opening its keys (`Tenancy.get_switch_settings`,
the policy in it always the locked one).

## 11. What remains possible, by access level

* **`giving_app`, no keys**: read every row (sealed values stay sealed); delay or stop changes;
  withhold mail; refuse service (a key row the vault cannot open, a damaged row: the church's
  changes held, its policy the narrowest, giving refused if the account check fails); put
  back a session or link row exactly as it was if it also holds the cookie or link it once
  had; money rows (section 2). It cannot make the program act on a row it wrote or changed,
  nor silence the alert.
* **Owner or superuser, no keys**: all of that; switch its own tables' triggers off; replace
  `db_now()` (delays only); put back the church's **whole** protected state with an older
  manifest and the record with its anchor, consistently: shown only by the weekly digest. It
  cannot make gifts go to an account the church did not choose, nor change who is told,
  unseen (CONFIRM-3's main goal (b) closed, as far as the tests here show).
* **With the master keys**: everything; inherent.

## 12. Not done (the brief's order)

Item 3 (section 3); X9 (section 7); Y10, Y11 (section 6); the weekly digest's manifest line
is checked by `verify-audit`, not shown on the church's own record page.

## 13. Commits, removal proofs, final check

Commits on `claude/inspiring-gates-79ar6p` after `f0f31b9` (not pushed):

* `cbea97d` item 1: migration 0014 and the upgrade tier.
* `f096ac3` CONFIRM-3's report and tests copied in.
* `df4eea2` migrations 0015 and 0016, the policy and proposal MACs, the listings' MACs, the
  signed manifest, `recover-integrity`, `retire-master-key`; the new tests; CONFIRM-3's defect
  tests as passing tests.
* `fb9f1f2` existing tests following the program (section 10).
* `5821d01` documents and changelog.
* `8a4ceec`, `e6d6ee6`, `0c3269c` tests for the remaining branches (the manifest's own edges,
  the upgrade of policy proposals, key retirement, verify-audit against a digest).
* this note's last commit.

Removal proofs: the 29 of section 9 were run again on the final code (commit `e6d6ee6`'s
program, `/tmp/left-scratch/mutate.py`, log `/tmp/left-scratch/mutate-final.log`): all 29
caught, each by the test named in the table.

One branch is marked as not covered, with its reason: in `integrity.events.hostile`, the
insert of an event row that another transaction recorded between the look-up and the
insert (only a race reaches it).

Final check: `bash scripts/check.sh` on commit `0c3269c` against a fresh cluster (port
5691, data under `/tmp/left-pg`, wiped and made again with `initdb` just before): **all
checks passed** (ruff, format, mypy --strict, bandit, pip-audit; 6501 passed, 36 skipped in
34 minutes; 100% line and branch coverage overall and for `core/` and `db/`). Log:
`/tmp/left-scratch/final-check3.log`. This note's own commit changes no code.
