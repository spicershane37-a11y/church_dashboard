# Hardening: the integrity round, after the second confirming review (DRAFT)

Builder, 2026-12-06, from `b416224` on `claude/inspiring-gates-79ar6p` (main checkout,
nothing pushed, no pull request, no real processor account touched, no email sent; every
processor call is `FakeProvider`, every email goes to the outbox or a mail file). Work list:
the design decision of the brief ("every fact that security depends on is authenticated at
its origin, bound to everything it means, and re-derived or verified before use") and the
findings X1 to X11 and N5 of `CONFIRM-2.md`.

The threat this round answers: someone with the program's database login (`giving_app`), or
the database's owner or superuser, but **not** the master keys.

Commits (oldest first): `2b4a554`, `85a80e0`, `6939a8f`, `ca2bf48`, `cb45a6b`, `d801753`,
`ed5b99a`, `773e196` (work in progress, item by item), `e48c953` (older tests follow the
program's MACs; alerts never depend on an unrelated damaged change; bandit clean), and the
commit that adds this note. The final check result is in section 12.

## 1. Item 1: one integrity helper, and sealed values bound to their row

**Row MAC** (`vault/integrity.py`, `row_mac` and `row_mac_checks`). For a church, a purpose,
a table, a row id and a list of fields:

```
key  = HMAC-SHA256(audit data key of the church, "giving-row-mac-key-v2|" + purpose)
mac  = HMAC-SHA256(key, "giving-row-mac-v2" + encode_fields(2, purpose, church, table, row, *fields))
kept = 0x02 || key version (4 bytes) || mac (32 bytes)        -- 37 bytes, row_mac_shape()
```

`contracts.vault.encode_fields` is the one canonical encoding: each field is a type tag, a
4-byte length and its bytes (`None`, bool, int, str, bytes, UUID, and a time in UTC
microseconds; a time without a zone and a float are refused), so no two lists of fields
encode alike (`integration/vault/test_vault_row_mac.py`). The key is per church (the
church's audit data key, from the vault) and per purpose (`RowPurpose`, 14 of them). A key
version the vault cannot open (a row written into `tenant_keys` by someone else) checks
nothing. Checks are constant time. The older ad hoc MACs (`church_mac` for deliveries,
activations and the anchor; the audit anchor) are replaced; `church_mac_checks` stays only to
read rows written before 0013 (`upgrade-integrity`). `token_mac` stays as the lookup key of a
token (a keyed hash of the token, so the database never holds a token); the row that holds it
now has a row MAC too.

**Sealed values** (format 2, `vault/crypto.py`): the associated data is
`"giving-seal-v2" + encode_fields(church, purpose, table, column, row, key version)`. Every
`seal` and `open_sealed` names its place (`contracts.vault.RowBinding`, `bind`, `place`), so a
value copied to another row, column, table or church does not open
(`unit/vault/test_vault_crypto.py`). A format-1 value (before 0013: church and purpose only)
opens only if migration 0013 listed it in `sealed_before_0013` with the SHA-256 of its exact
bytes, for that table, column and row (`vault.sealing.check_place`,
`hardening_integrity/test_record_and_clocks.py::test_a_value_sealed_before_0013_opens_only_where_it_was_found`).

**Migration path.** After `migrate`, the operator runs `giving upgrade-integrity <church>`
once with the master keys (`ops/upgrade.py`). It MACs, as they stand at that moment, the
users, roles, changes (no session: an older change is trusted as written), every outbox row,
unused stop links, the contact address (bound to the newest applied contact change); rows
with an older MAC (activations, deliveries, the anchor) only if that older MAC checks, else
it refuses them by name; it writes `operator.access`; and it re-seals every format-1 value in
format 2 (`reseal_all`). Sessions and sign-in links made before have no MAC and end (people
sign in again). Tests: `ops/test_upgrade_integrity.py` (an older church set back by the
superuser to the shape 0012 left it, every row then refused by the sweep; after the command
nothing fails, no format-1 value is left, the officer signs in and the contact address stops a
change; a second run does nothing; an activation whose older MAC does not check stays
refused; the command's words and exit code).

What the step trusts: the database as it stands when it runs. Whoever had the database before
then could have changed it unseen; this is stated in the command's output and the guide.

## 2. Item 2: the protected rows, and each MAC's binding

Every row below has a `row_mac` (or a step MAC) written by the program in the same
transaction as the row, set once (trigger `row_mac_set_once` or a security-definer function),
and checked every time the row is used. A failing row is refused, recorded once in
`integrity_events` (table and key only, never a value) and alerted (`INTEGRITY_FAILED`) to every
officer and the contact address, through the officers and contact address as they stand (a
path that does not depend on the failing row). The daily job `integrity` (`integrity.sweep`)
checks them all, and reports through its own mail path.

| Table (purpose) | Bound fields (besides church, purpose, table, row id) | Checked by |
|---|---|---|
| `sessions` (session) | token hash, subject kind, giver, user, created, expires, code confirmed, stepped up | `AuthService.principal_for` on every request |
| `login_tokens` (login_token) | token hash, purpose, giver, user, created, expires | `redeem_link` |
| `stop_tokens` (stop_token) | token MAC, change, recipient, created | `ChurchAdmin.stop_by_link` |
| `users` (user) | status | `principal_for`; who is told |
| `user_roles` (user_role, row `user/role`) | user, role, granted at, granted by, effective at | `verified_roles` (every request), who is told |
| `tenant_settings` (contact) | contact address, the change that set it (must be the newest applied contact change) | every alert to the contact address |
| `church_changes`, proposed | kind, mode, proposed by, **session**, proposed at, account, account ref, from account, contact address, subject user, removal, **who had to be told then** | the job, before every use |
| `church_changes`, approved | approved by, **session**, approved at | the job |
| `church_changes`, applied | kind, applied at | who is told (removals, contact) |
| `outbox_emails` (outbox) | kind, template version, de-duplication key, address, parameters | the sender, before sending; the job's proof of delivery |
| `outbox_deliveries` (delivery) | the email row's MAC, sent at | the job's proof of delivery |
| `account_activations` (activation) | account, account ref, change, activated at | `activation_confirmed`, before any money moves |
| `audit_anchors` (anchor) | seq, entry hash, MAC count | `verify_chain` |
| `integrity_events` (set_aside) | ref, purpose, seen at | (append-only record) |

A change is proposed or approved only through `ChurchAdmin` with a principal from a signed-in
session (`_session`): the proposal's and the approval's MACs bind the officer and that
session. A change written by calling the database functions directly has no MAC and is set
aside (`hardening_integrity/test_attacks_on_protected_rows.py::test_a_role_granted_by_calling_the_database_directly_is_no_role`,
`...::test_an_approval_written_by_the_owner_is_set_aside`). A change that the record shows as
closed (`change.cancelled`, `change.stopped`) is not reopened by its row
(`...::test_a_cancelled_change_put_back_by_the_owner_stays_closed`).

The recipients of a change are bound into the proposal (`recipients`, a canonical JSON list of
officer ids and the contact address), so who had to be told then cannot be changed later.

Not covered by a row MAC (stated): `policy_proposals` (privacy settings changes; still guarded
by the database's own rules and the record), gifts, schedules and other money rows (guarded by
the processor's own records and reconciliation, unchanged this round).

## 3. Item 3: the job re-derives who must be told

`tenancy/changes.py` (`ChangeApplier`), for each open change, in one transaction:

1. The whole record verifies (`verify_chain`), or nothing takes effect and the officers are
   told (`hardening_integrity/test_record_and_clocks.py::test_an_entry_written_round_the_program_holds_every_change`).
2. The proposal's MAC checks, and each step the row claims (approval, taking effect) checks;
   otherwise the row is set aside and alerted; a change closed in the record stays closed.
3. **Who must be told** (`integrity/recipients.required`) is the union of: the officers and
   contact address bound into the proposal; every officer now (role and user rows whose MACs
   check, in effect, not disabled; an officer whose authenticator was reset is still one);
   every officer removed, disabled or reset by a change that took effect in the last 30 days;
   and the contact address now (only if its MAC checks and names the newest applied contact
   change). When the address then and now differ, both are told (`contact`, `contactp`).
4. For each recipient and each alert code the change needs, a copy bound to that recipient
   and that change (the key ends `:<recipient>`, the row's MAC checks, the address it was sent
   to is the recipient's address now) and a delivery record whose MAC checks. A copy marked
   sent without a proven delivery counts for nothing, and the real alert is queued again
   (`.r<n>`). Anyone missing: the alerts are queued and the change waits.
5. The wait counts from the **latest** of those proven deliveries (`notify.outbox.announced_at`)
   and must be over by **both** clocks: `min(program clock, db_now())`
   (`...::test_a_database_clock_moved_ahead_does_not_end_a_wait`). The database's own
   `church_change_due_at` must agree too.
6. `church_change_apply` runs, then its MAC is written; a contact change seals the new
   contact; a reset or disable seals the user's status and ends their sessions and links.

Who an alert goes to never depends on a row someone could damage to silence it: outside the
job's own decision, a change whose steps do not check is left out of the officer and contact
lists rather than stopping them (`trusted_changes(strict=False)`), and the job and the sweep
still find and alert it (`...::test_a_damaged_change_never_silences_the_contact_address`).

## 4. Item 4: resetting another officer's authenticator (X3)

Another officer's reset is a change (`officer_reset`, migration 0013
`church_change_propose_reset`, screen `/church/people/{id}/reset`): it waits 24 hours after
every officer (the subject too), recent former officers and the contact address got the alert
(`OFFICER_RESET_PROPOSED`) with its stop link, and any of them can stop it. When it takes
effect, the user is set back to invited, their sessions and links end, and they are told. A
reset officer still counts as an officer for alerts, stop links and the 30-day rules (an
account change within 30 days of a reset waits 14 days). `AuthService.reset_authenticator`
refuses an officer as the subject when an officer asks ("an officer's authenticator is reset
by a change"); self-reset keeps the existing recovery path. Tests:
`hardening_integrity/test_reset_and_stop_links.py` (four tests),
`hardening_confirm2/test_fixed_reset_and_stop.py::test_resetting_the_other_officer_does_not_leave_them_out`.

## 5. Item 5: stop links before any shared limit (X4)

`web/routes/stop.py`: the posted token is looked up and checked first (a keyed hash, then the
row MAC, constant time; a stand-in row is checked when there is none, so wrong, used and late
tokens do the same work and get the same page). Only a post that stops nothing is counted,
per address (`STOP_LINK_PER_ADDRESS`) and across every church (`STOP_LINK_FAILED_ALL`, 1000 an hour), so
the global budget is spent only by failures and a real token is never refused. Tests:
`hardening_integrity/test_reset_and_stop_links.py::test_a_real_token_works_whatever_was_posted_before`,
`::test_failures_are_limited_per_address`, `::test_wrong_used_and_late_tokens_get_the_same_page`,
`hardening_confirm2/test_fixed_reset_and_stop.py::test_the_contact_address_can_stop_a_change_whatever_others_post`.
Timing is the same work, not measured; a timing test was not written.

## 6. Item 6: the contact address's stops (X7)

A stop from the contact address now pauses the change (`CHANGE_PAUSED`): it is cancelled and
may be proposed again. When the same change (same kind and target) was approved by two
eligible unlinked officers and stopped from the contact address twice before in 180 days,
the third stop holds it instead (`override_from`, audit `change.stopped` with `held`): it takes
effect 30 days later, with a weekly `CHANGE_OVERRIDING_STOPS` alert to everyone; any officer can
still stop it; further contact stops do not. Stops of a change before its approval never
count. Recovery: `docs/runbooks/officer-changing.md`, "When the contact address keeps stopping
a change". Residual, stated: a church with **one** officer and a lost or hostile contact
mailbox cannot get past the stops without the operator. Tests:
`hardening_integrity/test_contact_stops.py` (four tests).

## 7. Item 7: the database computes start times; a real-clock tier (X5)

`role_grant` (0013) sets an officer's start itself: `greatest(asked, db clock + 24 hours)`
(72 for the operator's), instead of refusing a start the program read a moment too early. A
grant dated before the record's latest entry is still refused. Tests:
`hardening_confirm2/test_fixed_clock_and_record.py::test_an_officer_can_invite_an_officer_when_the_database_reads_its_clock_later`,
`hardening_confirm/test_fixed_clock.py::test_a_program_clock_behind_cannot_shorten_a_grants_wait`,
`integration/authz/test_authz_roles.py`.

**Real-clock tier** (`tests/real_clocks/`, 8 tests, and the practice walk-through
`ops/test_trial_walk_through.py`): the program's clock is `TickingClock` (the real clock plus a
shift), and the test database's `db_now()` is the real `clock_timestamp()` plus the same shift
(`test_support.clock.shift`). Waits of days are crossed by moving the shift, so both clocks
move together and the wait is real for both. How production cannot enable it: there is no
switch. Migration 0012 defines `db_now()` as `clock_timestamp()`; only the test harness, as the
database superuser, replaces the function in its own throwaway database (`tests/conftest.py`).
The program has no code that reads a shift, and no migration creates `test_support`.

## 8. Item 8: entries the database writes are covered (X6)

Every program path that calls a database function which appends to the record does so inside
`audit.macs.sealing_database_entries`: it takes the record's lock, reads the head, runs the
function and MACs every new entry in the same transaction. From 0013 on every entry needs a
MAC (`audit_all_macs_from`; 1 for a church made since), so an entry written round the program
fails the record, and no change takes effect while the record does not verify. Tests:
`hardening_confirm2/test_fixed_clock_and_record.py::test_an_entry_written_round_the_program_is_seen`,
`hardening_integrity/test_record_and_clocks.py::test_an_entry_written_round_the_program_holds_every_change`,
`hardening_r3/test_r3_audit_mac.py::test_every_entry_the_program_writes_gets_a_mac_that_checks`.

## 9. Lows

- **X8** (master key retirement): `docs/self-host/keys.md` says which links die when the
  lowest master key is dropped. **Not done**: a warning or refusal in the program while
  sensitive changes are pending.
- **X9** (backup login): `migrate` sets `lock_timeout` (60 s) and stops with a plain error
  when another session holds a table (`integration/test_migrate.py::test_a_table_held_by_another_session_stops_a_migration_soon_not_never`).
  **Not done**: stopping `giving_backup` from lifting its own `statement_timeout` and
  similar (PostgreSQL lets any login change its own settings; a connection check in `backup`
  was not written).
- **X10**: guide faults corrected; over-claims removed from `security-model.md` (the table
  was rewritten, each row naming its tests).
- **X11**: a table the backup login may not read ends `backup` with a plain refusal
  (`ops/test_backup.py::test_a_table_the_backup_login_may_not_read_is_a_plain_refusal`).
- **N5** ("waiting" line of a statement shown and tested out of season): **not done**.
- Officer grants waiting from proven delivery: **not done** (an officer grant still waits 24
  hours from the grant, by the database's clock; the alert is queued in the same transaction).

## 10. Migration 0013

`migrations/0013_integrity.sql`, six sections: (1) `row_mac` columns and `row_mac_shape`, the
set-once trigger, column grants; (2) `integrity_events` (row security, append-only); (3)
`user_role_seal`, `role_grant` with the database's start time; (4) sealed format 2 accepted,
`sealed_before_0013` filled per church; (5) the change columns (`proposed_session`,
`recipients`, step MACs, `stopped_by`, `override_from`), kind `officer_reset`,
`church_change_seal`, `church_change_propose_reset`, the reset branch of
`officer_removal_do`, the waits (`church_change_due_at`, `church_change_announced_at` per
recipient from the key, the held change's 30 days) and `church_change_stop` (X7); (6)
`audit_all_macs_from`. New tables keep row security ENABLE and FORCE with the one tenant
policy (`tenancy/test_separation.py`, `tenancy/test_grants.py`).

**Found in 0012 (not changed, it is frozen):** the inserts into `accounts_before_0012` and
`audit_rules_from` run under FORCE row security with no church set, so on a real upgrade they
insert nothing. Effect: an account in use before 0012 is treated as unconfirmed (refused,
alerted; `upgrade-integrity` cannot fix that: its older MAC never existed) and the older
entries need MACs they do not have. 0013's own per-church inserts set the church first. A
fix needs a later migration and a decision; it is listed in section 13.

## 11. Removal proofs (R7)

Each protection was removed in a copy under `/tmp/integ-scratch/mut/<n>` (never in the
repository) and its tests run there (`/tmp/integ-scratch/mutate.py`):

All 30 removals are caught (the last full run of the script on the final code; the
first, before section 13's tests were written, left 13, 14 and 15 uncaught, which led to the
tests named for them below). `n: protection removed -> the test that fails`:

| n | Protection removed | Caught by |
|---|---|---|
| 0 | session row MAC checked | `hardening_confirm2/test_fixed_db_login.py::test_a_giver_session_moved_onto_an_officer_is_no_session` |
| 1 | user row MAC checked | `hardening_integrity/test_attacks_on_protected_rows.py::test_an_officers_status_changed_by_the_owner_is_refused` |
| 2 | role row MAC checked | `test_attacks_on_protected_rows.py` (role rows) |
| 3 | sign-in link row MAC checked | `...::test_a_sign_in_link_row_with_a_copied_mac_signs_nobody_in` |
| 4 | stop link row MAC checked | `...::test_a_stop_link_row_inserted_with_a_copied_mac_stops_nothing` |
| 5 | the sender checks the outbox row MAC | `...::test_an_email_row_written_round_the_program_is_never_sent` |
| 6 | sealed values bound to their row | `unit/vault/test_vault_crypto.py` |
| 7 | format-1 values open only where 0013 found them | `test_record_and_clocks.py::test_a_value_sealed_before_0013_opens_only_where_it_was_found` |
| 8 | a delivery's MAC checked | `...::test_a_delivery_row_the_sender_did_not_write_proves_nothing` |
| 9 | proposal MAC checked by the job | `test_attacks_on_protected_rows.py` (change rows) |
| 10 | approval MAC checked by the job | `...::test_an_approval_written_by_the_owner_is_set_aside` |
| 11 | a change closed in the record stays closed | `...::test_a_cancelled_change_put_back_by_the_owner_stays_closed` |
| 12 | no change while the record does not verify | `test_record_and_clocks.py::test_an_entry_written_round_the_program_holds_every_change` |
| 13 | who had to be told at the proposal is required too | `...::test_an_officer_taken_out_of_the_database_after_a_proposal_is_still_waited_for` |
| 14 | the contact row must name the newest contact change | `...::test_an_older_contact_address_put_back_by_the_owner_is_never_sent_to` |
| 15 | the database's entries get the program's MAC | `hardening_r3/test_r3_audit_mac.py::test_every_entry_the_program_writes_gets_a_mac_that_checks` |
| 16 | every entry needs a MAC from 0013 on | `hardening_confirm2/test_fixed_clock_and_record.py` |
| 17 | another officer's reset is a change (screen) | `hardening_confirm2/test_fixed_reset_and_stop.py` |
| 18 | the sign-in package refuses an officer's reset by an officer | `test_reset_and_stop_links.py::test_the_sign_in_package_refuses_an_officers_reset_at_once` |
| 19 | a stop token is checked before any limit | `test_reset_and_stop_links.py::test_a_real_token_works_whatever_was_posted_before` |
| 20 | failures limited across every church | `test_reset_and_stop_links.py::test_failures_are_limited_per_address` |
| 21 | the third approved contact stop holds | `test_contact_stops.py` |
| 22 | the database sets a new officer's start | `hardening_confirm2/test_fixed_clock_and_record.py::test_an_officer_can_invite_an_officer_when_the_database_reads_its_clock_later` |
| 23 | both clocks must agree a wait is over | `test_record_and_clocks.py::test_a_database_clock_moved_ahead_does_not_end_a_wait` |
| 24 | a sent email counts only with its proven delivery | `test_attacks_on_protected_rows.py` (deliveries) |
| 25 | refusals recorded even when the request is refused | `test_attacks_on_protected_rows.py` (sessions) |
| 26 | `migrate` stops waiting on a held table | `integration/test_migrate.py::test_a_table_held_by_another_session_stops_a_migration_soon_not_never` (it hangs: stopped after 300 s) |
| 27 | `backup` refuses a table it cannot read plainly | `ops/test_backup.py::test_a_table_the_backup_login_may_not_read_is_a_plain_refusal` |
| 28 | a damaged change never silences the contact address | `...::test_a_damaged_change_never_silences_the_contact_address` |
| 29 | the contact address's MAC checked | `...::test_a_contact_address_written_by_the_owner_is_never_sent_to` |

Unmarked file names are under `tests/hardening_integrity/`; `...::` is
`test_attacks_on_protected_rows.py`. Not proven by a removal: equal work for wrong, used and
late stop tokens (a test shows the same page, not the same time).

## 12. Final check

`bash scripts/check.sh` on a fresh PostgreSQL 16 cluster (port 5671, data under
`/tmp/integ-pg`, created empty just before the run), on commit `ac02178` (this note's text
aside): ruff, ruff format, mypy --strict, bandit and pip-audit clean ("No known
vulnerabilities found"); **6152 passed**, none skipped, failed or xfailed, in 25 min 31 s;
coverage 100.00% line and branch (19463 statements, 4494 branches), and `core/` and `db/`
100% on their own. "All checks passed."

Tests changed to follow the program, never to make it pass (each says why in a comment): a
change approved, cancelled or a role granted by calling the database function directly is no
longer accepted, so the older tests that did that now use the screens or the packages; test
fixtures write the MACs the program writes (`grant_role_row(vault=...)`, contact sealed at a
church's making, `officer_principal()` carries a session id); the operator reset of the only
officer and the X3 reset tests expect the new rule; a contact stop's alert is now
`change_paused`; forged deliveries now raise `integrity_failed`; an officer's start is set by
the database (asserted as "no shorter than 24 hours", where it used to be refused); the grant
and table lists include 0013's tables, columns and functions.

## 13. What remains possible, and not done

**Per access level** (also `security-model.md`, "Who can do what alone"):

- **`giving_app` without keys**: read every row (sealed values stay sealed); delay or stop
  changes, withhold mail, refuse service (for example a data key row the vault cannot open
  stops every MAC, so everything is refused and alerted); put back a session or link row
  exactly as it was (MAC and all) if it also holds the cookie or link it once had. It cannot
  make a session, link, role, proposal, approval, delivery or activation the program accepts,
  nor send an email the program did not queue. The church sees "a record failed its check",
  changes that do not take effect, a missing digest.
- **Owner or superuser without keys**: all of that; replace `db_now()` (the program's clock
  must agree, so this delays and never hastens); put back an older complete copy of a row
  that changes over time (a user's status, the contact address), MAC and all, where nothing
  else contradicts it; keep an old copy of the record and its anchor and put it back later
  (only the weekly digest email, kept off the server, shows it). The church sees the same
  alerts, and the digest's head and count against `verify-audit --expect-head --expect-count`.
- **With the master keys**: everything; inherent.

**Not done** (in the brief's order of importance): X8 refusal or warning while sensitive
changes are pending; X9 role-level limits and a connection check for the backup login; N5;
officer grants counted from proven delivery; row MACs on `policy_proposals`; the 0012 finding
above; the attack tests do not cover every table with every one of insert, update, copy and
replay for both logins (section 14 lists what they do cover); stop-link timing is equal work,
not measured.

## 14. Attack tests

`hardening_integrity/test_attacks_on_protected_rows.py` (19 tests, 21 cases), each showing the refusal (and,
where a row fails its MAC, the `integrity_events` row and the alert):

| Table | Insert | Update | Copy | Replay | Login |
|---|---|---|---|---|---|
| sessions | copied MAC | stepped up | (insert copies) | | `giving_app`, owner |
| login_tokens | copied MAC | | | | `giving_app` |
| stop_tokens | copied MAC | | | | `giving_app`, owner |
| user_roles | round the program; by calling the function | | | | owner, `giving_app` |
| users | | status | | | owner |
| user_roles (deleted) | | | | an officer's row deleted after a proposal: still waited for | superuser |
| tenant_settings (contact) | | address | | older row put back after a contact change | owner, superuser |
| church_changes | copied proposal MAC | approval; a claimed step (other changes held, alerts still reach the contact address) | | cancelled put back | owner |
| outbox_emails | copied row; copied into a change's alerts | marked sent, never delivered | | | `giving_app` |
| outbox_deliveries | | | another row's | | `giving_app` |
| account_activations | another account's | MAC changed | | | superuser (`hardening_confirm/test_fixed_edges.py`) |
| audit_anchors | | | | old anchor put back: caught only by the digest (inherent) | superuser (`hardening_confirm/test_fixed_audit_cut.py`) |

Also `hardening_confirm2/test_fixed_db_login.py` (a giver's session moved onto an officer; the
database login cannot send a change's alerts to itself) and
`hardening_confirm/test_fixed_db_login.py` (deliveries forged, the change applied by the
database login itself: the account's key never opens, no gift goes there, everyone told).
