# I1-web: the web application (hand-back)

Builder: I1-web, 2026-12-06, in its own worktree, starting from integration head `a50b5cd`
(not pushed, no pull request, no merge). Owns `src/giving/web/**`, `tests/web/**`, the
templates and the stylesheet. One cross-package change: R5 on the return page
(`CheckoutApi.complete_from_return`, section 4). No migration. `tests/fixtures/real_stack.py`
and `CHANGELOG.md` untouched.

Inputs: BUILD.md sections 2 to 4 and the I1 paragraph; ENGINEERING-STANDARDS (S1 to S27,
3.3, 4); PLAN parts 2 to 5; `DECISIONS-AFTER-REVIEW.md` (R1 to R7); `contract-gaps.md`;
`integration-seams.md`; every `fix-*.md` "others must know"; `package-contracts.md`.

## 1. What was built

| Module | What it does |
|---|---|
| `web/wiring.py` | **The one composition root.** `build_services(pool=, clock=, vault=, public_base_url=, outbox_stream=, fakes=)` wires every package exactly as the wiring map (and `real_stack.py`) does; `PoolSlugs` is the `SlugLookup` (`TenancyApi.tenant_by_id` in a `service_tx`). |
| `web/app.py` | `create_app(services, settings)`; `create_app_from_env(env)` (settings, pool sized by `pool_size_for`, `LocalKeyVault`, services); `main()` for `uvicorn giving.web.app:main --factory`; one plain page per error kind; `route_table(app)` for route-enumerated tests. No OpenAPI or docs pages. |
| `web/settings.py` | `WebSettings` (`GIVING_PUBLIC_BASE_URL` https host only, `GIVING_MASTER_KEYS`, `GIVING_WEB_THREADS`, `GIVING_JOB_WORKERS`); `load_web_settings` takes these four out and hands the rest to `core.config.load_config`, so both stay strict about unknown names. |
| `web/middleware.py` | `SafeEdges`, the outermost layer (section 3). |
| `web/forms.py` | Signed double-submit CSRF and `checked_form`, the dependency every POST but the webhook uses. |
| `web/context.py` | The church from the address, the request's `tenant_tx` and principal, session cookies, rate limits, page rendering (Jinja2, autoescape, `StrictUndefined`). |
| `web/money.py` | `money(cents)`, the one formatter (also the templates' `money` filter); `parse_amount`, `parse_percent`. No float anywhere. |
| `web/wording.py` | Every page sentence not in a template, DRAFT; every page also shows `checkout.wording.DRAFT_LINE`. |
| `web/reads.py` | Read-only lists no package API offers yet (shared problem 1). |
| `web/routes/*` | `site`, `hooks`, `giving`, `manage`, `signin`, `church` (settings), `money`, `people`; `officer` holds what the church screens share. |
| `web/templates/*`, `web/static/site.css` | Plain, large, high-contrast pages; no script; no inline style; labels on every field. |

## 2. Route table

Read from the app itself by `web.app.route_table`. "Public" routes are listed in
`tests/web/test_protections.py::PUBLIC`; **every other route is private** and a test proves each
one is "not found" without a session of that church (a new route is private by default).

| Method | Path | Who | Notes |
|---|---|---|---|
| GET | `/health` | anyone | touches nothing |
| GET | `/ready` | anyone | `select 1` in a `service_tx`; 503 if not |
| GET | `/static/site.css` | anyone | the only cached response (1 hour) |
| POST | `/hooks/{tenant_id}/{account_id}` | processor | raw body, 256 KiB cap, no cookie or form; 400 and 404 same body |
| GET | `/c/{slug}/give` | anyone | funds, bank first, once or repeating, cover-the-fee box |
| POST | `/c/{slug}/give/review` | anyone | server checks, exact fee, exact permission text and its hash |
| POST | `/c/{slug}/give/edit` | anyone | the give page again, filled in |
| POST | `/c/{slug}/give/start` | anyone | rate limits, then `CheckoutApi.start`, then 303 to the processor |
| GET | `/c/{slug}/give/return/{reference}` | anyone | rate limit, `complete_from_return` (R5); thanks only for `COMPLETED`; no amount |
| GET | `/c/{slug}/give/cancelled/{reference}` | anyone | "nothing was taken" |
| GET | `/c/{slug}/manage` | anyone | the sign-in form, or the giver's own page |
| POST | `/c/{slug}/manage/schedules/{schedule}/{pause,resume,cancel}` | that giver | `schedule.changed` audited |
| GET | `/c/{slug}/manage/schedules/{schedule}/change` | that giver | amount, saved method, cover fee |
| POST | `/c/{slug}/manage/schedules/{schedule}/change/review` | that giver | the change's wording and its hash |
| POST | `/c/{slug}/manage/schedules/{schedule}/change/confirm` | that giver | `record_change_authorization` then `change_schedule`; audited |
| GET | `/c/{slug}/manage/statements/{statement}` | that giver | `VIEW_OWN_STATEMENTS`, `open_statement`, text download |
| GET/POST | `/c/{slug}/sign-in` | anyone | giver link request; same reply known or not |
| GET/POST | `/c/{slug}/church/sign-in` | anyone | church user link request |
| GET | `/c/{slug}/sign-in/{kind}/{token}` | link holder | a button; **uses nothing** |
| POST | `/c/{slug}/sign-in/{kind}` | link holder | token in the body; `SIGN_IN_ATTEMPT_PER_ADDRESS` first |
| GET/POST | `/c/{slug}/church/code` | pending user | first code; a wrong code is committed |
| POST | `/c/{slug}/church/enrol` | pending invited user | authenticator set-up (key shown once) |
| GET/POST | `/c/{slug}/church/step-up` | church user | fresh code, back to the asking page of this church only |
| POST | `/c/{slug}/sign-out` | anyone | revokes the session, clears the cookie |
| GET | `/c/{slug}/church` | church user | menu |
| GET | `/c/{slug}/church/settings` | `MANAGE_SETTINGS` | checklist, status, switch, details, limits, privacy, account, funds |
| POST | `/c/{slug}/church/settings/{profile,limits,policy}` | `ChurchAdmin` decides | a policy needing a second officer is refused with words |
| POST | `/c/{slug}/church/switches` | `OPERATE_SWITCHES` | with `SWITCH_OFF_WORDING` |
| POST | `/c/{slug}/church/status` | `MANAGE_SETTINGS` | open for giving / step back |
| POST | `/c/{slug}/church/processor` | `MANAGE_PROCESSOR` | step 1, shows the hook address |
| POST | `/c/{slug}/church/processor/{account}/secret` | `MANAGE_PROCESSOR` | step 2 |
| POST | `/c/{slug}/church/processor/{account}/activate` | `MANAGE_PROCESSOR` | step 3, probe with no transaction open (R5) |
| POST | `/c/{slug}/church/funds`, `.../funds/{fund}/archive` | `MANAGE_FUNDS` | audited `manage_funds` |
| GET | `/c/{slug}/church/totals` | `VIEW_TOTALS` | published snapshot only, logged first |
| GET | `/c/{slug}/church/deposits` | `VIEW_DEPOSITS` | list, audited |
| GET | `/c/{slug}/church/deposits/{payout}` | `VIEW_DEPOSITS` | by fund, logged first |
| POST | `/c/{slug}/church/deposits/{payout}/lines` | steward, reason, fresh code | logged first |
| GET | `/c/{slug}/church/explain` | `ACKNOWLEDGE_DEPOSIT_LINE` | processor lines that are no gift's, and payout changes |
| POST | `/c/{slug}/church/explain/{line,change}/{item}` | same, fresh code | code + sealed note; reconcile audits |
| GET/POST | `/c/{slug}/church/sign-off` | `SIGN_OFF_MONTH` | audited `sign_off_month` with the count |
| GET | `/c/{slug}/church/rate` | `VIEW_RATE_STATE` | audited |
| POST | `/c/{slug}/church/rate/{applied,approved}` | `RECORD_RATE_DECISION` | "Stripe said yes"; audited |
| GET | `/c/{slug}/church/stuck` | `VIEW_DEPOSITS` | items set aside: kind, id, code only |
| GET/POST | `/c/{slug}/church/people` | `MANAGE_USERS`, fresh code | list, invite (audited) |
| POST | `/c/{slug}/church/people/{person}/{grant,remove,reset,disable}` | `MANAGE_USERS` | steward 24 h and cancel; reset; disable (audited) |
| GET/POST | `/c/{slug}/church/look-up` | steward, reason, fresh code | `Guard.look_up_giver`, logged first |
| GET | `/c/{slug}/church/audit` | `VIEW_AUDIT_LOG` | logged first |
| POST | `/c/{slug}/church/audit/export` | `EXPORT_AUDIT_LOG`, reason, fresh code | logged first; text download |

## 3. What each layer does

* **`SafeEdges` (outermost, plain ASGI).** A random request id (`X-Request-Id`, and in the log
  line). Bodies over 64 KiB (256 KiB on `/hooks/`) refused with 413, by `Content-Length`
  before the app runs and while streaming. On **every** response, error pages included:
  `Content-Security-Policy: default-src 'none'; style-src 'self'; img-src 'self';
  form-action 'self'; frame-ancestors 'none'; base-uri 'none'` (no script at all, no
  third-party source), HSTS two years, `X-Frame-Options: DENY`, `nosniff`,
  `Referrer-Policy: no-referrer`, COOP/CORP same-origin, a closed Permissions-Policy, and
  `Cache-Control: no-store` on everything but the stylesheet. An error the app did not turn
  into a page becomes the plain 500 page; the log line names only the error's type. One log
  line per request: method, the route's **pattern**, status, milliseconds, request id. Never a
  query string, header, cookie, body or client address.
* **Error pages (`app._handlers`).** `NotFound`, any unknown address and 405: one identical
  "not found" page. `PermissionDenied("step_up_required")`: 303 to the church's step-up page
  (back to the GET page asked for, or the church home after a form); other refusals 403.
  `FormRefused` 403, `TooMany` 429, `SwitchedOff` 503, `Conflict` 409, `InvalidInput` 400.
  No page ever shows an error's message.
* **CSRF (`web/forms.py`).** Signed double submit: an `HttpOnly; Secure; SameSite=Strict;
  Path=/` cookie of 32 random bytes, and a hidden field = `KeyVault.service_mac` of it; plus
  `Origin` (when sent) must be our public origin and `Sec-Fetch-Site` (when sent)
  `same-origin`/`none`. Files and more than 60 fields refused. No new secret: the vault's
  service MAC key signs it.
* **Church and session (`web/context.py`).** The church comes from `/c/<slug>` only
  (`tenant_by_slug` in a `service_tx`); then one `tenant_tx` per request; the principal from
  `AuthApi.principal_for` inside it. Session cookie `HttpOnly; Secure; SameSite=Lax;
  Path=/c/<slug>`, always set from the `NewSession` auth returns.
* **Rate limits.** Each counted in its own committed transaction before the work:
  `CHECKOUT_PER_ADDRESS` + `CHECKOUT_PER_ADDRESS_ALL_CHURCHES` (start),
  `RETURN_PAGE_PER_ADDRESS` (return), `SIGN_IN_ATTEMPT_PER_ADDRESS` (link use),
  `SIGN_IN_LINK_PER_EMAIL_ALL_CHURCHES` through `link_allowed_across_churches` (link
  request; P09 counts the church-scope ones), `WEBHOOK_PER_ADDRESS` + `WEBHOOK_PER_CHURCH`
  (keyed by the account id). Addresses are `address_key`ed (IPv6 by /64); a client that is
  not an IP address shares one bucket.
* **Authorization.** Every screen goes through `authz.decide` (directly, or through
  `Guard`, `Totals`, `Deposits`, `ChurchAdmin`, `Roles`), never a check of its own. Showing
  reads (`view_totals`, `view_deposit`, `deposit_lines`, `look_up_giver`, `view_audit_log`,
  `export_audit_log`) are the **first** audit-writing thing their request does, so the read
  log's second connection never waits on the request's own audit lock.
* **Pool.** `create_app_from_env` sizes the pool at least `pool_size_for(GIVING_WEB_THREADS,
  GIVING_JOB_WORKERS)` (two connections per request handled at once, decision 15); 40
  threads by default, FastAPI's thread pool.

## 4. R5 on the return page (the cross-package change)

`CheckoutApi.complete_from_return(tenant_id, *, reference, checkout_ref, at)` (was
`(conn, ...)`): a short transaction reads the gift or schedule and binds its account (key
opened and audited there, committed); then **with no transaction open** the page, payment and
method are fetched; then a new transaction takes the completion lock, **looks again** (the
webhook may have finished it meanwhile: then nothing is recorded twice and nothing is detached)
and completes with what was fetched. A page still open needs no second transaction. Tests:
`tests/unit/checkout/test_checkout_complete.py` (six new: no transaction open at any processor
read, one-time and repeating and set-up; two transactions; webhook winning in between, for a
gift and a set-up) and `tests/integration/checkout/test_checkout_flows.py::
test_the_return_page_holds_no_connection_while_the_processor_is_asked` (real stack: the pool
has no connection checked out at any processor read). Existing callers in the tests updated.

## 5. Decisions made here (inside the rules; please confirm)

1. **Private routes without a session are "not found"**, not a redirect, so a page of a
   church that does not exist, a page of another church and a private page signed out are the
   same page (S3). `/manage` alone is the sign-in form when signed out.
2. **Webhook rate limits count every post**, signed or not (`RateLimiter` can only count, not
   look). Stricter than "unsigned only"; the processor retries a 429 and catch-up fills gaps.
   At scale `WEBHOOK_PER_ADDRESS` (120/min across churches) could slow the processor's own
   senders: shared problem 4.
3. **Items set aside** are shown to those who may `VIEW_DEPOSITS` (audited as such): no action
   names this screen. Kind, id and error code only.
4. **A church user's names are not shown** on the people screen (ids, status, roles): their
   identity is sealed and P09 offers no read (shared problem 1).
5. **Fund closing waits for no live schedule** (decision 34) in the web layer, because the
   ledger does not refuse it yet (shared problem 2): the safer side.
6. **The web process sends no email**: its console sender drops what is written to it (the
   job runner's delivery sends, with its own stream). The outbox still queues.
7. **Totals screen:** the latest published snapshot of one year, rows as the snapshot gives
   them; "the year before" link; no free date range.
8. A giver's own changes and stops are audited as `schedule.changed` (`change`: `paused`,
   `resumed`, `cancelled`, `terms`), contract-gaps 84.
9. Change wording names no giver (lead decision); a new card or bank account is added by a new
   gift on the give page (no set-up flow for an existing schedule exists).

## 6. Removal proofs (R7)

Runner `/tmp/claude-0/s/782697927357/scratchpad/i1web/mut/run.py` on a scratch copy of
`giving/` (one textual change, the named tests, restored). Results in
`.../mut/proofs-run1.txt` and `.../mut/proofs-run2.txt`. See section 6.1 for the table.

### 6.1 Results

**40 removals, all caught** in the end (`proofs-run3.txt` for the last two). Run 1 had 41: ten
survived and were closed:

* the four security headers survived because the test compared the response with the
  module's own list; the test now writes the expected headers out;
* "no cookie needed" and "declared size" survived because another protection gave the same
  answer; each now has a test of its own (a field made for an empty cookie; a large declared
  length with a small body, refused before the app runs);
* the cross-church link limit survived because P09's per-church limit (5) hid it; the test now
  asks at three churches;
* "a gift's line listed to officers" survived because no test had a charge line that is no
  gift's; a payment made twice (two tabs) now makes one, and the explain screen is checked;
* the return page's second look under the lock survived twice. For a **gift** it is
  redundant (completion is idempotent: "whichever comes second finds the work done") and was
  **deleted**; for a **set-up** it keeps a stopped set-up from detaching its method inside the
  transaction (R5), and a test now stops one between the fetch and the last transaction.

| # | Protection removed | Result |
|---|---|---|
| 1 | forms: the anti-forgery field is not checked | caught |
| 2 | forms: no cookie needed | caught (run 3) |
| 3 | forms: the Origin is not checked | caught |
| 4 | forms: Sec-Fetch-Site is not checked | caught |
| 5 | forms: files and too many fields accepted | caught |
| 6 | csrf cookie not HttpOnly/Strict | caught |
| 7 | headers: no Content-Security-Policy | caught (run 2) |
| 8 | headers: no HSTS | caught (run 2) |
| 9 | headers: frames allowed | caught (run 2) |
| 10 | headers: referrer sent | caught (run 2) |
| 11 | headers: private pages may be cached | caught |
| 12 | errors: the error's message is logged | caught |
| 13 | errors: the stack trace is logged | caught |
| 14 | log: the address, not the pattern | caught |
| 15 | body: declared size not checked | caught (run 3) |
| 16 | body: streamed size not checked | caught |
| 17 | church screens: a giver counts as a church user | caught |
| 18 | church screens: no session needed | caught |
| 19 | church screens: decide's refusal ignored | caught |
| 20 | manage: a church user counts as a giver | caught |
| 21 | manage: another giver's record allowed | caught |
| 22 | manage: a giver's change not written to the record | caught |
| 23 | giving: starting gifts not limited | caught |
| 24 | giving: return page not limited | caught |
| 25 | sign-in: link use not limited | caught |
| 26 | sign-in: the cross-church limit ignored | caught (run 2) |
| 27 | sign-in: step-up returns anywhere | caught |
| 28 | sign-in: a wrong code is rolled back | caught |
| 29 | sign-out: the cookie is kept | caught |
| 30 | session cookie readable by script | caught |
| 31 | session cookie for every path | caught |
| 32 | templates: no escaping | caught |
| 33 | hooks: posts not limited | caught |
| 34 | hooks: unknown and refused differ | caught |
| 35 | funds: one with live schedules closed (decision 34) | caught |
| 36 | pool: not sized for the read log | caught |
| 37 | explain: a gift's line listed to officers | caught (run 2) |
| 38 | R5: return page fetches the page inside a transaction | caught |
| 39 | R5: return page fetches payment and method inside a transaction | caught |
| 40 | R5: set-up return page does not look again under the lock | caught (run 2) |

Not proved by removal (no single line to remove): the route-enumerated not-found and header checks themselves (they are the tests); the GET of a sign-in link using nothing (there is no redeem call to remove: proved by counting used tokens after three GETs).

## 7. Shared problems (not worked round silently)

1. **Reads with no API** (`web/reads.py`): a giver's schedules (P06), payouts list, lines and
   payout changes to explain (P08), users with roles (P09), processor account status (P04),
   live schedules of a fund (P06/P03). Plain `select`s in the request's `tenant_tx`, after
   `decide`, returning no sealed value. Each should become its owner's API.
2. **Decision 34 is not enforced by `LedgerApi.archive_fund`** (it archives a fund with live
   schedules). The web refuses first; P03 should refuse too (and the database, ideally).
3. **A deposit holding one gift shows that gift's gross** to officers and the bookkeeper (P10's
   `fund_rows` merges small funds into "other funds" until only it is left, so its row equals
   the one gift). Decision 13 says "never gift by gift". The blind walk here uses three gifts;
   P10 and the lead should decide (hide the fund rows of a deposit from fewer than k givers).
