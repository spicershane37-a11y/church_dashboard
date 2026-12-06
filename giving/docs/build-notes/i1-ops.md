# I1-ops: operations, and the follow-ups the integration left

Builder: I1-ops, 2026-12-06, in its own worktree branch (not pushed, no pull request),
started from `a50b5cd` (the integration head). Inputs: BUILD.md sections 2 to 4 and the I1
paragraph, ENGINEERING-STANDARDS (security rules, Definition of Done, runbooks), PLAN 7.2,
`DECISIONS-AFTER-REVIEW.md` (R1-R7), `contract-gaps.md`, `integration-seams.md` sections 6
and 7, and every `fix-*.md` "others must know" section.

Owned and changed: `src/giving/ops/**`, `tests/ops/**`, `migrations/0004_operations.sql`,
`docs/self-host/`, `docs/runbooks/`, and the follow-ups in ledger, webhooks, reconcile,
tenancy. Also touched, minimally, because a follow-up or the command line needed them (see
section 9): `contracts/` (ledger, stuck, states, tenancy, scheduler, audit, auth),
`core/config.py` (four setting names), `auth/service.py`, `authz/readlog.py`, `authz/guard.py`,
`audit/writer.py`, `audit/log.py`, `src/giving/__main__.py`, `docs/dev/package-contracts.md`.
Not touched: `web/`, `checkout/`, `tests/fixtures/real_stack.py`, `CHANGELOG.md`.

## 1. Commits

| Commit | What |
|---|---|
| `5ffc516` | Migration 0004; attempt machine, activated_at, PAYOUT_ACCOUNT, mail switch, job_state; WebhookService needs the scheduler |
| `3a5145e` | `access.denied` audit action |
| `97f13d9` | `AuthService(vault=)` required; `reset_authenticator` matches its contract |
| `8b4f89a` | `giving.ops`: settings, compose, jobs, switches, health, commands, cli |
| `201e38a` | `docs/self-host/`, `docs/runbooks/` |
| `6ae2227` | hand-back note, package-contracts pointer |
| (next) | cancel before free (section 6a): `cancel_payment`, scheduler, resolver, webhooks, tests, this note |

## 2. The command line

`python -m giving <command>` (`src/giving/__main__.py` -> `giving.ops.cli.run`). Every command
loads and checks the settings first, prints plain `name: value` lines (ids, codes, counts;
never a name, an address, an amount tied to a person or a secret), and writes
`operator.access` (or `switch.*`, `role.granted`) to the affected church's own log.

