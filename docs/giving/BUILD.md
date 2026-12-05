# Giving Platform: Build Document

Written 2026-12-05. This is the document the builders work from.

Shane, 2026-12-05: Fable makes the decisions and writes the build document; Opus builders, about ten at once,
do the building. Shane has plenty of Opus capacity and limited Fable capacity, so Fable is used for decisions,
contracts and final review only.

**Read first, in this order:** this file, then `ENGINEERING-STANDARDS.md` (the rules every change must meet),
then `PLAN.md` (what the product does and why), then `LEGAL-RESEARCH.md` and `PROCESSORS.md` when a rule's
reason is needed. Where this file and an older document disagree, this file wins.

**What this build is.** The back end and a plain working front end for stages 0 to 4 of `PLAN.md` part 4:
foundations, one-time gifts, recurring gifts, cover the fee, receipts and statements, the blind permission
model, deposit matching, and the nonprofit rate check. Built multi-church from the first line.

**What this build is not.** No real Stripe account, no live keys, no deployment, no email or text to any real
person, no church-approved wording (all giver-facing text is a clearly marked draft), no percent calculator,
no bank-linked giving. Pretend money only. Nothing here goes live; going live is `PLAN.md` part 6.9.

---

## 1. Decisions made for this build

Made by Fable on Shane's instruction. Any of them can be changed by Shane before the code is public.