4. **Webhook limits** (decision 5.2 above): `RateLimiter` needs a "would this be allowed"
   look, or the per-address limit a list of the processor's sender ranges.
5. **`core.config` does not know the web's variables**; `web.settings` takes them out first.
   Fold `WEB_VARIABLES` into `KNOWN_VARIABLES` once the ops builder's variables land (both
   builders touch the same set: done by the integrator to avoid a conflict).
6. **Starlette 1.x warns that the test client should use "httpx2"** (not allowed, D6); the web
   tests silence that one warning where they import the client (`tests/web/support.py`).
7. **`package-contracts.md` and `checkout.md`** still describe `complete_from_return(conn,
   ...)` in prose; the contract docstring is updated (the docstring is the rule).
8. **The second-officer step for a sensitive policy change** (`check_policy_change(second=)`)
   has no screen: the change is refused with words saying a second officer is needed.
9. **Not built (not done):** settling an unknown gift (`SETTLE_UNKNOWN`), resending a
   statement (`RESEND_STATEMENT`), a list of past officer alerts (they are emails; the stuck
   screen shows what was set aside), the church data export (`EXPORT_CHURCH_DATA`), and a
   QR code for authenticator set-up (the key is shown as text: no script, no image library).
10. **A deposit's payout lines show `gift_id` null for a matched charge** in one test world
    (a payment made twice): seen while writing the blind test, not investigated (P08).