| Command | Does |
|---|---|
| `setup-database` | once, with `GIVING_ADMIN_DATABASE_URL`: roles (passwords from the two logins), database, hardening, migrations |
| `migrate` | pending migrations as `giving_owner` |
| `create-church SLUG --name --time-zone` | pending church with first keys |
| `invite-officer SLUG --name --email` | P09 `invite_user` + P10 `grant_role(OFFICER, by=operator)` |
| `reset-authenticator SLUG USER_ID` | decision 23, the operator's reset of an only officer |
| `rotate-key SLUG [--resume]` | `rotate_seal_key` + `reseal_all(every package's resealers)`; `--resume` only re-seals |
| `rotate-index-key SLUG` | `rotate_index_key(every reindexer)` in one transaction |
| `rewrap-keys SLUG` | `rewrap_church_keys` (new master key) |
| `verify-audit [SLUG]` | `verify_chain` for one church or all |
| `run-scheduler [SLUG]` | the `daily_run` job now (each church's own today) |
| `run-job JOB [SLUG]`, `run-due`, `jobs` | run one job, all due jobs, show the table |
| `checks` | self-check per church, set-aside items, overdue jobs, oldest waiting item |
| `status`, `switch global NAME off/on --reason R`, `switch church SLUG NAME off/on` | the off switches |
| `health` | the readiness data |

Exit codes: 0 ok; 1 done but something needs a person; 2 bad command or settings (nothing
done); 3 refused (`GivingError`; nothing changed).

## 3. The jobs (`giving.ops.jobs.JOBS`)

| Job | Every | Churches | Call |
|---|---|---|---|
| `sign_in_queue` | 1 min | all (`churches_for_mail`), mail switch | `auth.process_sign_in_requests` |
| `outbox` | 5 min | all, mail switch | `delivery.deliver_due` |
| `resolver` | 10 min | ever active (`charging=False`) | `scheduler.resolve` |
| `events_catch_up` | 1 h | ever active | `webhooks.catch_up` |
| `abandoned_pages` | 1 h | ever active | `checkout.expire_abandoned` |
| `daily_run` | 1 h | active (`charging=True`) | `scheduler.run(run_date=today in the church's zone)` |
| `payouts` | day | ever active | `reconciler.pull_payouts(since=today-40d)` |
| `self_check` | day | ever active | `reconciler.run_self_check` (findings fail the step) |
| `reprobe` | day | active | `accounts.reprobe` for each active account |
| `purge` | day | all | `auth.purge_expired`; service step `DbRateLimiter.purge` (global buckets) |
| `totals` | day | ever active | `totals.publish_snapshot(year in progress)` |
| `audit_chain` | day | all | `verify_chain`; a break alerts `self_check_failed` at once |
| `audit_digests` | day | ever active | `queue_weekly_digest` (writes `audit.head_sent`) and `queue_monthly_summary`, deduplicated by week/month |
| `statements_reissue` | day | ever active | `statements.reissue_all` |
| `statements_year` | day | ever active | January only, once settled and not yet issued: `issue_year_in_turns(last year)` |

Runner rules: one `LockName.OPS_JOB` session lock per job (another runner: `locked`, nothing
done); each church its own step (R2): a failure is a `StuckKind.OPS_JOB` stuck item (subject
the job name), `item_set_aside` to the church's officers once set aside, and the run ends
`failed` in `job_state` and in the report (exit 1) (R1); a success resolves it. Off switches:
the money jobs rely on the packages' own `require_giving_enabled` (so a switched-off day is
recorded as the scheduler records it, decision 35); the two mail jobs skip a church while
`outgoing_mail` or its `mail_paused` is on. `daily_run` runs hourly so each church's early
morning is reached whatever its zone; `run_day` is safe to repeat.

## 4. The composition function (for the web builder)

```python
from giving.ops.compose import Services, build_services, open_services
services = open_services(settings, clock=SystemClock(), mail_stream=stream,
                         web_workers=N, job_workers=M)   # pool sized pool_size_for(N, M)
# or, in tests: build_services(pool=, clock=, vault=, public_base_url=, mail_stream=, fakes=)
```

`Services` holds one instance of everything in the wiring map (pool, clock, vault, audit,
tenancy, givers, ledger, factory, outbox, delivery, statements, roles, accounts,
church_admin, limiter, auth, reconciler, scheduler, checkout, webhooks, guard, totals,
deposits) plus `resealers` and `reindexers`. `TenancySlugs` is the `SlugLookup`. Settings:
`giving.ops.settings.load_settings(os.environ)`. Readiness: `giving.ops.health.check_health
(services) -> Health` (`.ready`, `.database`, `.migrations_current`, `.jobs`,
`.overdue_jobs`, `.oldest_waiting_since`, `.oldest_waiting_church`); it never raises when the
database is down.

## 5. Migration 0004 (`migrations/0004_operations.sql`)

1. `attempt_transition_allowed` gains `requires_action -> succeeded` and `-> failed`;
   `gift_attempts_guard` lets a finished `requires_action` attempt **carrying a payment**
   move once more to those two (request columns still frozen).
2. `tenants.activated_at` (check `>= created_at`), back-filled with the old guess,
   stamped once by the replaced `set_tenant_status`, guarded by `tenants_activated_at_guard`
   (never changed once set).
3. `stuck_items.kind` adds `payout_account` and `ops_job`; old `payout`/`account:<id>` rows
   moved (per church, under row security).
4. `service_switches` adds `outgoing_mail` (owner-only insert policy for the migration);
   `tenant_settings.mail_paused` with `giving_app` update grant.
5. `job_state` (global, service scope only): RLS enabled and forced, `service_only` policy,
   `giving_app` select/insert/update.

## 6. Follow-ups done (integration-seams 6 and 7)

