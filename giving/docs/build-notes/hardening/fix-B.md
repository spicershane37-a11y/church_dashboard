# Hardening fix B: operations and documentation

Fix builder B, 2026-12-06, from `4fcae4b` on the branch `worktree-agent-aadebf6e2188ade3c`.
Work list: all 34 findings of `R4-docs.md`, R2 F4, F9, F10, F11 and R3's operator-notice and
restricted-key items, except what belongs to fix builder A (who-can-do-what-alone). The lead's
decisions 1 to 9 of the brief are answered below in that order.

## What was done, by the lead's items

### 1. Backup and restore that work (BLOCKER; R4 1, 2; R2 F4, F11 S26)

- **`python -m giving backup --file FILE`** (`ops/backup.py`). Logs in with a dedicated
  read-only login, `giving_backup` (`SELECT` and `BYPASSRLS`, nothing else; made by
  `setup-database` when `GIVING_BACKUP_DATABASE_URL` is set; `db/bootstrap.py`), and refuses any
  login that row security binds (the owner's dump is empty or stops). In one read-only snapshot
  it counts every table, runs `pg_dump --snapshot` of that snapshot into `FILE.partial` (`0600`),
  reads the file back with `pg_restore` and counts each table's `COPY` lines. Only if every
  table is there with the same count is the file renamed; otherwise the partial file is deleted
  and the command prints `FAILED:` with the tables that differ and exits 1.
- **`restore --file FILE --database NAME`**: a superuser login (FORCE RLS tables can be filled
  only by a role that bypasses row security), a **new** database only (an existing name is
  refused), missing roles made `NOLOGIN` with no password and existing roles never touched
  (no live password is reset), `pg_restore --exit-on-error --single-transaction`, then every
  table's count compared with the file's; any failure drops the new database.
- **`restore-check --file FILE [--keep]`**: restore into `giving_restore_check_<random>`, then,
  acting as `giving_app` under row security (`SET SESSION AUTHORIZATION`, only in `db/`),
  checks migrations, the master keys (`vault.keycheck`), every church's audit chain, and opens
  every sealed value of every church except processor keys (S7: only `providers/` opens those;
  the S7 scan test enforced this). It is a command for the operator's weekly timer; the guide now
  says the restore check runs when **their** timer runs it, and the sentence that said backups
  "are restored automatically" and "cannot be deleted" is gone.
- **Least privilege, and the risk** (`docs/self-host/backup-restore.md`): the backup login can
  read every row and write nothing; the program refuses to run as it (the pool refuses
  BYPASSRLS); its password is set only in the backup timer's environment. Anyone holding it reads
  the whole database (sealed values stay sealed). A superuser dump carries the same risk and more.
- **What else is needed to read a backup:** the master keys, kept apart (said in the guide).
- **The test:** `tests/ops/test_backup.py::test_a_backup_restored_into_a_second_database_holds_everything_and_opens`
  seeds a database through the real web pages, the processor (`FakeProvider`), webhooks and jobs,
  backs it up with the backup login, restores it into a second database (and checks the live
  `giving_app` password hash did not change), runs `restore_check` (audit chains, keys, every
  sealed value opened, row counts compared), and checks the scratch copy is dropped. Other tests
  cover the owner login refused, a partial dump deleted, a failed `pg_dump`, an existing file,
  a failed or short restore removed, the tools, and the command line.
- Requires `pg_dump`/`pg_restore` 16 on the `PATH` or in `GIVING_PG_BIN` (also in CI: the
  workflow now prints their versions).

### 2. No live keys in this version (HIGH; R4 4, 30)

`providers.keys.check_api_key` refuses anything live first (`rk_live_`, `sk_live_`, `pk_live_`,
or an account in live mode) with one message, `NOT_FOR_REAL_MONEY`: "This version is not ready
for real money. Live processor keys are refused until an outside human review (Gate A) is
done." Entry points, each with a test: adding a key (`ProviderAccounts.add_account`), opening a
stored key (the factory, including a live row written round the checks), `StripeProvider`
itself, a probe reporting live mode (never usable), and the settings route (refuses before
anything else so a full-power live key gets the plain reason; the screen offers test mode only
and says why). No setting turns it off; ADR 0041 records that lifting it is a code change after
Gate A. A database CHECK was considered and left out (ADR 0041 says why). Every self-host page,
runbook, the user README and the README carry the same banner.

### 3. Practice mode on the pretend processor (BLOCKER; R4 3; R2 F11 S19)

`GIVING_ENVIRONMENT=trial` (`core.config.Environment.TRIAL`, `ops/trial.py`):

- the real program with `FakeProvider` (`PracticeProvider`, every public call under one lock),
  whose payment page is our own `GET/POST /practice/pay/<church>/<account>/<page>`
  (`web/routes/practice.py`): "Pay with a pretend card", "... bank account", "Leave without
  paying"; the pretend processor's signed events go to the real webhook handling;
- `PracticeJobs`, a thread in the `serve` process, runs `JobRunner.run_due()` and the pretend
  processor (due steps, a payout once a day, events delivered) every minute; the command line
  refuses `run-due`, `run-job`, `run-scheduler` and `checks` in practice mode (the pretend
  processor lives in `serve`); the practice web process writes its mail to `GIVING_MAIL_FILE`;
- "Practice mode. No real money moves." on every page (`base.html`) and at the top of every
  email, with `[PRACTICE]` in the subject (`PracticeSender`);
- guards: only `trial` builds the registry; in practice mode no real processor opens
  (`refuse_real_processor`) and the settings screen accepts only the pretend processor; outside
  it, the screen refuses `fake` (`Settings.processors_allowed`); a database records once whether
  it is practice or real (migration 0010 `installation`, `ops/installation.py`) and refuses the
  other; live keys are refused anyway. `trial` and `production` are two values of one setting.
- Why the fake ships in `src/` (S19): deliberate now, for practice mode; `architecture.md` and
  `ops/trial.py` say so and how it is guarded.
- Walk-through: `docs/self-host/trial.md`; a runbook: `docs/runbooks/practice-mode.md`.
- Known limit, written in the guide: restarting `serve` forgets the pretend processor's memory.

### 4. Master keys (HIGH; R4 6; R2 F11 key reuse)

- **Key check** (`vault/keycheck.py`, migration 0010 `master_key_checks`, append-only, service
  scope): every command that opens the services and the web process
  (`ops.compose.open_services`) compares each master key with its stored check value before
  anything else; a version seen for the first time must open every church key wrapped by it, and
  church keys wrapped by a version not given are refused. `rotate-key` with a wrong key now
  exits 2 and changes nothing (test and the walk-through below).
- **One key, one purpose** (`vault/local.py`): wrapping uses `HKDF(master, "giving-wrap-v2")`
  (`kek_id` `local-v2`); the service MAC keeps its own label; the check value has its own. Keys
  wrapped before (`kek_id` `local`, the master key itself) still open; `rewrap-keys` moves them
  (it re-wraps any key whose `kek_id` differs). Tested: `test_vault_local.py`
  (format, distinct keys, legacy path) and `test_vault_keycheck.py` (a church re-sealed after
  its keys were turned into the old format, re-wrapped, values still open). `keys.md` and
  `upgrade.md` tell operators to run `rewrap-keys` once after upgrading.

### 5. Jobs tell the truth (HIGH; R4 7, 9, 10)

- Each job names the stuck-item kinds its step records (`Job.items`); if any failed during a
  church's step, the church is reported failed (`items_failed_<n>`), the run ends `failed`, and
  `run-due` exits 1. The item is not recorded twice. `events_catch_up` with an account that fails
  now says `FAILED ... items_failed_1`.
- `health`: `ready` is the database, the migrations **and** no job failing or overdue (exit 1
  otherwise; it names the failing jobs). The web `/ready` page stays "can serve" (database and
  migrations) so a load balancer keeps givers flowing while a job is behind; the guides say so.
  (The lead asked for readiness to include the jobs; the web page is the one deliberate
  exception, for that reason, and is documented.)
- `checks` runs each church on its own: an error is printed on that church's line and the rest
  are checked; exit 1 if anything needs a person, and it names failing jobs.
- The `run.md` sentence "while catch-up succeeds, the books are complete" is replaced.

### 6. Wording that matches the pages (HIGH; R4 19, 23, 24, 25, 27)

- The stored permission names the button the giver presses (`AGREE_BUTTON`, the same constant
  the page renders) and no box. `tests/web/test_giving_pages.py::test_the_stored_permission_is_the_text_the_page_showed_and_names_its_button`
  renders the review page for card and bank, takes the button label and the `<pre>` text, starts
  the gift, opens the stored text and compares.
- "three copies a day"; the covered fee pays the processor so the church receives about the
  full gift (page and permission text); the bank line on the thank-you page; "the General Fund
  fund"; the too-many-tries message no longer promises an hour.
- The operator's switch email says which switch, which way and who ("The service operator
  turned the church's mail off. ..."). A church's own mail switch never holds back sign-in links,
  officer alerts or operator notices (`ops.jobs.ALWAYS_SENT`), and the switch screen says so.
- The sign-in email no longer tells a lone officer only to "tell another officer".

### 7. Runbooks and guides (HIGH; R4 5, 8, 11-18, 22; R2 F9; R3 F11)

- Every self-host page rewritten or corrected; new `trial.md`, `processor-key.md` (the permission
  list the code actually uses, what a stolen key could still do, the address restriction).
- Runbooks use the real screen names, the record-page chain-head comparison written to match
  builder A's display ("the record page shows the current head and the head as of the last
  digest"), and say plainly what is not built (a steward cannot pause a giver's gift, print a
  statement or see the permission text; there is no close-church command). New runbooks: the
  processor outage, practice mode. "Before a reset": the identity check.
