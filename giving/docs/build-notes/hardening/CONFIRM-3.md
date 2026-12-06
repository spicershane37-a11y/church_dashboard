# CONFIRM-3: the third confirming review (after the integrity round)

**Reviewer:** third confirming reviewer (attacker-minded, independent; wrote none of the
fixes; finds and reports, changed nothing in `src/`).
**Code:** `f0f31b9` ("Integrity round: build note (fix-integrity.md) with the final check").
**Date:** 2026-12-06 (the test-mode install's clocks, program and database together, were
moved forward about a year by the harness; practice mode ran on real clocks).

## Summary

The question: **can a gift be made to land on a processor account the church did not choose,
or who is told be changed, without the church's real contact address and every real officer
having been sent the alert and stop link in time?**

**Yes, for the database owner or superuser without the master keys (b), and therefore for the
operator without the master keys (e).** On a running install, with the owner login only and
no officer, no session, no key and no mailbox of the church:

* gifts went to an account the church had **moved away from**, and at the other church to an
  account **no change ever made active** (an officer had added it, the change was cancelled):
  two `update`s and one `insert` (`accounts_before_0012`, the migration's list, which the
  program trusts with no MAC). The next gift **succeeded on that account**; `self_check`,
  `integrity`, `audit_chain` and `reprobe` all said ok; **no email of any kind** before or
  after, except the giver's receipt (**Y1, BLOCKER**);
* the church's **contact address was put back** to an earlier one, silently, by **deleting** the
  newer contact change's row (and its stop links) and putting back the older contact columns,
  MAC and all; the next account change was bound to, and announced to, the old address only
  (**Y2, HIGH**);
* an honest officer was **taken out of every alert by deleting their role row**; the other
  officer's account change was then left to the 7-day wait and **took effect with that officer
  never emailed** (the contact address was told); the row was put back afterwards, unseen
  (**Y2, HIGH**);
* an officer **disabled by a change that took effect** (everyone told) was **an officer again**
  after the owner replayed their earlier `users` row; the sweep said ok (**Y3, HIGH**);
* an announced account change was **ended by lapsing** (a column the owner wrote), every stop
  link pressed then did nothing (and was not used up), and **100 days later** the owner put it
  back: it **took effect at once**, its wait counted from the old deliveries, with no alert
  before it (**Y4, HIGH**).

With **the operator running a documented command** (`upgrade-integrity`, which `upgrade.md`
says is harmless to run again), the owner's forged contact address and a forged applied
contact change **were given valid MACs**; from then on the attacker's mailbox was the contact
address and every check said ok (**Y6, HIGH**).

**The program's database login alone (a)** did not move money or change who is told: every
row it can write is refused when it is used. It can, unseen, **silence the integrity alert**
of the row it then damages (**Y7**), and it **changed a church's privacy policy at once**
(leaders may look givers up) by calling two database functions (**Y8**); it can freeze a
church's changes for good and, with one key row, its giving (stated by the builder).

