# Run

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

Run everything from the `giving/` folder with `PYTHONPATH=src` and the settings of
`configure.md` in the environment (`install.md`, section 1).

## The web process

```sh
PYTHONPATH=src .venv/bin/python -m giving serve \
  --host 127.0.0.1 --port 8000 --forwarded-allow-ips 127.0.0.1
```

Put it behind an HTTPS proxy that serves `GIVING_PUBLIC_BASE_URL` (the pages' cookies are
`Secure`, so a browser sends them only over HTTPS) and give that proxy's address in
`--forwarded-allow-ips`, so the per-address limits see the real client.

**Always start it with `serve`**, never with `uvicorn` directly. `serve` runs uvicorn with
its access log off and the program's own request log on (one line per request: the route's
pattern, never the address itself). uvicorn's access log writes every full address, and
the sign-in links emailed to givers and church users carry their token in the address:
anyone reading such a log within the link's lifetime could sign in. If the app is started
some other way, it switches uvicorn's access log off itself as it starts, and refuses to
start if any access log would still be written (`giving.web.serve`). Do not add an access
log in your HTTPS proxy either, or set it to leave out the path (for nginx,
`access_log off;` or a `log_format` without `$request`). It reads the same
settings as the command line (`giving.ops.settings`) and builds the same services
(`giving.ops.compose`). It runs no job and sends no email: those are the job runner's.
`/health` answers while the process runs; `/ready` answers `ready` only when the database
answers and its migrations are exactly the program's (otherwise 503). `/ready` says only
whether the process can serve pages; whether the books are being kept is `health` and `checks`
(below). In practice mode (`trial.md`) this process also runs the jobs and the pretend
processor.

## The command line

Every operator action is a command: `.venv/bin/python -m giving` followed by the command. Each prints
plain lines of ids, codes and counts, never a person's name, an email address or a secret.

| Command | What it does |
|---|---|
| `serve [--host H] [--port P] [--forwarded-allow-ips A]` | run the web process (no access log; above) |
| `setup-database` | make the roles and the database, harden it, migrate (once; `install.md`) |
| `migrate` | apply new migrations (every upgrade) |
| `upgrade-integrity SLUG` | once per church after migration 0013 (refused after that, and for a church made since): the rows as they stand get their keyed MACs, older sealed values are bound to their row, and the church's signed list is made (`upgrade.md`) |
| `recover-integrity SLUG` | a church whose records no longer match its signed list and cannot be put back from a backup: first run tells every officer and the contact address; at least 72 hours later the second run cancels every open change and accepts the records as they stand (`alerts.md`, `integrity_failed`) |
| `retire-master-key VERSION [--force]` | before removing a master key version: what its removal ends, refused while a change is open (`keys.md`) |
| `create-church SLUG --name N --time-zone Z --contact-email C` | a new church, `pending`, with its first keys and its contact address, which may not be yours (`GIVING_OPERATOR_EMAIL`) |
| `invite-officer SLUG --name N --email E` | invite an officer only to a church with **no** officer account at all, none active and none invited (its first, or after every officer left): refused otherwise, since officers invite officers. A church's first officer ever starts at once; after that the operator's officer starts 72 hours later, and the contact address is emailed a link that cancels it (`runbooks/officer-changing.md`). It prints who was emailed |
| `backup --file FILE` | a complete, checked backup with the backup login (`backup-restore.md`) |
| `restore --file FILE --database NAME` | restore a backup into a **new** database (superuser login) |
| `restore-check --file FILE [--keep]` | restore into a scratch database, check it, drop it (put it on a weekly timer) |
| `list-users SLUG` | a church's users by id, status and roles, never a name (recorded in the church's log) |
| `reset-authenticator SLUG USER_ID --identity-confirmed` | reset a church's **only** officer who lost their authenticator (decision 23), only after the identity check in `runbooks/officer-changing.md`; it says whether the church's contact address was told |
| `rotate-key SLUG [--resume]` | new seal key, then re-seal everything; `--resume` carries on after an interruption (`keys.md`) |
| `rotate-index-key SLUG` | new blind-index key, every index recomputed |
| `rewrap-keys SLUG` | re-wrap a church's keys under the newest master key |
| `confirm-master-key VERSION` | record a new master key version, after checking it against the password manager (`keys.md`) |
| `verify-audit [SLUG] [--expect-head N:FINGERPRINT] [--expect-count C] [--expect-manifest V:FINGERPRINT]` | walk one church's audit chain and check its keyed MACs and its anchor, and its signed list against the rows, or every church's; with the values of a weekly digest email, also check the record still holds that entry and that many sealed entries, and the signed list is not older than the digest's (`runbooks/monthly-check.md`) |
| `unmatched SLUG` | the payments a church's steward must explain (when seen, why, which deposit; no amount, no giver), so the operator can point the church to **Payments waiting for a decision**; the operator decides nothing |
| `run-scheduler [SLUG]` | today's recurring gifts now (each church's own today, never another day) |
| `run-job JOB [SLUG]` | run one job now, for every church or one |
| `run-due` | run every job that is due (put this on a timer) |
| `jobs` | the job table and each job's last success |
| `checks` | each church's self-check (one church's error is printed on its line and the rest are still checked), everything set aside, failing and overdue jobs, the oldest item waiting |
| `status` | every off switch, service-wide and per church |
| `switch global NAME off/on --reason R` | a service-wide off switch (`off-switches.md`) |
| `switch church SLUG NAME off/on` | one church's off switch |
| `health` | database, migrations and jobs: `ready: yes` only when no job is failing or overdue |