1. **requires_action late success / failure.** Machine and trigger as above; the ledger's
   `move_gift` moves the attempt `requires_action -> succeeded` itself, in the same savepoint
   as the gift (so every caller, webhooks, checkout or resolver, gets it); `finish_attempt`
   refuses to move a `requires_action` attempt that carries no payment; webhooks close it
   `-> failed` only when the processor reports the payment **canceled** (section 6a). The
   reconcile self-check adds `gift_disagrees_with_attempt`: a succeeded gift with no
   succeeded attempt, or a gift not succeeded with a succeeded attempt.
2. `WebhookService(scheduler=)` required; `None` refused at start-up (`ConfigError`).
3. `activated_at` replaces `updated_at <> created_at` in `churches_for_jobs`.
4. Reconcile's set-aside account is `StuckKind.PAYOUT_ACCOUNT`, subject the account id.
5. `access.denied {action, deny_reason}`, subject the resource; the writer no longer exempts
   any entry from its action's reason rule; old `denied` rows still read and redacted.
6. `AuthService(vault=)` required (as the wiring passes it); `reset_authenticator` has no
   `vault` keyword; contract docstring says so.

### 6a. Cancel before free (lead decision after the first hand-back)

The first hand-back closed a `requires_action` attempt as failed on `payment_failed`; the lead
did not confirm it: at Stripe a failed (or authentication-needing) PaymentIntent goes back
to `requires_payment_method` and can still be confirmed; only `canceled` and `succeeded` are
final. Rule now: **an attempt is closed as failed (freeing its gift for a retry with a new
payment) only once its processor payment is final and took no money.**

* `PaymentProvider.cancel_payment(ref) -> PaymentState` (contract; moves no money):
  idempotent; a succeeded or processing payment is returned as it is; `ProviderError` means
  not known. `StripeProvider`: `POST /v1/payment_intents/{id}/cancel` (added to the one
  door's writable paths), a 400 read back with `fetch_payment`; `verify-with-stripe.md`
  item 26 (the restricted key's PaymentIntents write permission; **unverified against real
  Stripe**). `FakeProvider`: failed and `requires_action` payments are not final;
  `cancel_payment` makes them `canceled` (with a `payment_intent.canceled` event);
  `FakeProviderControl.confirm_later(ref)` succeeds one that was never canceled;
  `Fault.CANCEL_FAILS`. The webhooks and scheduler test processors model the same.
* **Scheduler** (`charging.read_answer` / `close_failed`): a declined saved charge is
  canceled (no transaction open, R5) before its attempt is recorded. Canceled: `failed` as
  before. Taken after all: the success is recorded (R4; a payment that is not exactly ours
  goes to a person). Processing: recorded processing. Not shown canceled (no answer, or
  still failed): the attempt is recorded `requires_action` (`Answer.held`), so ledger M2
  blocks any new attempt, the gift is failed and the officers get `item_set_aside` (subject
  the attempt); nothing retries (R3). The resolver does the same for a payment it finds
  failed after the replay window.
* **Webhooks**: a `payment_failed` that would close an open attempt asks the service to
  cancel the payment first (fetch kind `cancel`, no transaction open; a failure becomes
  `CancelFailed`); outcomes as above. A held attempt not yet answered becomes
  `requires_action`; a held bank debit already `processing` stays processing with its gift
  (its money may still arrive), and is alerted. `payment_intent.canceled` closes a waiting
  `requires_action` attempt as failed with the code it ended with; a `payment_failed` for it
  changes nothing now.
* **Checked elsewhere:** a hosted page whose card fails sends `payment_intent.payment_failed`
  for the open checkout attempt: covered by the webhooks rule above. **Open, not mine to
  change (`checkout/`):** `CheckoutService._record_money` can still finish an attempt
  `failed` for a completed page whose payment it reads as failed (a gift still `pending`
  whose bank debit failed between the page and the read). One-time gifts are not retried, so
  no second payment follows today, but the same rule should apply there: the checkout owner
  should cancel first (or leave it to the webhook path).

Also: the outgoing-mail switch (global and per church, `ChurchAdmin.set_church_switches(
mail_paused=)` audits `switch.church`), and the fix-auth item 6 global bucket purge.

## 7. Tests changed (none weakened, skipped or xfailed)

* The two webhook tests of "built without the scheduler" (alerted at run time) became one
  test that the service refuses to be built so; the path they exercised no longer exists.
* The auth "vault from the call or the service" test became "never built without the vault".
* Refusal entries: the authz and audit tests now read `access.denied` (the helper writes the
  refused action and reason from the data, so each assertion still checks them).
* Schema inventories (`test_grants`, `test_separation`, `test_tenancy_rules`) know 0004.
* Reconcile's test gift now succeeds through an attempt that took the money (the new
  self-check finding flags the old shortcut, which the real ledger cannot produce).