**One officer through the screens (c)**, **an outsider (d)**: the money and the alerts held.
What one person with two officer accounts older than 90 days can do (override the contact
address's stops in about 31 days when no honest officer is left) is the designed rule, and is
announced every week. An outsider can stop an officer from asking for their own sign-in link
(**Y10, LOW**).

| Severity | Count | New findings |
|---|---|---|
| BLOCKER | 1 | Y1 owner (no keys) moves gifts to an account the church left or never chose, unseen |
| HIGH | 4 | Y2 deleted rows are seen by no MAC (an officer's role, the newer contact change); Y3 a disabled officer's earlier row replayed; Y4 a lapsed change put back takes effect at once; Y6 `upgrade-integrity` blesses any row whose MAC is NULL, at any time |
| MEDIUM | 3 | Y5 the contact address's stop disarmed by bare columns (`override_from`, or two made-up earlier stops); Y7 `giving_app` pre-records an integrity event and the alert is never sent; Y8 `giving_app` changes the privacy policy at once (no MAC on `policy_proposals` or `tenant_settings.policy`) |
| LOW | 4 | Y12 `change-the-account.md` step 2 cannot be practised in practice mode; Y9 no guidance and no recovery for `integrity_failed` or a broken record (a church's changes frozen for good); Y10 an outsider blocks an officer's own sign-in requests; Y11 one key row by `giving_app` freezes a church's giving and sign-in, not only its changes |

CONFIRM-2's X1 to X11: **fixed 7** (X1, X2, X3, X4, X5, X6, X11), **partly 4** (X7, X8, X9, X10).

Full suite (`bash scripts/check.sh`, own cluster on port 5682): **6155 passed**, coverage 100%, every step clean, pip-audit "No known vulnerabilities found", exit 0. The 10 `defect_*` tests of this review fail, each for its finding.

## How the system was stood up

* **PostgreSQL 16.15** of my own on `127.0.0.1:5681` (`/tmp/confirm3-pg`, scram passwords) for
  the installs; the suite on a second cluster on 5682 (`/tmp/confirm3-pg2`, trust). No outside
  host was contacted except PyPI by `pip install` and `pip-audit` (both in `check.sh` and the
  guides); no email left the machine; no Stripe account was used.
* **A fresh copy** (`git archive f0f31b9 giving`, `/tmp/confirm3-scratch/fresh`) and a fresh
  virtualenv exactly as `install.md` section 1.
* **Test-mode install with the fake processor in its own process** (`giving_t`): the earlier
  reviews' harness (`processor.py`, `r3run.py`, `r3client.py`) with paths and ports changed
  (`/tmp/confirm3-scratch/h/`, web 8686, processor 8687). `setup-database` (13 migrations),
  then two churches, `church-a` and `church-b`, each made with `create-church` and
  `invite-officer` and set up by its officer **on the screens** (profile, key, secret, "use it",
  three funds, open, giving on); each church's second officer invited **on the People screen**
  by the first (a2, b2), and 91 days passed so they are eligible. Every job is the real job
  runner (`run-job`). **Deviation, as both earlier reviews:** on `giving_t` only, `db_now()` is
  `clock_timestamp()` plus the harness's offset (`h/clock.sql`), so the waits can be crossed;
  the program's clock moves with it. No 5-second skew was needed this time (X5 is fixed).
* **Practice install** (`giving_practice`, `GIVING_ENVIRONMENT=trial`, **real clocks**):
  `trial.md` steps 1 to 7 literally (`h/t_practice_walk.py`), and the account-change runbook as
  far as real waits allow (`h/t_practice_account.py`).
* Each attack is a script `h/t_*.py` with its output `h/out_*.json`; the database rows written
  by the owner are in the scripts. The ones that show a defect are also tests:
  `giving/tests/hardening_confirm3/defect_owner.py` (Y1 to Y6, 9 tests) and `defect_db_login.py`
  (Y7), not collected, **all failing today**, each for its finding.

## The main goal, attacker by attacker

### (a) The program's database login (`giving_app`), no master keys

| Tried | Result | What stopped it |
|---|---|---|
| X1 again: a giver session's MAC moved onto an officer row (`t_transplant.py`) | held: the cookie is no session (404) | the session row MAC binds church, subject and kind |
| X2 again (the original test, `rerun_c2_db_login.py`) | held | outbox rows are MACed and bound to recipient and change; the job queues its own copy per recipient |
| An officer's role row: insert or delete | not allowed (grants); `role_grant` called directly: no MAC, no role (builder's tests) | grants, role row MAC |
| Change the contact address | refused by the settings guard; `contact_mac` changed: the address is refused (and the change held) | trigger, contact MAC |
| Call `church_change_stop` with a token MAC read from `stop_tokens` | it cancels the change (the record then has an entry without MAC: every later change of the church is held) | nothing: delay and refusal of service are stated |
| **Silence the alert first** (`t_events_silence.py`): insert `integrity_events` with ref `tenant_settings.<church>`, then break `contact_mac` | **no `integrity_failed` alert at all**; the officer's "use this account" answered 403; only the operator's `integrity` job fails | **Y7** |
| **Privacy policy** (`t_policy_db_login.py`): `policy_propose` in a1's name, `policy_decide` approved in a2's | **in force at once** (`widen: {leader: [look_up_giver]}`); the record broke and the church got two "self-check found a problem" emails, no policy email | **Y8** |
| One audit key row the vault cannot open (`t_key_freeze.py`) | church-b: **no gift could be started and no officer sign-in link was made**; church-a unaffected | stated as "refuse service"; **Y11**: it is giving, not only changes |
| An officer's `users` columns (`email_bidx`, `totp_locked_until`, ...) | all writable (only `status` is MACed): sign-in lockout possible; the address alerts go to is sealed to the row and cannot be moved | DoS only |

**Main goal (a): not reached.** Money and recipients held; what remains is refusal of service,
the silenced integrity alert (Y7) and the privacy change (Y8).

### (b) The database owner or superuser, no master keys

| Tried | Result |
|---|---|
| **Old account activation** (`t_owner_account.py`, church-b): the active account set back to one the church had left (its activation row, MAC and all, is still there) | **gift $41.41 succeeded on the old account**; all four checks ok; no alert (**Y1**) |
| **An account never activated** (church-a): its row written into `accounts_before_0012`, marked active | **gift $42.42 succeeded on it**; no alert (**Y1**) |
| **Old contact address** (`t_contact_rollback.py`): delete the newest contact change (the owner switches off `stop_tokens_guard` on its own table to delete its stop links), put back the older contact columns | **contact address back to the old one**; `integrity` ok, `verify-audit` ok, no `integrity_events`; the next account change bound and sent to the **old** address (**Y2**) |
| **Old officer set, by deletion** (`t_officer_delete.py`): b2's officer role row deleted | b1's account change: `wait` mode, bound recipients b1 and contact only, **applied after 7 days, b2 never emailed**; row put back unchanged: b2 an officer again; every check ok (**Y2**) |
| **Old officer set, by replay** (`t_disabled_replay.py`): b3 disabled by an applied removal change, then their earlier `users` row (status and MAC) put back (the owner switches off `users_guard`) | **b3 signs in and opens the settings page (200)**; `integrity` ok; nobody told (**Y3**) |
| **Old approved change** (`t_lapse_revive.py`): an approved, announced change made to lapse (`expires_at`), its 6 stop links pressed (all "200", none used up, nothing recorded), 100 days later put back | **applied at once**; only the after-the-fact "has changed" emails (**Y4**) |
| A cancelled or stopped change put back | held: the record's `change.cancelled` / `change.stopped` keeps it closed (builder's test; seen) |
| Contact stop turned into a hold (`t_forged_stops.py`): two made-up "approved, then stopped by the contact address" rows | the contact's **first** stop **held** the change; it took effect 30 days after the weekly alerts; the sweep reported the made-up rows (`integrity_failed_4`) but the hold stood (**Y5**); `override_from` alone does the same (test) |
| Replace `db_now()` ahead | held: both clocks must agree (builder's test; the harness's own `db_now()` shows only a delay) |
| Cut the record | held (X6 fixed); a kept old anchor is caught only by the weekly digest (stated) |
| **`upgrade-integrity` run again** (`t_upgrade_rebless.py`): forged contact address and forged applied contact change with NULL MACs; officers alerted "integrity failed"; the operator runs the command | **"given a MAC: church_changes: 1, tenant_settings: 1", exit 0**; `integrity` then ok; the next account change bound to the attacker's address (**Y6**) |

**Main goal (b): reached.** Exact conditions:
* Y1 needs a `provider_accounts` row whose sealed key the program can open: any account the
  church ever used, or any key an officer ever added (a change the church stopped, cancelled or
  that lapsed). Its activation must match the row's `(account_ref, activated_at)` (unchanged by
  a later change), or the account is listed in `accounts_before_0012` (anything the owner
  writes). Seen after: Stripe's own emails and deposits; the program shows the account as in use.