| # | Decision | Why |
|---|---|---|
| D1 | Code lives in the folder `giving/` of this repository, fully self-contained (its own `pyproject.toml`, docs, tests, licence). Nothing outside `giving/` is touched except `docs/giving/`. | It can be lifted into its own repository later with its history. Shane has not asked for a new repository. |
| D2 | Licence: **AGPL-3.0-or-later**. Every source file starts with `# SPDX-License-Identifier: AGPL-3.0-or-later`. | Shane's aim is that nobody can put a middleman back in. He may switch to MIT before the code is public. |
| D3 | Python 3.12. FastAPI. Postgres 16. Server-rendered pages (Jinja2), small plain JavaScript, **no third-party scripts**. | Same family as the rest of this repo's plans. Simple to review. |
| D4 | **No ORM.** `psycopg` 3 with explicit SQL, kept in one repository module per package. | Row-level security and database rules are SQL. Explicit SQL is easier to review than generated SQL. Fewer libraries. |
| D5 | Database changes are **numbered SQL files** (`0001_*.sql`, ...) applied in order by a small runner. Never edited once merged. | Matches the WHM practice in this repo's plans; the rules live in SQL anyway. |
| D6 | Dependencies: as few as possible, locked with hashes (`pip-tools`, `--generate-hashes`). Allowed at start: `fastapi`, `uvicorn`, `psycopg[binary,pool]`, `jinja2`, `python-multipart`, `cryptography`, `stripe`, `pyotp`, `itsdangerous`. Dev: `pytest`, `pytest-cov`, `hypothesis`, `mutmut`, `ruff`, `mypy`, `bandit`, `pip-audit`, `httpx`. **Any other library needs a decision note and Fable's yes.** | ENGINEERING-STANDARDS S17 |
| D7 | Money is `int` cents, US dollars only, in a `Cents` type. No floats anywhere near money. Percentages are basis points (`int`). | M1 |
| D8 | All times are UTC `timestamptz`. Each church has a time zone; "which day" and "which year" are always worked out in the church's zone. All code reads time from an injected `Clock`. Nothing calls `datetime.now()` directly; a lint rule enforces it. | M8 |
| D9 | Every church-owned table has `tenant_id`. Row-level security is enabled **and forced** on each. The program connects as `giving_app`, which owns nothing and cannot bypass the rules. Migrations run as `giving_owner`. The church is set per transaction with `set_config('app.tenant_id', $1, true)`. | S1, S2 |
| D10 | Lakeland Family Church is simply the first tenant. There is no single-church mode. | Shane's shared-service decision |
| D11 | Payment processor behind `PaymentProvider`. Two implementations: `FakeProvider` (complete, used by all tests) and `StripeProvider` (hosted Checkout by redirect, saved payment methods charged off-session, **no Stripe Billing, no Connect**). | PLAN; PROCESSORS |
| D12 | The program refuses a key that starts `sk_` and refuses to activate a church whose key can refund, pay out, transfer or touch bank accounts. `StripeProvider.probe_capabilities()` proves it by trying each forbidden call in a way that cannot succeed harmfully. | S5 |
| D13 | Each church's key, webhook secret, and each giver's name and email are sealed with a per-church data key, itself wrapped by a master key held by a `KeyVault`. The church's id is bound in, so a sealed value copied to another church will not open. This build ships `LocalKeyVault` (master key from the environment, for development and tests) and the interface a cloud key service will implement later. Key versions and rotation are in from the start. | S6, S8 |
| D14 | Giver identity: name and email are stored sealed in our database (needed to send sign-in links and receipts). Lookup by email uses a keyed hash. Card and bank numbers are never stored: only the processor's reference, brand, last four, and debit or credit. No postal address in this build. | S8; LEGAL-RESEARCH 5.1 |
| D15 | We do not store webhook bodies. We store the event id, type and object reference, then fetch the object from the processor. | Bodies carry names and emails |
| D16 | Givers sign in by emailed single-use link. Church users sign in by emailed link **plus** an authenticator-app code (TOTP), always. Passkeys come later. Sensitive actions need a fresh code. | S11 to S13 |
| D17 | One place decides who may see what: `authz.decide()`. No route or query makes its own privacy decision. | S4 |
| D18 | One row per due gift; attempts are separate rows. `UNIQUE (schedule_id, due_date)` on gifts. Our row is written before the processor is asked; the request label is derived from the attempt row. | M3, M4 |
| D19 | A charge with no known result becomes `unknown` and is resolved by asking the processor, never by retrying. | M5 |
| D20 | Refunds are never issued by this software. It learns of them from the processor and records them as adjustments. | PLAN part 1.3 |
| D21 | Email goes through an `EmailSender` interface. This build ships a sender that writes to an outbox table and a console; nothing leaves the machine. | No email to anyone real |
| D22 | The operator has no web login in this build. Operator actions are command-line only and are written to the affected church's audit log. | S15 |
| D23 | Commits use Conventional Commit titles and end with the attribution lines the session gives. Each names the model that wrote it. | ENGINEERING-STANDARDS 3.3 |
| D24 | **Python 3.13** or later, replacing 3.12 in D3. One lock, one tested version. | Phase 0 review; the locks were made on 3.13 and 3.12 was never tested |

Open for Shane (none blocks the build): the licence (D2); whether the code moves to its own repository (D1).

---

## 2. How the build runs

```
Phase 0  Foundations            1 builder          skeleton, tooling, database base, contracts, full schema
   |     Fable reviews the contracts and the schema before anything else starts
Phase 1  Packages               11 builders at once   one package each, each on its own branch
   |     each package is reviewed by a fresh adversarial reviewer before it is merged
Phase 2  Integration            2 builders          wire together, end-to-end tests, crash tests, cross-church tests
Phase 3  Hardening              3 to 4 reviewers    mutation testing, security test list, threat walk-through
   |     Fable gate on money, church separation and key handling
Phase 4  Report                 Fable               what was built, what the checks showed, what is still open
```

Then, outside this build: Gate A in `ENGINEERING-STANDARDS.md` section 9 (an outside human reviewer) before
any real money.

### 2.1 Rules for every builder

1. Work only inside the files your package owns (section 5). If you need a change elsewhere, write it in your
   hand-back as a request. Do not make it.
2. **Contracts are frozen after Phase 0.** The interfaces in `giving/src/giving/contracts/` and the schema in
   `0001_initial.sql` may not be changed by a package builder. If a contract is wrong, stop and say so.