Exit codes: `0` done and nothing wrong; `1` done but something needs a person (a job failed
for a church, a check found a problem, a broken chain, the job was already running); `2`
the command or a setting is wrong, nothing done; `3` refused (no such church, a rule said
no), nothing changed.

Every command that touches a church writes `operator.access` (or `switch.church`,
`switch.global`, `role.granted`) to **that church's** audit log, which its officers can read
and download.

## The jobs

Put `run-due` on a timer every minute. It runs each job only when it is due, in this order,
and never runs a job that another runner is already running.

| Job | Every | Churches | What it does |
|---|---|---|---|
| `sign_in_queue` | minute | all | seal and queue the sign-in links people asked for |
| `outbox` | 5 minutes | all | send the emails that are due |
| `resolver` | 10 minutes | ever active | settle charges whose result is unknown |
| `events_catch_up` | hour | ever active | read processor events that never arrived |
| `abandoned_pages` | hour | ever active | close checkout pages never finished |
| `held_payments` | hour | ever active | ask the processor again about each held payment (one that failed and could not be shown canceled) and retry its cancel: at the next run after it is held, then once a day; never charges |
| `daily_run` | hour | active | charge today's recurring gifts, in each church's own time zone |
| `payouts` | day | ever active | pull and match the processor's payouts (40 days back) |
| `self_check` | day | ever active | check the books against themselves and the processor |
| `reprobe` | day | active | check every processor key still cannot move money |
| `purge` | day | all | delete expired links, sessions and rate counters |
| `totals` | day | ever active | publish the totals snapshots that are due (each church's own cadence, monthly by default; this year and last) |
| `audit_chain` | day | all | re-check each church's audit chain |
| `audit_digests` | day | ever active | queue the weekly digest and monthly summary with the chain head |
| `statements_reissue` | day | ever active | re-issue any statement a correction changed |
| `statements_year` | day | ever active | in January, make last year's statements once every gift has settled |

*Churches:* **active** are churches taking gifts; **ever active** adds suspended and closed
churches and any that stepped back to pending (money may still be in flight; they are never
charged); **all** adds a new church that has never been active, which still needs its first
officer's sign-in link. The two mail jobs stop for a church while mail is switched off.

**One church never blocks the others.** If a job fails for one church, the others still
run. The failure is counted for that church; after five failures in a row it is *set aside*
and the church's officers get one alert. The job's run ends `failed`, `run-due` exits `1`,
and `checks` lists it every day until it is fixed. The next success clears it.

**A job also fails when an item inside it failed.** Several jobs keep going past one bad item
(a processor account in `events_catch_up`, an email in `outbox`, a payout in `payouts` ...) and
record that item for a person. The church's run is then reported as failed with the code
`items_failed_<n>`, so `run-due` exits `1` and `health` names the job. The item itself is in
`checks` and alerted by its own rules.

## Health

`health` shows whether the database answers, whether its migrations are exactly the program's,
the jobs whose last run failed, the jobs that are *overdue* (no success within two of their
cadences), and the oldest item still waiting. It says `ready: yes` and exits 0 only when all of
that is good. The web process's `/ready` page answers only the first two (so a load balancer
keeps sending givers to a process that can serve them while a job is behind). Watch `checks`
every day; a non-zero exit from `run-due`, `health` or `checks` is worth a look the same day.

## Webhooks during a flood

The processor's posts arrive at `/hooks/<church id>/<account id>`. Two limits count posts
that were **not** correctly signed: 600 a minute to one church's address and 120 a minute
from one network address (decision 32). A correctly signed post never counts. But while a
flood of bad posts keeps one of these limits full, **every** post to that address is
answered `429 Too Many Requests` before it is checked, the processor's own signed posts
included: checking a signature means opening a key, and a flood must not make the program
open keys at the attacker's pace. This is accepted (follow-ups note, item 8).

What happens to the processor's posts refused that way: Stripe retries a refused webhook for
up to three days, and the hourly `events_catch_up` job reads every event the program has not
seen (and fails loudly if it cannot), so gifts are recorded late by up to an hour (or until the
flood stops). What to do:

1. Nothing, for a short flood. The limits empty a minute after the bad posts stop.
2. For a long one, block the sending addresses in front of the program (your proxy or
   firewall). Keep the processor's published webhook addresses allowed.
3. If the processor emails that webhooks to the church are failing, run `checks` and
   `run-job events_catch_up`. The catch-up job reports a church as failed when any of its
   processor accounts or events could not be read or applied, so when it ends `ok` for every
   church and `checks` lists no `events_catch_up` or `provider_event` item, every event the
   processor still holds has been read. Events older than the processor keeps (Stripe says 30 days;
   not checked in this build) cannot be caught up. The processor disables an endpoint only after three days of
   failures.
