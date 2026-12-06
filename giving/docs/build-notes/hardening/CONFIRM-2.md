# CONFIRM-2: the second confirming review of the hardening fixes

**Reviewer:** second confirming reviewer (attacker-minded, independent; wrote none of the
fixes; finds and reports, changed nothing in `src/`).
**Code:** `6d2c2958` ("Hand-back note of the fixes after the confirming review").
**Date:** 2026-12-06 (the test-mode install's clocks, program and database, were moved
forward about six months).

## Summary

The single question: **by any route, can gifts be made to land in a different processor
account, or a church's contact address or officers be changed, without the church's real
contact address and real officers being told in time to stop it?**

**Yes.** On a running install, with **only the program's database login** (no master key, no
officer, no mailbox of the church), church-a's gifts were moved to an account of the
attacker's and **no officer and no contact address received any email before it took
effect** (X2). The pieces: a session can still be forged, by moving the keyed MAC of a token
the attacker legitimately holds (their own giver session, from any church on the install) onto
an officer's row (X1); and a change's wait is satisfied by one outbox row the attacker writes
first, addressed to themselves with sealed values copied from other rows of the same church,
which the real sender really sends (X2). The job then writes the activation MAC itself and the
next gift lands on the attacker's account. The database owner and superuser can do the same
(and more, X6), so the security model's "cannot make gifts flow to another account" is false
for both.

Through the screens, **one officer** still cannot move the money unseen in the way N1 and N2
did, but: resetting the other officer's authenticator is instant and silent and takes them out
of every later alert (X3), and **anyone** can make every stop link of a church answer "Please
wait a little" by posting 100 made-up stop tokens an hour from ten addresses (X4). Together,
one officer of a church with a second, honest, eligible officer moved the money in 7 days; the
contact address was emailed but its stop link was refused, and the other officer was never
emailed (`t_reset_bypass.py`).

And a functional regression the suite cannot see: with real clocks **no officer can invite an
officer** (X5). The suite's `db_now()` follows its fake clock, which hides it; practice mode,
followed literally, refuses the second officer of `trial.md` step 6.

| Severity | Count | New findings |
|---|---|---|
| BLOCKER | 1 | X2 the program's database login alone moves a church's gifts and nobody is told before (also the owner, the superuser, the operator without the master keys) |
| HIGH | 4 | X1 sessions forged by moving a token's MAC (any church's giver token); X3 "reset authenticator" takes the other officer out of the loop at once and silently; X4 anyone blocks every stop link of a church by filling its rate limit; X5 officers can never invite officers on a real server |
| MEDIUM | 2 | X6 record entries the database writes (change.proposed, cancelled, stopped, applied, role.granted) at the tail are covered by no anchor: cut unseen, and what they record undone; X7 whoever reads the contact address can veto every change of it and of the account forever, with no recovery path |
| LOW | 4 | X8 dropping the lowest master key kills every outstanding stop link (and sign-in, claim, cancel links); X9 the backup login can lift its own time limits and hold locks that stall `migrate`; X10 guide faults; X11 a table the backup login cannot read ends `backup` in a traceback |