3. Meet the Definition of Done in `ENGINEERING-STANDARDS.md` 3.3. In particular: tests first for money code;
   a failing-then-passing test for every bug you fix; negative tests; no weakened tests; no new library.
4. Never write a real key, real name, real email or real church data anywhere. Test people are
   `Test Giver 001`, `giver001@example.test`. Test keys are `rk_test_FAKE...`.
5. Never call the network in tests. `FakeProvider` only.
6. Never add a switch, environment variable or test hook that skips a security check.
7. Small commits, one idea each, each passing the checks.
8. Leave a hand-back note at `giving/docs/build-notes/<package>.md`: what you built, what you did not, every
   assumption you made, every request for another package, and how to run your tests.
9. If something in this document is impossible or contradictory, do not improvise. Stop and report.

### 2.2 The checks (must pass before a package is accepted)

```
ruff check . && ruff format --check .
mypy --strict src
bandit -q -r src
pip-audit
pytest -q                       # fast, offline
pytest --cov --cov-branch       # money, authz, tenancy, vault, scheduler packages: 100% line and branch
```

Phase 3 adds `mutmut` on `core/money`, `ledger`, `scheduler`, `authz`, `reconcile`, `vault`.

### 2.3 Branches

- Integration branch: `claude/inspiring-gates-79ar6p` (this planning branch) until Shane says otherwise.
- Each package builds on its own branch cut from the integration branch after Phase 0 is merged, named
  `claude/giving-<package>`.
- No pull request is opened unless Shane asks. Branches are merged into the integration branch by the
  integrator after review.

---

## 3. Layout

```
giving/
  LICENSE  README.md  SECURITY.md  CONTRIBUTING.md  GOVERNANCE.md  CHANGELOG.md  CODE_OF_CONDUCT.md
  pyproject.toml  requirements.txt  requirements-dev.txt        (hash-locked)
  migrations/0001_initial.sql ...
  src/giving/
    contracts/        frozen interfaces and shared data types           (Phase 0)
    core/             money, clock, ids, errors, config                 (Phase 0)
    db/               pool, tenant transaction, migration runner        (Phase 0)
    tenancy/          churches, settings, policy, switches              (P01)
    vault/            key vault, sealing, key rotation                  (P02)
    givers/           giver records, identity, blind index              (P02)
    ledger/           funds, gifts, attempts, events, adjustments       (P03)
    providers/        fake, stripe, capability probe                    (P04)
    checkout/         one-time and set-up flows, cover-the-fee          (P05)
    scheduler/        schedules, due gifts, runner, retries, unknown    (P06)
    webhooks/         receive, verify, dedupe, apply                    (P07)
    reconcile/        payouts, matching, self-check, rate check         (P08)
    auth/             sign-in links, sessions, TOTP, step-up            (P09)
    authz/            the single decision point, roles, small groups    (P10)
    audit/            hash-chained log per church                       (P10)
    notify/           email outbox, receipts, notices, statements       (P11)
    web/              app, middleware, routes, templates                (Phase 2)
    ops/              command line, health, off switches                (Phase 2)
  tests/
    unit/ integration/ property/ crash/ tenancy/ security/ fixtures/
  docs/
    architecture.md  security-model.md  threat-model.md  adr/  dev/  self-host/  user/  runbooks/
    release-checklist.md  support-policy.md  build-notes/
```

---

## 4. The contracts (Phase 0 turns these into code; then they are frozen)

Signatures are indicative; Phase 0 fixes exact names and types and documents each one.

### 4.1 Core

```python
Cents = NewType("Cents", int)          # never negative unless a type says so
BasisPoints = NewType("BasisPoints", int)

class Clock(Protocol):
    def now(self) -> datetime: ...     # aware, UTC

def gross_up(net: Cents, pct: BasisPoints, fixed: Cents, cap: Cents | None) -> Cents
    # smallest total such that total - fee(total) >= net; fee rounds half up (Stripe's stated rule)
def fee_for(total: Cents, pct: BasisPoints, fixed: Cents, cap: Cents | None) -> Cents
```

