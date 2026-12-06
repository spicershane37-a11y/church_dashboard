# R4: notes and documentation check (hardening)

Reviewer R4, 2026-12-06, at commit `0cf711b` ("docs: the fix-round-2 hand-back note").
A reviewer's report: faults only. Nothing in `src/` or the guides was changed.

## How this was done

I read the project as a newcomer: `README.md`, `CONTRIBUTING.md`, `SECURITY.md`,
`GOVERNANCE.md`, `CODE_OF_CONDUCT.md`, `docs/dev/setup.md`, every page of `docs/self-host/`,
`docs/runbooks/` and `docs/user/`, `architecture.md`, `security-model.md`, `threat-model.md`,
`release-checklist.md`, `support-policy.md`, `CHANGELOG.md` and the ADRs. Source was read only
afterwards, to explain a failure or to check a claim.

- A fresh copy of `giving/` in `/tmp/r4-scratch/fresh/` and a fresh virtualenv
  `/tmp/r4-venv` (linked as `.venv`), Python 3.13.18, PostgreSQL 16.15 on port 5614
  (`/tmp/r4-pg`, `trust` login, run as the `postgres` user because the shell is root).
- `pip install --require-hashes --no-deps -r requirements.txt -r requirements-dev.txt`:
  worked, 9 seconds.
- `scripts/check.sh --fast` with `GIVING_TEST_DATABASE_URL` pointing at port 5614: ruff,
  format, mypy clean; **5350 passed in 18 min 38 s**. `bandit -q -r src` clean. `pip-audit`
  and the coverage run were not done (pip-audit needs an outside host; coverage is a second
  20-minute run).
- The self-host guide followed with `GIVING_ENVIRONMENT=production`: `setup-database`, two
  churches, first officers invited and signed in by script over plain HTTP (cookies carried by
  hand, `Origin: https://localhost:8443`), sign-in links read from `GIVING_MAIL_FILE`, the TOTP
  computed from the enrolment key, profile, fund, processor, open, switches, a card gift, the
  jobs, backup, restore into two databases, `verify-audit`, key rotation, index rotation, a
  second master key with `rewrap-keys`, `migrate` again, every off switch, `status`, `health`,
  `checks`, `reset-authenticator`.
- The fake processor cannot be reached by any documented route (finding 3). To finish the
  trial I wrote a harness (`/tmp/r4-scratch/run/trial.py`) that serves the real app on the real
  database with a `FakeProviderRegistry`, as `tests/fixtures/real_stack.py` does, and added
  the fake account through `ChurchAdmin.add_processor`. Everything after that went through
  the web pages and the command line.

Scripts and logs: `/tmp/r4-scratch/run/` (wrapper `g`, `web.py`, `officer_signin.py`,
`drive.py`, `trial.py`, `mail.txt`, `serve.log`), `/tmp/r4-scratch/check-fast.log`.

## Findings

Severity: BLOCKER = a newcomer cannot go on, or would do something unsafe; HIGH; MEDIUM;
LOW.

### Self-host: install, back up, restore, keys

**1. The documented backup command fails, and leaves a file that looks like a backup.** BLOCKER
- Where: `docs/self-host/backup-restore.md` table line 10 and "Backing up" lines 19-21.
- Did: `pg_dump --format=custom --file=giving-$(date -u +%Y%m%d).dump 'postgresql://giving_owner:...@127.0.0.1:5614/giving_r4'`.
- Happened: `ERROR: query would be affected by row-level security policy for table "adjustments"`
  (every table has FORCE ROW LEVEL SECURITY, which binds the owner too). Exit 1, but a
  340 KB `giving-20261206.dump` stayed on disk. A cron job that ignores the exit code keeps
  making such files every night. The obvious repair is worse: `pg_dump --enable-row-security`
  as `giving_owner` exits **0** and writes a dump with **no rows** (audit_log 0, gifts 0),
  because no church is set. Only a superuser dump (`postgres`) held the data
  (audit_log 24 rows, gifts 1).
- Expected: a command that works, the login it needs, and a warning that an exit code must
  be checked and that an owner dump is empty.

**2. The restore steps cannot be followed.** BLOCKER
- Where: `backup-restore.md` "The weekly restore test" step 1 (lines 31-33), and "Getting a
  copy back" step 2 (line 43).