Original findings N1 to N14: **fixed 8** (N1, N6, N8, N10, N11, N12, N13, N14; N8 and parts of
N13 on the builders' tests), **partly 5** (N2, N4, N5, N7, N9), **not fixed 1** (N3).

Full suite (`bash scripts/check.sh`, own cluster on port 5662): see **Regression** below.

## How the system was stood up

* **PostgreSQL 16.15** of my own on `127.0.0.1:5661` (`/tmp/confirm2-pg`, scram passwords);
  the suite on a second cluster on 5662 (`/tmp/confirm2-pg2`, trust). Nothing contacted an
  outside host (`pip-audit`, which needs PyPI, was replaced by a stub in a wrapper virtualenv:
  `/tmp/confirm2-scratch/venvwrap`; every other step of `check.sh` ran as written); no email
  left the machine; no Stripe account was used.
* **A fresh copy** (`git archive 6d2c295 giving`, `/tmp/confirm2-scratch/fresh`), **a fresh
  virtualenv** exactly as `install.md` section 1 (3 s), the settings of section 2 in
  `/tmp/confirm2-scratch/g`.
* **Production install** (`giving`): `setup-database` (12 migrations, backup login made),
  `health` (ready: NO, exit 1, as the guide says), `create-church test-church ...
  --contact-email`, `invite-officer` (told: nobody), a second `invite-officer` (refused, exit
  3), `create-church` with the operator's address in any case (refused).
* **Practice install** (`giving_practice`, `GIVING_ENVIRONMENT=trial`): `trial.md` steps 1-7
  literally, `serve` on port 8668, the browser steps scripted over HTTP with **real clocks**
  (`h/t_practice_walk.py`): link arrived after 300 s, authenticator, profile, fund, the pretend
  processor's three buttons, **"Invite a second officer": 400** (X5), a bookkeeper: 303, open,
  give, "Pay with a pretend card", thank-you page, receipt with `[PRACTICE]` (267 s).
* **Test-mode install with the fake processor in its own process** (`giving_t`): the first
  review's harness (`h/processor.py`, `h/r3run.py`, `h/r3client.py`) with paths and ports
  changed. Three churches (church-a, church-b, church-c), each created with the CLI and set up
  by its officer on the screens (profile, key, secret, "use it", funds, open, giving on).
  **Deviation, needed to move time now that the waits use the database's clock:** as the
  database owner on `giving_t` only, `db_now()` returns `clock_timestamp()` plus the harness's
  offset (`h/clock.sql`), and `audit_future_allowance()` is 400 days (as the first review did).
  Because of X5, `db_now()` there also runs **5 seconds behind** the program's clock;
  otherwise no officer could be invited.
* Scripts and outputs: `/tmp/confirm2-scratch/h/` (`t_*.py`, `t_*.sql`, `out_*.json`).

## Original findings N1 to N14: status now

"Seen" means re-run against a running install by the original steps.

| # | Finding | Now | Evidence |
|---|---|---|---|
| N1 HIGH | the maker approves the sock's proposal | **Fixed** | seen (`t_original.py`, church-c): the sock's proposal is left to `wait` (the maker is linked); the maker's "approve" answers 400 "That change can no..."; the change stays `pending`, `approved_by` null |
| N2 HIGH | other officers removed or disabled at once and silently | **Partly** | seen: "disable" now opens an `officer_removal` change; `officer_removal_proposed` queued to both officers and the contact address with stop links; the subject's stop link cancelled it; direct SQL disable refused. **Bypassed by "reset authenticator"** (X3) |
| N3 HIGH | the database login alone moves the money, nobody told | **Not fixed** | original step 1 (a row with `sha256(token)`) is refused (404, seen). But X1 forges a stepped-up officer session another way, and X2 moves the money with nobody told, with the program's own activation MAC |
| N4 MED | cutting the record with its MACs | **Partly** | cut of MACed entries caught (builders' tests; `verify-audit --expect-head/--expect-count` seen working, a wrong fingerprint answers "DIFFERS", exit 1). **Entries the database's functions write at the tail are not covered** (X6, seen). The kept-old-anchor case is uncaught by any digest older than the anchor (seen; inherent, documented) |
| N5 MED | "This was not me" blocks the giver's own card | **Fixed** (builders' tests) | Manage My Giving seen: "Is this yours? Someone gave these gifts using your email address. Until you say they are yours, they are not on your statement", the gift listed with both answers. The statement's line not seen live (`statements_year` skipped outside its season); builders' test |
| N6 MED | operator's silent officers in a new church | **Fixed** | seen: second `invite-officer` on a new church refused, exit 3 |
| N7 MED | backup login holds advisory locks | **Partly** | seen: every `pg_advisory*` refused to `giving_backup`, no temp tables, no writes, no change functions. But its time limits are only defaults it may lift itself (X9) |
| N8 LOW | leaders' gifts count as people | **Fixed** (builders' test, in the full suite) | |
| N9 MED | guides that fail | **Partly** | switches step added to `trial.md` and `install.md` (read); `trial.md` step 6 and `install.md` 4.6 "invite a second officer" fail with real clocks (X5); other faults (X10) |
| N10 LOW | operator touches with no record | **Fixed** | seen: `backup` and `restore-check` "recorded in each church's record: 3 churches"; `run-job` and `verify-audit` write `operator.access` |
| N11 LOW | waits on the program's clock | **Fixed** in the program | seen: a program clock ahead does nothing; but the owner login can replace `db_now()` (I did, `h/clock.sql`); and X5 |
| N12 LOW | global mail switch holds alerts while the wait runs | **Fixed** | seen (`t_n12.py`): mail off 12 days, no delivery, still `pending`; mail on, 6 days `pending`, 7 days `applied` |
| N13 LOW | small CLI faults | **Fixed** (partly re-run) | seen: a new master key version refused until `confirm-master-key`, a wrong version 1 refused; restore under its own name on the builders' tests |
| N14 LOW | a redirect recruits every repeating giver | **Fixed** | seen (`t_pause.py`): after a change, the monthly gift `paused`, its card `blocked`, the giver's notice queued for 7 days later, 40 days of the scheduler made no attempt on the new account |