### 4.2 Database

```python
@contextmanager
def tenant_tx(pool, tenant_id: TenantId) -> Iterator[Connection]:
    """One transaction with app.tenant_id set for its duration. The only way package code touches church data."""

@contextmanager
def service_tx(pool) -> Iterator[Connection]:
    """For the few global tables only (tenants directory, global switches, migrations). Cannot read church tables."""
```

### 4.3 Key vault

```python
class KeyVault(Protocol):
    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey: ...
    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes: ...

def seal(plaintext: bytes, *, tenant_id, purpose: str, vault, conn) -> Sealed      # AES-256-GCM, AAD = tenant|purpose|version
def open_sealed(sealed: Sealed, *, tenant_id, purpose: str, vault, conn) -> bytes  # raises on wrong church or purpose
def blind_index(value: str, *, tenant_id, purpose: str, vault, conn) -> bytes      # HMAC-SHA256, per-church key
```

### 4.4 Payment provider

```python
class PaymentProvider(Protocol):
    def probe_capabilities(self) -> Capabilities
        # can_refund, can_payout, can_transfer, can_edit_bank, can_create_payments, key_kind
    def create_checkout(self, req: CheckoutRequest) -> CheckoutRedirect
        # mode: "payment" | "setup"; amount; method kinds allowed; our reference; return urls
    def fetch_checkout(self, ref: str) -> CheckoutResult
    def charge_saved(self, req: SavedChargeRequest, *, idempotency_key: str) -> ChargeResult
        # status: succeeded | processing | failed(code) | requires_action
        # raises OutcomeUnknown when the call may or may not have happened
    def fetch_payment(self, ref: str) -> PaymentState
    def find_payment_by_idempotency_key(self, key: str) -> PaymentState | None
    def verify_webhook(self, raw_body: bytes, headers: Mapping[str, str]) -> ProviderEvent
    def fetch_event_object(self, event: ProviderEvent) -> ProviderObject
    def list_events_since(self, cursor: str | None) -> Iterable[ProviderEvent]
    def list_payouts(self, since: date) -> Iterable[PayoutSummary]
    def list_payout_lines(self, payout_ref: str) -> Iterable[PayoutLine]
        # category, gross, fee, net, payment_ref | None, fee_billed_separately flag
    def detach_payment_method(self, ref: str) -> None
```

There is deliberately **no** `refund`, `payout`, `transfer` or bank method on this interface, and a test fails
if one is ever added.

`FakeProvider` is a full in-memory processor with a script for every outcome: success, each decline, bank
gift pending then succeeded, pending then failed, succeeded then returned, dispute, refund made "in the
dashboard", timeout before the call, timeout after the call, duplicate and out-of-order events, payouts with
every line type, fees billed separately. It takes the same `Clock`.

### 4.5 Authorization and audit

```python
def decide(principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy) -> Decision
    # Decision: allow | deny, plus redactions (which fields must be withheld)
def audit(conn, *, actor: Principal, action: str, subject: SubjectRef, reason: str | None, data: Mapping) -> None
    # appends to the church's hash chain inside the caller's transaction
```

Roles: `giver`, `officer`, `steward`, `bookkeeper`, `leader`, `reviewer`. Defaults are the table in `PLAN.md`
part 5.3. The church's policy can widen or narrow them; nothing else can.

### 4.6 Email

```python
class EmailSender(Protocol):
    def send(self, msg: OutgoingEmail) -> None      # this build: outbox + console only
```

---

## 5. The schema (migration 0001; Phase 0 writes the SQL, then it is frozen)

