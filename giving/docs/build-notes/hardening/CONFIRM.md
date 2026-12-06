# CONFIRM: the confirming review of the hardening fixes

**Reviewer:** confirming reviewer (attacker-minded, independent; wrote none of the fixes; finds
and reports, changed nothing in `src/`).
**Code:** `f155de01` ("join-A-B.md: LOW gaps closed and the final check result").
**Date:** 2026-12-06 (the test-mode install's clock was moved forward about three months).

## Summary

The technical walls the fixes added mostly hold when attacked head-on: the database now
refuses every direct write of the program's login that the reviews found (an account made
active, the policy, roles, changes, the contact address, the practice mark, the key checks,
the MACs); live keys are refused on every screen route tried; a wrong master key is refused
before anything happens; backups are complete or deleted; practice and real databases never
open each other; an error after a charge never charges twice; the ledger equals the
processor; the double-payment dead end is gone.

What does **not** hold is again the **governance** layer, by routes the fixes did not
consider:

| Severity | Count | New findings |
|---|---|---|
| BLOCKER | 0 | |
| HIGH | 3 | N1 the "second officer" can be approved by the officer who made the proposer (one human, about 4 days); N2 an officer disables or removes the other officers at once and nobody is told, then the money change is left to a 7-day wait only they can cancel; N3 the program's database login alone (no master key, no officer, no mailbox) forges officer sessions and silences every alert, and moves a church's money unseen |
| MEDIUM | 5 | N4 the database superuser without the master keys cuts the record with its MACs, unseen, and the next entry re-seals it; N5 "This was not me" blocks the answering giver's own card and stops their own monthly gift; N6 the operator adds officers silently to a new church before its first officer signs in; N7 the "read-only" backup login stops any job and freezes any church through advisory locks; N9 the practice walk-through and the install guide never turn Giving on, and other guide faults |
| LOW | 6 | N8 leaders' own gifts count as people in the totals they read; N10 operator touches with no record entry; N11 the waits run on the program's clock; N12 the global mail switch holds every alert while a change's time runs; N13 smaller CLI/guide faults (killed restore, key versions burned, partial key list); N14 after a redirect the program asks every repeating giver to give again on the new account |

