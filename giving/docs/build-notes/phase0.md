# Phase 0 hand-back: Foundations

Builder: one Claude Opus session, 2026-12-05, on branch `claude/inspiring-gates-79ar6p`.
Not pushed; no pull request. For Fable's review of the contracts and schema before Phase 1
(BUILD.md section 7). Nothing here has been reviewed by anyone else yet.

## 1. What was built

| Area | Where | Notes |
|---|---|---|
| Skeleton | `giving/` | Layout of BUILD.md section 3; empty packages (one-line docstring) for tenancy, vault, givers, ledger, providers, checkout, scheduler, webhooks, reconcile, auth, authz, audit, notify, web, ops |
| Licence | `LICENSE` | Full AGPL-3.0 text (see 4.1 for where it came from). SPDX line in every source file, checked by a test |
| Tooling | `pyproject.toml`, `requirements*.in/.txt`, `scripts/check.sh`, `.pre-commit-config.yaml` | ruff (incl. banned system-time APIs), mypy strict, pytest, coverage floor 100%; locks with hashes |
| Workflow | `../.github/workflows/giving.yml` | Runs only on `giving/**` (and itself); `permissions: contents: read`; actions and the `postgres:16` image pinned by hash; runs `scripts/check.sh` |
| Local Postgres | `scripts/dev-postgres.sh`, `docs/dev/setup.md` | Throwaway cluster on 127.0.0.1, free port; runs the server as `postgres` when invoked as root |
| core | `src/giving/core/` | `money` (Cents, SignedCents, BasisPoints, fee_for, net_of, gross_up), `clock` (Clock, SystemClock, FakeClock, local_date), `ids` (typed UUID ids), `errors`, `config` |
| db | `src/giving/db/` | `make_pool` (refuses unsafe logins), `tenant_tx`, `service_tx`, `migrate` (runner), `bootstrap` (roles, databases) |
| contracts | `src/giving/contracts/` | `provider`, `ledger`, `scheduler`, `vault`, `authz`, `audit`, `email`, `states` (see section 6) |
| Schema | `migrations/0001_initial.sql` | All 26 church tables + `tenants`, `service_switches` (+ `schema_migrations`, made by the runner); checks, composite tenant foreign keys, triggers, indexes, RLS enabled and forced, grants |
| Fixtures | `tests/fixtures/factories.py` | Fake-only values and database helpers, including `populate_church` (a row in every church table) |
| Tests | `tests/` | 501 tests: unit, property, integration, tenancy, security (crash/ empty, for P06) |
| Documents | `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `GOVERNANCE.md`, `CHANGELOG.md`, `CODE_OF_CONDUCT.md`, `docs/*` | Every document in ENGINEERING-STANDARDS 3.4; stubs say what will go there |
| Decision notes | `docs/adr/0000` to `0020` | D1-D23 (grouped into 0001-0019) and Phase 0's own choices (0020, status Proposed) |
| PR template | `../.github/pull_request_template.md` | None existed, so created (repository-wide; says the checklist is for `giving/`) |

Size: 2,683 lines of Python in `src/`, 3,268 in `tests/`, 1,046 lines of SQL.

## 2. From a fresh clone

```
git clone <repository> && cd <repository>/giving
python3.13 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt -r requirements-dev.txt
scripts/check.sh
```

PostgreSQL 16 server binaries must be installed (`apt-get install postgresql-16`), or set
`GIVING_TEST_DATABASE_URL` to a superuser URL of any PostgreSQL 16 server. The tests start
and remove their own cluster otherwise. When running as root, the server runs as the
`postgres` user (`GIVING_PG_USER` to change). Details: `docs/dev/setup.md`.

## 3. Results (2026-12-05, Python 3.13.18, PostgreSQL 16.15, local cluster)

```
== ruff check                     All checks passed!
== ruff format --check            104 files already formatted
== mypy --strict src              Success: no issues found in 36 source files
== bandit -q -r src               (no output) -- bandit -r src: No issues identified. 2042 lines; High 0, Medium 0, Low 0
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      501 passed in 6.58s
                                  TOTAL 1169 statements, 0 missed, 200 branches, 0 partial: 100%
                                  Required test coverage of 100.0% reached. Total coverage: 100.00%
== core/ and db/ alone            TOTAL 339 statements, 0 missed, 76 branches, 0 partial: 100%
All checks passed.
```

Also: `HYPOTHESIS_PROFILE=ci pytest tests/property` (2000 derandomized examples each):
4 passed. The locks were also installed into a second, fresh virtual environment with
`--require-hashes --no-deps`; `pip check` found no broken requirements and the fast checks
passed. The GitHub workflow itself has **not** been run (no push).

One `# pragma: no cover` exists (`db/pool.py`, a `pg_roles` row that cannot be missing), with
its reason. Ruff per-file ignores for tests are listed with reasons in `pyproject.toml`.

## 4. Assumptions and departures from BUILD.md

*Several of these were changed after the review: see `phase0-fixes.md` (items 3, 4, 5, 7,
8 and 13 in particular).* Each is also in `docs/adr/0020-phase0-schema-and-contract-choices.md` where it is a design
choice.

1. **Licence text source.** gnu.org could not be reached through the session's proxy
   (connection reset, three tries). The text was taken from GitHub's choosealicense.com
   repository (`_licenses/agpl-3.0.txt`, front matter removed): 661 lines, SHA-256
   `8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef`, which is the
   published hash of the FSF's `agpl-3.0.txt` as far as I know. **Please compare once with
   <https://www.gnu.org/licenses/agpl-3.0.txt>.**
2. **Files outside `giving/`** (D1 allows only `docs/giving/`): `.github/workflows/giving.yml`
   and `.github/pull_request_template.md`, both required by the task and by GitHub's layout.
   The template applies to the whole repository.
3. **Global tables need a second setting.** BUILD.md's policy uses only `app.tenant_id`. To
   make `tenants` and `service_switches` reachable only through `service_tx`, `service_tx`
   also sets `app.scope = 'service'`, and their policy requires it with no church set. The
   church tables' policy is exactly as specified, written through a function
   `app_tenant_id()` whose body is `nullif(current_setting('app.tenant_id', true), '')::uuid`
   (a test checks the body).
4. **Uniqueness per church, not global**, for `payouts.processor_payout_ref` and
   `outbox_emails.dedupe_key` (BUILD.md says "unique"), so one church cannot detect another
   church's references through a constraint error. `gift_attempts.idempotency_key`,
   `login_tokens.token_hash` and `sessions.token_hash` are globally unique as written.
5. **Stricter than BUILD.md:** the provider account safety check applies in test mode too,
   and also requires `key_kind = 'restricted'`, a probe time and a matching `livemode`;
   `adjustments` and `month_signoffs` are append-only; `statements` are append-only except
   `sent_at` once; a succeeded gift also freezes `succeeded_at`, `effective_date` and
   `payment_ref`; gifts cannot be deleted or inserted as `succeeded`; `TRUNCATE` is refused
   on append-only tables and gifts; month sign-off is refused for `pending` payouts as well
   as `mismatch` (as the task said).
6. **`audit()` takes `occurred_at`.** BUILD.md 4.5's signature has no time; D8 forbids
   reading the system clock, so the contract adds `occurred_at: datetime` (from the
   caller's clock). The database computes `seq`, `prev_hash` and `hash` itself.
   `audit_log.data` is canonical JSON **text**, not `jsonb`, so the hashed bytes equal the
   stored bytes.
7. **CI runs Python 3.13, not 3.12** (D3). The locks were resolved on 3.13 (the only
   Python here); a 3.12 install could miss marker-only dependencies. `requires-python` is
   `>=3.12`.
8. **pip-tools and pre-commit are not locked dependencies** (D6 does not list them). BUILD.md
   asks for both; they are used as tools only. The pre-commit config uses local hooks that
   call the locked tools, so pre-commit downloads nothing.
9. **The package is not installed** (`pip install -e .` would need a build backend such as
   setuptools, not in D6). pytest and mypy put `src/` on the path.
10. **The live-key scan** flags `sk_live_`/`rk_live_` followed by 8 or more letters or digits,
    and `whsec_` followed by 20 or more, rather than any bare mention of the prefix, so that
    documentation and code can name the prefixes (for example `key_is_live`). Fake live keys
    in tests are `rk_live_FAKE001` (too short to flag).
11. **Names chosen to avoid scanner false positives:** `KeyKind.UNRESTRICTED` (value
    `unrestricted`) for Stripe `sk_` keys; `SealPurpose.USER_TOTP_SEED` and
    `PROVIDER_WEBHOOK_SIGNING_KEY`. No `nosec` marks were needed.
12. **Extra modules not named in BUILD.md:** `giving.db.bootstrap` (role and database
    creation, used by tests and later by the operator's command line), `contracts.states`
    (status vocabularies), `scripts/check.sh`.
13. **Every column name, status list and default limit** not spelled out in BUILD.md section 5
    is Phase 0's choice (see the migration and `contracts/`). Examples: `tenant_settings`
    keeps profile, policy, features and fee rates as JSON objects; `schedules` anchors are
    `anchor_weekday` (ISO 1-7) or `anchor_day_1`/`anchor_day_2`; `givers` and `users` record
    `email_bidx_key_version`.
14. **Retry spacing** (PLAN 4.2 gives no numbers): bank, insufficient funds only, 3 then 5
    days; card, soft declines, 1, 3, 5 days.
15. **Default permissions:** PLAN 5.3 has no `officer` row; officers were given running the
    church's giving and totals, never individual records. `export_church_data` is granted to
    no role by default.
16. **Cap semantics in `fee_for`:** the cap limits the whole fee (percentage plus fixed). For
    US bank debits (0.8% capped at $5, no fixed fee) this makes no difference.
17. Docker instructions in `docs/dev/setup.md` were written but not tried here; the local
    binaries were used throughout.

Nothing in BUILD.md was found impossible. No contradiction blocked the work; item 2 and
item 8 are the closest (BUILD.md asks for things its own D1 and D6 do not list).

## 5. Open questions for the reviewer

1. **Approve or change ADR 0020** (every Phase 0 choice), before Phase 1 freezes it.
2. **Church activation is not tied in the database** to an active, safe processor account
   (that check would span `tenants`, visible only in service scope, and `provider_accounts`,
   visible only in tenant scope). P01 must enforce it in code. Add a cross-scope check, or
   accept?
3. **Index-key rotation:** `givers.email_bidx` is unique per church; during rotation old and
   new indexes coexist row by row. P02 needs a plan (re-index in one transaction per church,
   or a second column). The schema has `email_bidx_key_version` but no second column.
4. **Small-group threshold** may be set as low as 1 by church policy (1 turns hiding off).
   Should the floor be 3?
5. **An officer can grant any role, including steward, to themselves.** Logged, but allowed.
   Should granting steward need a second officer?
6. **Retry day counts** are a guess; the church (and Stripe's rules for bank debits) should
   set them.
7. **Are pip-tools and pre-commit acceptable as unlocked tools,** or should they get a D6
   decision note and be locked?
8. **Python 3.12:** lock separately for 3.12 and test it in CI, or move D3 to 3.13?
9. **`fastapi` brings `opentelemetry-api`** (and `annotated-doc`) as transitive dependencies
   in this version. Acceptable?
10. **Licence text:** compare with gnu.org (4.1).

## 6. What each Phase 1 builder needs to know

*Rewritten after the Phase 0 review and its fixes (`phase0-review.md`, `phase0-fixes.md`).
Where sections 1 to 5 above disagree with this section, this section is right.*

**Everyone**

- Read `docs/dev/package-contracts.md` first: what your package implements, what it may
  call, what it must never do, and the shared questions answered once. Then the contract
  modules it names. Code against the `Protocol`s in `src/giving/contracts/`; use stubs of
  other packages' Protocols in your tests until they are merged. Do not change a contract
  or the schema; if one is wrong, stop and report it.
- Use only `tenant_tx(pool, tenant_id)` for church data and `service_tx(pool)` for the
  global tables. A `tenant_tx` can also **read its own `tenants` row and both
  `service_switches`** (decision D31), so `require_giving_enabled` and every M9 re-check run
  in the same transaction as the work. Never call `set_config`, `SET ROLE` or mention
  `app.tenant_id` outside `giving.db`: a test fails the build.
- **One writer per table** (the list is in `package-contracts.md`). Call the writer's API;
  never write its table yourself.
- Pass every timestamp from the injected `Clock`. Columns have no defaults. SQL must not
  read the server clock (`now()`, `current_date` ...): a test scans for it.
- Money is `Cents`/`SignedCents`; no floats, `Decimal`, `math` or `/` in `contracts`,
  `core/money.py`, `ledger`, `checkout`, `scheduler`, `reconcile` (scanned).
- **No free text, names or emails in plain text in any column** (D27). A "why" is a code
  from `contracts.reasons`; a person's own words are sealed. A test fails on any text
  column whose name suggests identity or free words.
- Status strings and reason codes come from the enumerations in `contracts/`; a test keeps
  them equal to the database `CHECK` lists. Status machines exist for gifts, attempts,
  schedules and churches, each enforced by a trigger generated from the contract.
- Lists are paginated by keyset (`contracts.common`), at most 200 per page.
- Test data from `tests/fixtures/factories.py` only. `populate_church()` gives a church
  with a row in every church table. `make_church()` uses `create_tenant()`. Helpers write
  rows the way the owning package must: `insert_gift` also writes the first event,
  `move_gift` writes the event then the status, `insert_attempt` derives number, key and
  amount, `insert_active_schedule` follows the set-up order. Fixtures: `app_pool`
  (session, `giving_app`), `owner_conn`, `clock` (`FakeClock` at 2026-12-01 12:00 UTC),
  `test_db`, `empty_database`.
- Coverage fails under 100% overall. Keep it there.
- Errors: raise the `giving.core.errors` types. Messages never contain names, emails, keys
  or amounts tied to a person.

**P01 tenancy.** Implement `contracts.tenancy.TenancyApi`. Churches are created only with
the database function `create_tenant(...)` (service scope; makes the settings and
`rate_check` rows too) and their status changed only with `set_tenant_status(...)`, which
follows `TENANT_TRANSITIONS` and refuses `active` without an active processor account and a
complete `ChurchProfile`. Settings JSON is the `to_json()` of the `contracts.settings` types
and `ChurchPolicy`; read with `from_json`. The small-group threshold floor is 3. Switch
reasons are `SwitchReason` codes; `changed_by` is an operator label.

**P02 vault, givers.** Implement `KeyVault` (including `service_mac`), sealing,
`GiversApi`. `Sealed.encode()` is the storage format; AAD is `aad_for()`; blind-index input
is `index_message()`. New purposes: `AUTHORIZATION_TEXT`, `BANK_NAME`, `AUDIT_REASON_NOTE`;
`IndexPurpose.RATE_LIMIT`. `givers.identity_sealed` holds JSON `{"name", "email"}`.
`read_identity` needs an allowing `Decision`. A bank's name is stored only in
`payment_methods.bank_name_sealed`; `card_brand` is a `CardBrand`.

**P03 ledger.** Implement `LedgerApi`. A gift is inserted only as `created`, with its first
event in the same transaction; every status change is `move_gift` (event then status, in
one transaction); at commit the database checks the gift's status equals its latest event.
Events are numbered per gift by the database and must follow one another. On `succeeded`
set `succeeded_at`, `effective_date` (from `effective_date_for`), `payment_ref` and
`method_kind`. Attempts: one open per gift (index `gift_attempts_one_open`), `attempt_no`
1, 2, 3, `amount_cents` = the gift's total, `idempotency_key_for`, kind and processor
account; only `ATTEMPT_TRANSITIONS`; a finished attempt never changes. A gift's money,
fund and giver freeze once it leaves `created`; its method cannot change while
`processing`/`unknown`. Adjustments: unique per (church, kind, reference), only on a
succeeded gift, never more than its total; `refund_reversal` exists. Authorizations are
recorded sealed, with `text_key_version` equal to the sealed value's version.

**P04 providers.** Implement `PaymentProvider` exactly (no other methods; a test lists
them), `FakeProviderControl` on `FakeProvider` (`contracts.fake_provider`),
`ProviderFactory` and `ProviderAccountsApi`. `create_checkout` takes the idempotency key;
the provider creates the processor customer. Every payment carries
`metadata["giving_attempt"]`. `find_payment_for_attempt` answers found / not found /
cannot tell. List every Stripe behaviour you assume (D32 is one) in your hand-back.

**P05 checkout.** Implement `CheckoutApi`. A checkout that covers the fee offers exactly
one method kind (`CheckoutRequest.covers_fee`), and its rate is
`fee_rate_for(method, funding, settings.fee_rates, rate_check)`, stored on the gift
(`fee_rate_*`). Write the attempt (kind `checkout`) before `create_checkout`. Recurring
set-up order: `SchedulerApi.create_pending_schedule`, the first gift with
`due_date = start_date` if taken now, the page, then method, authorization (with
`schedule_id`; method may be attached once later), `activate_schedule`. A second payment
for one gift goes to `record_unmatched_payment` plus an officer alert.

**P06 scheduler.** Implement `SchedulerApi` and `DueDates`. Schedules start
`pending_setup`; the database refuses `active` without the schedule's own unrevoked
authorization for an active method, refuses gifts on a schedule that is not active (except
the first gift of one being set up), and refuses a second gift for (schedule, date).
`UNIQUE (tenant_id, schedule_id, due_date)` is named `gifts_one_per_schedule_and_date`.
Locks: `LockName.SCHEDULER` / `RESOLVER` with `ADVISORY_TRY_LOCK` and `lock_text`, plus one
running `scheduler_runs` row per church (index `scheduler_runs_one_running`). Unknown
attempts: `resolver_action`, `resolve_lookup` (D32). Retry rules as before
(`next_retry_in_days`, `BLOCKS_PAYMENT_METHOD`, `CATCH_UP_MISSED_GIFTS = False`);
`gifts.next_attempt_on` holds the next retry date. `tests/crash/` is yours.

**P07 webhooks.** Implement `WebhookApi`. The address is
`/hooks/<tenant uuid>/<provider_account uuid>`; open `tenant_tx` for that id; verify with
that account's own secret (`provider_for_account`). `provider_events` keeps id, type,
`object_kind`, `object_ref`, `livemode`, the event's `created_at`, `outcome`, `tries`; no
body. `(tenant_id, event_id)` is unique: insert first to dedupe. The catch-up job keeps its
place in `provider_accounts.events_cursor`.

**P08 reconcile.** Implement `ReconcileApi`. Payouts record their processor account; a
payout's reference, amount and date never change; payouts, payout lines and sign-off share
one per-church lock taken by the triggers; once a month has a sign-off, nothing about its
payouts or lines can be added or changed. Sign-off is refused while a payout of the month
is pending or mismatched. `rate_check` rows exist from `create_tenant`; `RateCheck` and
`fee_rate_for` say how they are used.

**P09 auth.** Implement `AuthApi` and `RateLimiter`. Store only SHA-256 of tokens.
`users.totp_last_step` only goes up (the database refuses otherwise): accept a code only for
a greater step and store it in the same transaction. `login_tokens.used_at` is the only
updatable column. Constants (lifetimes, step-up age, TOTP settings) are in
`contracts.auth`; limits in `contracts.ratelimit`.

**P10 authz, audit.** Implement `DecideFunction` exactly as its docstring orders the rules
(a `SYSTEM` principal holds exactly `SYSTEM_ACTIONS`), `RolesApi` (nobody grants themselves
`steward`; the database refuses it too) and `AuditFunction`. Audit rows: `actor_id` an id
or label, `subject_id` an id, `reason_code` an `AccessReason`, `reason_sealed` the sealed
note (required for `other`), `data` from `canonical_json` (no spaces, no `@`). The hash
covers `reason_code` and the hex of `reason_sealed`. Verifier: walk by `seq`, recompute.
`tests/integration/test_audit_chain.py` shows the database and the contract agree,
including under eight concurrent writers.

**P11 notify.** Implement `enqueue_email` and the outbox sender. `TEMPLATE_PARAMS`,
`DEDUPE_PARTS` and `dedupe_key_for` fix every kind's parameters and key; the database
checks the key's pattern. `(tenant_id, dedupe_key)` is unique; `sent_at` is set exactly
when `status = 'sent'`; overwrite `params_sealed` after sending a sign-in link.
Statements: `(tenant_id, giver_id, year, version)` unique; only `sent_at`, `delivery`
(email or print) and `outbox_email_id` may be set, once, together.
`OutgoingEmail.__repr__` hides the address and body; keep it that way in logs.