## New findings

### X2 (BLOCKER): the program's database login alone moves the gifts; nobody is told before

**What.** A change's wait starts when `church_change_announced_at` finds, for each of its alert
codes, that every outbox row whose key starts with `officer_alert:<code>:<change>:` has a
delivery and that one of them ends in `:contact`. The change-applying job queues the real
alerts only when **no** row with that prefix exists (`tenancy/changes.py`, `_announce`,
`_QUEUED`). The program's login may insert outbox rows, and a sealed value is bound to the
church and its purpose only, not to its row: the recipient and parameters of any row of the
same church can be copied into a new one. The sender sends to whatever the row's sealed
recipient is and records a real delivery MAC over (row, key, time), not the address. So:

1. (X1) a forged officer session adds the attacker's key on the settings screen and presses
   "use it" (the program checks the key); as `giving_app` the program's proposal is cancelled
   and its two alerts marked sent before the outbox job runs (or the job is held off with its
   advisory lock, which `giving_app` may take);
2. in one transaction as `giving_app`: `church_change_propose('processor_account', 'wait',
   <officer>, ...)` and one outbox row `officer_alert:account_change_proposed:<change>:contact`
   with `recipient_sealed` copied from a row addressed to the attacker (a receipt or sign-in
   link they got as a giver) and `params_sealed` from any officer alert;
3. the ordinary jobs run: the job sees a row with the prefix and queues nothing; the sender
   sends it to the attacker with a real MAC; 7 days later the job re-probes the key, applies
   the change, **writes the activation MAC** and pauses the repeating gifts.

Rows for `account_changed` and `account_change_complete` pre-written the same way (with the
local date in the key) silence the after-the-fact notices too; in my run I left out the date,
so the officer and the contact address were emailed "has changed" **after** it happened.