Every table below except `tenants`, `service_switches` and `schema_migrations` has `tenant_id uuid not null`,
row-level security enabled and forced, a policy `tenant_id = current_setting('app.tenant_id', true)::uuid` for
both reading and writing, and per-church uniqueness. Ids are `uuid`. Money columns are `bigint` cents with
`CHECK` constraints. Status columns are `text` with `CHECK` lists.

| Table | Purpose and the rules the database itself enforces |
|---|---|
| `tenants` | The churches. `slug` unique. `status`: pending, active, suspended, closed. Readable only through `service_tx`. |
| `tenant_settings` | One row per church: profile, **policy**, feature switches, fee rates, limits (minimum and maximum gift, daily run ceiling), time zone, `giving_enabled`, `recurring_paused`. |
| `service_switches` | Global off switch. |
| `tenant_keys` | Per-church data keys, wrapped. `version`, `created_at`, `retired_at`. |
| `provider_accounts` | Processor, mode (test or live), sealed key, sealed webhook secret, key version, capabilities as last probed, `status`. A church cannot be `active` with a live account whose capabilities include refund, payout, transfer or bank edit (`CHECK`). |
| `funds` | `name` unique per church (case-insensitive). `status`: active, archived. |
| `givers` | Random id, processor customer reference, `email_bidx` unique per church, sealed identity, `status`. |
| `payment_methods` | Giver, processor reference, `kind` card or bank, brand, last four, `funding` debit, credit or unknown, mandate reference, `status`: active, blocked, removed. |
| `authorizations` | What the giver agreed to: kind, wording version, hash, the exact text shown, when. **Append-only** (a trigger refuses update and delete; revocation is a new column set once). |
| `schedules` | Giver, fund, payment method, amount, cover-the-fee flag, cadence (weekly, every two weeks, twice a month, monthly), anchors, `start_date`, `next_due_date`, authorization, `status`: active, paused, cancelled, blocked. Amount > 0. |
| `gifts` | Giver, fund, optional schedule and `due_date`, `amount_cents` > 0, `fee_cover_cents` >= 0, method, `status`: created, pending, processing, succeeded, failed, unknown, cancelled; `effective_date` (the date used on statements). **`UNIQUE (schedule_id, due_date)`**. A trigger refuses any change to amounts, fund or giver once status has been `succeeded`. |
| `gift_attempts` | One row per try: `attempt_no`, `idempotency_key` **unique**, processor references, `status`, timestamps, failure code. `UNIQUE (gift_id, attempt_no)`. |
| `gift_events` | Every status change: from, to, when, why. **Append-only.** |
| `adjustments` | Refunds, disputes, dispute reversals, returns: signed amount, processor reference unique per church. Never edits the gift. |
| `provider_events` | Event id (unique per church), type, object reference, received, processed, outcome. **No body.** |
| `payouts` | Processor payout reference (unique), amount, arrival date, `reconcile_status`: pending, matched, mismatch; `mismatch_cents`. |
| `payout_lines` | Each line of a payout: category, gross, fee, net, linked gift or adjustment. Processor reference unique. |
| `month_signoffs` | Church, month, who signed, when, totals. Cannot be created while any payout in the month is `mismatch` (trigger). |
| `users` | Church people who are not givers: sealed identity, `email_bidx`, sealed TOTP secret, `status`. |
| `user_roles` | User, role. |
| `login_tokens` | Hash of a single-use sign-in token, purpose, expiry, used-at. The token itself is never stored. |
| `sessions` | Hash of the session token, principal, expiry, `stepped_up_at`, `revoked_at`. |
| `audit_log` | Per church: `seq` (unique per church, no gaps), actor, action, subject, reason, data, `prev_hash`, `hash`. **Append-only.** `giving_app` has INSERT and SELECT only. |
| `outbox_emails` | What was to be sent and when: kind, template and version, sealed parameters, `dedupe_key` unique, status. |
| `statements` | Giver, year, version, total, content hash, sealed content, sent-at. |
| `rate_check` | The nonprofit rate state for the church: state, dates, expected rate, count of clean matches, last mismatch. |
| `rate_buckets` | Counters for rate limits. |
| `scheduler_runs` | Each run: when, how many, how it ended. |

