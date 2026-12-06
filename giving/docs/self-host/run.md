# Run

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
answers and its migrations are exactly the program's (otherwise 503).

## The command line

Every operator action is a command: `.venv/bin/python -m giving <command>`. Each prints
plain lines of ids, codes and counts, never a person's name, an email address or a secret.

| Command | What it does |
|---|---|
| `serve [--host H] [--port P] [--forwarded-allow-ips A]` | run the web process (no access log; above) |
| `setup-database` | make the roles and the database, harden it, migrate (once; `install.md`) |
| `migrate` | apply new migrations (every upgrade) |
| `create-church SLUG --name N --time-zone Z` | a new church, `pending`, with its first keys |
| `invite-officer SLUG --name N --email E` | invite an officer (the first, or another) |
| `reset-authenticator SLUG USER_ID` | reset a church's **only** officer who lost their authenticator (decision 23); the church's contact address is told |
| `rotate-key SLUG [--resume]` | new seal key, then re-seal everything; `--resume` carries on after an interruption (`keys.md`) |
| `rotate-index-key SLUG` | new blind-index key, every index recomputed |
| `rewrap-keys SLUG` | re-wrap a church's keys under the newest master key |
| `verify-audit [SLUG]` | walk one church's audit chain, or every church's |
| `run-scheduler [SLUG]` | today's recurring gifts now (each church's own today, never another day) |
| `run-job JOB [SLUG]` | run one job now, for every church or one |
| `run-due` | run every job that is due (put this on a timer) |
| `jobs` | the job table and each job's last success |
| `checks` | each church's self-check, everything set aside, overdue jobs, the oldest item waiting |
| `status` | every off switch, service-wide and per church |
| `switch global NAME off/on --reason R` | a service-wide off switch (`off-switches.md`) |
| `switch church SLUG NAME off/on` | one church's off switch |
| `health` | what the readiness page shows |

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
| `totals` | day | ever active | publish the totals snapshot of the year in progress |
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

## Health

`health` (and the web layer's readiness page) shows whether the database answers, whether
its migrations are exactly the program's, each job's last success (a job is *overdue* when
it has not succeeded within two of its cadences), and the oldest item still waiting. Watch
`checks` every day; a non-zero exit from `run-due` or `checks` is worth a look the same day.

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
seen, so nothing is lost; gifts are recorded late by up to an hour (or until the flood
stops). What to do:

1. Nothing, for a short flood. The limits empty a minute after the bad posts stop.
2. For a long one, block the sending addresses in front of the program (your proxy or
   firewall). Keep the processor's published webhook addresses allowed.
3. If the processor emails that webhooks to the church are failing, check `checks` and the
   `events_catch_up` job's last success (`health`): while catch-up succeeds, the books are
   complete. The processor disables an endpoint only after three days of failures.