Original findings: R2 11, R3 13, R4 34, 58 in all (tables below). **Fixed 42** (7 of them rest
on the builders' tests or a reading, not re-run: R2 F7, F8; R3 F10; R4 7, 9, 14, 20), **partly
11**, **not fixed 0**, **documented or left as placeholders only 5** (R2 F10, R3 F8, R4 31, 32,
33).

Tests kept under `giving/tests/hardening_confirm/`: 7 `defect_*.py` files (10 tests that
**fail today**, not collected; run each with `pytest tests/hardening_confirm/defect_<x>.py`)
and 2 `test_*.py` files (12 collected tests, attacks that held).

## How the system was stood up

* **PostgreSQL 16.15** of my own on `127.0.0.1:5641`, data under `/tmp/confirm-pg`, **password
  (scram) authentication** this time (R3 and R4 used `trust`). The test suite ran on a second
  cluster on port 5642 (`/tmp/confirm-pg-tests`, `trust`): the suite resets the shared roles'
  passwords on its cluster, which broke the running install the first time I pointed it there
  (`setup-database` again restored them; R4 finding 14's warning holds).
* **A fresh copy** (`git archive` of `f155de01` into `/tmp/confirm-scratch/fresh`), **a fresh
  virtualenv** exactly as `install.md` section 1 (`pip install --require-hashes --no-deps -r
  requirements.txt`, 4 s), the settings of section 2 (`/tmp/confirm-scratch/g` wraps them).
* **Production install** (`giving`): `setup-database`, `health` (ready: NO, as the guide says),
  `create-church test-church`, `invite-officer`, every operator command, `backup`,
  `restore-check`, `restore`, the key commands.
* **Practice install** (`giving_practice`, `GIVING_ENVIRONMENT=trial`): `trial.md` followed
  literally, `serve` on port 8648, the browser steps scripted over HTTP
  (`h/t_practice_walk.py`): sign-in link from the mail file, authenticator, profile, fund, the
  pretend processor's three buttons, open, give, "Pay with a pretend card", thank-you page,
  receipt in the mail file with `[PRACTICE]`.
* **Test-mode install driven by a separate fake processor** (`giving_t`), R3's approach
  reproduced: `GIVING_ENVIRONMENT=test`, the `FakeProviderRegistry` in its own process
  (`h/processor.py`), the real `python -m giving` (`serve`, `run-job`, every command) through
  `h/r3run.py` with an offset clock and optional SIGKILL around a processor call. Two
  churches, both onboarded through the officers' own screens. **One deviation, needed for any
  time travel:** as the owner I replaced `audit_future_allowance()` with 400 days on this
  database only (the migration's own comment invites a self-hoster to raise it); without that
  the moved program clock cannot write any audit entry.
* Nothing contacted an outside host; no email left the machine; no Stripe account was used.
  Scripts and outputs: `/tmp/confirm-scratch/h/` (`t_*.py`, `out_*.json`).

## Original findings: status now

"Seen" means re-run by the original steps against a running install, not by the builders'
tests.

### R2 (security list)

| # | Finding | Now | Evidence |
|---|---|---|---|
| F1 HIGH | operator `invite-officer` on a running church, nobody told | **Fixed** for a church with an active officer; **partly**: see N6 | seen: `invite-officer church-a` → exit 3 "officers invite officers" |
| F2 MED | policy writable by `giving_app` | **Fixed** | seen: `update tenant_settings set policy` → permission denied |
| F3 LOW | account made active by writing JSON | **Fixed** | seen: update and insert `status='active'` → "an account becomes active only through a confirmed change"; `activated_at` likewise |
| F4 HIGH | documented backup fails | **Fixed**; the login's rights: see N7 | seen: `backup` 47 tables, file 0600, second run refused (exit 3); a `pg_dump` that loses its tail → "FAILED", nothing kept; a backup during 300 concurrent writes → consistent; `restore-check` "result: ok" |
| F5 MED | one item's error blocks the day | **Fixed** | `test_confirm_poisoned_item.py`: an error **after** the money was taken, twelve times: one payment, the other schedule charged, failures counted, set aside, gift left `unknown` for a person |
| F6 MED | forward-dated entry locks the log | **Fixed** at the default allowance; see N11 | seen: `append_audit(now()+1 day)` → "cannot be dated in the future"; with the allowance raised (as the migration invites) a forward-dated entry inside it still locked church-b (500 on sign-in) until removed |
| F7 LOW | load-sensitive test | Fixed (join) | not re-run under load |
| F8 LOW | redundant layers untested | Fixed (join item 6) | builders' tests only |
| F9 LOW | restricted-key permission list | **Fixed** (docs) | `self-host/processor-key.md` read |
| F10 LOW | S7 one process | Documented (architecture) | unchanged by design |
| F11 LOW | smaller gaps | **Partly** | duplicate `Stripe-Signature` → 400 (seen); key reuse → HKDF labels (read); `verify-audit`/`checks` now write `operator.access` (seen); S20 signing, S18 scan scope, mutation testing still open (listed by fix B) |

### R3 (threat walk)

| # | Finding | Now | Evidence |
|---|---|---|---|
| F1 BLOCKER | one officer re-points the money at once, silently | **Partly** | a lone proposal now waits for an eligible second officer and 72 h, everyone told (seen); bypassed by N1 (sock proposes, maker approves: new account active after 24 h + 72 h, `out_sock_reverse.json`), N2 (other officers disabled silently, 7-day wait, `out_remove_then_wait.json`), N3 (database login only, `out_db_only.json`) |
| F2 HIGH | officer grants instant and silent | **Partly** | grants wait 24 h and alert every officer and the contact address (seen); the eligibility rule is one-directional (N1); removing or disabling an officer is still instant and silent (N2) |
| F3 HIGH | operator makes themselves officer | **Fixed** for running churches (seen, exit 3); **partly**: N6 (new church); recovery path after `reset-authenticator` is allowed and told (seen: contact address gets the reset alert, the operator notice and the cancel link) |
| F4 HIGH | unmatched payment dead end | **Fixed** | seen (`h/t_unmatched.py`): pay twice, refund, payout → both `resolved` `refund_seen`, payouts `matched`, `checks` 0 findings |
| F5 MED | deposit totals and sock gifts | **Partly** | card join and staff exclusion work (builders' tests and a control here); leaders are not staff (N8); bank amount and several cards remain (T23, plainly) |
| F6 MED | gifts in someone else's name | **Fixed**, with a new side effect N5 | seen: unconfirmed until answered; the not-mine page shows no amount; links refused at another church, with the other answer's MAC, with a made-up MAC, and twice (`test_confirm_held.py`) |
| F7 MED | superuser rewrites history | **Partly** | a changed entry is caught; cutting entries **with their MACs** is not, and the next entry re-seals it (N4, seen with `verify-audit`, `checks` and `restore-check`) |
| F8 LOW | "the church is told" = the operator's mail file | Documented (`configure.md`); unchanged in this build | |
| F9 LOW | several sign-in links at once | **Fixed** | seen: the older of two links → 404 |
| F10 LOW | fund-close answer not logged | Fixed (builders' test) | my run had no live repeating gift on the fund; the close went through and was logged |
| F11 LOW | no key permission list | **Fixed** (docs) | read |
| F12 LOW | active key not probed | **Fixed** | as R2 F3 |
| F13 LOW | right codes counted | **Fixed** | seen: six right step-ups in three minutes, all 303; whoever holds the mailbox can still lock the codes (documented) |

### R4 (documentation)

| # | Finding | Now | Evidence |
|---|---|---|---|
| 1 | backup fails | **Fixed** | seen |
| 2 | restore impossible | **Fixed** | seen: `restore` into a new name, existing names refused (exit 3), roles untouched; a killed restore leaves an empty database (N13) |
| 3 | no trial on the fake | **Partly** | practice mode works end to end, but its walk-through fails at step 7 as written (N9) |
| 4 | live key accepted | **Fixed** | seen: `rk_live_`, `sk_live_`, `pk_live_`, upper case, leading space, live mode with a test key, the pretend processor in live mode: all 400 with the Gate A reason |
| 5 | install step 2 before configure | **Fixed** | seen |
| 6 | wrong master key accepted | **Fixed** | seen: wrong key → exit 2 for `status` and `rotate-key`; see N13 for a new version |
| 7 | events catch-up "ok" while failing | Fixed (builders' test) | not re-run |
| 8 | officer sign-in address | **Partly** | `install.md` and runbooks give it; the CLI's "next:" line still says "on the church's page" |
| 9 | one church aborts `checks` | Fixed (builders' test) | not re-run |
| 10 | health ready while jobs fail | **Fixed** | seen: "ready: NO" with overdue jobs, exit 1 |
| 11 | mail file world-readable | **Fixed** | seen: both mail files 0600 |
| 12 | reset-authenticator id and identity | **Fixed** | seen: `list-users`; refused without `--identity-confirmed`; truthful output |
| 13 | key pages small gaps | **Fixed** | read; `status` lists slugs |
| 14 | dev set-up | Fixed (docs) | not re-run; the shared-roles warning bit me (above) |
| 15 | Monthly Check chain head | **Partly** | step 6 now matches the page; the page's "last weekly email" line is read back from the chain itself, which N4 can cut; only the email is a real anchor, and in this build it is in the operator's file |
| 16 | runbook screens | **Fixed** (read) | |
| 17 | processor-outage runbook | **Fixed** | exists |
| 18 | data-leak runbook | Fixed (read) | |
| 19 | off switches | **Fixed** | seen: church mail off still sends alerts and sign-in links; switch email says which and who |
| 20 | step-up after sign-in | Fixed (builders' test) | not re-run by hand |
| 21 | one-officer church | Docs fixed; program still opens with one officer (by decision) | |
| 22 | runbook small points | Fixed (read) | |
| 23 | permission text names a box | Fixed (builders' test) | |
| 24 | "three copies an hour" | **Fixed** | template reads "three copies a day" |
| 25 | "All of it goes to the church" | **Fixed** | gone from templates |
| 26 | raw codes | Fixed (join item 5) | not re-walked page by page |
| 27 | small wording | Fixed (read) | |
| 28 | Phase 0 pages | **Fixed** | read; but `security-model.md` now over-claims in two places (N3, N4) |
| 29 | ADRs | Fixed (read) | |
| 30 | Gate A missing | **Fixed** | every self-host page, every runbook, the user README, README, architecture, security model and release checklist carry it; `threat-model.md` does not (it is not a guide); no page claims readiness for real money |
| 31 | DCO | Documented (CONTRIBUTING) | history unchanged |
| 32 | security contact | Placeholder | maintainer to set |
| 33 | governance | Placeholder | maintainer to set |
| 34 | release, changelog | **Partly** | as fix B says |

## New findings

### N1 (HIGH): the officer who made the proposer can be its "second officer"

**What.** `officer_eligible` (migration 0009) refuses an approver whom the **proposer** invited
or gave a role in the last 30 days. It does not refuse the officer who invited the
**proposer**. So one person who has been an officer for 7 days makes a second account an
officer (24 hours, everyone told), proposes a processor account of their own **from the
second account**, and approves it **as themselves**. 72 hours later the gifts go there. The
same function decides privacy changes and **contact-address changes**, and an approved
contact change takes effect at once: so the same pair moves the contact address to the
attacker's own in 24 hours, after which every later alert reaches only them. The steward rule
checks both directions; this one checks one. The runbook says "A brand-new officer cannot
approve their inviter's change for a month", which is true, and silent about the reverse.

**Reproduce.** Running install: `h/t_sock_reverse.py` (church-a, one officer): sock invited 303,
24 h, sock proposes (`two_officer`), the maker approves, 72 h, `run-job apply_changes`: the
sock's account `active`, the old one `disabled`, the next gift (`$77.77`) on the new account.
Test: `pytest tests/hardening_confirm/defect_second_person.py -k maker` (fails: "approved").

**Owner:** migrations (`officer_eligible`: also refuse a candidate who invited or granted the
proposer a role within 30 days), `tenancy.admin` (same rule), runbook `officer-changing.md`.

### N2 (HIGH): officers removed or disabled at once and silently; the 7-day wait cannot be stopped

**What.** Any officer with a fresh code disables another officer ("for good") or removes their
officer role, at once. No alert code exists for it: nothing is queued for the other officers
or the contact address (only two `manage_users` entries in the record). The remaining officer
is then alone, so their account change is left to the **7-day wait**, which only an active
officer can cancel. The disabled officer cannot sign in (no link is sent to a disabled user);
the contact address is told of the proposal but has no way to cancel it; the operator cannot
add an officer while one is active, and only the off switch remains. Combined with a contact
change proposed at the same time, the money change's alerts go only to the attacker.

**Reproduce.** Running install: `h/t_remove_then_wait.py` (church-b: honest officer b2 of 31
days, eligible): b1 disables b2 (303; the only email queued is b1's own sign-in link), proposes
a new account (mode `wait`, 7 days), b2 asks for a link (none sent), 7 days, `apply_changes`:
the new account is active. Tests: `pytest tests/hardening_confirm/defect_second_person.py`
(the other two tests).

**Owner:** `authz.roles` (`remove_role`), `auth.service` (`disable_user`), `notify` (an alert to
every officer and the contact address), `tenancy` (removing an officer who could be the second
person should itself wait, or the contact address should be able to cancel a waiting change).

### N3 (HIGH): the program's database login alone moves a church's money and nobody is told

**What.** `security-model.md` says the operator cannot move a church's money: "Pointing a church
at another processor account needs two officers and a wait ... with every officer and the
contact address told". With **only `giving_app`'s password** (no master key, no officer, no
mailbox):

1. a session row is `sha256(token)`, unkeyed: a row written with a token the writer chose is a
   signed-in, code-confirmed, stepped-up officer session;
2. through the screens, the program itself seals the attacker's key and proposes the change; a
   second forged session (another eligible officer) approves it;
3. `giving_app` may move a queued email to `sent` (the outbox guard allows it), so no alert
   is ever written;
4. 72 hours later the job applies it. The record names the two officers as the actors.

The same login can also mark unconfirmed gift claims confirmed and set `job_state`. The
database cannot know which human is acting: whatever holds the program's login can be any
officer.

**Reproduce.** Running install: `h/t_db_only.py`: forged session opens the church home (200),
key added, proposal, approval by a forged second session, three batches of alerts hushed, 72 h,
`apply_changes`; the new account `active`, **no line about it in the mail file**. Tests:
`pytest tests/hardening_confirm/defect_db_login.py` (2 tests fail).

**Owner:** `auth` (key the stored token hash with a key derived from the master key, so the
database alone cannot mint a session; this closes step 1), `notify`/`db` (an alert cannot be
protected from a writer of the database: say so), `docs/security-model.md` (the operator's list
must say: anyone with the program's database login, with or without the master keys, can act
as any officer and suppress every email).

### N4 (MEDIUM): cutting the record together with its MACs is not seen, and is re-sealed

**What.** The verifier accepts an entry with no MAC (database functions write entries with
none). The database superuser, **without the master keys**, deletes entries from `n` on **and
their MACs**: `verify-audit`, the daily `audit_chain` check and `restore-check` all say ok
("keyed MACs right through entry n-1"), and the program's next ordinary entry gets a MAC that
vouches, through the chain, for the cut record. `security-model.md` says "Change the record
... but not unseen. ... Someone with both the database and the master key could still rebuild
it": the database alone is enough. T25 says "the MACs removed together with a rebuilt chain";
this is a partial removal with no rebuild at all.

**Reproduce.** `psql -U postgres -v from=43 -f h/t_audit_cut.sql` (church-a: the 8 entries of
the N3 attack and their 5 MACs deleted), then `verify-audit church-a`: "ok, 43 entries checked,
keyed MACs right through entry 43" (its own `operator.access` entry sealed the cut); then a
backup and `restore-check`: "result: ok", "keyed MACs vouch for 165 of them". Test:
`pytest tests/hardening_confirm/defect_audit_cut.py`.

**Owner:** `audit` (an entry of an action only `AuditWriter` writes, with no MAC, is a fault;
keep a MAC count or the highest MAC'd number outside the chain, for example in the weekly
email), `docs/security-model.md`, T25.

### N5 (MEDIUM): "This was not me" blocks the giver's own card

**What.** A giver who gives signed out (the ordinary way) has every gift unconfirmed until they
answer. "This was not me" on **any** gift blocks every saved method of that giver that no
**confirmed** gift uses (`web/routes/claims.py`, `_UNCLAIMED_METHODS`): their own card, saved
with their own unconfirmed monthly gift, too. An outsider who gives $5 once under the
giver's address makes the giver, by doing exactly what the receipt asks, stop their own
monthly gift. The outsider's one-time gift saved no method at all.

**Reproduce.** Running install: `h/t_not_mine.py` then `h/t_not_mine2.py` (church-b): Vera's
$20 monthly (card 4242, claim unconfirmed), an outsider's $5 under her address, Vera presses
"This was not me" on the $5 receipt: her schedule's card `blocked`; a month later her schedule
is `blocked`, she gets `payment_method_blocked`, the officers `gift_skipped`. Test: `pytest
tests/hardening_confirm/defect_not_mine.py`.

**Owner:** `web.routes.claims` (block only the method of the disowned gift or schedule).

### N6 (MEDIUM): the operator's silent officers in a new church

**What.** `invite-officer` is refused only while the church has an **active** officer. A new
church's first officer stays `invited` until they sign in and set up their authenticator, so
in that window the operator may run `invite-officer` again, for themselves. That officer starts
after 72 hours, but the church has no contact address yet and no active officer: **nothing is
queued for anyone**, and the command prints "the church's contact address was told and can
cancel it". Once the real officer is in, the operator's officer is a full officer, eligible as
the second person on the real officer's changes (and the real officer on theirs) after 7 days.
The same holds after a `reset-authenticator` of the only officer (that path is told, seen).

**Reproduce.** Production install: `create-church test-church`, `invite-officer` twice: both
officers, the second effective in 72 hours, `outbox_emails` empty. Test: `pytest
tests/hardening_confirm/defect_operator.py`.

**Owner:** `ops.commands` / migration `role_grant` (count invited officers, or refuse a second
operator officer before any officer has signed in), the CLI's message (say who was told).

### N7 (MEDIUM): the "read-only" backup login stops jobs and freezes churches

**What.** PostgreSQL lets every login run `pg_advisory_lock`, and the program's locks have
fixed, published names. Holding `giving.ops.job:<job>` stops that job for every church
(`run-job outbox` and `run-job apply_changes` print "another runner has this job; nothing done"
and exit 1, which looks like a slow previous run); holding `giving.audit_log:<church>` blocks
every audited action of that church with no time limit (`verify-audit` hung until killed; every
sign-in, setting and gift record waits, and the web pool drains). `backup-restore.md` says the
login "may read every row ... and nothing else". (The program's own login can do the same;
that one is trusted.)

**Reproduce.** `psql -U giving_backup -c "select pg_advisory_lock(hashtextextended('giving.ops.job:outbox', 0)); select pg_sleep(20)"` and `run-job outbox`; the same with `giving.audit_log:<church id>` and `verify-audit test-church`. Test: `pytest tests/hardening_confirm/defect_backup_login.py`.

**Owner:** `db/bootstrap.py` (revoke `EXECUTE` on the advisory-lock functions from `PUBLIC` and
grant them to the program's and owner's logins; a `lock_timeout` on the audit lock), the guide.

### N8 (LOW): leaders' own gifts count as people in the totals they read

**What.** Leaders (and reviewers, when enabled) see totals by default, but `authz.people`
counts only officers, stewards and bookkeepers as the church's own. A leader who gives under
their own address with two real givers makes a k = 3 snapshot publish; the leader subtracts
their gift and learns the other two's sum. T23's residuals name officers only.

**Reproduce.** `pytest tests/hardening_confirm/defect_small_group.py` (the officer control
passes; the leader test fails: one snapshot published).

**Owner:** `authz.people` (every role that may read totals), T23.

### N9 (MEDIUM, documentation): guides that fail or mislead when followed

* **`trial.md` step 6-7 and `install.md` step 7 never turn Giving on.** A new church's giving
  switch is off; after "open the church" the give page answers 503 "Online giving is not
  available right now". The walk-through fails at step 7 as written; only after turning
  **Giving** on in **Off switches** (not in the guide) did the pretend payment work. (MEDIUM)
* **Statements leave out unconfirmed gifts with no word.** A giver who gave signed out and never
  pressed "confirm" gets a year-end statement (a tax document) missing those gifts; the
  statement does not say so, and neither `year-end.md` nor `send-statement-again.md` tells the
  steward why a statement is short or what to tell the giver. (MEDIUM; the join noted it as
  not built.)
* `officer-changing.md`: "A brand-new officer cannot approve their inviter's change" (true) but
  not the reverse (N1); step 3 "Remove the leaving officer's roles, then disable" does it with
  nobody told (N2); "When the church has no officer left ... the contact address (and any
  officer) gets an email at once" is false in a new church (N6). (LOW)
* `trial.md`: the sign-in link "arrives within a minute": the outbox runs every 5 minutes (99 s
  and 270 s here); "Within a day of pretend time" is a real day. (LOW)
* `security-model.md`: the two over-claims of N3 and N4. (counted there)

### N10 (LOW): operator touches with no entry in the church's record

`rotate-key SLUG --resume` (opens and re-seals every sealed value of the church), `run-job
JOB SLUG` and `run-scheduler SLUG` (charges, mail, statements), `backup` and `restore-check`
(every sealed value of every church opened in a scratch copy) write no `operator.access`.
Seen with `h/t_operator_touch.sh`. Everything else did. (And anyone with the master keys and
the database leaves no entry by working outside the commands: inherent.)

### N11 (LOW): the waits run on the program's clock

`church_change_apply`, the approval and the 24-hour and 7-day rules compare times the program
passes in; the database bounds them only by `audit_future_allowance()` (5 minutes), which the
migration's comment invites a self-hoster to raise "whose program clock runs ahead". Raised to
a day, a job runner whose clock is a day fast applies a 72-hour change after 48; and R2 F6
returns inside the raised allowance (seen: forward-dated entries within a raised allowance
made church-b's sign-in answer 500). Compare with `clock_timestamp()` in the change functions,
and remove the invitation.

### N12 (LOW): the global mail switch holds every alert while a change's time runs

`switch global mail off` stops every officer alert, sign-in link and operator notice for every
church (recorded as `switch.global` in each record). The change-applying job does not wait for
mail: a 72-hour change approved while mail is off takes effect before anyone is told. Operator
power and recorded, but the wait is meant to give people time to object: pause the clocks
while outgoing mail is off.

### N13 (LOW): smaller command and guide faults

* A `restore` killed part-way leaves an empty database of that name; `restore` then refuses the
  name and `health` on it ends in a Python traceback (`relation "installation" does not
  exist`). `backup-restore.md` does not say to drop it.
* A master-key version is accepted the first time it is seen whatever it is (seen: a random
  version 3 accepted and its check value stored for good, append-only); `keys.md` says "a
  mistyped key during ... a key change cannot wrap a church's new keys under it", which holds
  only from the second start. Say to start once with the password manager's copy before
  `rewrap-keys`.
* The start-up key check looks at churches that take mail only: with the key that wraps a
  **pending** church's keys left out, commands start and then fail on that church with "this
  vault cannot open that data key".
* An operator command whose clock is behind the church's newest entry ends in a traceback
  ("cannot be dated before the church's latest entry"), not a plain refusal.

### N14 (LOW, design note): a successful redirect recruits every repeating giver

When an account change takes effect, every repeating giver gets "please set up your repeating
gift again on the church's giving page", which now pays the new account. After N1, N2 or N3
the program itself asks every regular giver to re-enter their card for the attacker's account.

## Attacks that held (beyond the table)

* **Money:** a crash of the job runner (SIGKILL before and after the probe) while an account
  change takes effect: applied once, one `schedule_paused` per schedule, three `account_changed`
  alerts (`h/t_crash_apply.py`); the ledger equals the processor for every account of both
  churches, no gift with two succeeded attempts (`h/t_ledger_vs_processor.py`, after the jobs
  caught up a payment whose events were never delivered); one charge per gift with an error
  after the charge (`test_confirm_poisoned_item.py`).
* **Direct SQL as the program's login:** user roles, `church_changes`, `church_change_apply`
  early, the contact address (change or remove), the policy, an active account, `activated_at`,
  the MACs, the practice mark, the key checks, undoing a "not mine": all refused
  (`h/t_sql_app.sql`, `test_confirm_held.py`).
* **Backup login:** no temp tables, no writes, no definer functions, cannot cancel the
  program's queries.
* **Practice and real:** a practice database refused by `production`, `development` and `test`;
  a real database and a restored real copy refused by `trial`; the pretend payment page 404
  outside practice mode; `run-due`, `checks` refused in practice mode.
* **Live keys:** every spelling tried on the screen refused with the Gate A reason.
* **Keys:** wrong key refused before `rotate-key`; `2,1` and `1,2` orders both fine;
  `rewrap-keys` 5 then 0.
* **Webhook:** two `Stripe-Signature` headers → 400.
* **Operator:** `invite-officer` refused on running churches; `reset-authenticator` refused
  without `--identity-confirmed`; the reset-then-invite recovery path tells the contact address
  three times.

## What is inherent (plainly, for the church's owner)

* **Whoever runs the server can read everything.** With the master key and the database, the
  operator can open every name and email and read every gift. No software stops that; only
  their conduct, the law, and choosing someone you trust (or running your own copy) do.
* **Whoever holds the program's database password can act as any officer** (N3) and stop any
  email. The two-officer rule and the waits protect against one officer acting alone through
  the screens; they cannot protect against the computer the program runs on. Keying sessions
  (N3's fix) makes the database password alone not enough, but the master key plus the database
  is always enough.
* **In this build every email lands in a file on the server.** "The church is told" means the
  operator passes it on. Until real email exists, the operator can read every sign-in link and
  every alert, and can simply not pass them on.
* **One person who controls a church's only two officer accounts and its contact address is
  that church.** The rules make it slow (days) and loud (emails), not impossible: a church
  should have two real, independent officers and a contact address read by someone else (a
  board member).
* **A bank deposit's amount is on the bank statement**, so a deposit holding one gift shows it.
* **Anyone with a login to the church's Stripe account sees every giver.**
* **Someone who controls a giver's mailbox is that giver** (sign-in links, "confirm", "not mine").
* **Stripe's own behaviour** (account ids, fingerprints, live mode, permissions) was never seen:
  everything here ran on a pretend processor.

## What I could not try

* Anything against real Stripe: whether a key's account id can be made to look like the church's
  ("same account" changes), fingerprints, a test account turning live, restricted-key
  permissions (`verify-with-stripe.md`).
* Real email: bounces, an officer with an unreachable address, mail bombing at scale (the give
  page limits starts per network address, not per recipient address; each receipt costs the
  sender a gift; not run).
* An HTTPS proxy in front; a browser (every step was scripted HTTP).
* The approve/cancel and propose/propose races under load (the row locks and the unique index
  were read, not raced); the join's 22 open race gaps.
* `trial.md` step 8 (a pretend payout needs a real day) and step 9.
* The whole suite: only `tests/e2e`, `tests/separation`, `tests/tenancy`, `tests/crash`,
  `tests/hardening_r2`, `tests/hardening_r3`, `tests/web`, `tests/ops` were re-run (results below).
* R4 7, 9, 14, 20 by hand; the record page read word by word (R4 26).
* An interrupted migration (no pending migration exists).

## Regression sweep

On `f155de01`, cluster on port 5642, four processes: `tests/e2e` 58 passed; `tests/separation`
and `tests/tenancy` 95 passed; `tests/crash`, `tests/hardening_r2` and `tests/hardening_r3` 77
passed; `tests/web` and `tests/ops` 539 passed. Nothing failed. `tests/hardening_confirm`: 12 collected tests
pass; the 10 `defect_*` tests fail, each for its finding (the one control in `defect_small_group.py` passes).

## Files

* `giving/tests/hardening_confirm/conftest.py`: fixtures (the site, a superuser without the
  keys, proposing an account, reading alerts).
* `defect_second_person.py` (N1, N2: 3 tests), `defect_db_login.py` (N3: 2),
  `defect_audit_cut.py` (N4), `defect_not_mine.py` (N5), `defect_operator.py` (N6),
  `defect_backup_login.py` (N7), `defect_small_group.py` (N8, with its passing control): fail
  today, not collected.
* `test_confirm_held.py`, `test_confirm_poisoned_item.py`: attacks that held (collected).
* `/tmp/confirm-scratch/`: the install wrapper `g`, the harness `h/` (`r3run.py`,
  `processor.py`, `r3client.py`, `webctl.sh`, `practice_serve.sh`), every attack script `h/t_*`
  and its output `h/out_*.json`, the backups, the logs `reg-*.log`.