Indexes are Phase 0's to choose; every foreign key and every `tenant_id` gets one.

---

## 6. The packages

Each has: what it owns, what it must do, and the tests that prove it. "Done" always includes the checks in
2.2 and the hand-back note.

### Phase 0. Foundations (one builder; everything else waits on this)

Owns: everything at the top of `giving/`, `contracts/`, `core/`, `db/`, `migrations/0001_initial.sql`,
`tests/fixtures/`, the tooling and the workflow file.

Must do:

- The skeleton in section 3, with every document in `ENGINEERING-STANDARDS.md` 3.4 present as at least an
  honest stub that says what will go there. `README.md` states plainly: not yet reviewed, not for real money.
- Tooling: `pyproject.toml` with ruff, mypy strict, pytest, coverage thresholds; hash-locked requirements;
  pre-commit; a GitHub workflow at `.github/workflows/giving.yml` that runs only when `giving/` changes, with
  actions pinned to commit hashes and read-only permissions.
- A way to get Postgres 16 for tests that works in a fresh cloud container and in the workflow, documented in
  `docs/dev/setup.md`. Tests create and drop their own database. Two roles are created: `giving_owner` and
  `giving_app`.
- `core`: `Cents`, `BasisPoints`, `fee_for`, `gross_up`, `Clock` with `SystemClock` and `FakeClock`, typed
  ids, the error types, configuration loading. A lint rule or test that fails on any direct call to the system
  time outside `core/clock.py`.
- `db`: connection pool, `tenant_tx`, `service_tx`, the migration runner and its tests.
- `contracts`: every interface in section 4 as typed protocols and frozen data classes, documented.
- `0001_initial.sql`: every table in section 5 with its constraints, triggers, row-level security and grants.
- Test fixtures: a factory for churches, givers, funds and gifts that only ever makes obviously fake data, and
  a guard test that fails if a fixture contains anything that looks real (live-key prefixes, non-`.test`
  email domains).

Tests that prove it:

- Schema tests: every table with `tenant_id` has row-level security enabled and forced and a policy for read
  and write; `giving_app` owns nothing and has no bypass right; with no church set, every church table returns
  nothing; two churches on one pooled connection, one after the other, never see each other.
- Trigger tests: append-only tables refuse update and delete; a succeeded gift's amount cannot change; the
  second gift for the same schedule and date is refused; a month cannot be signed with a mismatch.
- Property tests for `gross_up` and `fee_for`: for all amounts and rates, the church nets at least the
  intended gift and the extra is the smallest that does so.
- The migration runner applies cleanly to an empty database, and a second run changes nothing.

### P01. Churches and settings (`tenancy/`)

Create and read churches; settings and policy with validation; feature switches; the per-church and global
off switches; the limits. A church starts `pending`; activating it requires a verified processor account with
safe capabilities. Tests: every setting validated; a church cannot be activated with an unsafe key; switches
are honoured by a helper every other package calls (`require_giving_enabled`).

### P02. Key vault and givers (`vault/`, `givers/`)

`LocalKeyVault`; data key creation, wrapping, versions and rotation (re-seal everything for a church under a
new key, resumable); `seal`, `open_sealed`, `blind_index`. Giver records: create, find by email through the
blind index, read identity only through a function that takes a `Decision` from `authz`. Tests: a sealed
value from church A will not open as church B, or under another purpose, or after tampering; rotation
interrupted at any point can be resumed with nothing lost; no plaintext identity or key ever reaches a log
(capture logs during a full round trip and search them).

### P03. Ledger (`ledger/`)