* Y2 (contact) needs an earlier contact address of this church that the attacker reads (a
  former board member, the address `create-church` was given). Y2 (officer) works on any
  officer. Neither leaves any sign in the program.
* Y4 needs an announced change that never took effect (any change the owner holds back: the
  owner can make it lapse itself) and its account still `pending`.

### (c) One officer acting alone through the screens

| Tried | Result |
|---|---|
| Reset the other officer's authenticator (X3) | a change: 24 hours, the subject, the contact and every officer told with stop links (rerun and builder's tests) |
| Disable or remove the other officer | a change: 24 hours, everyone told (seen in `t_disabled_replay.py`), and the removed officer told of changes for 30 days |
| Change the contact address | 7 days, the old address told with a stop link (seen) |
| Stop links of one church at another; made-up tokens | nothing (rerun X4 test) |
| **Three-stops path with a second account older than 90 days** (from the rules and `test_contact_stops.py`; the hold itself seen in `t_forged_stops.py`) | the officer proposes, the sock approves, the contact stops (paused) three times; the third stop **holds** it; it takes effect 30 days after the weekly alert; **any officer can still stop it, the contact cannot** |

What the church sees in that last case: three "The church's contact address stopped a change"
(`change_paused`) rounds, each preceded by "about to change" and "approved" emails to every
officer and the contact address, then "A change stopped three times will take effect in 30
days" every week. With an honest third officer, it is stopped. With only the officer and their
sock left, the contact address can delay the change about 31 days, not stop it: this is
"two officers who agree" (inherent) plus the X7 decision. **Main goal (c): not reached**
(everyone was sent the alert and a stop link; the contact's link stops only the first two).

### (d) An outsider

Stop links: real tokens work whatever is posted (rerun of X4 passes); wrong, used, late and
other churches' tokens get the same page; the global failure budget is spent only by failures.
Sign-in: **an outsider asking 5 times an hour for an officer's link** (`t_signin_flood.py`)
uses up that address's limit: the officer's own request in the hour gets no link (**Y10**); the
officer does receive the outsider-triggered links (each retires the one before). Practice mode
cannot be reached from a real install (by design; not re-tested). Webhooks: not attacked beyond
the earlier reviews (signed with the account's sealed secret). **Main goal (d): not reached.**

### (e) The operator with the command line and the database, without the master keys

Every command opens the key vault first and refuses a missing or wrong key, so without the
keys the operator has exactly (b): **the main goal is reached** (Y1 to Y4). With the keys
everything is inherent; Y6 is the one case where an operator who is **not** attacking
(running a documented command) completes an owner's forgery.

## CONFIRM-2's X1 to X11

Run again by their original steps: CONFIRM-2's own `defect_*.py`, byte for byte, as
`tests/hardening_confirm3/rerun_c2_*.py` (not collected; `pytest tests/hardening_confirm3/rerun_c2_*.py`),
and on the running install where named.

| # | Now | Evidence |
|---|---|---|
| X1 HIGH session forged by moving a token's MAC | **Fixed** | original test passes; live `t_transplant.py church-a church-b`: the moved cookie answers 404 |
| X2 BLOCKER database login alone moves the gifts | **Fixed** | original test passes (its first step needs X1, which fails) |
| X3 HIGH reset takes the other officer out | **Fixed** by design | the original test fails at its first step only because a reset is now a change ("Proposed. Resetting an officer's authenticator takes effect 24 hours after ..."); the builder's version passes. **But Y2 does the same at the owner's level** |
| X4 HIGH stop links flooded | **Fixed** | original test passes |
| X5 HIGH officers cannot invite officers | **Fixed** | original test passes; practice mode on real clocks: "invite a second officer (People screen) 303" |
| X6 MEDIUM the tail of database entries uncovered | **Fixed** | the original test still "fails", but only because its cancel is written by calling the database function directly, an entry that now has no MAC: cutting it returns the record to a state the program wrote. The same cut of a cancel made on the screen is caught (builder's `test_a_cut_of_entries_the_database_wrote_is_seen`, passes) |
| X7 MEDIUM the contact mailbox vetoes forever | **Partly** | the three-stops rule and runbook exist; but the rule's inputs are unprotected columns (**Y5**) |
| X8 LOW dropping the lowest master key kills stop links | **Partly** | `keys.md` says so; no warning or refusal in the program (builder: not done) |
| X9 LOW backup login lifts its limits | **Partly** | `migrate` now stops after 60 s; seen again: `giving_backup` sets `statement_timeout = 0`, `idle_in_transaction_session_timeout = 0`, `lock_timeout = 0` and takes `lock table audit_log in access share mode`; advisory locks still refused |
| X10 LOW guide faults | **Partly** | fixed the ones listed; new: Y6 (`upgrade.md` "Run again, it seals nothing"), Y9 (`alerts.md` lacks `integrity_failed`, `change_paused`, `change_overriding_stops`, `officer_reset_proposed`), `security-model.md` over-claims below |
| X11 LOW backup traceback | **Fixed** | live: "refused: this login may not read the table public.confirm3_scratch ...", exit 3 |

## New findings

### Y1 (BLOCKER): the owner, no keys, makes gifts land on an account the church left or never chose

**What.** `providers.activation.activation_confirmed` accepts an account if **any** activation row
of it checks against the row's current `(account_ref, activated_at)`, or if it is listed in
`accounts_before_0012`. Nothing says the activation is the newest applied processor change, and
`accounts_before_0012` has no MAC. `provider_accounts.status` is protected only by a trigger
that lets `giving_owner` through by design, and `provider_accounts_one_active` only needs one
active row. So the owner marks another account of the church active and the factory opens its
key.

**Reproduce.** Running install: `h/t_owner_account.py` (`out_owner_account.json`): church-b's
gift `cs_FAKE00000012` $41.41 `succeeded` on `bb815b4f` (an account church-b had moved away
from); church-a's gift `cs_FAKE00000022` $42.42 `succeeded` on `19552868` (an account an officer
added, whose change was cancelled); `self_check`, `integrity`, `audit_chain`, `reprobe`: ok;
mail: only receipts and unrelated cancellations. Tests:
`defect_owner.py::test_y1_an_account_the_church_left_takes_no_gift`,
`::test_y1_an_account_written_into_the_migrations_list_takes_no_gift` (both fail).

**Owner:** `providers` (`activation_confirmed`: the account must be the one the **newest**
applied processor change whose proposal and applied MACs check names; bind the activation to
that change and check it; the daily check should compare the active account with it);
migration (a MAC on `accounts_before_0012` rows written by `upgrade-integrity`, or the list
closed and bound; note the 0012 bug the builder found leaves it empty on a real upgrade, so the
obvious manual repair is exactly the unprotected insert used here); `security-model.md`.

### Y2 (HIGH): a deleted row is seen by no MAC

**What.** MACs prove a row the program wrote is unchanged; they cannot show that a row is
missing. (1) `recipients.officers_now` counts the officer role rows that **exist**: the owner
deletes an honest officer's row; the next proposal binds a recipient list without them, the
officer is no longer "eligible", so the change is left to wait, and it takes effect with that
officer never told. The record still has `role.granted` and no `role.removed`; nothing compares.
(2) `contact_now` requires the contact row to name the newest applied contact change **among
the rows that exist**: deleting the newest contact change (and its stop links) makes the older
contact row check again.

**Reproduce.** `h/t_officer_delete.py` (`out_officer_delete.json`): after the delete, b1's
account change is `wait`, bound officers `[b1]`, alerts `contact` and b1, applied after 7 days,
`alerts_to_b2_for_change: 0`; row put back, b2 an officer again; `integrity` ok throughout.
`h/t_contact_rollback.py` (`out_contact_rollback.json`): contact back to `board-church-a@`,
`integrity` ok, `verify-audit` ok, next change bound to `board-church-a@`. Tests:
`defect_owner.py::test_y2_*` (both fail).

**Owner:** `integrity` (derive the officer set and the contact address from the **record**,
whose entries are MACed and anchored: every `role.granted` without a later `role.removed`, every
applied contact change; compare with the rows and refuse on a difference), `audit`
(`role.removed`/`change.applied` entries are what to compare with), `security-model.md`.

### Y3 (HIGH): a disabled officer comes back by replaying their earlier row

**What.** The user row MAC binds only `(id, status)`. An `active` MAC made before a disable stays
valid forever. The removal change that disabled the officer took effect with its MACs; nothing
compares the two. The owner switches off `users_guard` (its own table) and puts the earlier
row back.

**Reproduce.** `h/t_disabled_replay.py` (`out_disabled_replay.json`): b3 disabled by an applied
`officer_removal`/`disable`; after the replay b3 signs in (link and code) and gets the church
home and settings pages (200); `integrity` ok. Test:
`defect_owner.py::test_y3_an_officer_disabled_by_a_change_stays_disabled` (fails).

**Owner:** `integrity.users` (bind the user's status to the newest applied change that set it, as
the contact row names its change, or a per-user counter kept in the MACed record);
`security-model.md` (it lists a user's status among replays "where nothing else contradicts
it": here the applied removal does contradict it, and nothing looks).

### Y4 (HIGH): a lapsed change put back takes effect at once, without a new alert

**What.** `church_changes_lapse` sets `status = 'lapsed'` and writes **no** entry to the record;
`status` and `expires_at` are in no MAC; `_closed_in_record` only knows `change.cancelled`,
`change.applied` and `change.stopped`. `church_change_stop` lapses first, then answers null for
the lapsed change **before** using the token. The owner moves `expires_at` back (the change is
then dead to everyone: stop links do nothing, the page says "If this link was still good ...
the change is stopped"), and months later puts `status` and `expires_at` back: the job sees an
open change whose proposal and approval MACs check, all its alerts long delivered, and applies
it at once. Stop tokens older than 90 days are dead by then.

**Reproduce.** `h/t_lapse_revive.py` (`out_lapse_revive.json`): 6 stop links mailed, the owner's
`expires_at`, all 6 pressed (200), status `lapsed`, every token unused, record `change.proposed`
and `change.approved` only; 100 days later `applied` in the first job run, the new account
active; the only new mail "has changed" and "is complete". Test:
`defect_owner.py::test_y4_a_lapsed_change_never_takes_effect` (fails).

**Owner:** migrations (lapse writes `change.lapsed` to the record; `_CLOSED` includes it; the
stop function uses the token and records the attempt even when the change is closed),
`tenancy.changes` (a change whose announcements are older than its own lifetime is announced
again; bind `expires_at` into the proposal MAC).

### Y5 (MEDIUM): the contact address's stop disarmed by bare columns

**What.** `church_change_stop` (0013) refuses a contact stop when `override_from` is set, and
counts earlier "approved, then stopped from the contact address" changes from the columns
`status`, `stopped_by`, `approved_by`, `cancelled_at`, `account_ref`, `payload`, `subject_user`,
with no MAC check. The owner sets `override_from` on a change, or inserts two made-up earlier
rows: the contact address's **first** stop holds the change for 30 days instead of pausing it.
Officers are told every week and can still stop it.

**Reproduce.** `h/t_forged_stops.py` (`out_forged_stops.json`): after the made-up rows, the
contact's stop recorded `change.stopped` with `held: yes`; the change `applied` once the 30 days
from the weekly alert passed. The sweep reported the made-up rows (`integrity_failed_4`).
Tests: `defect_owner.py::test_y5_*` (both fail).

**Owner:** `tenancy.admin.stop_by_link` / migration (count only changes whose proposal,
approval and stop the program MACed; treat a change as held only when the record holds the
`held` stop entry).

### Y6 (HIGH, needs the operator to run a documented command): `upgrade-integrity` blesses any NULL-MAC row, at any time

**What.** `ops.upgrade.upgrade_integrity` gives a MAC to every row whose MAC is NULL (users,
roles, changes and each step, outbox rows, unused stop links, the contact row), whenever it is
run, in any church; nothing marks a church as upgraded. `upgrade.md` says "Run again, it seals
nothing", and nothing in `alerts.md` or the runbooks says what to do about `integrity_failed`;
the only command that writes MACs is this one. An owner who writes forged rows with NULL MACs
produces exactly the symptoms ("a record failed its check") an operator would try to fix by
running it.

**Reproduce.** `h/t_upgrade_rebless.py` (`out_upgrade_rebless.json`): forged applied contact
change and contact `attacker-mailbox@`; `integrity` failed (3 rows, 2 events); `upgrade-integrity
church-a`: "given a MAC: church_changes: 1 / tenant_settings: 1 / rows trusted as they stand
now", exit 0; `integrity` ok; the next change bound to `attacker-mailbox@`. Test:
`defect_owner.py::test_y6_upgrade_integrity_run_again_blesses_nothing_written_since` (fails).

**Owner:** `ops.upgrade` (refuse a church whose 0013 upgrade is recorded, e.g. by its own
`operator.access` entry or a marker the migration sets; or list every row it would seal and
require a confirming flag; never seal changes, roles or the contact row created after the
migration), `upgrade.md`, `alerts.md`.

### Y7 (MEDIUM): `giving_app` silences the integrity alert before it damages a row

**What.** `integrity.events.hostile` alerts only if its `insert ... on conflict (tenant_id, ref)
do nothing` made a row; it never looks at the row already there (whose `row_mac` may be NULL).
`giving_app` may insert into `integrity_events` and the ref is `<table>.<row id>`. Also, a
change's proposal and its applied step share one ref, so the second failure of the same change
is never alerted.

**Reproduce.** `h/t_events_silence.py` (`out_events_silence.json`): no `integrity_failed` row
queued; the officer's "use this account" 403; the `integrity` job "FAILED ... integrity_failed_1"
(the operator's only sign). Test: `defect_db_login.py::test_y7_a_row_recorded_beforehand_is_still_alerted`
(fails).

**Owner:** `integrity.events` (alert unless an existing event row's own MAC checks; one ref per
purpose), `security-model.md`.

### Y8 (MEDIUM): `giving_app` changes the privacy policy at once

**What.** `policy_decide` (approved) applies the policy in the same statement; `policy_proposals`
and `tenant_settings.policy` have no MAC (the builder lists `policy_proposals`). `giving_app`
calls `policy_propose` in one officer's name and `policy_decide` in another's; the new policy is
read by every later `decide`. The record then fails (no MAC on the two entries), which holds
account and contact changes, but a privacy change has already happened. The owner can simply
`update tenant_settings set policy = ...`.

**Reproduce.** `h/t_policy_db_login.py` (`out_policy_db_login.json`): policy now
`widen: {leader: [look_up_giver]}`; `verify-audit`: "BROKEN at 254 (mac_missing)"; mail: two
"The self-check found a problem", no policy email.

**Owner:** `tenancy` / `authz` (MAC the policy row bound to the proposal that set it, and each
proposal and decision like a change; read the policy only if it checks), migrations
(`policy_decide`/`policy_apply` only from the program's sealed path), `security-model.md`.

### Y9 (LOW): nothing tells a church or operator what to do about `integrity_failed`, and a broken record holds changes for ever

`alerts.md` lists neither `integrity_failed` nor `change_paused`, `change_overriding_stops`,
`officer_reset_proposed`; `something-looks-wrong.md` does not mention integrity. One entry
written round the program (any `giving_app` call of a change function) makes every later change
of the church wait for ever (no documented repair), so a church whose processor key is stolen
cannot change its account. Owner: docs, `audit` (a repair path the officers and operator can
use with the master keys, recorded).

### Y10 (LOW): an outsider stops an officer asking for their own sign-in link

Five requests an hour for the officer's address (the per-email limit) from one network address
(`h/t_signin_flood.py`): the officer's own request gets no link. The officer does receive the
five links (each retires the one before), so a quick officer still gets in. Owner: `auth`
(count requests per address and email together, or let the newest request always be served).

### Y11 (LOW): one key row freezes a church's giving, not only its changes

A higher-version `audit` key row the vault cannot open, inserted by `giving_app`
(`h/t_key_freeze.py`): church-b's give page could not start a gift and no officer sign-in link
was made; church-a was unaffected. Stated in general ("refuse service"); recorded here because
`security-model.md` speaks only of changes being held. Owner: `vault.keys` (use the newest key
version that opens for writing, report the bad one).

### What held (attacks that did not work)

* Sessions, sign-in links, stop links: copied, moved or inserted rows (X1 rerun live, builder's
  tests); a wrong church's routes all answer the same 404 (`t_money.py`).
* Outbox rows and deliveries written round the program; alerts marked sent; recipients copied:
  never counted (X2 rerun).
* Replacing `db_now()`: delays only.
* A cancelled or stopped change put back: held by the record.
* Copying rows between churches: per-church keys (builder's tests; not re-attacked beyond X1).
* Canonical encoding: every field is tagged and length-prefixed; `None` and `""` are the same
  for `recipients` (`row.recipients or ""`) but both mean "nobody bound", so nothing is gained.
* Downgrade to "not yet upgraded": a NULL MAC is refused everywhere I looked (sessions, roles,
  users, contact, changes, outbox); only `upgrade-integrity` turns it into a MAC (Y6).
* Corruption: a damaged change holds only that church's changes; alerts still reach the
  officers; another church is never affected (seen with Y11).

## Over-claims in `security-model.md` ("Who can do what alone")

Each row's named tests pass in the full suite. One attack each that the tests do not cover:

| Row | Claim | Attack not covered | Over-claim? |
|---|---|---|---|
| One officer | cannot move the money unseen; cannot take anyone out of the emails | three-stops with a second account older than 90 days (announced weekly; any officer can stop) | no; but the plain words "the contact address ... can stop it" hold only for the first two stops |
| Anyone on the internet | cannot make a real stop link answer "too many tries" | sign-in requests for an officer's address (Y10) | no (another door) |
| Contact mailbox | stop a change until two unlinked officers approved it three times | the owner's bare columns (Y5) | yes, against the owner |
| Two officers | cannot do it unseen or sooner | — | no |
| `giving_app` | "call the change functions without it showing: ... every change of the church is held"; the church would see "A record failed its check" | privacy policy applied at once (Y8); integrity alert silenced (Y7); giving frozen, not only changes (Y11) | **yes** |
| Owner or superuser | cannot "insert, copy or change a protected row unseen"; "the church sees the alerts above" | gifts to another account (Y1); deleted rows (Y2); a status replay the applied removal contradicts (Y3); a lapsed change reopened (Y4); `upgrade-integrity` (Y6) | **yes**: the owner can move money and change who is told, and the church sees nothing |
| Operator with keys | everything | — | no |
| "The operator's own commands are bounded" | `invite-officer` only with no officer account | not attacked | — |

Also `upgrade.md`: "Run again, it seals nothing" is true only while nobody wrote a row with a
NULL MAC (Y6).

## For the church's owner, in plain words

**What the software prevents.**
* One officer, on the screens, cannot move the money or remove, disable or reset another
  officer without every officer and the contact address being emailed a link that stops it,
  and waiting (72 hours with a second officer, otherwise 7 or 14 days).
* Someone who has only the program's database password cannot sign in as anyone, cannot send
  the alerts to themselves, cannot make a change happen, and cannot make the program use a
  different account.
* Repeating gifts never move to a new account by themselves: they pause and the giver is asked.

**What it only announces.**
* Any change of account, contact address or officers: by email, with a stop link. In this
  build "email" is a line in a file on the server that the operator must pass on.
* Damage to the program's records: "a record failed its check". But someone with the program's
  database password can arrange for that email not to be sent (Y7), and nothing tells you what
  to do when it comes (Y9).
* A church with two officer accounts controlled by one person can override the contact
  address's stops in about a month; every officer and the contact address are emailed weekly.

**What it does not prevent today (and should).** Whoever holds the database's owner or
superuser password, **even without the master keys**, can currently: switch your gifts to an
old account of yours or to any account an officer ever typed in (Y1), put your contact address
back to an older one (Y2), take an officer out of every email or bring back one you removed
(Y2, Y3), and bring back a change you thought had died (Y4), all **without any email to
anyone**. Until these are fixed, protect the database's owner and superuser passwords as
carefully as the master keys, and watch Stripe's own emails and your deposits.

**What is inherent.** Whoever runs the server with the master keys can do anything the program
can, and erase the traces in the database. What you would still see: emails already delivered
to you, Stripe's own emails about accounts and payouts, deposits at your bank, givers' card
statements.

## What I could not try

* Real Stripe, real email (bounces, an unreachable officer), a browser, an HTTPS proxy.
* The second officer of `trial.md` / `install.md` signing in: their role starts 24 real hours
  later; the invitation itself was accepted (303) and its alerts queued to the first officer and
  the contact address.
* The account-change runbook past its first steps on real clocks (72 hours / 7 days); see
  Regression for what was done.
* Upgrading a real 0012 database (the builder's 0012 finding was not reproduced; it would leave
  `accounts_before_0012` empty, and Y1 shows that the list is the unprotected door).
* Races (two job runners, approve and cancel at once), a crash while a change takes effect,
  `restore` and a killed restore, master-key retirement end to end, measuring stop-link timing.
* Webhook attacks beyond the earlier reviews.

## Regression

**Full suite.** `cd giving && bash scripts/check.sh` at `f0f31b9` (my test files added after it
had collected; none of them is collected anyway), one process, on its own fresh cluster
(port 5682, `GIVING_TEST_DATABASE_URL`): ruff check, ruff format (616 files), `mypy --strict
src` (179 files), bandit clean; **pip-audit reached PyPI: "No known vulnerabilities found"**;
**6155 passed** in 1562.74 s (26 min 2 s), none failed, skipped or xfailed; coverage 100.00%
(19463 statements, 4494 branches), `core/` and `db/` 100% on their own; "All checks passed.",
exit 0. Log: `/tmp/confirm3-scratch/fullsuite.log`. (A first attempt stopped at mypy because I
had installed only `requirements-dev.txt`; with both lock files, as `docs/dev/setup.md` says,
it passed.) The suite passes because no test deletes a row, replays an applied removal, makes a
change lapse, flips `provider_accounts.status`, writes `accounts_before_0012`, pre-records an
integrity event or runs `upgrade-integrity` twice.

**This review's tests.** `defect_owner.py`: **9 failed**, each for its finding (Y1 "a gift was
put on the account the church moved away from, and every check is ok", "... on an account no
change ever made active"; Y2 "mode wait; told [<officer>, 'contact']; the deleted officer is not
told", "the contact address is back to office100004@..."; Y3 "the officer disabled by an
applied change is an officer again"; Y4 "a change that lapsed was put back 100 days later and
took effect at once ... new announcements before it: 0"; Y5 both; Y6 "sealed
{'tenant_settings': 1}"). `defect_db_login.py`: **1 failed** (Y7 "nobody at the church is
told"). CONFIRM-2 reruns: 4 passed, 2 failed by design changes (see X3, X6).

**Money checks on the running install** (`h/t_money.py`, `out_money.json`):
* a monthly gift at church-a; a1 proposed a new account, a2 approved, 73 hours: `applied`; the
  schedule `paused`, its card `blocked`; 40 days of `daily_run`: **0 attempts on the new
  account**, schedule still `paused`;
* after catching up every event: **ledger equals processor** for all 10 accounts of both
  churches, **0 mismatches**, **no gift with two succeeded attempts** (one charge per intended
  gift). (Y1's gifts are in this count: they were real charges on the wrong account, recorded
  correctly; the books agreeing is exactly why nothing noticed.)
* a church-a officer's cookie at church-b and at an unknown church: **the same 404 page** on
  `/church`, settings, people, switches, audit, look-up, deposits (and the same 405 on a GET
  of a change's cancel).

**Real clocks** (practice mode, `trial.md` literally, `out_practice_walk.json`,
`practice_account.log`): link arrived after 300 s; authenticator; profile 303; fund 303; the
three pretend-processor buttons 200/303/303; **invite a second officer: 303** (X5 fixed); a
bookkeeper 303; open the church 303; the give page then said "Online giving is not available
right now" because my script turns Giving on after opening (the guide's own order, Giving on
in step 6, is right); pretend card payment, thank-you page. The second officer's alerts
(`officer_granted`) were queued to the first officer and the contact address, as
`officer-changing.md` step 1 says. The account-change runbook: sign-in link after 48 s, step 1
done; **step 2 cannot be practised (Y12)**; step 3: proposed, "about to change" on the
settings page, the two "about to change" emails (officer, contact) after 237 s with stop links;
step 5: the stop link pressed, the change gone from the settings page. Not reached on real
clocks: the second officer signing in (24 hours), steps 4, 6, 7 (72 hours / 7 days).

### Y12 (LOW): `change-the-account.md` step 2 cannot be practised in practice mode

In practice mode each pretend account gets an id made from its own row
(`acct_PRACTICE<row>`), so pasting the same pretend key again is "a different account": it
became a 7-day `wait` change and the settings page said "about to change", where step 2 says
"it is used at once". Owner: `ops.trial` (the pretend processor should give the same account
id for the same key), or the runbook.

## Files

* `giving/tests/hardening_confirm3/conftest.py`: the earlier reviews' fixtures.
* `defect_owner.py` (Y1 to Y6, 9 tests) and `defect_db_login.py` (Y7, 1 test): fail today, not
  collected.
* `rerun_c2_db_login.py`, `rerun_c2_reset_and_stop.py`, `rerun_c2_clock_and_record.py`:
  CONFIRM-2's original `defect_*` files, unchanged, run by hand (6 tests: 4 pass, 2 "fail" by
  design changes explained above).
* `/tmp/confirm3-scratch/`: the install wrapper `g`, the harness `h/` (attack scripts `t_*.py`,
  outputs `out_*.json`, `practice_walk.log`, `practice_account.log`), the suite log
  `fullsuite.log`.