- `list-users SLUG` (ids, statuses, roles; never a name; recorded as `operator.access`).
  `reset-authenticator` refuses without `--identity-confirmed`, and says truthfully whether the
  church's contact address was told. (The alert to the officers and the contact address was
  already queued by P09; with the only officer reset it goes to the contact address.)
- The mail file is created `0600` and refused if others can read it (`ops.settings.open_mail_file`).
- `tests/security/test_docs_match_the_program.py`: every `python -m giving ...` command in the
  README, `docs/dev/setup.md`, the self-host guide, the runbooks and the user pages parses with
  the real command line; every command named in backticks exists; every address
  (`/c/...`, `/hooks/...`, `/practice/...`, `/health`, `/ready`) is in the route table.

### 8. Pages that are stale or contradict (HIGH; R4 28-34)

README (honest Status section), `architecture.md`, `security-model.md` (with a marked place,
`<!-- OPERATOR SECTION ... -->`, for builder A), `threat-model.md` (every row now names its
tests; new rows T19 to T22), ADR 0041 (no live keys) and 0042 (amends 0035, 0036, 0017, 0002,
each now marked with a pointer), `CONTRIBUTING.md` (how the code was really written; sign-off
asked of future human contributors; history not rewritten), `SECURITY.md`, `GOVERNANCE.md`,
`CODE_OF_CONDUCT.md`, a new `NOTICE` (copyright and the licence for files without an SPDX line),
`docs/user/README.md`, `docs/dev/setup.md`, `docs/release-checklist.md`.