Funds; gifts; attempts; the status machine with every legal and illegal move written out as a table; events;
adjustments; totals by fund and period. Every status change goes through one function that writes the event
in the same transaction. Tests: 100% coverage; every illegal move refused by code **and** by the database;
property test that any sequence of legal moves leaves totals equal to the sum of events; adjustments never
alter a gift row.

### P04. Providers (`providers/`)

`FakeProvider` as described in 4.4, with a small scripting language for scenarios that tests in other packages
use. `StripeProvider` implementing the interface with the official library: hosted Checkout by redirect in
payment and set-up modes, saved-method off-session charges with our idempotency key, event verification on
the raw body, object fetch, payouts and payout lines with the charge expanded, the capability probe. Key
checks: refuse `sk_`, accept `rk_`. Tests: `StripeProvider` is tested against recorded-shape fixtures written
by hand from Stripe's documentation (no network, no real recordings yet), with a guard that no fixture holds a
live-looking secret; signature verification with good, bad, stale and wrong-secret cases; a test that the
interface has no money-moving method. A list, in the hand-back, of every Stripe behaviour that is assumed
rather than verified, for the later live-sandbox pass.

### P05. Checkout flows (`checkout/`)

Start a one-time gift; start a recurring gift (first gift now, or set-up only with a future start); complete
on return and on webhook, whichever comes first, safely either way; cover-the-fee using the rate for the
chosen method and the church's verified rate, falling back to the standard rate; record the authorization the
giver accepted, with the exact wording shown; limits and the off switches; record debit or credit. Tests:
return-then-webhook and webhook-then-return both give one gift; abandoned checkouts expire; amounts outside
limits refused server-side; the authorization stored equals the text rendered, byte for byte.

### P06. Scheduler (`scheduler/`)

