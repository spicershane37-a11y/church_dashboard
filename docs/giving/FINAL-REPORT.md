# Giving Platform: Final Report of the Build

Written 2026-12-06 for Shane, at the end of the build described in `docs/giving/BUILD.md`.
Branch `claude/inspiring-gates-79ar6p`, last commit `cbd6e90`. Every number here was read from a
build note or counted from the repository. Where notes disagree, it says so.

---

## 1. In one page

**What exists now.** A complete giving program in the folder `giving/`: one-time and repeating gifts
by card and bank, "cover the fee", receipts and year-end statements, deposit matching to the cent,
the nonprofit-rate check, blind-by-default screens for church staff, sign-in by emailed link (plus an
authenticator code for church staff), an operator command line, backup and restore, a practice mode
with pretend money, and guides and runbooks. It is built for many churches from the first line:
51,110 lines of program code and 79,534 lines of tests (section 3).

**Verdict.**

- **Not ready for real money. Nothing is live.** No real Stripe account has ever been touched. The
  program refuses live keys, and there is no setting to turn that off. Everything was built and
  tested against a pretend processor only.
- **The money path held** in every test and every review round, including crashes at awkward
  moments: one gift is charged once; a lost answer is never retried blindly; a failed payment is
  cancelled before a retry; the books match the processor. The lead read the charging code personally
  and found no fault. It rests on **28 assumptions about how Stripe behaves** that have not been
  checked against Stripe's real test mode (section 7).
- **Church separation held** in every review round: one church never saw or changed another's data.
- **"Nobody can quietly redirect a church's money"** held, in the last independent review, against an
  outsider, a single officer, and someone holding only the program's database password. It did
  **not** hold against someone with full database-owner access, which the service operator would have.
  Three independent review rounds each broke the previous round's fixes at this level. A further fix
  was built after the third round (a signed list of each church's officers, contact address,
  receiving account and changes, with a version number). It passes its own tests, but **no
  independent reviewer has attacked it. Treat it as unconfirmed.**
- **Limits no software can remove.** Whoever runs the hosted service and holds the master keys can do
  anything to the data. A database owner can roll back a church's whole protected state to an earlier
  consistent point, which only the weekly digest email kept off the server would show. In both cases
  the church would still see Stripe's own emails and its bank deposits.
- **Who checked it.** The whole thing was written by AI builders and checked by AI reviewers of the
  same family, directed by one AI lead. That is weaker than human expert review. The outside human
  review ("Gate A" in `docs/giving/ENGINEERING-STANDARDS.md` section 9) is required before any real
  money. This report is the best argument for it.

**Four things to know.**

1. **No email leaves the machine in this build.** Every receipt, alert, sign-in link and weekly digest
   is written to a file on the server. "The church is told" today means a line in that file. Until a
   real email sender exists, the digest that guards against a rollback sits on the same server it
   guards.
2. **The last fix is untested by anyone but its builder** (the signed list, section 5, CONFIRM-3).
3. **Blind giving has a cost**: a small church will see most deposits as a total only, and there is
   no running total (section 6). The settings are Pastor Rick's call.
4. **Several decisions were made by the lead during the build** (waits, retry windows, how totals are
   counted). You may want to reverse some (section 10).

**What happens next.** Small steps, in order (section 11): read this; try practice mode; with your yes,
check the 28 Stripe assumptions in a Stripe test account; have a fourth independent reviewer attack the
last fix; get the outside human review; only then decide about a pilot.

---

## 2. Verdict, in full

As written by the lead (summarized above, not repeated here). Two facts from the notes sit beside it:

- The weekly digest is the only thing that shows a whole-state rollback. In this build it is a line in
  the operator's mail file on the server (`giving/docs/self-host/configure.md`, "The mail file").
- The database-owner level matters because the operator of a shared service, or anyone who gets the
  database's owner password, has it. CONFIRM-3's advice still stands until the last fix is confirmed:
  protect the database owner and superuser passwords as carefully as the master keys, and watch
  Stripe's own emails and the bank deposits.

---

## 3. What was built

### Sizes (counted from the repository at `cbd6e90`)

| What | Count |
|---|---|
| Program code (`giving/src/giving`, Python) | 183 files, 51,110 lines |
| Page templates and stylesheet | 37 HTML files and 1 CSS file, 1,061 lines |
| Database changes (`giving/migrations`) | 16 numbered files, 7,098 lines |
| Tests (`giving/tests`, Python) | 366 files, 79,534 lines, 2,875 test functions (many run with several inputs) |
| Tests in the last recorded full run | 6,501 passed, 36 skipped (section 4) |
| Decision notes (`giving/docs/adr`) | 43 files, numbered 0000 to 0042 |
| Web handlers (GET and POST) | 77 |
| Operator commands | 27 |
| Build notes | 41 notes, 11 package reviews, 13 hardening notes (16,571 lines) |
| Commits on the branch | 397 (361 touch `giving/`) |
| Places in the code marked "verify with Stripe" | 39 marks, for 28 listed behaviours |

### Package by package (`giving/src/giving/`)