## 8. What I2 and the ops builder must know

* **I2:** build the app with `tests/web/support.py` (`app_for(stack)`, `browser(app)` on
  https with a real client address, `Site.sign_in_giver`, `Site.sign_in_officer`,
  `Site.person(n, *roles)`, `Site.paid_gift`, `Site.payout`). Enumerate routes with
  `giving.web.app.route_table(app)` (FastAPI 0.165 keeps included routers as one entry each;
  `app.routes` alone shows none). `PUBLIC` in `test_protections.py` lists the public routes.
  The return URL's `session_id` is a hint only. Statements need `issue_year` after year end.
* **Ops:** run the web process with `uvicorn 'giving.web.app:main' --factory` and the
  variables in section 1 plus `GIVING_ENVIRONMENT`/`GIVING_DATABASE_URL`; behind a proxy, give
  uvicorn `--proxy-headers --forwarded-allow-ips=<proxy>` so per-address limits see the client.
  `web.wiring.build_services` is the composition root the job runner should use too (pass a
  real console stream and the job-worker count). The web process runs no job: the outbox,
  sign-in queue, sweeps, payouts, snapshots and the rest are the job runner's.

## 9. Checks

`bash scripts/check.sh` at commit `79ecf40` (code identical to the hand-back commit), against
a fresh throwaway cluster (no `GIVING_TEST_DATABASE_URL`): ruff, ruff format,
`mypy --strict src` (143 files), bandit and pip-audit (no known vulnerabilities) clean;
**4731 passed** (4441 at the start), line and branch coverage **100.00%** (13620 statements,
3126 branches); `core/` and `db/` 100% on their own; "All checks passed." The web package
alone is 100% line and branch from `tests/web` (187 tests). Against a reused cluster
`db/bootstrap.py:38` shows as missed (the known environment-only line, fix-providers note).

## 10. Suggested CHANGELOG entry

"Web: the first working pages. Givers give once or repeatedly by bank or card on the
processor's own page, review the exact permission first, and manage their own gifts,
repeating gifts and statements after signing in by emailed link. Church officers sign in with
a link and an authenticator code and see totals, deposits by fund, month sign-off, the
nonprofit rate, items set aside, people and roles, and the record of who did what; only the
giving steward may open one giver's record, with a reason, and every look is written down
first. Every page carries strict security headers and an anti-forgery check; any page of
another church is simply 'not found'. The checkout return page no longer holds a database
transaction while it asks the processor. All wording is a draft."