- Did: `setup-database` for a scratch database, then `pg_restore --no-owner --role=giving_owner --dbname=<scratch> <dump>`.
- Happened: `setup-database` has no way to "not let it migrate" (`giving setup-database -h`
  shows no options); it applied 0001 to 0007. The restore then failed with **495 errors**
  (objects already there; `permission denied for function lo_from_bytea`). What worked: an
  empty database `create database ... owner giving_owner` and `pg_restore --exit-on-error`
  **as the superuser, keeping owners**; then `health` ready, `verify-audit` ok for both
  churches, and `rotate-key` re-sealed every value with the real master keys (so the sealed
  data opened). None of that is written.
- Also: step 2 of "Getting a copy back" says to do step 1 "on the real machine".
  `setup-database` "makes (or resets) the two roles with the passwords in the two URLs"
  (`install.md` line 46): run there with scratch passwords, it resets the live logins.
- Expected: a tested restore procedure, step by step, that does not touch live roles.

**3. A trial cannot use the fake processor, and nothing says so.** BLOCKER (for a trial)
- Where: `docs/self-host/install.md` section 4 (lines 73-78), `README.md` line 13 ("Everything
  here runs on a fake payment processor and Stripe's test mode"), `docs/dev/setup.md` "Run the
  app" last paragraph.
- Did: looked for a way to connect a church to the fake processor for a trial.
- Happened: the settings screen offers only a Stripe restricted key, mode Test or Live. The
  program builds its services without a fake registry (`ops.compose.build_services`:
  "the program passes none, so only real accounts work"). A Stripe test key needs
  `api.stripe.com`. So a self-hosted trial cannot take a test gift without writing Python
  against the test fixtures. When I did that, the real CLI then failed on that church
  (finding 9).
- Expected: either a documented trial mode (for example `GIVING_ENVIRONMENT=development` with
  a fake processor), or a plain statement that a trial needs a Stripe test account.

**4. A live Stripe key is accepted in this build.** HIGH
- Where: `README.md` lines 12-14 ("There are no live keys"), `self-host/README.md` lines 3-6.
- Did: on the settings screen, added `rk_live_FAKE...` with mode Live (`GIVING_ENVIRONMENT=production`).
- Happened: 200. "Account ...: stripe, live mode, pending", with "Check the key and use this
  account" offered. (I did not press it; it would call Stripe's live API.) The pending account
  then blocks adding a test key (generic "That change was not accepted"), and no screen
  removes it.
- Expected: the README's promise kept in code (refuse live mode until Gate A), or the README
  saying that the only guard is the operator's own care. As it stands, a church could open for
  real money and no document stops it except the README's words.

**5. `install.md` step 2 fails as written.** HIGH
- Where: `install.md` lines 39-44 (step 2 exports three URLs; "Configure" is step 3).
- Did: exported the three URLs and ran `setup-database`.
- Happened: `error: GIVING_ENVIRONMENT must be one of...` (exit 2). Then, one at a time,
  `GIVING_DATABASE_URL is required`, `GIVING_PUBLIC_BASE_URL is required`, and the master
  keys. Every setting of `configure.md` is needed before step 2. The errors also come one per
  run, not all at once.
- Expected: configure before setup, or a list of what `setup-database` needs.

**6. A wrong master key is accepted and breaks every later seal.** HIGH
- Where: `keys.md` (all), `configure.md` line 26 ("Master keys that are not valid ... are
  refused"), `backup-restore.md` step 2 of the restore test.
- Did: on the restored copy, `rotate-key test-church` with a freshly made, wrong
  `GIVING_MASTER_KEYS`.
- Happened: exit 0, "seal key version: 2, values left under older keys: 5". The church's new
  current seal key is wrapped by the wrong master key. After that, with the **right** key,
  `invite-officer` failed: `refused: this vault cannot open that data key` (exit 3). Only
  another `rotate-key` with the right key repaired it. Nothing checks that the configured
  master keys open the database's keys before writing new ones. An operator who mistypes the
  key during a restore or a master-key change, then rotates (the yearly chore), leaves the
  church unable to seal anything.
- Expected: `health` (or start-up) refuses master keys that open no church's key; `keys.md`
  says to run `health` or `verify` first and how to tell the right key.

**7. `events_catch_up` reports success while an account fails.** HIGH
- Where: `run.md` lines 118-128 ("while catch-up succeeds, the books are complete"); the
  `Something Looks Wrong` and `Give Money Back` runbooks depend on the same idea.
- Did: `run-due` with a church whose processor account could not be opened.
- Happened: log `events catch-up: an account failed (ConfigError)`, but the job line was
  `events_catch_up: ok, 1 churches, 0 failed` and its last success was recorded. A
  `stuck_items` row was written (`events_catch_up`, tries 1, `configerror`) that `checks` would
  list, but the job's own success, which the guide tells the operator to watch, says
  nothing.
- Expected: the guide to say "and `checks` lists no `events_catch_up` item", or the job to
  report the account as failed.

**8. The officer's sign-in address is in no document.** MEDIUM
- Where: `install.md` line 75 ("asks for a sign-in link on the church's page"), the CLI's
  "next: they ask for a sign-in link on the church's page", `officer-changing.md` step 2.
- Happened: `/c/<slug>/sign-in` is the **giver** sign-in ("Sign in to Manage My Giving").
  Church users use `/c/<slug>/church/sign-in`, found only by reading the routes. No email is
  sent to an invited officer, so the operator has to pass on an address that is not written
  down anywhere.
- Expected: the address in `install.md` and in the CLI's "next:" line.

**9. One church's error stops `checks` for every church.** MEDIUM
- Where: `run.md` line 96 ("One church never blocks the others"), `alerts.md` (every
  "`checks` shows it").
- Did: `checks` with one church on an account the program cannot open.
- Happened: `error: fake processor accounts are for tests only`, exit **2** ("the command or
  a setting is wrong, nothing done"). Nothing was listed for the other church, so the
  set-aside items, the overdue jobs and the oldest item could not be read. `run-due` did
  isolate the church; `checks` did not. Reached here only through the fake account, but any
  error a church's account raises in the self-check does the same.
- Expected: `checks` reports that church's error and carries on.

**10. `health` says `ready: yes` and exits 0 while jobs fail.** MEDIUM
- Where: `install.md` line 64, `upgrade.md` step 6, `run.md` "Health".
- Happened: with daily_run, payouts, self_check and reprobe failing and one set aside,
  `health` printed `ready: yes`, the overdue list, and exited 0. The guides treat "ready: yes"
  as the success test of an upgrade. The CLI `jobs` output calls the job scope "charging
  churches"; `run.md` calls it "active".
- Expected: the guides to say that `ready` means only "database and migrations", and that
  `checks` is the test.

**11. The mail file is created world-readable.** MEDIUM
- Where: `configure.md` lines 44-47 ("readable only by the account that runs the program").
- Happened: `GIVING_MAIL_FILE` was created `-rw-r--r--` (umask 022). It holds sign-in links
  that work for 15 minutes, and givers' receipts.
- Expected: the program creates it 0600, or the guide says to create it with `install -m 600`
  first.

**12. `reset-authenticator` needs a user id nobody can find, and has no identity check.** HIGH
- Where: `run.md` line 43, `officer-changing.md` step 5, `alerts.md`.
- Did: `reset-authenticator test-church <id>` with the id printed by `invite-officer` long
  before.
- Happened: it worked ("the church's contact address and officers are told"), even for a
  church with **no** contact address (test-church's profile was empty). No command lists a
  church's users, so in practice the operator must query the database. No page says that
  the operator must confirm who is calling before resetting. A phone call from "the
  treasurer" is the classic way to take over such an account.
- Expected: a way to find the id, and a runbook step: confirm the person through a second,
  known channel (another church leader, a known phone number) before resetting.

**13. Key pages: smaller gaps.** LOW
- `keys.md` step 1 "Restart": restart what (the web process, the timer, both)? Step 2 "For
  every church": no command lists the slugs except `status`. Rotating is said to be audited;
  it is.
- `configure.md`'s "`GIVING_OWNER_DATABASE_URL`: leave it out of the running program's
  environment", but `install.md` exports it in the same shell as everything else, and nothing
  warns when it is present.
- `install.md` line 14 starts at `cd giving`, with no word on getting the code (clone URL,
  release archive, checksum).

### The developer page

**14. `docs/dev/setup.md` worked, with small gaps.** LOW
- The test suite takes about 19 minutes and sat at 32% for over 10 minutes (an exhaustive
  oracle test, `tests/property/authz/test_authz_deposits_oracle.py`). The page gives no time,
  so a newcomer may think it hung.
- `scripts/dev-postgres.sh` keeps its state in `/tmp/giving-dev-postgres.state` by default.
  On this shared machine another user's file was already there, so `start` would refuse.
  There is also no way to choose the port.
- An interrupted run leaves its `giving_test_*` database behind.
- The tests ran unharmed while `setup-database` reset the shared roles' passwords, because
  the throwaway cluster uses `trust`. Worth saying, since the tests and a dev app on one
  cluster share role names.

### Runbooks

**15. Monthly Check step 5 cannot be done, and its rule is wrong.** HIGH
- Where: `runbooks/monthly-check.md` step 5.
- Did: opened "The record of who did what" as an officer.
- Happened: the page has no chain head at its bottom: only rows of numbers, codes and ids.
  The weekly email carries **two** different heads (for example "Latest entry number: 17 ...
  fingerprint d534bf06...(64 hex)" and "Record check: the latest entry is number 23,
  fingerprint 388d6688... (16 hex)"). The live log has moved on by the time anyone compares,
  so "They must agree" is false on any working day. A tired volunteer following it declares
  an incident.
- Expected: say which number to look up in the log, and that the email's fingerprint must
  match that entry, not the latest one. Put the fingerprint on the page.

**16. Screens named in the runbooks do not exist or have other names.** HIGH
- `year-end.md` steps 3-4 and `send-statement-again.md` steps 2-3: there is no
  **Statements** screen for church users, no "Send again" button (it is "Email a copy of
  the YYYY statement" on the steward's look-up page), and no print option anywhere.
- `leave-the-platform.md` step 5: no command closes a church (`giving -h` lists none), and
  no screen "disconnects" the processor account (only "Stop taking gifts and go back to
  set-up").
- `monthly-check.md` step 4 **Access log** is "The record of who did what"; step 6 **Month
  sign-off** is "Sign off a month"; `data-out.md` **Export** is "Download the church's data";
  `turn-giving-off.md` step 1 "Open Settings and turn Giving off" is on the **Off switches**
  page.
- `data-out.md` step 2 "Download the gifts, funds, deposits and the audit log": the officer
  download is "totals only, never who gave", and only after a second officer approves a
  privacy change.
- The common header ("Screens ... being built alongside; where one is not there yet, the
  operator can do the step from the command line") is stale: the screens exist, and the CLI
  has none of the missing steps.

**17. No runbook for a processor outage.** HIGH
- Asked to walk "a processor outage": no runbook or self-host page covers it. What a
  volunteer sees ("The payment page could not be opened"), whether to switch giving off,
  what happens to the day's repeating gifts (unknown results, the 10-day retry window), and
  how to check afterwards (`checks`, "Gifts waiting on a person"). `run.md` "Webhooks during
  a flood" is the nearest, and it is for the operator.

**18. Suspected data leak runbook: legal claims stated as fact.** MEDIUM
- Where: `something-looks-wrong.md` steps 3-4.
- "tell the processor within 48 hours" and "the church has 30 days to notify" are stated
  as rules. Breach-notice deadlines differ by state and by data. With "(ask the church's
  attorney)" it should read "may have as little as". The step also does not say who keeps
  the evidence (logs, the mail file) before anyone "looks at the program's logs", and turning
  giving off does not stop sign-ins by an attacker who holds a session. Nothing tells the
  operator how to end sessions or turn mail off so that sign-in links stop.

**19. Off switches: two traps not written down.** MEDIUM
- Where: `off-switches.md`, `turn-giving-off.md`, the Off switches screen.
- Turning **mail** off at a church also stops sign-in links ("Mail (receipts, notices and
  sign-in links)"). An officer who does it and then signs out cannot sign back in to turn
  it on; nor can any other officer. Only the operator can undo it. No runbook warns of this.
- `off-switches.md` line 29 says the officers "are emailed that the operator changed a
  switch". The email says "Someone turned giving on or off, or paused repeating gifts. About:
  mail" for a **mail** change, says neither "on" nor "off", and does not say it was the
  operator.
- Docs say "test them regularly ... turn back with `resolved`"; `switch global giving off
  --reason resolved` is refused (right), but `switch global giving on --reason incident` is
  accepted, so the log can say a switch was turned on because of an incident.

**20. Step-up right after sign-in fails and counts toward lockout.** MEDIUM
- Did: signed in with a code, then opened Settings in the same 30 seconds.
- Happened: Settings asks for a fresh code at once. The same six numbers are refused ("That
  code did not work ... After five wrong codes, sign-in is locked for 15 minutes"), and the
  audit log records `sign_in.code_refused`. A volunteer following "Sign in with your link
  and your authenticator code" and going straight to a task meets an alarming refusal and an
  entry they did not cause on purpose.
- Expected: the sign-in counts as fresh, or the page says "wait for the next code".

**21. "Two officers at all times" is not how the guide sets a church up.** MEDIUM
- `officer-changing.md` line 17 says "never leave the church with one", and every privacy
  widening needs a second officer. But `install.md` section 4 invites one officer and opens the
  church, and the program let a church with one officer open for giving. The guide should
  ask for the second officer before opening.

**22. Runbooks: smaller points.** LOW
- `gift-did-not-go-through.md` step 1: the alert codes are `gift_failed_final` and
  `outcome_never_confirmed`, not the italic phrases. The email subjects are again different.
- The `sign-in link` email ends "If you did not ask for this, please tell another officer";
  the first officer has no other officer.
- Officer alert emails end "This alert is for your church." for one church and "This alert is
  for Test Church Inc." for another.
- `alerts.md`: error codes appear as `config_error` in `run-job` but `configerror` in
  `stuck_items`/the stuck screen.

### Wording seen by givers and church users

No em dash or en dash appears in any template, in `web/wording.py` or in the emails I received.
Every page carries "DRAFT WORDING: not yet approved by the church or its attorney" and every
email "[DRAFT]". Templates are not marked one by one (the mark comes from `base.html`).

**23. The stored permission describes a box and a button the giver never sees.** HIGH
- Where: `checkout/wording.py` lines 198 and 213; `web/templates/give_review.html`.
- Did: reviewed a monthly card gift.
- Happened: the agreed wording, which is stored and hashed as the giver's authorization,
  ends "By ticking the box and pressing Start My Gift, I agree". The page has no box, and the
  button reads "I agree. Continue to the payment page". A record that misstates how consent
  was given is weak evidence in a dispute (the very use `giver-disputed.md` step 2 makes of
  it).

**24. The statement-copy limit is stated wrong.** MEDIUM
- Where: `web/templates/manage.html` line 57 "up to three copies an hour".
- `CHANGELOG.md` line 163 and `contracts/ratelimit.py` line 93: three a **day**. After the
  third, the giver sees "Please wait an hour and try again" (`wording.TOO_MANY`), which also
  will not work.

**25. "All of it goes to the church" is untrue when the fee is covered.** MEDIUM
- Where: `give_review.html` line 5.
- The added amount pays the processor's fee; the church receives about the gift. The give page
  itself says "so the church receives about the full gift". The review page should say the
  same.

**26. Jargon and raw codes on church screens.** MEDIUM
- The record page shows `sign_in.code_confirmed`, `operator.access`, `provider.key_opened`,
  "operator operator", and full UUIDs; the set-aside page shows `item.kind.value` and error
  codes; deposit lines show `line.category.value`; settings shows "not open for giving
  (pending)"; the rate page asks for "hundredths of a percent". An older treasurer cannot
  read these. Mixed spellings: "Cancelled" and "canceled" on the same pages.

**27. Small wording faults.** LOW
- `give_returned.html`: a card gift's thank-you page says "A gift from a bank account takes
  about four business days to arrive".
- Review page: "to the **General Fund** , one time" (space before the comma); permission
  text: "Each gift goes to the General Fund fund."
- A refused key ("sk_...", or a second account) only says "That change was not accepted.
  Please check what you typed.", with no hint that a restricted `rk_` key is needed or that
  an account is already pending.
- `docs/user/README.md`: "The screens do not exist yet (Phase 2)". They do; the guides it
  promises are not written, and it uses "treasurer", which is not a role in the program.

### Consistency between documents

**28. README, architecture, security model and threat model describe Phase 0.** HIGH
- `README.md` lines 16-19: "Mostly not built yet ... Gifts, schedules, sign-in, receipts and
  the web pages are Phase 1 and later"; lines 55-57: self-host, user and runbooks "(not
  written yet)". All exist except the user guides.
- `architecture.md` line 4 ("P01 to P11 are being built"), line 33 (`web/, ops/` "Phase 2"),
  line 40 ("when built"); line 34 "0001 is the whole schema" (there are seven migrations);
  line 69 lists the global tables without the ones added later.
- `security-model.md` line 4: "most of it is not built yet".
- `threat-model.md` rows T1, T2, T5, T7, T9-T13 still say *planned* for built work, and its
  last line lists backups, restores and master-key loss as "not covered yet" (they are covered,
  and finding 1 shows the backup threat is real).
- A newcomer cannot tell from these pages what exists.

**29. ADRs not updated when decisions changed.** MEDIUM
- ADR 0035 says snapshots are counted by the date gifts were **recorded** and published when k
  givers changed something; `CHANGELOG.md` "second fix round" says totals count only money
  already **paid into the bank**, monthly by default, per deposit with a second officer. No
  ADR records that change and 0035 is not marked amended (`CONTRIBUTING.md` item 16).
- ADR 0036: "funds from fewer than the threshold ... merged into 'other funds'"; the screens
  and CHANGELOG show a deposit by fund only after totals publish, otherwise only the bank
  total. Not marked amended.
- ADR 0017: the sender writes "to the outbox table and the console only"; it writes to
  `GIVING_MAIL_FILE` or discards.
- ADR 0002 and README line 69: "Every source file starts with SPDX..."; the 32 HTML templates
  have no SPDX line.
- `run.md` line 85 "`totals` | day | publish the totals snapshot of the year in progress"
  versus the monthly cadence above.
- Rules that do agree, checked against behaviour: the 10-day retry (runbook, ADR 0040,
  CHANGELOG, the permission text); a second officer for widening privacy (CHANGELOG, settings
  page); the 15-minute link (email, wording, ADR 0037); the steward 24-hour wait (people page,
  ADR 0034).

**30. Not ready for real money: said in two places, missing in the rest.** HIGH
- README lines 9-14 say it plainly and name Gate A; `release-checklist.md` names Gate A.
- `self-host/README.md` says "Nothing here is ready for real money" but not that an outside
  review (Gate A) must come first. `install.md`, `configure.md`, the runbooks and the user
  pages say nothing, and the settings screen offers "Live" (finding 4).
- Over-claims: `backup-restore.md` lines 3-4 state as fact "backups are restored
  automatically every week ...; someone is named ...; backups cannot be deleted from the live
  system". Nothing does any of it, and the documented backup fails (finding 1).
  `upgrade.md` line 3 "A database change is always safe to apply while the previous release
  is still running" is a rule for contributors, not a tested promise. `run.md` line 120 "so
  nothing is lost" rests on finding 7. `security-model.md` line 16-18 "proves that the key
  cannot refund..." is accurate for the probe but has never run against Stripe in this build.
- Expected: one short, identical "not for real money until Gate A, an outside review" banner
  at the top of every self-host page, every runbook and the user README.

### Open-source hygiene

**31. Contribution rules are not followed by the project's own history.** HIGH
- `CONTRIBUTING.md` lines 11-13 and item 12: every commit signed off (DCO) and a named human
  accountable. `git log -- giving`: 266 commits, all authored "Claude", **0** `Signed-off-by`
  lines. Either the rule or the history must change before the code is public.

**32. Security contact depends on a feature that may not be there.** MEDIUM
- `SECURITY.md` offers only GitHub private vulnerability reporting "on this repository". The
  code sits inside a larger, apparently private repository (`church_dashboard`), the feature
  must be switched on by the owner, and there is no email or fallback contact, no PGP key, no
  named team. Rejecting reports without "a working demonstration" is strict for a project
  that wants reports; it should at least promise a reply.

**33. Governance, maintainers, conduct: placeholders.** MEDIUM
- `GOVERNANCE.md`: "a stub", one maintainer named by first name only, design decisions "made
  by the reviewing model (Fable)". No MAINTAINERS list, no decision process, no succession.
  `CODE_OF_CONDUCT.md`: own short text, enforcement "through the repository's owner on
  GitHub" with no contact. A pre-2020 well-run project would have a named maintainer list, a
  contact address, and the Contributor Covenant or similar with an enforcement address.

**34. Release, support and changelog.** LOW
- `support-policy.md` and `release-checklist.md` are stubs (honestly marked). No versioning
  scheme is stated, and there are no tags and no release signing key.
- `CHANGELOG.md` claims Keep a Changelog 1.1.0 but uses headings of its own ("Changed after the
  Phase 0 review", "Tested end to end") under `[Unreleased]`, not Added/Changed/Fixed/Security.
- No `LICENSE` copyright line or `NOTICE`: nothing says who holds copyright. The AGPL's "How
  to apply" asks for one.
- No issue templates. The pull request template and CI workflow live outside `giving/`
  (ADR 0001 accepts this). Many documents cite `docs/giving/*.md`, outside `giving/`, which
  will dangle if the folder is lifted out as ADR 0001 plans.
- `GOVERNANCE.md` and ADRs 0001-0002 name a private person ("Shane") in a document meant to be
  public; check that is wanted.

## Summary

| # | Finding | Where | Severity |
|---|---|---|---|
| 1 | Documented backup fails; owner dump empty or partial | self-host/backup-restore.md | BLOCKER |
| 2 | Restore steps impossible; setup-database cannot skip migrate; resets live roles | self-host/backup-restore.md | BLOCKER |
| 3 | No documented way to trial on the fake processor | install.md, README | BLOCKER |
| 4 | Live Stripe key accepted despite "no live keys" | README, settings screen | HIGH |
| 5 | install.md step 2 fails before configure | self-host/install.md | HIGH |
| 6 | Wrong master key accepted; rotate then breaks sealing | keys.md, configure.md | HIGH |
| 7 | events_catch_up "ok" while an account fails | self-host/run.md | HIGH |
| 8 | Officer sign-in address not documented | install.md, CLI | MEDIUM |
| 9 | One church's error aborts `checks` for all | run.md, alerts.md | MEDIUM |
| 10 | health "ready: yes" while jobs fail | install.md, upgrade.md | MEDIUM |
| 11 | Mail file world-readable | configure.md | MEDIUM |
| 12 | reset-authenticator: no way to find id, no identity check | run.md, officer-changing.md | HIGH |
| 13 | Key and install pages: small gaps | keys.md, configure.md, install.md | LOW |
| 14 | Dev set-up: time, shared state file, leftovers | dev/setup.md | LOW |
| 15 | Monthly Check chain-head step impossible and wrong | runbooks/monthly-check.md | HIGH |
| 16 | Runbook screens missing or misnamed; no close-church | runbooks/* | HIGH |
| 17 | No processor-outage runbook | runbooks/ | HIGH |
| 18 | Data-leak runbook: legal deadlines as fact; no session/mail stop | something-looks-wrong.md | MEDIUM |
| 19 | Off switches: mail off locks out sign-in; vague alert | off-switches.md | MEDIUM |
| 20 | Step-up right after sign-in refused, counts to lockout | web sign-in | MEDIUM |
| 21 | One-officer church can open; guide never asks for a second | install.md | MEDIUM |
| 22 | Runbooks: small points | runbooks/*, emails | LOW |
| 23 | Stored permission mentions a box and button that do not exist | checkout/wording.py | HIGH |
| 24 | "three copies an hour" (it is a day) | manage.html | MEDIUM |
| 25 | "All of it goes to the church" with fee cover | give_review.html | MEDIUM |
| 26 | Raw codes and jargon on church screens | templates | MEDIUM |
| 27 | Small wording faults | templates, user/README | LOW |
| 28 | README, architecture, security, threat model describe Phase 0 | those pages | HIGH |
| 29 | ADRs not amended (0035, 0036, 0017, SPDX) | docs/adr | MEDIUM |
| 30 | Gate A missing from guides; backup and other over-claims | self-host, runbooks | HIGH |
| 31 | No DCO sign-off on any commit | CONTRIBUTING.md vs history | HIGH |
| 32 | Security contact relies on GitHub feature only | SECURITY.md | MEDIUM |
| 33 | Governance, maintainers, conduct are placeholders | GOVERNANCE.md, CODE_OF_CONDUCT.md | MEDIUM |
| 34 | Release, support, changelog format, copyright | several | LOW |

Counts: BLOCKER 3, HIGH 12, MEDIUM 14, LOW 5 (34 findings).

What worked as written: the locked install; `check.sh --fast` (5350 passed); `serve`
with no access log (no token or address in `serve.log`); `/health` and `/ready`; `create-church`,
`invite-officer`, the sign-in link in the mail file, authenticator enrolment by key; the
settings checklist; opening a church; a card gift through to its receipt; `run-due` isolating
a failing church and setting a job aside after five failures with one officer alert; `migrate`
(re-run: "applied: none"); `rotate-key`, `--resume`, `rotate-index-key`, `rewrap-keys` (4, then
0) and retiring master key 1; `verify-audit` on the live and restored databases; every off
switch, `status`, and each change in the audit log.