* Strengthened: the ledger and webhooks late-success tests also assert the attempt moved.
* The first hand-back's "a waiting payment that finally fails closes its attempt" test is
  replaced by its opposite (a failure keeps it blocking; `canceled` closes it), per the lead.
* `test_providers_interface`: `/v1/payment_intents/{id}/cancel` is no longer in the list of
  paths the one door refuses (lead decision); `capture` and `confirm` take its place there.
  The verify-with-stripe item count is 26.

## 8. Removal proofs (R7)

Script `/tmp/claude-0/s/782697927357/scratchpad/i1ops/mut/run.py` on a scratch copy of
`giving/` (one textual change, the named tests, the file restored); results in
`.../i1ops/mut/proofs-run*.txt`.

**40 removals, all caught on the first run.** The cancel-before-free rule has its own
script (`.../i1ops/mut/run2.py`, results `.../i1ops/mut/proofs2-run1.txt`):

**14 removals, all caught.** Among them the late-success-after-failure cases: without the cancel, the scheduler test sees the old payment confirmed and a second payment taken by the retry, and the webhooks test sees the late success refused.

| Protection removed | Result |
|---|---|
| scheduler: a decline closed without a cancel | caught |
| scheduler: an unanswered cancel taken as a cancel | caught |
| scheduler: a cancel that did not end the payment taken as one | caught |
| scheduler: money found by the cancel not recorded | caught |
| scheduler: no alert for a held gift | caught |
| resolver: a found failed payment not canceled | caught |
| webhooks: a failed payment closed without a cancel | caught |
| webhooks: an unanswered cancel taken as a cancel | caught |
| webhooks: CancelFailed taken as canceled | caught |
| webhooks: a failed payment closes a waiting attempt again | caught |
| webhooks: a held attempt not alerted | caught |
| fake: a failed payment cannot be confirmed later | caught |
| fake: cancel does not cancel | caught |
| stripe: the cancel path refused by the one door | caught |

The first 40:

| Protection removed | Result |
|---|---|
| db: requires_action -> succeeded not in the machine | caught |
| db: a requires_action attempt without a payment moves on | caught |
| db: activated_at may be changed | caught |
| db: set_tenant_status does not stamp activated_at | caught |
| db: job_state readable in a church transaction | caught |
| ledger: a late success leaves its attempt behind | caught |
| ledger: a requires_action attempt without a payment moves on | caught |
| webhooks: a finally failed payment leaves its attempt waiting | caught |
| reconcile: no gift-attempt disagreement check | caught |
| reconcile: an account set aside under PAYOUT again | caught |
| tenancy: churches_for_jobs back to the updated_at guess | caught |
| tenancy: the mail switch is not stored | caught |
| tenancy: a missing mail switch counts as on | caught |
| webhooks: built without the scheduler | caught |
| auth: built without the key vault | caught |
| authz: a refusal under the refused action's name again | caught |
| audit: a 'denied' subject excuses the reason again | caught |
| jobs: one failing church stops the run | caught |
| jobs: a failure is not counted for the church | caught |
| jobs: no alert when set aside | caught |
| jobs: a success does not clear the failure | caught |
| jobs: two runners at once | caught |
| jobs: the mail switches ignored | caught |
| jobs: money jobs visit a church never active | caught |
| jobs: a failed run recorded as ok | caught |
| jobs: a broken chain is not alerted | caught |
| jobs: statements made before the gifts settle | caught |
| jobs: the daily run for another day | caught |
| switches: a closed church gets the global entry | caught |
| switches: a church switch not audited | caught |
| switches: officers not told of a church switch | caught |
| switches: a church whose entry failed is not reported | caught |
| health: migrations never compared | caught |
| health: no job is ever overdue | caught |
| settings: an http address accepted | caught |
| settings: master keys not checked | caught |
| compose: sign-in builds its own audit writer | caught |
| compose: one resealer list short | caught |
| commands: operator.access not written on invite | caught |
| commands: a resume opens a new key | caught |