Schedules and their calendar rules (the 29th to 31st, leap years, the church's time zone, clock changes);
creating due gifts; the daily runner under a database lock so only one runs; write the attempt, then charge
with the derived label; re-check at charge time that the gift is still wanted; retries by the rules in
`PLAN.md` 4.2; `unknown` handling and the resolver job; the daily ceiling; pause, resume, change, cancel;
blocked payment methods. Tests: three simulated years with `FakeClock` for each cadence, every due gift
exactly once; **the crash suite**: kill the runner at each step (before the attempt row, after it, during the
call, after the call before recording) and on restart no double charge and no lost gift; two runners at once
give one charge; processor down, slow, or answering after we gave up; several schedules in every loop, never
just one. 100% coverage.

### P07. Webhooks (`webhooks/`)

Receive on a per-church address; verify on the raw body; refuse test events on a live account and the
reverse; record the event id and refuse repeats; fetch the object; apply it through the ledger; return "try
later" when our own record is not ready yet; a catch-up job from the event list. Tests: bad signature, stale
timestamp, wrong secret, replay, an event for church A arriving on church B's address, every order of
arrival for the events of one gift, a missed day filled in.

### P08. Deposits and checks (`reconcile/`)

Pull payouts and lines; match each line to a gift or adjustment; mark each payout matched or mismatched to
the cent; cope with fees billed separately; month sign-off, with the church's policy deciding how many people
must sign; the continuous self-check (ledger against itself, ledger against processor) with alerts; the
nonprofit rate check from `PLAN.md` part 3. Tests: payouts built from every line type; a single missing cent
is caught; negative payouts; the rate check on fixtures for the nonprofit rate, the standard rate, American
Express, an international card, a zero fee and a late fee; two clean matches verify, one mismatch alarms.

### P09. Sign-in (`auth/`)

Single-use sign-in links (hashed at rest, short-lived, bound to purpose, same reply whether or not the email
is known, rate-limited); sessions (hashed, expiring, revocable, rotated at sign-in); TOTP enrolment and
checking for church users, required always; step-up for sensitive actions; sign-out everywhere. Tests: the
list in `ENGINEERING-STANDARDS.md` section 3.2 S11 to S13, plus: a used link fails; an expired link fails; a
link for church A fails at church B; opening the link's page without submitting does not use it up.

### P10. Who may see what, and the record of it (`authz/`, `audit/`)

`decide()` with the role table and church policy; redaction of individual amounts and names; small-group
hiding (fewer than three givers, and no working it out by subtracting totals); the steward's "give a reason"
flow; the hash-chained audit log with a verifier and a per-church export. Tests: a table of every role
against every action and field, walked in full; a property test that no combination of totals queries
reveals a group smaller than the threshold; tampering with any audit row is detected; the program's database
role cannot update or delete audit rows. 100% coverage.

### P11. Messages and statements (`notify/`)

The outbox with de-duplication; templates versioned and kept in one place, every one marked DRAFT; receipts;
failure and decline notices; schedule confirmations with the authorization copy; year-end statements: one per
giver per year, every gift with date, amount and fund, the required sentence, corrected versions after a
refund or return, a sealed copy kept. Tests: the statement set in `PLAN.md` 6.7 (late on December 31, a bank
gift across the year end, a refund in the following year, 104 weekly gifts); every statement total equals the
ledger; all statements for a year equal the year; a statement for giver X contains only X's gifts; nothing is
sent twice.

### Phase 2. Integration (two builders, after all packages are merged)

**I1. Web and operations (`web/`, `ops/`).** The FastAPI app; church resolution from the address; middleware
for security headers (strict content policy, no third-party sources), CSRF, sessions and rate limits; routes
for giving, Manage My Giving, the church screens (totals, deposits, sign-off, steward look-up, settings, the
setup checklist, the rate state) and health; plain accessible templates with DRAFT wording; the command line
(migrate, create church, rotate key, verify audit chain, run scheduler, run checks, off switches).

**I2. End-to-end and separation tests (`tests/`).** A giver's whole journey on `FakeProvider` for one-time
and recurring gifts by card and bank; a church's month from gifts to sign-off; **the route-enumerated
cross-church test** that reads the app's own route table and tries every route as the wrong church,
expecting "not found"; the blindness walk over every route and download; the log-leak test over a whole
journey; security headers; the full list in `ENGINEERING-STANDARDS.md` section 4 not yet covered.

### Phase 3. Hardening (reviewers, not builders)

- **R1. Mutation testing** on the money, scheduler, authz, reconcile and vault packages. Every surviving
  mutant is either killed with a new test or explained in writing.
- **R2. Security test list.** Go down section (ii) of the security research (summarized in
  `ENGINEERING-STANDARDS.md` section 4) and confirm each test exists and would fail if the protection were
  removed, by removing it.
- **R3. Threat walk-through.** Take each row of `docs/threat-model.md` and try to carry it out against the
  running system on `FakeProvider`.
- **R4. Notes check.** A fresh reader follows `docs/dev/setup.md` and `docs/self-host/` from nothing and
  reports every step that failed or was unclear.

Reviewers report findings; they do not fix them. Builders fix; a different reviewer confirms.

---

## 7. Review and acceptance

For each package: a reviewer in a fresh session receives the diff, this document, the standards and the
package's hand-back, and is told to find faults, not to approve. Findings are answered one by one in
`giving/docs/build-notes/<package>-review.md`. A package is merged when the checks pass and every finding is
fixed or answered.

Fable reviews: the Phase 0 contracts and schema before Phase 1 starts; every answer of "will not fix"; and,
at the end, the money path (P03, P05, P06, P08), church separation (Phase 0, I2) and key handling (P02, P04).

**Honest limit.** The reviewers are AI models from the same family as the builders. That is weaker than a
human expert and weaker than a truly different model. It is why Gate A exists and why nothing here handles
real money.

## 8. What the final report must contain

What was built, package by package. The checks and their results, including coverage and mutation scores.
Every assumption about Stripe that has not been verified against Stripe's real test mode. Every finding that
was answered rather than fixed. What is not built. What Shane and the church still have to decide. No claim
that anything is ready for real money.