| Package | Lines | What it does |
|---|---|---|
| `core` | 470 | Money as whole cents (never decimals), one clock every part must use, ids, errors, settings. |
| `db` | 733 | Database connections. Every church's work runs inside a transaction that names that church; with no church named, the database shows nothing. Applies the numbered database changes. |
| `contracts` | 6,997 | The agreed shapes of every call between packages, so eleven builders could work at once. |
| `tenancy` | 2,583 | Churches, settings, privacy policy, limits, off switches. Changes to where money goes, the contact address and officers wait and are announced. |
| `vault` | 1,384 | Seals (encrypts) names, emails and Stripe keys with a key per church, itself locked by a master key. Key rotation. |
| `givers` | 983 | Giver records. A name can be opened only with a permission slip from `authz`. Gifts made in someone else's name stay "unconfirmed". |
| `ledger` | 1,872 | Funds, gifts, payment attempts, refunds and returns. Every change of a gift's status is written with an event; the database refuses illegal moves. |
| `providers` | 4,191 | Talks to the processor. A pretend processor for tests and practice; a Stripe version tested only on hand-written copies of Stripe's answers. Refuses full-power and live keys. Probes a key to prove it cannot refund, pay out or transfer. |
| `checkout` | 2,375 | Starts a gift on Stripe's hosted page and records it when it completes, whether the giver's return or Stripe's message comes first. |
| `scheduler` | 3,529 | Repeating gifts: dates (the 31st, leap years, clock changes), the daily run, retries, and payments whose outcome is unknown. |
| `webhooks` | 1,726 | Receives Stripe's messages, checks their signature, keeps only the event id, fetches the facts, applies them once. |
| `reconcile` | 2,737 | Matches every deposit line to a gift or correction, to the cent; month sign-off; the nonprofit-rate check. |
| `auth` | 2,324 | Sign-in links, sessions, authenticator codes, a fresh code for sensitive actions. |
| `authz` | 2,460 | The one place that decides who may see what, including the small-group hiding rules. |
| `audit` | 1,134 | A record of who did what that the program cannot change, chained so a change shows. |
| `integrity` | 1,574 | Added in hardening. Signs each row a security decision depends on, and the signed list (manifest) of each church's officers, contact address, account and changes. |
| `notify` | 4,420 | Email outbox, receipts, notices, year-end statements, the weekly digest. Writes to a file only. |
| `web` | 5,510 | The pages: give, Manage My Giving, church screens (totals, deposits, sign-off, steward look-up, settings, people, alerts, export), webhook address, practice payment page. |
| `ops` | 4,099 | The command line, the jobs, backup and restore, practice mode, health checks. |

**Command line.** 27 commands, for example `setup-database`, `create-church`, `invite-officer`,
`backup`, `restore`, `restore-check`, `rotate-key`, `verify-audit`, `run-due`, `checks`, `health`,
`switch`, `upgrade-integrity`, `recover-integrity`, `retire-master-key`.

**Practice mode.** `GIVING_ENVIRONMENT=trial` runs the real program with a built-in pretend processor.
Every page and email says "Practice mode". A practice database and a real one never mix.
Guide: `giving/docs/self-host/trial.md`.

**Backup and restore.** A read-only backup login; a backup that checks every table's rows and keeps
nothing partial; restore only into a new database; `restore-check` restores, checks and drops a copy.
Guide: `giving/docs/self-host/backup-restore.md`.

**Guides and runbooks.** Self-host guide (11 pages in `giving/docs/self-host/`), 18 runbooks plus an
index (`giving/docs/runbooks/`), a user page, security model, threat model, architecture. All
giver-facing wording is marked DRAFT for the attorney.

---

## 4. How it was built and checked

### Timeline (from `git log` and the build notes; all on 2026-12-05 and 2026-12-06)

| When | Phase |
|---|---|
| 12-05, 17:42 to 19:08 | **Phase 0**: one builder made the foundations, contracts and schema. One reviewer found 44 faults; all answered before Phase 1. |
| 19:09 to 19:49 | **Phase 1**: eleven package builders at once, merged at 19:49. |
| 19:53 to 20:12 | **Eleven package reviewers**, one per package; a consolidated gap list; the lead's decisions (`DECISIONS-AFTER-REVIEW.md`). |
| 21:06 to 22:10 | **Fix round**, one builder per package, merged. |
| 22:10 to 12-06, 01:55 | **Integration**, then web and operations (two builders), then their join. |
| 03:01 to 08:22 | **End-to-end tester**; remaining screens; follow-ups; fix rounds 2 and 3. |
| 06:17 to 10:01 | **Four hardening reviewers**: R4 (guides), R3 (threat walk), R2 (security list), R1 (mutation testing). |
| 09:22 to 13:02 | **Fix rounds A and B**, then their join. |
| 13:35 to 23:43 | **Three confirming reviews** (CONFIRM, CONFIRM-2, CONFIRM-3), each followed by a fix round (fix-confirm, the integrity round, the integrity leftovers). |

### The checks

The full check (`giving/scripts/check.sh`) runs a style checker, a strict type checker, a security
scanner, a check of dependencies against known vulnerabilities, and every test with coverage.