**Reproduce.** Running install: `h/t_transplant.py church-b church-a` then
`h/t_untold_redirect.py` (`out_untold_redirect.json`): the attacker's account `active`, the
old `disabled`, one activation row, the change `applied`, the next gift ($88.88) on the
attacker's account and recorded `succeeded` (the ledger equals the processor); the mail file
since the start holds five emails to `m***` (the attacker) and two to `o***`, both "has
changed", sent after it took effect. Test: `pytest
tests/hardening_confirm2/defect_db_login.py -k itself` (fails: "the attacker's account is
active and the only alert row was ['contact']").

**Also:** the owner and the superuser can do all of this, and more: replace `db_now()` (the
wait is over at once; I replaced it for the harness), or put a cancelled or stopped change
back to `pending` (X6). The operator without the master keys cannot run a command, but with
the database's superuser password this is all theirs.

**Owner:** `notify` (bind the delivery MAC to the recipient: the MAC should cover the address
the row was queued for, and the job should check, for each officer and the contact address,
that a delivered row exists **to that person's current address**, rather than "some row with
the prefix"); `tenancy.changes` (`_announce` must queue for every recipient that has no
delivered row to their own address, not skip when any row exists); `db` (the sealed recipient
should be bound to the row it was sealed for: purpose plus row id or dedupe key as associated
data); `docs/security-model.md` (the "database login" and "superuser" paragraphs).

### X1 (HIGH): an officer session forged by moving a token's MAC

**What.** `token_mac(vault, token)` is an HMAC of the token alone (`auth/tokens.py`), the same
for sessions, sign-in links and stop links, for every church. The program's login may delete
and insert `sessions` rows. A giver session the attacker legitimately holds (give once, ask
for a link, at **any** church of the install) has its MAC moved onto a new row naming an
officer of another church, code confirmed and stepped up: the giver's own cookie is then that
officer's session.

**Reproduce.** `h/t_transplant.py church-b church-a`: giver session at church-b 200; after the
move, `/c/church-a/church` 200 and the settings page with the processor form. Test: `pytest
tests/hardening_confirm2/defect_db_login.py -k moved` (fails).

**Owner:** `auth` (the MAC must cover what the row says: church, subject kind and id, the kind
of token; or the row must carry its own MAC over those), `docs/security-model.md`.

### X3 (HIGH): "Reset authenticator" takes the other officer out of the loop at once and silently

**What.** Removing or disabling an officer now waits 24 hours with everyone told (N2), but an
officer's reset of another officer's authenticator (People and roles, "reset", `something-
looks-wrong.md` step 3 recommends it) is at once and sets them `invited`. Then: (a) nobody is
eligible to approve, so the resetting officer's account change is left to the 7-day wait;
(b) alerts go to *active* officers only (`notify/repository.active_officers`), so the reset
officer gets no email and no stop link of the change; (c) the `authenticator_reset` alert
itself goes to active officers only: the one row queued was the resetting officer's own; the
reset officer and the contact address are not told. The reset also links the two in the
record (`officers_related`), so for 90 days the reset officer cannot approve the other's
changes even after setting up again.

**Reproduce.** `h/t_reset_bypass.py` (church-b; b2 invited by b1 and an officer for 91 days,
so eligible): b1 resets b2 (303, b2 `invited`; the only reset alert row is b1's); b1 adds a
key and presses "use it": mode `wait`; the proposal's alert rows: b1 and `contact` only; 7
days later the new account is `active`; `outbox_emails` for that change addressed to b2: 0.
Test: `pytest tests/hardening_confirm2/defect_reset_and_stop.py -k reset` (fails).

**Owner:** `auth.service.reset_authenticator` / `notify` (tell the reset person and the
contact address; keep a reset officer among the recipients of change alerts), `tenancy`
(treat a reset of another officer like a removal for the change rules: 14-day wait, former
officers told), the runbook.

### X4 (HIGH): anyone can make every stop link of a church answer "too many tries"

**What.** `POST /c/<church>/stop/<token>` counts the post against the church's limit (100 an
hour) **before** looking at the token, whatever the token is (`web/routes/stop.py`). Ten
addresses (an IPv6 /64 each: anyone with a /48 has 65,536), ten made-up tokens each, fill it;
every real stop link of that church, the contact address's included, then answers 429 "Please
wait a little" for the hour, and again each hour the posts are repeated, for the whole wait.
The contact address (not an officer) has no other way to stop a change. The officers can
still cancel on the screen, which helps only if they are honest, active and reading their
mail (see X3).

**Reproduce.** `h/t_reset_bypass.py` step 4: `flood_codes {200: 100}`, then the contact's own
link: 429, change still `pending`; an officer's link: 429. Test: `pytest
tests/hardening_confirm2/defect_reset_and_stop.py -k contact` (fails).

**Owner:** `web.routes.stop` (count against the church limit only posts whose token is real
for that church, or drop the church limit and keep the per-address one; a real token must
always work).

### X5 (HIGH): officers can never invite officers on a real server

**What.** `role_grant` (0012) refuses a new officer whose start is less than 24 hours after
`greatest(p_at, db_now())`. The program sets the start to exactly `at + 24 hours`
(`authz/roles.py`), `at` being read when the request began. On a real server `db_now()` is
read later (the request's own time, plus any clock difference), so every officer an officer
invites is refused: "a new officer takes effect after 24 hours". The suite never sees it:
its `db_now()` is the fake clock, equal to `at`. The screen then says "A steward role starts
24 hours after another officer grants it" (the wrong role). Consequences: no church can get a
second officer; every account change of every church is left to the 7-day wait; the
officer-changing runbook, `install.md` 4.6 and `trial.md` step 6 cannot be done.

**Reproduce.** Practice mode, real clocks, `trial.md` step 6 (`h/t_practice_walk.py`):
"invite a second officer (People screen) 400 ... That change was not accepted"; a bookkeeper
303. In SQL on the practice database as `giving_app`: `select role_grant(<user>, 'officer',
<officer>, 'user', <officer>, now() + interval '24 hours', now())` raises. Test: `pytest
tests/hardening_confirm2/defect_clock_and_record.py -k invite` (fails).

**Owner:** `authz.roles` (compute the start in the database: `greatest(at, db_now()) + 24
hours`, or let `role_grant` set it), the same for the operator's 72 hours; a test with a
`db_now()` that runs a moment after the program's clock.

### X6 (MEDIUM): the tail of entries the database writes is covered by no anchor

**What.** The anchor (N4's fix) moves with each entry the program writes with a MAC. Entries
the database's own functions write have no MAC by design: `change.proposed`,
`change.approved`, `change.cancelled`, `change.stopped`, `change.applied`, `role.granted`,
`role.removed`. Those after the newest MACed entry are covered by nothing. The superuser,
**without the master keys**, cuts them and undoes what they record; `verify-audit` says ok
and its own `operator.access` entry then seals the cut. Here an officer's cancel of an officer
removal was cut and the removal put back to `pending`: the job applied it, and the officer was
disabled, although everyone had been emailed that it was stopped.

**Reproduce.** `psql -U postgres -f h/t_audit_tail2.sql` (church-c): the cancel is entry 56;
after the cut `verify-audit church-c`: "ok, 56 entries checked, keyed MACs right through entry
56"; then `t_pause.py`: the removal `applied`, the officer `disabled`. Test: `pytest
tests/hardening_confirm2/defect_clock_and_record.py -k cut` (fails). (Within the digest's week
`--expect-head` cannot see it either.)

**Owner:** `audit` (anchor every entry, or have the program MAC the database's entries when it
next writes, before any verifier's own entry), `docs/security-model.md`.

### X7 (MEDIUM): whoever reads the contact address can veto it, and every account change, forever

**What.** Every change of the contact address is announced to the **old** address with a stop
link, and every account change to the contact address with one. Whoever controls that
mailbox (a hijacked board member's account, a former board member, the operator who typed
it) stops every attempt to replace it and every account change, indefinitely, with no
recovery path in the runbooks. A removed officer can do the same for 30 days. Read and
reasoned from the stop mechanics seen in N2, X4; not run as a separate attack.

**Owner:** governance decision (lead); `runbooks/officer-changing.md` (a recovery path).

### X8 (LOW): dropping the lowest master key kills every outstanding stop link

The service MAC key is derived from the **lowest** master key version (`vault/local.py`).
`keys.md` step 3 says dropping it "also resets the counters kept across churches ..., which is
harmless". It also ends every session, sign-in link, "Stop this change" link, "This is mine /
This was not me" link and the contact address's "Cancel the new officer" link: a change in its
wait can then be stopped only on the screens. Read, not run. Owner: `keys.md` (say so; drop a
version only with no change open), or derive the service key per version and accept all.

### X9 (LOW): the backup login lifts its own limits

`giving_backup`'s `statement_timeout`, `idle_in_transaction_session_timeout`, `lock_timeout` and
`default_transaction_read_only` are role defaults: seen, `set statement_timeout = 0` and `set
idle_in_transaction_session_timeout = 0` are accepted, and `lock table audit_log in access
share mode` is granted: held open, that stalls `migrate` (any `alter table`) without end.
Writes are still refused (seen). Owner: `db/bootstrap.py`, `backup-restore.md`.

### X10 (LOW): guide faults found by following them

* `trial.md` step 6, `install.md` 4.6, `runbooks/officer-changing.md` step 1: inviting an
  officer fails (X5); the refusal speaks of a steward.
* `runbooks/monthly-check.md`: two steps numbered 7.
* `install.md` 4.3: "fills in the church's profile ..., including a contact address": the
  address is already set by `create-church`; a different one there becomes a 7-day change.
* `runbooks/something-looks-wrong.md` step 3 recommends resetting authenticators "at once"
  without saying the reset officer then receives no alert of any change (X3).
* `security-model.md`: the database login "cannot make a session", "cannot make an account
  active that the program will charge", and the superuser "cannot make gifts flow to another
  account": false (X1, X2, X6).
* `create-church` compares the contact address with `GIVING_OPERATOR_EMAIL` only (any other
  address of the operator's passes): fine as a typo guard, but the guides present it as a
  protection.

### X11 (LOW): `backup` ends in a traceback on a table it cannot read

A table the backup login has no right to read (here my own scratch table) makes `backup` end
in a Python traceback (`InsufficientPrivilege`) instead of a plain refusal. Owner:
`ops/backup.py`.

## Attacks that held

* **Stop links:** GET stops nothing; a used link gives the same page and nothing more; a link
  of church-c posted at church-a does nothing (same page); a made-up token the same page;
  tokens are 32 random bytes (no enumeration); valid while the change is open.
* **Database login, directly:** disabling an officer and removing a role refused; a session
  row with an unkeyed hash refused; alerts marked sent never start a wait (N12 and builders'
  tests); deliveries with made-up MACs are refused by the job (builders' test).
* **Waits:** program clock ahead changes nothing; mail switch off holds the wait (seen);
  the 14-day rule after a removal applied (seen: church-c's account change applied after 14
  days, not 7).
* **Money:** ledger equals the processor for every account of the three churches, no gift
  with two succeeded attempts (`t_ledger_vs_processor.py`, after `t_catchup.py`); after an
  account change the repeating gift was paused, its card blocked, nothing charged on the new
  account over 40 days (`t_pause.py`).
* **Backup login:** no advisory locks of any form, no temp tables, no writes, no change
  functions (seen).
* **Keys:** a wrong master key and an unconfirmed new version refused before anything is done.
* **Operator:** `reset-authenticator` refused without `--identity-confirmed`; with it, "told:
  the church's contact address (an alert and the operator notice)".
* **Audit:** `--expect-head` with the full or the 16-character fingerprint; a wrong one
  "DIFFERS", exit 1.

## What one person can and cannot do alone (for a church's owner, in plain words)

**What the software prevents.**

* One officer, using the screens, cannot make the money go elsewhere at once: a new account
  waits at least 7 days (72 hours with a second officer's approval), and the contact address
  is emailed with a "Stop this change" link. An officer cannot be removed or disabled by
  another at once (24 hours, everyone emailed).
* A wrong master key, a live processor key, and a second operator officer are refused.
* A saved card is never charged on a new account: repeating gifts pause.

**What it only announces (and how that can fail today).**

* The waits are only as good as the emails. Today, **one officer can take the other officer
  out of every email at once** by resetting their authenticator (X3), and **anyone on the
  internet can make the stop link answer "too many tries"** for as long as they like (X4).
  The contact address is still emailed, and can still phone the officers.
* Whoever holds the **program's database password** (not the master key) can currently send
  the change's emails to themselves instead and move the money with nobody told before
  (X2). Today, this password protects your money as much as the master key does.

**What is inherent (no software can stop it).**

* Whoever runs the server with the master keys can do anything the program can, and erase
  the traces in the database. What you would still see: emails already delivered to you,
  Stripe's own emails about the account and its payouts, deposits stopping at your bank,
  givers' card statements.
* Two officers who agree, or one person who controls two officer accounts made more than 90
  days apart (neither brought in the other, in the record): after the second account has
  been an officer for 7 days and the link in the record is older than 90 days, they can move
  the money after 72 hours. What you would see: the "new officer" email 90+ days earlier, the
  "about to change" emails with stop links to the contact address and every officer, Stripe's
  emails, deposits stopping. That is why the contact address must be read by someone who is
  not an officer.
* Whoever controls the contact address's mailbox can stop any change, forever (X7).
* In this build every email is a line in a file on the server: "told" means the operator
  passes it on.

## What I could not try

* Anything against real Stripe or real email (bounces, an unreachable officer, mail bombing).
* A browser and an HTTPS proxy in front (all steps scripted over HTTP to the web process).
* The year-end statement's "waiting" line live (`statements_year` runs only in its season).
* Real races: two job runners at once, approve/cancel races, a crash while a change takes
  effect (the first review's crash test was not repeated); the backup taken during writes.
* Master key retirement end to end (X8 is from the code).
* `restore` (only `restore-check`) and a killed restore.
* X7 as a running attack.
* The 30 days of the contact-address rule and the 90-day lapse, end to end.

## Regression

`cd giving && bash scripts/check.sh` at `6d2c295`, on its own cluster (port 5662), one
process, with `VENV` pointing at a wrapper whose `pip-audit` is a stub (no outside host):
ruff check, ruff format, `mypy --strict src`, bandit clean; pip-audit **skipped**; **6027
passed** in 1789 s (29 min 49 s); coverage 100% (18450 statements, 4278 branches) and 100%
for `core/` and `db/` alone; "All checks passed.", exit 0. Log:
`/tmp/confirm2-scratch/fullsuite.log`.

The six `defect_*` tests of this review, on the same cluster: **6 failed**, each for its
finding (X1 "the giver's own cookie is now a stepped-up officer session"; X2 "the attacker's
account is active and the only alert row was ['contact']"; X3 "mode wait; the change's alert
went to ['contact', <the resetting officer>]"; X4 `(429, [('pending',)])`; X5
`a new officer takes effect after 24 hours`; X6 "the officer's cancel was cut from the record
and the record is 'ok'"). The suite passes because its `db_now()` is its fake clock (X5) and
no test writes outbox rows ahead of the job (X2) or moves a token's MAC (X1).

Money checks under the new rules, on the running test-mode install: one charge per intended
gift and the ledger equal to the processor for all 7 accounts of the three churches (0
mismatches, no gift with two succeeded attempts); a wrong church's stop link gives the same
page as any other and does nothing; an unknown church 404.

## Files

* `giving/tests/hardening_confirm2/conftest.py`: the first review's fixtures, two helpers.
* `defect_db_login.py` (X1, X2), `defect_reset_and_stop.py` (X3, X4),
  `defect_clock_and_record.py` (X5, X6): fail today, not collected.
* `/tmp/confirm2-scratch/`: the install wrappers `g` and `gt`, the harness `h/` (attack
  scripts `t_*`, outputs `out_*.json`), the backup `backups/t1.dump`, the suite log
  `fullsuite.log`.