### 9. The rest of R2 F11 and R4

- S16 (what the operator could hand over): a first, partial list for a self-hosted copy in
  `security-model.md`; the full list is still owed before any shared service.
- S20 release signing: none exists; the release checklist says the maintainer must choose one.
- S18 secret scan scope: the scan covers `giving/` only. Not changed: a scan of the whole
  repository and its history is for the maintainer before publishing (listed below).
- S19: answered by practice mode (above).
- CI timeout: 20 to 60 minutes.
- F10 (S7 not enforced by process split): not changed; the architecture records one process.

## The 34 R4 findings

| # | Finding | Outcome |
|---|---|---|
| 1 | Documented backup fails; owner dump empty or partial | **Fixed**: `backup` with the backup login, verified counts, partial deleted (item 1) |
| 2 | Restore steps impossible; resets live roles | **Fixed**: `restore` into a new database, roles never changed; `restore-check` (item 1) |
| 3 | No documented way to trial on the fake processor | **Fixed**: practice mode (item 3) |
| 4 | Live Stripe key accepted | **Fixed**: refused everywhere (item 2) |
| 5 | install.md step 2 fails before configure | **Fixed**: configure first, list of what `setup-database` needs |
| 6 | Wrong master key accepted | **Fixed**: key check before anything (item 4) |
| 7 | events_catch_up "ok" while an account fails | **Fixed** (item 5) |
| 8 | Officer sign-in address not documented | **Fixed** in install.md and the runbooks. The CLI's "next:" line of `invite-officer` is **left to A** (that command is A's) |
| 9 | One church's error aborts `checks` | **Fixed** (item 5) |
| 10 | health "ready: yes" while jobs fail | **Fixed**; the jobs command uses the guide's words for churches (item 5) |
| 11 | Mail file world-readable | **Fixed**: created 0600, refused if others can read it |
| 12 | reset-authenticator: no id, no identity check | **Fixed**: `list-users`, `--identity-confirmed`, the runbook procedure, truthful output |
| 13 | Key and install pages: small gaps | **Fixed**: restart both processes, `status` lists slugs, owner URL unset after set-up, getting the code (placeholder for the repository address). No warning in code when the owner URL is present: answered, the guides now unset it |
| 14 | Dev set-up: time, state file, leftovers | **Fixed** in docs/dev/setup.md (no script change) |
| 15 | Monthly Check chain-head step | **Fixed** in the runbook to match builder A's head display; the display itself is **left to A** |
| 16 | Runbook screens missing or misnamed | **Fixed**: real names; what is not built is said plainly (listed below) |
| 17 | No processor-outage runbook | **Fixed**: `runbooks/processor-outage.md` |
| 18 | Data-leak runbook | **Fixed**: deadlines as "may be as short as", evidence kept first, sessions ended, sign-in links stopped |
| 19 | Off switches: mail off locks out; vague alert | **Fixed** (item 6). "on --reason incident" accepted: **answered** in off-switches.md (write the true reason); no code change |
| 20 | Step-up right after sign-in refused, counts to lockout | **Answered** in the Monthly Check runbook (wait for the next code); the sign-in behaviour is **left to A** (authenticator limit) |
| 21 | One-officer church can open | **Docs fixed** (install.md, officer-changing.md ask for a second officer before opening); enforcing it is officer-creation policy, **left to A** |
| 22 | Runbooks: small points | **Fixed**: alert codes, the lone-officer sign-in email, the two spellings of an error code explained. "This alert is for your church" when the profile has no legal name: **answered**, it is the fallback for an incomplete profile |
| 23 | Stored permission mentions a box and button | **Fixed** with the page-versus-stored test (item 6) |
| 24 | "three copies an hour" | **Fixed** |
| 25 | "All of it goes to the church" with fee cover | **Fixed** (page and permission text) |
| 26 | Raw codes and jargon on church screens | **Not done** (time): the record page still shows action codes and ids, the set-aside page codes; "Cancelled"/"canceled" not unified |
| 27 | Small wording faults | **Fixed**: thank-you page, "General Fund fund", refused-key reason shown, user README. The space before a comma on the review page was **not reproduced** in the template |
| 28 | README, architecture, security, threat model describe Phase 0 | **Fixed** (item 8) |
| 29 | ADRs not amended | **Fixed**: ADR 0042; 0035, 0036, 0017, 0002 marked; run.md totals line |
| 30 | Gate A missing; over-claims | **Fixed**: one banner everywhere; backup, upgrade, run and security-model over-claims removed |
| 31 | No DCO sign-off on any commit | **Fixed** in CONTRIBUTING.md (truthful history, sign-off from now on); history not rewritten |
| 32 | Security contact relies on GitHub only | **Fixed** with a maintainer placeholder; every report gets a reply |
| 33 | Governance, maintainers, conduct placeholders | **Fixed** with maintainer placeholders; the reviewing model is no longer named as a decider |
| 34 | Release, support, changelog, copyright | **Partly**: NOTICE (copyright placeholder), release signing and versioning written as open items in the checklist. CHANGELOG format **left to the lead** (I may not edit CHANGELOG.md). Issue templates **not done**. The `docs/giving/` references are named in README as needing to travel with the folder |