**The lead's own run, on commit `cbd6e90` (the final code), against a fresh throwaway database:** all checks passed; 6,501 tests passed, 36 skipped, none failed, in 32 minutes. This agrees with the builder's figures below. The security scanner's exclusions (11 `nosec` marks in the program code) were not individually reviewed by the lead, except the one in the upgrade command, which builds a query from two fixed table names and no user input.

The last result recorded by a builder (`fix-integrity-2.md` section 13): on commit `0c3269c`, against
a freshly made database: all checks passed; 6,501 passed, 36 skipped, in 34 minutes. The commit after it
(`cbd6e90`) changes only the note.

**Coverage.** 100% of lines and branches are measured as run by tests, overall and for `core/` and
`db/` on their own. A small number of lines are excluded by `pragma: no cover`: 18 lines in
`giving/src` (`grep -rn "pragma: no cover" giving/src`):

| File and line | Why excluded (as written) |
|---|---|
| `__main__.py:6`, `ops/cli.py:767`, `web/app.py:234`, `web/serve.py:139` | Process entry points |
| `ops/commands.py:179` | the profile refuses an empty address first |
| `ops/switches.py:175` | a church is never deleted |
| `tenancy/service.py:413`, `tenancy/admin.py:545` | the row was just read |
| `tenancy/changes.py:327` | the database requires it |
| `integrity/policy.py:208`, `integrity/manifest.py:274` | the row was just written or locked |
| `integrity/events.py:80` | only a race between two transactions reaches it |
| `audit/writer.py:151` | the lock forbids it |
| `db/pool.py:62`, `db/stuck.py:77` | the database always returns a row here |
| `webhooks/apply.py:485`, `webhooks/apply.py:965`, `webhooks/repository.py:115` | cases the callers rule out |

The configuration also excludes type-checking blocks, `...` placeholder lines and `@overload`.

**36 skipped tests.** All in `giving/tests/hardening_integrity_2/test_attack_matrix.py` (248 cases, 212
run). The test that copies a row's signature from "another row" skips tables that hold one row per
church ("see another church"); the same test from "another church" skips where the other church has no
such row ("see another row"). Each attack is still tried from the other direction.

**Mutation testing** (R1): small deliberate faults put into the code to see whether a test fails. R1
ran 2,356 of 5,145 generated faults (every one on a rule line, plus a fixed random sample), plus 78
hand-made database-query faults. It found **no fault in the program**, one low fault in the test
suite (fixed in the join), and gaps where no test noticed a fault.

| Package | Faults run | Caught (all) | Caught (leaving out faults that change nothing) | With R1's new tests |
|---|---|---|---|---|
| ledger | 338 | 96.7% | 97.9% | 99.4% |
| scheduler | 364 | 89.8% | 91.3% | 93.9% |
| checkout | 353 | 91.5% | 93.9% | 94.8% |
| webhooks | 312 | 92.3% | 95.0% | 95.4% |
| reconcile | 235 | 96.2% | 96.2% | 96.2% |
| authz | 190 | 94.2% | 95.2% | 95.2% |
| audit | 118 | 95.8% | 96.6% | 97.4% |
| vault | 125 | 89.6% | 94.9% | 96.6% |
| tenancy | 152 | 94.1% | 95.3% | 96.0% |
| core | 91 | 91.2% | 95.4% | 100.0% |
| database queries | 78 | 62.8% | 74.2% | 77.3% |
| **Total** | **2,356** | **92.1%** | **94.3%** | **95.6%** |

After the join of fixes A and B (`join-A-B.md`): every MEDIUM gap closed. Still open: **22 of 26 gaps
that only a race between two actions can show** (1 closed, 3 shown masked); **62 LOW gaps**; database
query faults caught **57 of 65 that matter (88%), short of the 90% target**. The tool named in the
build plan (`mutmut`) was not used; R1 wrote its own runner, kept outside the repository. No
mutation testing ran on the code added after R1 (the hardening fixes, `integrity/`).

**Removal proofs.** Rule R7: every protection must have a test that fails when the protection is
removed. Each fix round removed its new protections one by one in a scratch copy: fix-confirm 42
(41 caught, 1 shown to change nothing), the integrity round 30 (all caught), the integrity leftovers 29
(all caught, run again on the final code). Independently, R2 broke 112 protections of its own choosing:
105 were caught by the builders' tests and 7 were not (one is caught by the style checker, two were
redundant layers); R2's follow-up finding F8 is marked fixed, on the builders' tests only. The scratch copies and logs were in
temporary folders and are not kept in the repository.

---

## 5. What the reviewers found, and what happened to each

Status words: **Re-checked** (fixed, and a different reviewer confirmed it); **Fixed, not re-checked**;
**Partly**; **Open**; **Answered** (not fixed, with a reason; section 9); **Inherent** (no software can
remove it). Where a later reviewer contradicted a builder's "fixed", the reviewer's word is used.

### Phase 0 review (`phase0-review.md`, `phase0-fixes.md`)

44 findings: 9 BLOCKER, 9 HIGH, 14 MEDIUM, 12 LOW. 43 fixed with a test, 1 answered (L4).