## 9. Shared problems and what others must know

* **Web builder (I1-web):** use `ops.compose.Services` (section 4); readiness page from
  `check_health`; settings from `load_settings`. `core/config.py` gained `GIVING_MASTER_KEYS`,
  `GIVING_PUBLIC_BASE_URL`, `GIVING_MAIL_FILE`, `GIVING_ADMIN_DATABASE_URL` in
  `KNOWN_VARIABLES` (a likely merge point if you added names too). The settings screen can
  offer the mail switch (`ChurchAdmin.set_church_switches(mail_paused=)`).
  `TenantSettings.mail_paused` and `Switches.outgoing_mail_off` are new fields with defaults.
  Refusals are now `access.denied` entries. `real_stack.py` was not changed; it still matches
  the composition (a test keeps them equal).
* **I2:** the jobs visit every church in the database, so job tests need a database of their
  own (`tests/ops/conftest.py`'s `ops` fixture does this). The CLI is `ops.cli.main(argv,
  env=, out=, clock=, connector=)`.
* **Contracts touched** (shared): `ATTEMPT_TRANSITIONS`, `StuckKind`, `GlobalSwitch`,
  `Switches`, `TenantSettings`, `TenancyApi.set_church_switches`, `LockName.OPS_JOB` +
  `PaymentProvider.cancel_payment`, `FakeProviderControl.confirm_later`,
  `Fault.CANCEL_FAILS` (section 6a; any other implementation of `PaymentProvider`, and
  test processors, need `cancel_payment`),
  `lock_text_for_job`, `AUDIT_ACTIONS` (`access.denied`; `switch.church` gains
  `mail_paused`), `AuthApi.reset_authenticator` docstring.
* Postgres for this work ran at `/tmp/i1ops-pg` (port 5562), not in the scratch folder: the
  harness reset the scratch folder's permissions, which crashed a cluster kept there.
* `db/bootstrap.py` line 38 is covered only on a fresh cluster (known since Phase 1).

## 10. Suggested CHANGELOG entry

"Operations: `python -m giving` sets up the database, creates churches, invites officers,
rotates keys (resumably), checks audit chains, runs the jobs (each church isolated, one
runner per job, failures set aside and alerted) and turns giving, recurring charges or mail
off for one church or all, every change written to the church's own log. A payment that
needed the giver and later succeeds or fails now moves its attempt too, and the daily check
flags any gift and attempt that disagree. Refusals are logged as `access.denied`. Jobs know
when a church first became active. A charge that failed is canceled at the processor
before its gift may be tried again with a new payment; one that cannot be shown canceled
keeps the gift from being retried and alerts the officers. Self-host guide and DRAFT runbooks
written."

## 11. Not done, and why

* No web readiness page or switch screen (I1-web's).
* Runbooks are DRAFT and name screens I1-web is building; not walked by a volunteer.
* The CLI takes an officer's name and email as arguments (shell history: the guide says to
  clear it); a prompt would be better.
* `daily_run` is hourly per church rather than "early morning church time": simpler and safe
  (repeated runs are no-ops), but it writes a `scheduler_runs` row per hour per church.
* `job_state` keeps only the last run of each job, not a history.
* No `bootstrap` for a cloud key service: `LocalKeyVault` only, as the build decided.

## 12. Checks

`bash scripts/check.sh` after section 6a, on a fresh database cluster (no
`GIVING_TEST_DATABASE_URL`): ruff, ruff format, `mypy --strict src`, bandit and pip-audit clean;
**4611 passed**, line and branch coverage 100.00% (13109 statements, 3140 branches, none
missed); `core/` and `db/` 100% on their own; exit 0. `xfail` in `tests/`: 0. (Before 6a:
4583 passed at `6ae2227`.)
