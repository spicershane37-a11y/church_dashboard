# R3: threat walk-through against the running system

**Reviewer:** R3 (attacker-minded; finds and reports, fixes nothing in `src/`).
**Code:** `0cf711b` ("docs: the fix-round-2 hand-back note").
**Date:** 2026-12-06 (the system's clock was moved forward to mid-January 2027 during the walk).

## Summary

Every row of `threat-model.md` was tried against a running system, as its attacker would
have access: over HTTP to the web process, through the command line, and directly in the
database. The technical walls held well: row security, the webhook signature, sign-in
links, the anti-forgery check, the money-fact triggers, the append-only audit grants, crash
recovery around the charge call, and key rotation all stood up to every attempt.

The walls that broke are **governance** ones: what **one person** with a church role, or the
operator, can do alone and without anyone being told.

| Severity | Count | Findings |
|---|---|---|
| BLOCKER | 1 | F1: one officer silently re-points the church's money to a processor account they choose |
| HIGH | 3 | F2: officer grants are instant and silent, so "two officers" and the steward wait are one person's choice; F3: the operator can make themselves an officer of any church without the church being told (and then do F1); F4: an unmatched (double) payment can never be resolved, so the deposit stays mismatched and the month can never be signed off |
| MEDIUM | 3 | F5: deposit totals give one giver's exact amount, and the officer's own sock-puppet gifts make the k-rule moot; F6: anyone can give in anyone's name, which attaches their card and schedule to the other person's record (who can then raise it); F7: anyone with the database superuser can rewrite a church's audit history and `verify-audit` still says ok |
| LOW | 6 | F8 to F13 (below) |

About 290 attempts in all (one HTTP request, command or SQL statement each, not counting
set-up), plus a run of the "Proved by" tests named in the threat model (792 passed). Kept as
tests: `tests/hardening_r3/test_r3_held.py` (3 attacks that held, collected) and three
`defect_*.py` files (8 tests that fail while F1 to F4 are there; not collected; run each by
hand with `pytest tests/hardening_r3/defect_<name>.py`).

## How the system was stood up

Exactly as `docs/self-host/install.md` and `run.md` say, with these differences (each
needed to run locally with no real processor):

* **PostgreSQL 16** on `127.0.0.1:5613`, data in `/tmp/r3-pg`. It uses `trust`
  authentication, so the database passwords were not tested.
* `setup-database`, then `create-church` for `church-a` (America/New_York) and `church-b`
  (America/Chicago), then `invite-officer` for each. **Everything after that was done through
  the screens**: each officer's link and authenticator set-up, the church's details, the
  processor's three steps, three funds, opening the church, and the off switches. Church A
  also got a second officer, a bookkeeper, a leader and a steward (granted by the second
  officer after the 24-hour wait). Seven givers with invented data made one-off card gifts,
  a bank gift, a cover-the-fee gift, and monthly and weekly repeating gifts.
* **The processor** is `FakeProvider`. The program allows the `fake` processor only with a
  test registry, so `/tmp/r3-scratch/r3run.py` runs `python -m giving <command>` (the real
  `cli.run`, the `serve` command included) with two substitutions:
  1. the `FakeProviderRegistry` lives in **a separate process** (`processor.py`, reached over
     a local socket), so the processor outlives crashes of the web process and the job runner,
     as Stripe would;
  2. `SystemClock` adds an offset read from a file, so days could pass.
  An optional `R3_CRASH=<method>:before|after` kills the process (SIGKILL) around a
  processor call, and `reseal:N` kills it after the Nth batch of a key rotation.
* **The web process** is `serve --host 127.0.0.1 --port 8613 --forwarded-allow-ips
  127.0.0.1`, with no HTTPS proxy. The client scripts play the proxy: they send
  `X-Forwarded-For` and keep the `Secure` cookies themselves. Forms carry
  `Origin: https://localhost:8443` (the `GIVING_PUBLIC_BASE_URL`).
* **The job runner** is `run-job` / `run-due` through the same wrapper, as separate
  processes. The emails went to `GIVING_MAIL_FILE`. Nothing reached any outside host, and
  no email left the machine.

Scripts: `/tmp/r3-scratch/` (`r3client.py` is the scripted browser; each `t_*.py` is one
group of attacks; `out_*.json` hold the results).

## Per threat row

Verdicts: **held**, **broken**, or **partly** (held as written, but the attacker got around
it another way).

### T1: the program moves money

| Attempt | Result | Verdict |
|---|---|---|
| Add a full-power `sk_test_` key, a `pk_` key, or an unknown processor (`settings`, `processor`) | Refused (400) | held |
| Activate an account whose key the probe never saw, as `giving_app` in SQL: copy a safe capabilities object and the webhook secret onto a pending row, disable the active one, set it active (rolled back) | **Accepted by the database**: the check constraints test only JSON the program writes | partly (F12) |
| One officer adds a new restricted key (their own processor account), sets its secret, activates it | Done at once; the old account is disabled; the next gift is paid to the new account | **broken** (F1: not "moving" money but redirecting it) |
| Search the interface for refund, payout or transfer methods | None (contract test passes) | held |

### T2: one church reads or changes another church's records

| Attempt | Result | Verdict |
|---|---|---|
| B's officer, after a fresh code, sends 46 routes x 2 addresses (A's address with B's cookie, and B's address with A's ids: fund, payout, account, user, giver, schedule, attempt, gift, line, statement) | Every route under A's address answered 404. Under B's address with A's ids: 404, or 400/403 for B's own pages. A's state, audit count and roles unchanged; no audit entry in A names a B user (`out_cross.json`) | held |
| The same, kept as a test over the app's own route table | `test_r3_held.py::test_an_officer_of_another_church_reaches_nothing_of_this_one` | held |
| SQL as `giving_app` with A set: read B's gifts; move A's gifts to B; insert a fund with no church set | 0 rows; trigger refused; RLS refused | held |

### T3, T4: no church set; a pooled connection

| Attempt | Result | Verdict |
|---|---|---|
| `select count(*) from gifts` with no church set; an insert | 0; refused | held (T3) |
| `set row_security = off`; `set role giving_owner` | Refused | held |
| Two churches' pages and jobs interleaved for two days on the one pool; the named test | No cross-church value was ever seen; the test passes | held (T4) |

### T5: a double charge after a crash or a retry

| Attempt (church B, Frank's weekly gift, the job runner killed with SIGKILL) | Result | Verdict |
|---|---|---|
| Killed **after** the processor charged, before recording (`charge_saved:after`), then `daily_run` and `resolver` | The same payment found by the idempotency replay; 1 charge, gift `succeeded` | held |
| Killed **before** the call, after the attempt row was written (`charge_saved:before`), then the resolver every 10 minutes for 2 h 20 | Orphan marked unknown after 1 h, replayed with the same key; 1 charge, gift `succeeded` (`out_crash2.json`) | held |
| The same, but the runner stayed down past the 20-hour replay window | The gift became `failed` (`outcome_never_confirmed`, no retry); the giver and officers were told; the schedule went on; 0 charges | held (a missed gift by design, R3) |
| Web process killed right after `create_checkout` (the page made, its reference not stored) | Gift left `created`; the processor page expired; `abandoned_pages` cancelled it; nothing charged | held |
| Web process killed on the return page after the processor said "paid" (`fetch_checkout:after`), then restarted; the events delivered twice each | Gift `succeeded` once; 1 payment | held |
| A giver pays twice in two tabs | The second payment recorded as unmatched, with an officer alert | held, but see F4 |
| One repeating gift changed from two tabs at once (16.00 and 17.00 plus the fee) | Both answered 303; the schedule matches the last permission recorded | held |

### T6: a succeeded gift's money facts change

| Attempt | Result | Verdict |
|---|---|---|
| SQL as `giving_app`: change `amount_cents`, `fee_cover_cents`, `giver_id`, `fund_id` or `tenant_id` of a succeeded gift | Trigger refused each one | held |

### T7: the record of who did what is altered

| Attempt | Result | Verdict |
|---|---|---|
| SQL as `giving_app`: `update`, `delete`, an insert with a forged `seq` and hash, `truncate` on `audit_log` | Permission denied | held |
| As the database superuser: disable the append-only trigger, delete church A's 153 entries, insert back 150 (the officer's processor swap left out) through the chain trigger | `verify-audit church-a` says "ok, 150 entries checked" | **partly** (F7) |

### T8: a month signed off while money is missing

| Attempt | Result | Verdict |
|---|---|---|
| SQL as `giving_app`: insert a sign-off for a month whose payout does not match | Trigger refused | held |
| Screen: sign off a month with an unmatched payout | 409 | held. The flip side is F4: such a month can **never** be signed off |

### T9: a stolen database dump with no master key (`pg_dump --data-only`, searched)

| What was searched for | Found in the dump? |
|---|---|
| Givers' and church users' emails and names (10 values) | no |
| Processor keys, webhook secrets (4) | no |
| Authenticator seeds (8), session cookies (8), sign-in tokens from the emails (38) | no |
| Client network addresses | no |
| Church profile (address, phone, contact email, tax id) | **yes**, in plain text |
| Processor references (`cs_`, `pi_`, `cus_`) | yes |
| Every gift's amount, fund, dates and random giver id | yes (by design) |

Verdict: **held** for everything secret. A thief gets each pseudonymous giver's whole
giving history, which the processor references can turn into names (next row).

**A stolen restricted key:** the self-host guide has **no list** of the permissions the key
needs (F11). From what the program calls, it must be able to create Checkout Sessions,
Customers and PaymentIntents (off-session charges), read PaymentMethods, events, payouts
and balance transactions, cancel PaymentIntents and detach methods. So a thief with the key
can, with no refund or payout: read every Stripe customer's billing name, email and the last
four digits from the Checkout pages; **charge any giver's saved card or bank account any
amount** (to the church's account, never the thief's); make Checkout pages in the church's
name; cancel payments; and detach saved methods (every repeating gift then fails). Not
tried against Stripe (no outside host); worked out from `contracts/provider.py` and
`verify-with-stripe.md`.

### T10: a forged webhook

| Attempt | Result | Verdict |
|---|---|---|
| A garbage signature; a guessed secret; no header; the header twice in different spellings | 400 "refused" | held |
| A's real signed event posted to B's address; to B's church with A's account id | 400; 404 | held |
| The same event twice | 200 both times, recorded once | held |
| Replayed after 5 minutes; a timestamp 11 days ahead | 400 | held |
| 300 KB body, with and without `Content-Length` | 413 | held |
| An unknown church, an unknown account, a bad signature | The same body, "refused" | held |
| Kept as a test | `test_r3_held.py::test_a_signed_event_of_one_church_is_refused_by_another_and_counted_once` | held |

### T11: staff learn who gave what

| Attempt | Result | Verdict |
|---|---|---|
| A sole officer (church B) makes a second account an officer (no alert), signs in as it, approves their own proposal "officers and stewards may export, per-deposit totals", grants the second account steward (the alert goes to the two accounts one person holds), waits 24 h, opens Frank's record by giver id, downloads `givers.csv` and `gifts.csv` | Every name, email and gift of the church (`t_sock.py`, `t_sock2.py`) | **broken** (F2) |
| A curious officer, with no steward: Grace is the only giver to B's Missions Fund. The officer gives two $1 gifts there under invented addresses. Then the totals and the deposits screens | Totals: the Missions cells are hidden, but "All funds, 2026" shows $124.77. Deposits: one deposit of **$76.55 = Grace's gift + the two socks, less fees**. The socks' net ($0.67 each) is known, so Grace gave (76.55 - 1.34 + 0.30) / 0.971 = **$77.77** exactly. Without the socks the deposit alone would show it (`t_sockgifts.py`) | **broken** (F5) |
| Totals before and after one known gift, for the monthly cadence | Not differenced: a snapshot waits for k new givers and whole matched deposits | held |
| Closing a fund as an oracle | "This fund still has repeating gifts" tells whether anyone has a live repeating gift to that fund. The refusal is not logged | partly (F10) |
| An officer opens a giver's record; exports; reads the audit log; resends a statement | Look-up refused (403, logged `access.denied`); export refused until the policy allows it; the audit screen shows ids and codes only | held |
| Error pages and timing of the sign-in answers for a giver, an officer and an unknown address | The same page; 17 to 31 ms with no pattern | held |

### T12: sign in as an officer with a stolen email

| Attempt | Result | Verdict |
|---|---|---|
| Use A2's link (from the mailbox) and open 8 church screens with the half-made session | 404 each | held |
| Enrol a new authenticator over A2's | "Your authenticator is already set up" | held |
| 8 code guesses | 400; the 5-per-15-minutes limit, then a lock (`totp_locked_until` set) | held. Whoever has the mailbox can lock the officer out (F13) |
| An older and a newer link outstanding for one person | Both work until used or 15 minutes pass | LOW (F9) |
| A link reused; one character changed; used at church B; a giver link used as a church-user link; after 16 minutes | 404 each | held |

### T13: secrets or names in the logs

| Attempt | Result | Verdict |
|---|---|---|
| Search the web log (1,056 lines) after the whole walk for `@`, `cs_`/`pi_`, `whsec`, `rk_`, sign-in paths, names, client addresses | None. Route patterns, ids and request ids only; `new giver <id> in church <id>` with a timestamp | held |
| The mail file | Holds every sign-in link and receipt, with the recipient masked (`a***@example.test`). Documented ("protect it like the database"); see the operator below | held as documented |

### T14 to T18

| Row | Attempt | Verdict |
|---|---|---|
| T14 | Not tried: `pip-audit` needs the network. The lock files' hashes were used for the install | not tried |
| T15 | `create temporary table`, `create table`, `create schema` as `giving_app` | held (permission denied) |
| T16, T17 | The scans pass | held |
| T18 | Amounts `-5.00`, `0`, `0.001`, `1e3`, `99999999999999999999`, full-width `５０`, `50.0000001`, `NaN`, `50,00` refused; over the maximum or under the minimum refused **even when posted straight to `start`** with no review; the money property tests pass | held |

### The anonymous outsider (beyond the rows)

| Attempt | Result | Verdict |
|---|---|---|
| A form from another origin; `Origin: null`; `Sec-Fetch-Site: cross-site`; another browser's token with my cookie | 403 each | held |
| Framing | `X-Frame-Options: DENY`, `frame-ancestors 'none'` | held |
| `Host:` and `X-Forwarded-Host: evil.example` on a link request | The emailed link still uses the public address | held |
| `next=https://evil.example/` and `next=/c/church-a/church//evil.example` on step-up | Ignored (the church's home) | held |
| Caching: private pages; `/static/site.css?x=`; `/static/../c/church-a/give` | `no-store`, except the stylesheet | held |
| 100 form fields; a 70 KB form; a NUL in a name; markup in a name; a 300-character email | 403, 413, 400, escaped, 400 | held |
| Rate limits from 25 spoofed addresses for one address (mixed case) | 5 links an hour were sent | held |
| `X-Forwarded-For: <spoofed>, <real>` | The right-hand (real) address is counted | held |
| Church B's fund on church A's give page | 400 | held |

### A giver of church A

| Attempt | Result | Verdict |
|---|---|---|
| Dave opens, pauses, cancels, resumes or reviews a change to Alice's schedule (by its id) | 404 each; Alice's schedule unchanged | held |
| Dave puts Alice's saved card on his own schedule | "Please choose one of your saved..." | held |
| Dave's session at church B; on the church screens | Not signed in; 404 | held |
| Confirm an amount other than the one reviewed (the permission's hash) | Refused; nothing changed | held |
| A repeating gift: start with another amount, or tick cover-the-fee after the review | Refused (the hash) | held |
| A one-off gift reviewed as card plus fee, started as bank | Started with the server's own bank fee ($0.81, not the $3.30 shown) | held (no harm; the processor's page shows the total) |
| Pause, resume and cancel at once; resume a cancelled schedule | `cancelled`; 409 | held |
| Replay an older reviewed change | The schedule goes back to that change. The giver's own permission, recorded | held |
| Give in someone else's name | See F6 | **broken** |

### The operator of the shared service

**There is a path by which the operator could receive money**, contrary to `security-model.md`
("Money never passes through this program or anyone running it"):
`python -m giving invite-officer <slug> --name .. --email <their own>` works on any church,
however many officers it already has. It writes `operator.access` and `role.granted` to the
church's log **but sends nothing** (F3). The operator signs in as that officer, enrols an
authenticator, and does F1 with a Stripe account of their own. Tried end to end on church A
(the operator's officer signed in; F1 was done by A1, and the operator's officer has the
same rights).

What the operator can see or do, from this walk:

* everything in the database, and the master key: every name and email (by design: "cannot
  be fully blind");
* **the mail file**: in this build every email lands there (D21), so the operator can sign
  in as **any giver** (ask for a link, read it) and see or change their gifts. Every
  "the church is told" notice also lands there, so in this build the church is never really
  told of anything the operator does (F8);
* rewrite any church's audit log so that `verify-audit` still passes (F7);
* the commands: switches, key rotation, `reset-authenticator` (sole officer only; notice
  sent), `invite-officer` (no notice, F3), `run-job`.

### Failure as an attacker

See T5. Also:

* **Key rotation killed half-way** (after 3 one-value batches): a giver signed in while it
  was half done; `--resume` finished; a second `--resume` changed nothing; officer sign-in,
  a gift, its webhooks and `verify-audit` all worked; `rotate-index-key` then worked and
  givers still signed in. Six permission texts stay under the retired key, as `keys.md`
  says. **Held.**
* **Mid migration**: not tried (there is no pending migration to interrupt).

## Findings

### F1 (BLOCKER): one officer silently re-points the church's money

**What:** `POST /church/processor` (step 1), then `.../secret` and `.../activate` (steps 2
and 3), by any one officer with a fresh code, make a new processor account active **at
once**. `ProviderAccounts.activate_probed` disables the old one in the same transaction. No
second officer, no wait, no alert to the other officers or the church's contact address; only
`manage_processor` and `processor.connect` entries in the audit log. The key need only be a
restricted key of **any** Stripe account, for example the officer's own. Every later gift
is paid there. Existing repeating gifts' saved methods belong to the old account, so they
also stop working (not run to the end).
Privacy changes need two officers; the money's destination needs one.

**Reproduce:** `/tmp/r3-scratch/t_redirect.py`, or `pytest
tests/hardening_r3/defect_processor_swap.py`. The output was "1. one officer, one code: add
200 secret 303 activate 303 [(old, 'disabled'), (new, 'active')]", "emails queued by the
switch: [] officer alerts: 0", and the next gift had `provider_account_id = new`.

**Owner:** `tenancy` (`ChurchAdmin.add_processor`/`activate_processor`), `providers`
(`activate_probed`), `notify` (an alert code), `web` (settings).
**Fix direction:** a second officer approves a new account (as for policy), or a delay with
every officer and the contact address told first, and the old account kept until then.

### F2 (HIGH): officer grants are instant and silent, so every two-person rule is one person's

**What:** `POST /church/people` with `role=officer` (and `grant` `officer`) takes effect at
once and alerts nobody. The account then counts as "a different officer" everywhere:

1. **approving the first officer's own policy proposal**, which widens export to officers
   and stewards and moves totals to per-deposit (`approve_policy` checks only `approver !=
   proposer`);
2. **being made steward by the first officer**. `_officer_chain_includes` stops only "the
   account I made makes **me** steward", not "I make the account I made steward". The
   24-hour wait passes, and the `STEWARD_GRANTED` alert goes to the two accounts one person
   holds;
3. then **opening any giver's record and downloading `givers.csv` and `gifts.csv`**.

The review that led to D16 (authz-audit F5) recommended "an alert to all officers on every
steward **or officer** grant"; only the steward half was built.

**Reproduce:** `/tmp/r3-scratch/t_sock.py`, then `t_sock2.py` (church B, one officer). The
output was "2b. sock approves: 200 ... widen officer export_church_data, per_deposit",
"officer alerts sent: 6 (2 x proposed, 2 x approved, 2 x steward), all to B1 and the sock",
"5. sock steward opens the giver: 200 True", then the zip with `givers.csv` holding
`Frank Giver FAKE,frank@example.test` and `Alice Giver FAKE,alice@example.test`. Also
`pytest tests/hardening_r3/defect_officer_grants.py` (3 tests).

**Owner:** `authz` (`Roles.grant_role`, the chain rule), `tenancy` (`approve_policy`),
`notify`.
**Fix direction:** an alert, and a wait, for officer grants. An approver or a steward grantee
must not be someone the proposer or granter made officer, or someone made officer within N
days. Tell the church's contact address (outside the officers) about steward grants and
policy approvals.

### F3 (HIGH): the operator can make themselves an officer of any church, and the church is not told

**What:** `invite-officer` is documented as "invite an officer (the first, or another)". On a
church with active officers it queues **no** `operator_access_notice` and no officer alert
(`ops.commands.invite_officer`; only `reset_authenticator` notifies). With F1 this is a path
for the operator to take the church's gifts; with F2, to read every giver.

**Reproduce:** `python -m giving invite-officer church-a --name 'Operator Self FAKE' --email
operator-self@example.test` (it exited 0, with no new outbox rows; audit seq 139-140 only),
then the link and the code (`You are signed in. Your roles: officer`). Also
`defect_officer_grants.py::test_the_operator_adding_an_officer_to_a_church_tells_the_church`.

**Owner:** `ops` (`commands.invite_officer`), `notify`.
**Fix direction:** refuse it for a church that already has an active officer (that is what
the officers' own invite is for), or send `operator_access_notice` and an officer alert and
make it wait.

### F4 (HIGH): an unmatched payment can never be decided, so the month can never be signed off

**What:** a double payment is recorded in `unmatched_payments` (`open`) with an alert
("an officer decides", `alerts.md`). `LedgerApi.resolve_unmatched_payment` exists, but **no
screen and no command calls it**. The deposit that holds the payment matches
`UNMATCHED_PAYMENT_OPEN` and is `mismatch` for good. That holds **even after the officer
refunds it in the processor's dashboard as `give-money-back.md` says** ("Do nothing here"):
the refund line has no adjustment either. So:

* the daily `self_check` fails for that church every day (and after 5 days it is set aside);
* T8's trigger refuses the month's sign-off for ever;
* that deposit's gifts never reach the published totals.

A giver (or an outsider, for two minimum gifts) can put any church in this state.

**Reproduce:** `/tmp/r3-scratch/t_unmatched.py` (church B: pay twice, refund, payout). The
output was "unmatched now [('pi_FAKE00000148', 'open')]" and
"po_FAKE00000162 -112 mismatch"; `checks` prints "church-b: 1 findings ['payout_mismatch']"
from then on. Church A is stuck the same way from `t_giver.py` M9. Also `pytest
tests/hardening_r3/defect_unmatched_dead_end.py`.

**Owner:** `web` (a decision screen for officers), `reconcile` (a refunded unmatched payment
and its refund line should match each other), `ledger`.

### F5 (MEDIUM): deposit totals give one giver's exact amount; sock gifts defeat the k rule

**What:** the deposits screen and `deposits.csv` show every deposit's amount to officers and
the bookkeeper ("the amount the bank statement shows anyway"). A deposit holding one giver's
gift shows that gift less a fee anyone can work out. A curious officer who knows or guesses
who gave that day has the amount. The officer can also give small gifts of their own under
invented addresses: any cell, window or deposit then reaches k "distinct givers", and the
officer subtracts their own gifts. The k rule counts addresses, not people. `totals.py`'s
docstring says what it does not cover, but `threat-model.md` T11 claims "small groups
hidden" with no caveat.

**Reproduce:** `/tmp/r3-scratch/t_sockgifts.py`. The deposits screen showed
"December 16, 2026 $76.55". Grace's gift was $77.77, worked out as above.

**Owner:** `authz` (deposits, totals) and the threat model. Possible answers: show
deposits to the bookkeeper only; hold deposits under k behind a reason; and count, as one,
givers whose card fingerprint, customer or email domain matches a church user's.

### F6 (MEDIUM): gifts in someone else's name attach a card and a schedule to that person

**What:** the give page takes any email. `find_or_create_by_email` files the gift, and for a
repeating gift the payer's saved card and schedule, under **that address's** giver. In the
test, an outsider set up $5 a month with Alice's address and their own card. Alice's
"Manage My Giving" then listed the schedule and "Card ending 4242", and **Alice raised it to
$900 a month on the outsider's card** (303, `amount_cents = 90000`). The gifts also appear on
Alice's year-end statement (a tax document), and receipts go to her address. The reverse
is a typo: whoever owns the mistyped address controls the payer's card.

**Reproduce:** `/tmp/r3-scratch/t_inname.py`.
**Owner:** `checkout`, `givers`.
**Fix direction:** confirm the address before saving a method or starting a schedule, or file
an unconfirmed gift under a pending giver until the address is confirmed.

### F7 (MEDIUM): the audit chain is unkeyed, so the database superuser can rewrite it

**What:** the chain hash is `sha256("giving-audit-v1" || prev || fields)`, computed by the
database with no secret. The superuser (the operator, or a thief who has the server) can
delete entries and insert the rest again through the chain trigger. `verify-audit` then
passes. Only an emailed digest head from **after** the changed entries shows it. This
build's emails go to the operator's mail file, so not even that (F8).

**Reproduce:** `psql -U postgres -f /tmp/r3-scratch/t_audit_rewrite.sql`, then
`verify-audit church-a` printed "ok, 150 entries checked" after 153 entries were cut to 150.
**Owner:** `audit`, the threat model.
**Fix direction:** say so in T7. A keyed MAC per church (a key outside the database) would
make a rewrite need the master key too.

### LOW

* **F8:** in this build "the church is told" means a line in the operator's own mail file
  (D21). Every operator notice is therefore self-addressed until real email exists. Owner:
  `notify`, `security-model.md`.
* **F9:** several sign-in links for one person work at once (each once, 15 minutes). Owner:
  `auth`.
* **F10:** "This fund still has repeating gifts" tells an officer, unlogged, whether anyone
  has a live repeating gift to a fund. Owner: `web` (settings).
* **F11:** no list in the self-host guide of the restricted key's permissions, or of what a
  leaked key can still do (charge every saved method, read Checkout names and emails). The
  probe checks only that money cannot leave. Owner: `docs/self-host`, `providers`.
* **F12:** the "active key is safe" constraints check JSON that `giving_app` itself writes. A
  compromised program login can activate a key that was never probed (the daily `reprobe`
  would catch it within a day). Owner: `providers` / migrations.
* **F13:** `TOTP_PER_USER` (5 per 15 minutes) also counts **correct** codes, so an officer
  doing six sensitive things in a quarter of an hour is refused. Whoever holds an officer's
  mailbox can lock their codes (`totp_locked_until`). Also, the manage page says statements
  can be emailed "up to three copies an hour", but the limit is 3 a day. Owner: `auth`,
  `web` (wording).

## Threats missing from the threat model

| # | Threat | Shown by |
|---|---|---|
| T19 | A church user redirects where the money goes (the processor account) | F1 |
| T20 | One person defeats a two-person rule with a second account (officer grants, policy approval, steward) | F2 |
| T21 | The operator acts as a church officer, or reads the mail file, to impersonate any giver or church user | F3, F8 |
| T22 | A designed-for problem state has no way out (unmatched payments; also an account switch leaving repeating gifts on the old account) | F4 |
| T23 | Side channels outside the totals: deposit amounts, sock-puppet givers against k, the fund-archive answer | F5, F10 |
| T24 | Gifts in someone else's name: statements, saved cards and receipts on an unverified address | F6 |
| T25 | Someone with the database superuser rewrites history consistently | F7 |
| T26 | A leaked restricted key: what it can still do to givers (charge saved methods, read names) | F11 |
| T27 | Denial of service by one giver: a double payment that blocks a church's sign-off; card testing on the give page (10 starts an hour per address, 30 across churches, with no per-church or per-card limit across addresses) | F4; card testing not tried against a real processor |
| T28 | Losing the processor account (a key revoked, an account switched): every saved method orphaned | F1 (not run to the end) |

## What could not be tried, and why

* **A real Stripe account**, so nothing against Stripe's real probe or permissions: T1's
  probe and the stolen-key list were worked out from the code and `verify-with-stripe.md`.
  The processor here is `FakeProvider` in its own process.
* **An HTTPS proxy in front**: the scripts sent `X-Forwarded-For` and the cookies
  themselves. Whether a given proxy appends or replaces `X-Forwarded-For` is a deployment
  choice. The program counts the right-hand address, which is correct for an appending
  proxy.
* **Database passwords**: the cluster used `trust` (local only).
* **`pip-audit` and action pinning (T14)**: need the network.
* **An interrupted migration**: no new migration exists to interrupt. Two concurrent
  `migrate` runs were not tried either.
* **A one-church denial of service by volume** (thousands of requests a minute), and real
  card testing: not run, to spare the shared machine.
* **Alerts reaching people**: emails were read from the mail file only.
* **F1's effect on existing repeating gifts** (saved methods at the old account) was read
  from the code, not run to the next due date.

## Files

* `giving/tests/hardening_r3/test_r3_held.py`: three attacks that held, collected by the
  suite.
* `giving/tests/hardening_r3/defect_processor_swap.py` (F1),
  `defect_officer_grants.py` (F2, F3), `defect_unmatched_dead_end.py` (F4): fail today; not
  collected.
* `/tmp/r3-scratch/`: the harness (`r3run.py`, `processor.py`, `r3client.py`,
  `webctl.sh`), the attack scripts `t_*.py` and `t_*.sql`, and the results `out_*.json`,
  `out_db.txt`. The database is at `/tmp/r3-pg` (port 5613) and `dump.sql` is the dump
  searched for T9.