| Important ones | Status |
|---|---|
| B6: two charge attempts could be open on one gift at once; a gift's amount could change after money was asked for | Re-checked (R2 broke the rules behind these; tests caught it) |
| B7: one giver's card could be used on another giver's schedule | Fixed, not re-checked by name |
| B9: the plan relied on a Stripe lookup that does not exist; "not found" could lead to a second charge | Fixed (replay, then a lookup with 48 hours of slack); rests on Stripe items 4, 5, 21 |
| B3, B4: names, bank names and typed reasons stored in plain text forever | Re-checked (R2 S8) |
| B8: the program could make a church active without a safe account | Re-checked (R2 S1) |
| L4: row counts in database statistics visible across churches (no values) | Answered |

### Phase 1 package reviews (`reviews/*.md`, the eleven `fix-*.md`)

11 reviews, 173 findings: 4 BLOCKER, 25 HIGH, 62 MEDIUM, 82 LOW (counted from the review tables; the
five reviews that state their own counts agree). The fix notes mark nearly all fixed. The four
blockers:

| Blocker | Status |
|---|---|
| authz F1: totals could be subtracted from each other to reveal one giver | Re-checked (R2 broke decision 12; a test caught it) |
| authz F2: deposits showed individual amounts to officers and the bookkeeper | Re-checked (R2, decision 13) |
| checkout F1: a paid first gift was never recorded if saving the card failed | Re-checked (R2, rule R4 "record the money first") |
| scheduler B1: our clock 60 seconds fast could turn a lost charge into a second charge | Re-checked (R2, decision 2) |

Not fixed in that round: the sign-in token in the address (decided to keep, section 9); a value check
per audit key (authz F18, answered); two vault format points (F8 later fixed by migration 0013; F9
answered); one ledger filter that cannot be tested (answered).

### End-to-end tester (`i2-e2e.md`)

8 defects: 2 HIGH, 2 MEDIUM, 4 LOW. The money path and church separation held under everything tried.

| Defect | Status |
|---|---|
| D1 HIGH: one gift's amount worked out from two screens | Fixed (follow-ups' deposit rule); R3 then found a related leak (R3 F5 below) |
| D2, D3 MEDIUM: the deposit page showed a duplicate payment's or a refund's amount | Fixed (follow-ups), not re-checked by name |
| D4 HIGH: the web server's access log wrote sign-in tokens | Fixed (fix round 2: the program refuses to start if that log is on); not re-checked by name |
| D5 to D8 LOW: cache headers, a `..` in a redirect, a NUL character and month 9999-12 giving error pages | Fixed, not re-checked |

### R1 mutation testing (`hardening/R1-mutation.md`)

No fault in the program; 1 LOW test-suite fault (fixed). Gaps: section 4.

### R2 security test list (`hardening/R2-security-list.md`)

126 items checked. 11 findings: 2 HIGH, 3 MEDIUM, 6 LOW. Statuses from CONFIRM unless noted.