## Removal proofs (R7)

Each protection was removed in a scratch copy (`/tmp/hfb-scratch/removal-copy`, never the
repository) and the named test run; results in `/tmp/hfb-scratch/removals.txt`:

| Protection removed | Test run | Result |
|---|---|---|
| backup: refuse a login bound by row security | `test_backup.py::test_a_login_bound_by_row_security_is_refused_and_writes_nothing` | failed: proven |
| backup: compare every table's rows | `test_backup.py::test_a_dump_that_does_not_hold_every_row_is_deleted_not_reported` | failed: proven |
| restore: refuse a database that exists | `test_backup.py::test_a_backup_restored_into_a_second_database_holds_everything_and_opens` | failed: proven |
| restore: never change a role that exists | `test_bootstrap.py::test_a_restore_makes_only_missing_roles_with_no_login_and_changes_none_that_exist` | failed: proven |
| keys: the master key check at start | `test_cli.py::test_a_wrong_master_key_is_refused_before_any_command_changes_anything` | failed: proven |
| keys: the derived wrapping key | `test_vault_local.py::test_the_wrap_format_is_fixed` | failed: proven |
| live keys: `check_api_key` | `test_providers_accounts.py::test_no_live_key_or_live_account_is_ever_added` | failed: proven |
| live keys: the settings route | `test_church_settings.py::test_a_live_key_is_refused_with_the_gate_a_reason` | first run **passed** (the test was satisfied by the screen's own note); test tightened (commit `d65c8bb`), second run failed: proven |
| live keys: a probe reporting live | `test_providers_accounts.py::test_an_account_that_cannot_take_gifts_or_is_of_the_wrong_mode_stays_pending` | failed: proven |
| live keys: `StripeProvider` | `test_providers_stripe.py::test_a_live_key_is_refused_and_a_test_account_refuses_live_events` | failed: proven |
| jobs: items that failed inside a step | `test_jobs.py::test_the_events_catch_up_reports_an_account_that_failed` | failed: proven |
| health: ready includes the jobs | `test_health.py::test_a_job_whose_last_run_failed_makes_the_program_not_ready` | failed: proven |
| checks: one church at a time | `test_cli.py::test_checks_reports_a_church_whose_check_fails_and_checks_the_rest` | failed: proven |
| mail file: owner only | `test_cli.py::test_a_mail_file_others_can_read_is_refused_and_a_new_one_is_owner_only` | failed: proven |
| mail switch: sign-in links and alerts still go | `test_jobs.py::test_the_mail_jobs_honour_both_mail_switches` | failed: proven |
| switch email: which, which way, who | `test_switches.py::test_the_switch_email_says_which_switch_which_way_and_who` | failed: proven |
| permission text names the button | `test_giving_pages.py::test_the_stored_permission_is_the_text_the_page_showed_and_names_its_button` | failed: proven |
| reset: the identity check | `test_cli.py::test_the_operator_resets_a_churchs_only_officer` | failed: proven |
| practice: a database is one mode for good | `test_trial.py::test_a_database_is_practice_or_real_for_good` | failed: proven |
| practice: only the pretend processor, and only there | `test_trial.py::test_practice_mode_connects_only_the_pretend_processor` | failed: proven |
| docs: a written command that does not exist (planted) | `test_docs_match_the_program.py` | failed: proven |
| docs: a written page that does not exist (planted) | `test_docs_match_the_program.py::test_every_address_in_the_guides_is_a_route` | first run **passed** (addresses written with a host were skipped); regex fixed (commit `d65c8bb`), second run failed: proven |

Script: `/tmp/hfb-scratch/removals.py`; outputs `/tmp/hfb-scratch/removals.txt` and
`removals-first.txt`. The removals ran against a PostgreSQL of their own (port 5623).

## Followed from nothing

In a fresh copy (`git archive` of the branch into `/tmp/hfb-fresh`, a new virtualenv
`/tmp/hfb-venv`, `pip install --require-hashes --no-deps -r requirements.txt`: 4 s) against a
PostgreSQL 16 of its own (port 5623, password login), I ran the guides' commands as written
(`/tmp/hfb-scratch/walk.sh`, log `/tmp/hfb-scratch/walk.log`): install.md sections 2 to 5
(`setup-database` twice, `health` "ready: NO" then "ready: yes" after `run-due`, create a church,
invite an officer, `serve` with `/health`, `/ready` and the officer sign-in page answering 200,
no address in the server log), `list-users` and both refusals of `reset-authenticator`, every
key command (a wrong key refused with exit 2, a second master key, `rewrap-keys` 4 then 0, the
old key dropped), the switches, `backup` (44 tables, 57 rows, file `0600`; the owner login
refused), `restore-check` ("result: ok"), `restore` (and its refusal of an existing name),
`verify-audit` and `health` on the restored copy, `migrate`, then trial.md (a practice database,
`run-due` refused, the practice banner on the sign-in page, the jobs run by `serve`, and each mode
refusing the other's database). The browser steps (sign-in, settings, the pretend payment page,
a gift through to its receipt and a pretend payout) were exercised by the automated test
`tests/ops/test_trial.py` against the real app and database, not by clicking in a browser.

## Placeholders the maintainer must set before publishing

- `SECURITY.md`: a security contact address read by more than one person (and optionally a PGP
  fingerprint); and switch on GitHub private vulnerability reporting.
- `GOVERNANCE.md`: the maintainers' names or handles and a project contact address.
- `CODE_OF_CONDUCT.md`: a conduct contact address.
- `NOTICE`: the copyright holder.
- `docs/self-host/install.md`: the repository address, release tags and how to check a release.
- `docs/release-checklist.md`: the release signing method and the version scheme (one proposed).
- Before publishing (not placeholders in the text): a secret scan of the whole repository and its
  history (S18); ADRs 0001-0002 and `docs/giving/` name a private person; the `docs/giving/`
  planning documents live outside `giving/`.

## Not built (named in the runbooks for the maintainer)

A steward cannot pause or cancel a giver's repeating gift, print or download a giver's
statement, or see a giver's permission text; there is no paper statement for givers without
email; no command closes a church; no screen deletes a pending processor account.

## Proposed CHANGELOG entry (for the lead to place)

```
### Changed in hardening fix B (operations and documentation)

- **Backups that hold every row.** `python -m giving backup` uses a read-only backup login,
  checks every table's rows against the database and keeps nothing partial; `restore` goes only
  into a new database and never resets a password; `restore-check` restores, checks the audit
  chains, the keys and every sealed value, and drops the copy. Put both on timers.
- **No live processor keys.** Every live key and live account is refused until the outside
  review (Gate A); the settings screen offers test mode only (ADR 0041).
- **Practice mode.** `GIVING_ENVIRONMENT=trial` runs everything on a built-in pretend processor
  with pretend money; every page and email says so; a practice database and a real one never mix.
- **Master keys checked first.** A wrong master key is refused before anything is done; the
  wrapping key is derived from the master key (run `rewrap-keys` once for every church).
- **Jobs, health and checks tell the truth.** A job fails when an item inside it failed;
  `health` is ready only when no job is failing or overdue; `checks` checks every church even
  when one fails.
- **Wording.** The repeating-gift permission names the button the giver presses; three statement
  copies a day; the covered fee is said to pay the processor; a church's mail switch never stops
  sign-in links or alerts; the switch email says which switch, which way and who.
- `list-users`; `reset-authenticator` needs `--identity-confirmed`. The mail file is owner-only.
- The self-host guide, runbooks, README and project pages were rewritten to match the program;
  a test checks every command and page they name.
- Migration 0010 (`master_key_checks`, `installation`).
```

## For the lead

- **Migration 0009 here is a placeholder** (`migrations/0009_placeholder_builder_a.sql`, `select
  1;`) so 0010 applies on this branch. When joining with A, delete it and keep A's 0009; 0010
  depends on nothing in it. `tests/tenancy/test_separation.py` and `test_grants.py` list 0010's
  two tables; A's tables will need adding beside them.
- Likely join conflicts with A: `web/routes/church.py` (the processor route), `ops/cli.py`
  (A's `invite-officer`; I did not touch it), `docs/security-model.md` (A's operator section goes
  at the marked comment), `tests/ops/test_cli.py`.
- `/ready` (web) deliberately stays "can serve"; `health` carries the jobs (item 5).
- The full check result is at the end of this note.

## Check result

`bash scripts/check.sh` in full, on commit `d0ecdc1` (the last code commit; only this note
changed after it), in a fresh `git archive` copy against a newly initialised PostgreSQL 16
cluster (port 5622, data under `/tmp/hfb-pg`): ruff, format and `mypy --strict` clean; bandit
clean (three marks added in `ops/backup.py` for its `pg_dump`/`pg_restore` calls, reason beside
them); pip-audit "No known vulnerabilities found"; **5637 passed in 23 min 41 s**; coverage
**100%** line and branch overall (16920 statements, 3908 branches) and 100% for `core/` and
`db/` on their own. Log: `/tmp/hfb-scratch/final-check.log`.

An earlier full run on `e8046b4` failed at 99.96% coverage (the switch-sentence branches, the
pretend payout cadence, a late webhook secret in the practice registry, and the provider
accounts' fake-in-live check made unreachable by the live-key refusal). `d0ecdc1` adds the tests
and removes that unreachable check (the database's `provider_accounts_fake_is_test_only` still
refuses it).