| Finding | Status |
|---|---|
| F1 HIGH: the operator could add an officer to a running church and nobody was told | Re-checked (CONFIRM, then fix-confirm closed the new-church case) |
| F4 HIGH: the documented backup backed up nothing; restore impossible | Re-checked |
| F2 MEDIUM: the privacy policy writable by the program's database login | Re-checked (CONFIRM); the same hole by another route was CONFIRM-3 Y8 |
| F5 MEDIUM: one stuck schedule stopped every schedule behind it | Re-checked |
| F6 MEDIUM: a future-dated record entry locked a church's record | Re-checked at the default setting |
| F3, F7, F8, F9 LOW | Fixed (F7, F8 on the builders' tests only) |
| F10 LOW: "only the worker that talks to Stripe can unlock a key" is not true (one process) | Answered |
| F11 LOW: smaller gaps | Partly: release signing and the whole-repository secret scan still open |

### R3 threat walk (`hardening/R3-threat-walk.md`)

About 290 attempts on a running system. 13 findings: 1 BLOCKER, 3 HIGH, 3 MEDIUM, 6 LOW.

| Finding | Status |
|---|---|
| F1 BLOCKER: one officer could silently re-point the church's money | Re-checked for one officer alone (CONFIRM-3 found the money and alerts held). The same goal by other routes is the CONFIRM chain below |
| F2 HIGH: officer grants were instant and silent | Partly: grants now wait 24 hours and alert everyone, but by the clock, not from proven delivery (open) |
| F3 HIGH: the operator could make themselves an officer of any church | Re-checked |
| F4 HIGH: a double payment could never be resolved, so the month could never be signed | Re-checked |
| F5 MEDIUM: deposit totals gave one giver's amount; invented givers defeated the small-group rule | Partly; the rest is inherent (section 6) |
| F6 MEDIUM: anyone could give in anyone's name | Re-checked (with a side effect, CONFIRM N5, fixed later) |
| F7 MEDIUM: a superuser could rewrite a church's record | Partly; rolling back with an old anchor is inherent (digest only) |
| F8 LOW: "the church is told" means the operator's mail file | Answered (documented); open until a real email sender exists |
| F9 to F13 LOW | Re-checked |

### R4 guides check (`hardening/R4-docs.md`, `hardening/fix-B.md`)

34 findings: 3 BLOCKER, 12 HIGH, 14 MEDIUM, 5 LOW. The blockers: the documented backup failed; the
restore could not be followed; a trial could not use the pretend processor. All three re-checked by
CONFIRM. Of the rest: fixed, except finding 21 (a one-officer church can open: answered by decision),
31 to 33 (left as placeholders for the maintainer), 34 (partly: release signing and versioning open).

### CONFIRM, the first confirming review (`hardening/CONFIRM.md`)

Re-ran the 58 R2, R3 and R4 findings: 42 fixed, 11 partly, 0 not fixed, 5 documented or placeholders
only. New: 0 BLOCKER, 3 HIGH, 5 MEDIUM, 6 LOW. Statuses below are from CONFIRM-2.

| New finding | Status |
|---|---|
| N1 HIGH: the officer who made a second account could approve its proposal (one person, about 4 days) | Re-checked |
| N2 HIGH: an officer could disable the others at once, silently | Partly at CONFIRM-2 (bypassed by "reset authenticator", X3); X3 re-checked by CONFIRM-3 |
| N3 HIGH: the program's database login alone could forge officer sessions and move money unseen | Not fixed at CONFIRM-2 (X1, X2 found other ways); X1, X2 re-checked fixed by CONFIRM-3 |
| N4 MEDIUM: a superuser could cut the record unseen | Partly at CONFIRM-2; the remaining tail (X6) re-checked by CONFIRM-3 |
| N5 MEDIUM: "This was not me" blocked the answering giver's own card | Partly; a per-card limit on unconfirmed gifts left to the lead (open) |
| N7 MEDIUM: the backup login could block jobs | Partly; see X9 |
| N6, N9, N8, N10 to N14 | Re-checked (N9 fully once X5 was fixed) |

### CONFIRM-2 (`hardening/CONFIRM-2.md`)

New: 1 BLOCKER, 4 HIGH, 2 MEDIUM, 4 LOW. Statuses from CONFIRM-3, then the integrity leftovers.

| Finding | Status |
|---|---|
| X2 BLOCKER: the program's database login alone moved a church's gifts, nobody told before | Re-checked |
| X1 HIGH: sessions forged by moving a token's signature | Re-checked |
| X3 HIGH: "reset authenticator" took the other officer out at once | Re-checked (owner-level version was Y2) |
| X4 HIGH: anyone could block every stop link of a church | Re-checked |
| X5 HIGH: on real clocks no officer could invite an officer | Re-checked |
| X6 MEDIUM: record entries written by the database not covered | Re-checked |
| X7 MEDIUM: whoever reads the contact mailbox could veto every change for ever | Partly at CONFIRM-3 (Y5); Y5 fixed, not re-checked |
| X8 LOW: dropping the lowest master key kills every stop link | Fixed, not re-checked (`retire-master-key`) |
| X9 LOW: the backup login can lift its own time limits | Open, partly inherent |
| X10 LOW: guide faults | Fixed, not re-checked (Y9 docs) |
| X11 LOW: a backup traceback | Re-checked |

### CONFIRM-3 (`hardening/CONFIRM-3.md`, `hardening/fix-integrity-2.md`)

New: 1 BLOCKER, 4 HIGH, 3 MEDIUM, 4 LOW. The main goal was reached at the database-owner level. **No
reviewer has looked at the fixes below.**

| Finding | Status |
|---|---|
| Y1 BLOCKER: the database owner, without keys, made gifts land on an account the church had left or never chose; every check said ok; no email | Fixed, not re-checked |
| Y2 HIGH: deleted rows went unseen (an officer taken out of every alert; an older contact address put back) | Fixed, not re-checked |
| Y3 HIGH: a disabled officer came back by replaying their earlier row | Fixed, not re-checked |
| Y4 HIGH: a lapsed change put back took effect at once without a new alert | Fixed, not re-checked |
| Y6 HIGH: the documented `upgrade-integrity` command sealed forged rows | Fixed, not re-checked |
| Y5 MEDIUM: the contact address's stop could be disarmed | Fixed, not re-checked |
| Y7 MEDIUM: the database login could silence the integrity alert | Fixed, not re-checked |
| Y8 MEDIUM: the database login could change the privacy policy at once | Fixed, not re-checked |
| Y9 LOW: no guidance or recovery after "integrity failed" | Fixed, not re-checked (`recover-integrity`, runbook) |
| Y10 LOW: an outsider can use up an officer's sign-in link limit | Open |
| Y11 LOW: one unreadable key row stops a church's giving, not only its changes | Answered (stated) |
| Y12 LOW: one runbook step cannot be practised in practice mode | Runbook says so |

---

## 6. Blind giving, plainly

**Pastor Rick has the final say on every setting below.** These are the defaults built.

**Who sees what.**

| Role | Can see | Cannot see |
|---|---|---|
| Leader | Totals by fund | Deposits, names, any one person's amount |
| Bookkeeper | Totals; each deposit by fund, with fees and corrections, when the hiding rule allows | Names, gift-by-gift lines |
| Officer | As the bookkeeper, plus settings, people, sign-off, alerts, the record of who looked | Names, gift-by-gift lines |
| Giving steward | One giver's record and a deposit's lines, to fix a problem | Anything without typing a reason and a fresh authenticator code |
| Reviewer | Totals and the record of who looked | Off unless the church turns it on |

**The rules.**

- **Totals count only money already deposited**, by the date of the deposit, and are brought up to date
  **once a month** by default. A church may choose "after each deposit", which a second officer must
  approve. An update waits until at least the threshold of new givers are in it.
- **A deposit shows a fund split only when enough givers are behind every figure.** Otherwise it shows
  as a total only. The threshold is 3 and cannot go lower.
- **The minimum group counts people, not addresses.** Givers who paid with the same card or bank account
  count as one person. Gifts from anyone with a church role (officers, stewards, bookkeepers, leaders),
  and from anyone sharing their card, count as nobody.
- **The steward's look-up is written to the record, in its own step, before the name is shown.**
- **Export is off for everyone by default.** Turning it on, or letting the steward export names, is a
  widening that a second officer must approve.

**What can still be worked out.**

- A deposit holding one gift: its bank amount is that gift less the fee. The bank statement shows it anyway.
- A determined insider who gives under invented addresses with several cards still counts as several
  people. One who never gives under their own address counts as one person, not nobody.
- After a double payment is explained by the steward, the deposit's amount less its gifts shows the size
  of the extra payment.
- **Anything in Stripe's own dashboard.** Anyone with a login to the church's Stripe account can see every
  giver and amount. Keep very few Stripe logins.
- Blind does not hide records from a court, the IRS, an auditor or a giver's own request.

**The cost.** A small church will see most deposits as a total only. There is no running total: money
appears on the totals screen once it is in the bank and the monthly update has run.

---

## 7. Every assumption about Stripe not yet verified

From `giving/docs/dev/verify-with-stripe.md`: **28 items**. Nothing in this build talked to Stripe.
Each must be checked in a Stripe test-mode account, with a restricted key, before any real money.

**Charging once** (a wrong answer here could mean a double charge)

- 4. Finding a payment by our own reference is complete and quick enough; a 48-hour margin covers clock differences.
- 5. Repeating a request with the same "idempotency key" (a label that tells Stripe it is the same request) returns the first answer, for at least 24 hours.
- 21. Our replay window (20 hours, at most 23) is inside what Stripe really keeps.
- 8. Which error answers may still have charged (server errors, conflicts, dropped connections) and which never did.
- 9. The exact answers to charging a saved card or bank account without the giver present.
- 26. Cancelling a failed payment is allowed with our key, and a cancelled payment can never succeed.
- 27. Cancelling the payment of a completed hosted checkout page. Stripe's documentation may say this is not allowed; if so, those gifts are held for an officer (noise, not a double charge).

**Failures and returns**

- 1. A bank debit returned after it succeeded looks different from one that failed before; the code tells them apart by one field.
- 7. Bank failure codes arrive where the code reads them.
- 18. Card decline codes and brands are as Stripe's pages say.
- 25. The time used for a bank gift's date.

**Key safety**

- 2. The probe: a key without a money-moving permission gets a "permission missing" refusal on every route tried. If some routes answer differently, every key stays pending until the probe is adjusted.
- 24. Restricting a key to our servers' addresses works with the probe.
- 22. Setting Stripe's library logging to "warnings only" keeps names and emails out of our logs.

**Stripe's messages**

- 3. The event list: order, paging, 30 days kept, error on an old position.
- 20. Message signatures, the five-minute tolerance, retries for three days, then the address disabled.
- 23. Which message types cover every case we apply.

**Hosted checkout and saved methods**

- 13. Which details come back with a completed page; where the bank permission ("mandate") is.
- 14. Creating the Stripe customer first; two pages at once give one customer.
- 15. Page settings, expiry, and the return address filled in.
- 16. Asking for instant bank verification leaves no account waiting for small test deposits.

**Disputes, refunds, deposits and fees**

- 6. Dispute statuses and which ones take money.
- 11. Where the fee is, when it is late, and zero when fees are billed separately.
- 12. Deposit (payout) dates and the lines listed in each, including the deposit's own line.
- 17. Refund statuses.
- 19. Removing a saved method twice, or one that does not exist.

**Library and fingerprints**

- 10. Field names and shapes for library version 17.1.0 and the pinned API version.
- 28. A card or bank account has the same fingerprint across customers (the blind-giving people count relies on it; if wrong, protection is lost, not money).

---

## 8. What is not built or not finished

**Pilot** = before any real money at one church. **Publishing** = before the code is made public.

| Item | When it matters |
|---|---|
| The 28 Stripe behaviours, unchecked (section 7) | Pilot |
| The signed-list fix (Y1 to Y8) has had no independent attack | Pilot |
| Gate A outside human review; legal review of the DRAFT wording | Pilot |
| **No real email sender.** Every receipt, alert, sign-in link and digest goes to a file on the server, which the operator must pass on | Pilot |
| Officer grants take effect 24 hours after the grant by the database's clock, not after proven delivery of the alert (fix-integrity-2 section 3) | Pilot |
| 22 race-only mutation gaps; database query faults at 88% against a 90% target; no mutation testing on the hardening code | Pilot |
| Not attacked by any reviewer: two job runners at once on a change, approve and cancel at once, a crash while a change takes effect, a killed restore, master-key retirement end to end, the account-change waits on real clocks past their first steps (CONFIRM-3 "could not try") | Pilot |
| A steward cannot pause or cancel a giver's repeating gift, see a giver's permission text, or print a giver's statement; no paper statement for givers without email | Pilot (if the church has such givers) |
| Restricting the Stripe key to our servers' addresses (S9) is not enforced | Pilot |
| Checkout's unit tests still run on hand-made stand-ins: 159 test functions (235 cases). The same behaviour also runs on the real parts in `tests/integration/checkout` | Pilot |
| Master keys come from an environment setting only; no cloud key service | Publishing (and before any shared service) |
| Placeholders the maintainer must set: security contact, maintainers, conduct contact, copyright holder, repository address, release signing method, version scheme | Publishing |
| No release signing; the secret scan covers `giving/` only, not the whole repository or its history | Publishing |
| The planning documents (`docs/giving/`) and ADRs 0001 to 0002 name a real person and church | Publishing |
| An outsider can use up an officer's sign-in link limit for the hour (Y10) | Can wait |
| One key row the program cannot open stops a church's giving and sign-in links (Y11) | Can wait |
| The backup login can lift its own time limits (X9; partly inherent) | Can wait |
| 62 LOW mutation gaps | Can wait |
| No command closes a church; no screen deletes a pending processor account | Can wait |
| The weekly digest's signed-list line is checked by `verify-audit`, not shown on the church's record page | Can wait |
| A per-card limit on gifts made in someone else's name (CONFIRM N5) | Can wait (a decision) |
| Changing a repeating gift's cadence (monthly to weekly) is not offered on the web | Can wait |
| The command line takes an officer's name and email as arguments (they stay in shell history) | Can wait |
| The job table keeps only each job's last run | Can wait |
| No yearly tie to Stripe's 1099-K figures (reconcile hand-back) | Can wait |
| Two protections not proven by removal (an alert's repeat guard; the lapse rule in the signed list) | Can wait |
| The upgrade tests do not cover data written by the program as of migration 0013 | Can wait (no real install exists) |
| Runbooks are DRAFT and have not been walked by a volunteer | Pilot |

---

## 9. Findings answered rather than fixed

| Finding | Reason given |
|---|---|
| Phase 0 L4: row counts in database statistics are visible across churches | No rows or values are visible; documented in `security-model.md` |
| Vault F9: the key-wrapping format does not name the key kind and version | Format pinned by a test; out-of-order versions refused |
| Ledger L4: one filter cannot be proved by a test | Only succeeded gifts have the date it filters on; kept as a statement of intent |
| Authz F18: no type check per audit value | The registry was final for that phase; values are ids and codes by another rule |
| R2 F10: one process holds the master key (web and jobs) | Architecture, documented |
| R3 F8: "the church is told" means the operator's mail file | No real email in this build (D21); documented in `configure.md` |
| Sign-in token kept in the emailed link (I2 D4) | A typed code is a design change; the address is kept out of logs and other sites; flagged for later |
| A deposit holding one gift shows its amount | The bank statement shows it anyway |
| After the steward explains a double payment, its size is visible by difference | Accepted by the lead (fix round 3 item 4) |
| The webhook address's status tells whether a church id exists; 405 against 404 | The routes are public in the source |
| Signed Stripe messages refused while a flood fills the limit | The catch-up job fetches them later |
| R4 20: a step-up right after sign-in was refused | Answered in the runbook; later the sign-in code counts as fresh for one minute |
| R4 21: a church can open with one officer | By decision; the guides ask for a second officer first |
| Two officer accounts older than 90 days can override the contact address's stops in about 31 days | The designed rule; announced weekly; any officer can stop it |
| Y11: one key row stops a church's giving | Stated; the fallback was not built |
| X9: the backup login can change its own session settings | PostgreSQL allows every login this; no role-level way to forbid it |
| CONFIRM N5: a per-card limit on unconfirmed gifts | The card is known only after payment; a limit would mean holding a paid gift. Left to the lead |
| Two colluding officers; the operator with master keys; a whole-state rollback | Inherent; stated in `security-model.md` and `threat-model.md` |

---

## 10. What Shane and the church still have to decide

**For Shane.**

1. **Who the outside reviewers are.** Gate A (a person with payments or security experience reviews the
   scheduler, deposit matching and key handling) and the legal review of the DRAFT wording, including
   the repeating-gift permission text and the bank-debit wording.
2. **Licence.** AGPL-3.0 was chosen by default (ADR 0002). MIT is the alternative; it allows closed,
   fee-taking copies.
3. **Who operates any shared service, and who holds the master keys.** The findings argue against the
   keys being held by one volunteer alone. The options, without choosing:

   | Option | What it means | Main cost |
   |---|---|---|
   | Each church hosts its own copy (`PLAN.md` 1.6 A) | Each church holds its own keys and data | Each church needs someone to run upgrades, backups and checks |
   | A shared service run by an organization (`ENGINEERING-STANDARDS.md` 7) with the keys held by more than one person, or in a cloud key service | Churches need no technical person | Needs a nonprofit or sponsor, Gate B, legal work; a cloud key service is not built |
   | A shared service run by one volunteer | Simplest to start | One person holds every church's keys; the reviews show what that access can do; the plan calls it "not recommended" |

   Note: `PLAN.md` "Decisions so far" first says "each church gets its own copy, no shared service",
   then later "open source, plus a free shared service". Both lines are still in the table.
4. **A second maintainer** (the standards require one before opening to any church).
5. **Whether and when to publish.** The planning documents name a real person and church and need a pass
   first; the maintainer placeholders must be set.

**For the church (Pastor Rick and the board).**

6. The blind-giving settings in section 6, and the questions in `PLAN.md` 5.5: kept blind from whom,
   who is the steward and backup, who holds Stripe logins, whether reviewers may open records.
7. Opening the church's own Stripe account and applying for the nonprofit rate (the church's job).
8. The other questions in `PLAN.md` part 8 (legal name, funds offered, cover the fee, CPA and attorney).

**Lead decisions made during the build that you may want to reverse.**

| Decision | Where |
|---|---|
| A failed repeating gift is retried for 10 days after its due date (day after, +4, +9), then given up | Decisions 4 |
| A charge whose answer was lost and cannot be found is marked failed for good and never retried automatically ("a double charge is worse than a missed gift") | Decisions 2, R3 |
| A missed repeating gift is charged at most 3 days late; later, skipped | Decision 3 |
| Turning giving off skips that day's repeating gifts; they are not caught up | Decision 35 |
| Totals count deposited money by deposit date, monthly by default | Fix rounds 2 and 3 |
| Waits: steward 24 hours; officer added, removed or reset 24 hours; account change 72 hours after proven delivery with a second unlinked officer, 7 days without one, 14 days after a recent officer removal; contact address change 7 days; a third stop by the contact address holds a change 30 days; integrity recovery 72 hours; "not linked" means not in the last 90 days | fix-A, fix-confirm, runbooks |
| A disabled user is never re-enabled | Integration |
| A gift given while signed out is "unconfirmed" and left off the giver's statement until they confirm it | join-A-B |
| The web "ready" page means "can serve pages"; job health is in the `health` command | fix-B |
| A church may open with one officer | R4 21 |
| The sign-in token stays in the emailed link | Fix round 3 |
| Bank accounts by instant verification only | Decision 33 |
| A gift with an unexplained extra payment is blocked from any new charge for good, even after a refund | Fix round 3 |
| Only the steward can explain an unexplained payment | Fix round 3 |
| The sign-in code counts as a fresh code for one minute | fix-A |
| The pretend processor ships in the program (for practice mode), not only in tests | fix-B, ADR 0041 |
| A changed date for a repeating gift starts no earlier than the next period by the old and new cadence | Fix round 3 |

---

## 11. Suggested next steps, in order

1. Read this report.
2. Try practice mode yourself: `giving/docs/self-host/trial.md`.
3. **With your yes**, verify the 28 Stripe behaviours in Stripe's test mode, using a test account and a
   restricted key that you or the church create. Nothing in this build did this.
4. Have a fourth independent reviewer attack the last fix (the signed list) at the database-owner level.
5. Decide on a real email sender, and close the "pilot" items in section 8.
6. Find the outside human reviewer (Gate A) and the attorney for the wording.
7. Take the blind-giving settings to Pastor Rick.
8. Only then decide about a pilot.

---

## 12. Where everything is

| What | Path |
|---|---|
| The plan | `docs/giving/PLAN.md` |
| The standards (Gate A is section 9) | `docs/giving/ENGINEERING-STANDARDS.md` |
| The build document | `docs/giving/BUILD.md` |
| Legal research; processor comparison | `docs/giving/LEGAL-RESEARCH.md`, `docs/giving/PROCESSORS.md` |
| Build notes, package reviews, hardening notes | `giving/docs/build-notes/`, `giving/docs/build-notes/reviews/`, `giving/docs/build-notes/hardening/` |
| The lead's decisions after review | `giving/docs/build-notes/DECISIONS-AFTER-REVIEW.md` |
| Security model; threat model; architecture | `giving/docs/security-model.md`, `giving/docs/threat-model.md`, `giving/docs/architecture.md` |
| Stripe items to verify | `giving/docs/dev/verify-with-stripe.md` |
| Decision notes | `giving/docs/adr/` |
| Self-host guide; practice mode | `giving/docs/self-host/`, `giving/docs/self-host/trial.md` |
| Runbooks; user page | `giving/docs/runbooks/`, `giving/docs/user/README.md` |
| Release checklist; changelog | `giving/docs/release-checklist.md`, `giving/CHANGELOG.md` |
