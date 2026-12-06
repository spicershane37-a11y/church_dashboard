# I2: end-to-end and separation tests (hand-back)

Builder: I2, 2026-12-06, in its own worktree, starting from integration head `8ad789d`
(not pushed, no pull request, no merge). Owns only new files: `tests/e2e/**`,
`tests/separation/**` and this note. No change to `src/`, to existing tests or to fixtures.
Invented data only (`Test Giver 00n`, `giver00n@example.test`, `rk_test_FAKE...`); no real
Stripe account touched, no email sent. Postgres: a throwaway cluster on port 5581 under
`/tmp/i2-pg` for day-to-day runs.

**Result in one line:** the money path held under everything thrown at it (no second charge,
no money outside the books, in any order, replay, crash-free timeout, skew or month end), and
church separation held on every route. **Eight defects were found** elsewhere: three in blind
giving (one HIGH), one HIGH in how the web process is run (its access log), and four LOW. Each
is a failing test in `tests/e2e/defects_found/defect_*.py` (not collected, so the check
passes); section 4 lists them with steps and owners.

## 1. What is covered

Everything runs through the real web app (`giving.web.app.create_app` on the real stack,
`tests/web/support.py`), the real operations job runner (`ops.jobs.JobRunner`, one church at a
time with `only=`), the real command line (`ops.cli.main` with the stack's services), real
Postgres, `FakeProvider`, and the injected clock. Helpers: `tests/e2e/support.py` (`World`:
the site, the runner, webhook delivery over HTTP, and the **money facts** check
`assert_money_agrees`: every payment that took money at the processor is exactly one gift or
one recorded unmatched payment, for exactly its amount; every gift we say took money is a
payment that did; never two gifts for a schedule and date; ledger total equals processor
total; never two payments for one attempt), `tests/separation/support.py` (two churches and a
fingerprint of every church-owned table) and `tests/separation/blindness.py` (the walk and the
oracle).

| Item | File | What it does |
|---|---|---|
| 1 Giver journeys | `tests/e2e/test_giver_journeys.py` | One-time card gift with the return page before/after the webhook, events once, twice, reversed, shuffled, late (old signature), never (catch-up job), and the sweep alone; card and bank, fee covered on and off (`$31.37`, exact cents); bank debit failing after the page; abandoned page; declined on the page; needing the giver then succeeding, failing, abandoned; a payment left open on an abandoned page and confirmed a day later (still in the books); double-submitted review; paid twice in two tabs. Receipts sent exactly once. |
| 1 Repeating, Manage My Giving, statement | `tests/e2e/test_repeating_and_manage.py` | Monthly by card and by bank from set-up to the second month day by day; sign in by emailed link; change amount and switch card to bank account through the shown permission and the confirm button; pause, start again, stop (no charge after); the confirm posted twice; an old wording refused; the year-end statement made by the January job, downloaded, with each gift and the total. |
| 2 Over time | `tests/e2e/test_recurring_over_time.py` (`@pytest.mark.long`) | The 31st through February 29 2028, March 31, April 30; the 29th in a non-leap year; a declined card retried on due+1, +4, +9 and never after day 10 (next try cleared), next month charged; timeout after charge, timeout before charge, slow answer: at most one charge; a lost answer never found: failed for good, never retried, next month goes on; an off-session charge needing the giver: held, one attempt, recorded once when confirmed; a day switched off is skipped and never caught up; a runner down 2 days charges late, down 5 days skips; a processor clock 7 h behind, 7 h and 30 h ahead with a timed-out charge: one charge; daylight-saving days (spring and autumn) run hourly: one charge; a change made at 00:30 on the due day is what is charged; four runners at once: one charge each. |
| 3 A church's month | `tests/e2e/test_church_month.py` (`long`) | March 2027: seven gifts (card, bank, covered fee, repeating), a $10.00 reserve held back, three payouts pulled by the job, the deposits screen and each deposit, the reserve line on the explain screen, sign-off refused (409) until it is explained, explained with a sealed note and fresh code, signed off (audited), totals published; **seal key and index key rotated mid-month by `rotate-key` and `rotate-index-key`**; afterwards a giver from before the rotation signs in (new index), the steward's look-up opens a name and email sealed before, the officer's authenticator seed works, the processor key takes a gift, the webhook secret verifies, no email fails; audit chain verified by the job and by `verify-audit`. |
| 4 Cross-church, route-enumerated | `tests/separation/test_cross_church_routes.py` | `ROUTES` describes every `(method, path)` of `route_table(app)`; `test_every_route_is_described` **fails on any route added or removed** (no allow-list). For every private route and every choice word (`what`, `part`, `step`, `kind`): church B's officer (fresh code), steward (fresh code) and giver, at A's address in B's browser and with B's session cookie forced onto A's path: byte-identical status, body and headers (request id aside) to a church that does not exist. Then every route that names a record, at B's own address with A's ids in the path and in form fields (fund, giver, payment method, sign-in token): identical to an id that exists nowhere (ids and the form token normalised). A's every church-owned table fingerprinted before and after (unchanged, audit log included). B's people checked still signed in afterwards (not a walk of 404s: 200, 400, 403 and 404 answers all seen). A correctly signed A event at B's hook address, or A's church with B's account: refused like nowhere. |
| 5 Blindness walk | `tests/separation/test_blindness_walk.py` | Sentinel amounts (`$313.37`, `$271.83`, ...). The officer, the bookkeeper and the leader walk every GET of the route table (each deposit in turn) and every read-only POST (deposit lines, look-up, the record's download; every POST must be classified as read or change, so a new one fails). Searched: bodies, headers, titles, addresses, emails to church users, every log line. The oracle tries every sum and difference of up to three distinct shown dollar figures across all pages, deposits and **every totals snapshot ever published**. Cases: 1, 2, 3 (the threshold) and 5 givers in one payout; three plus one in a second fund; three then one the next day (pages only). The steward's deposit lines need a reason and fresh code, show the amounts, and each look is in the record; refusals show nothing. |
| 6 Log leak | `tests/e2e/test_log_leak.py` | Every log record (all loggers, DEBUG), stdout and stderr at the file-descriptor level, and the command line's output (`verify-audit`, `run-job`, `run-scheduler`, `rotate-key`, `jobs`, `status`, `health`) during a whole journey (card with covered fee, bank, repeating, sign-in, changes, stop, payout, officer and steward on every screen, look-up, deposit lines, the record's download, every job, January statements): no name, email, link token, session or anti-forgery cookie, authenticator secret, key or webhook secret, last four digits, bank name or amount. |
| 7 Edges | `tests/separation/test_edges.py`, `test_odd_input.py` | Headers and plain pages on 400, 403, 404, 405, 413, 429, 500, 503; PUT/PATCH/DELETE/OPTIONS/TRACE on every route (not found, nothing changed); GET, HEAD, `X-HTTP-Method-Override`, `_method` on every POST; bodies over the limit declared and streamed on every POST (and the larger hook limit); cookie attributes on every route; forms from `same-site`, `cross-site`, `null`, look-alike, http and other-port origins, and as JSON or text; a planted session cookie (the attacker's own valid one) never becomes the victim's; the token replaced at the code and at step-up, old ones dead; step-up age, idle limit, user lifetime, giver lifetime; sign-out ends the session on the server; 429 for starting gifts and using links; five wrong codes lock; a forged Host header changes no emailed link, redirect or return address; every address-like `next` (absolute, `//`, backslash, `javascript:`, encoded, another church, CRLF) kept on the church's pages; webhooks with no, garbage, wrong-MAC, old, future, double-timestamp, another church's secret, tampered body, replayed after tolerance: refused, nothing recorded. Odd values (huge, NUL, far dates, quotes, nobody's ids) in every address part, query and form field as officer and giver: no 500 except I2-D7, I2-D8. |
| 9 Zero dollars | `tests/e2e/test_zero_dollar.py` | Every request the program made to the processor during card and bank gifts, covered fees, a retried decline, a method change, a stop, an abandoned page, payouts and every job, replayed through `StripeProvider`'s builder onto a recording `StripeApi`: writes only to the gift-taking paths, no `transfer_data`, `application_fee_*`, `on_behalf_of`, `destination`, `transfer_group`, `stripe_account` at any depth, no payout or refund key; charges in USD, positive whole cents. The probe sends only empty or made-up-id requests. No provider method, POST route, setting name or Stripe-builder string offers a transfer, refund or other account. |

Run all of it: `.venv/bin/pytest -q tests/e2e tests/separation` (about 100 s on this machine;
`-m "not long"` leaves out the 18 long simulations). The marker `long` is registered in
`tests/e2e/conftest.py` and the long tests run in `scripts/check.sh` like the rest.

## 2. Section 4 of ENGINEERING-STANDARDS: each test kind

| Kind of test | Where | Notes |
|---|---|---|
| Crash at every step | `tests/crash/scheduler/test_scheduler_crash.py`, `test_scheduler_chaos.py` (existing) | Not added. The e2e lost-answer and held-attempt journeys cover the after-the-call cases through the runner. |
| Every way Stripe can fail | `tests/integration/scheduler/test_scheduler_failures.py`, `tests/unit/providers/*` (existing); e2e: `test_recurring_over_time.py` (timeout after/before charge, slow answer, lost answer, decline and retries, requires action, clock skew), `test_giver_journeys.py` (decline, requires action, bank failure, double payment) | "Wrong answer" (a 200 for another amount) is unit-tested in providers only. |
| Tests that check the tests (mutation) | Phase 3 (R1); the I1 and join removal proofs | Not in I2's scope. My own tests were checked against the defects they found (each fails on the code), not by removal. |
| Tests over all inputs | `tests/property/**` (existing: money, totals, matching, calendar, audit tamper, tenancy) | Not added. |
| Two workers at once | `tests/integration/scheduler/test_scheduler_concurrency.py` (existing); `test_recurring_over_time.py::test_two_runners_at_once_charge_each_gift_once` | Four job runners on three schedules. |
| Several items in every loop | Every e2e journey has several gifts per church; the month has seven givers and three payouts; the blindness cases 2 to 7 givers; the runners three schedules | |
| Church separation: S3 | `tests/separation/test_cross_church_routes.py`; `tests/web/test_protections.py` (existing) | Route-enumerated, fails on a new route. |
| Church separation: no church set; two churches on one connection | `tests/tenancy/test_separation.py` (existing: `test_with_no_church_set_*`, `test_two_churches_on_one_pooled_connection_never_see_each_other`) | Not added. |
| Blindness | `tests/separation/test_blindness_walk.py`; `tests/web/test_blind_and_plain.py` (existing) | **Defects I2-D1, D2, D3.** |
| Recorded Stripe conversations | `tests/unit/providers/stripe_fixtures.py` (hand-written shapes, not recordings) | **Not possible in this build** (no Stripe test account). |
| Nightly against Stripe's test mode | none | **Not possible in this build.** |
| Upgrade | `tests/integration/test_migration_000*.py` (existing: each migration on data) | No "last release" exists yet. |
| Restore | none | **Not built** (S26: backups are an operations task outside this build). |

The security rules of section 3.2 that tests can check, and where:

| Rule | Where |
|---|---|
| S1, S2 row security, fail closed | `tests/tenancy/test_separation.py` |
| S3 every page, other church | `tests/separation/test_cross_church_routes.py`, `tests/web/test_protections.py` |
| S4 one place decides | `tests/security/test_decisions_are_minted_by_authz.py`; every screen walked here goes through it |
| S5 restricted keys only | `tests/unit/providers/test_providers_keys.py`, `test_providers_probe.py`; `tests/e2e/test_zero_dollar.py` |
| S6, S8 per-church locks, nothing usable in a copy | `tests/integration/vault/*`; `tests/e2e/test_church_month.py` (rotation mid-month, all still readable) |
| S7 key unlock logged | `tests/integration/providers/test_providers_accounts.py` (existing) |
| S9 IP-restricted keys | not testable here (Stripe setting) |
| S10 no secrets in logs | `tests/e2e/test_log_leak.py`; `tests/security/vault/test_vault_no_secrets_in_logs.py`; **defect I2-D4** |
| S11 to S13 sign-in, step-up | `tests/auth/*`; `tests/separation/test_edges.py` (sessions, lock, step-up age) |
| S14 tamper-evident record | `tests/integration/test_audit_chain.py`, `tests/property/audit/*`; `test_church_month.py` (job and command) |
| S15, S16 operator access, public page | `tests/ops/test_cli.py` (operator access audited); S16 is a document |
| S17, S18, S20 supply chain, scans | `scripts/check.sh` (pip-audit, bandit, ruff, mypy) |
| S19 no test back doors | `tests/security/*` (existing); nothing here adds one |
| S21 off switches | `tests/ops/test_switches.py`; `test_recurring_over_time.py` (a switched-off day skipped) |
| M10 software never routes money | `tests/e2e/test_zero_dollar.py` |
| S26, S27 backups, master key loss | not built |

## 3. How each defect test is run

```
cd giving
.venv/bin/pytest -q tests/e2e/defects_found/defect_blind_giving.py   # I2-D1, D2, D3
.venv/bin/pytest -q tests/e2e/defects_found/defect_access_log.py     # I2-D4
.venv/bin/pytest -q tests/e2e/defects_found/defect_web_edges.py      # I2-D5, D6
.venv/bin/pytest -q tests/e2e/defects_found/defect_odd_input.py      # I2-D7, D8
```

Each fails today (9 failing tests). When one is fixed, rename its file or test to `test_*`
and move it next to the tests it belongs with, so it guards the fix. Where a passing test here
skips the defective case (`test_odd_input.DEFECTS`, the `..` value in `test_edges.NEXT_VALUES`,
the static-path cache line in `test_edges.assert_safe`), the comment names the defect: remove
the exception with the fix.

## 4. Defects found

| Id | Severity | What | Steps | File | Owner |
|---|---|---|---|---|---|
| I2-D1 | **HIGH** | A lone gift's amount is **exactly** computable by an officer, bookkeeper or leader from figures on two screens, each of which passes its own rule. | Threshold 3. Day 1: givers 1 to 3 give (one payout: its fund row is shown, 3 givers). Day 2: giver 4 gives alone (that deposit is total only). Day 3: givers 5 to 7 give (one payout, fund row shown) and the daily job publishes a totals snapshot (3 new givers). Then *year total* − *day-1 fund row* − *day-3 fund row* = giver 4's gift (both totals and deposit rows count gross). Same with the day-3 givers in another fund. | `defect_blind_giving.py::test_i2_d1_*` | `authz` (P10: `totals.py` / `deposits.py`) with the lead: the join note (item 5, point 4) expected this to be "blurred"; it is exact. Totals and deposit rows need one shared rule (e.g. deposit fund rows only for months whose totals cells are shown, or deposit rows counted into the same region check). |
| I2-D2 | MEDIUM | A giver who pays twice (two tabs) among three: the deposit page shows "Not yet explained **$313.37**", the duplicate payment's amount, to officers and bookkeepers. | Three givers in one payout, giver 1's page paid twice; open the deposit as officer or bookkeeper. | `defect_blind_giving.py::test_i2_d2_*` | `authz` (`Deposits.view_deposit`) with `reconcile` (decision 13: individual lines for the steward only). |
| I2-D3 | MEDIUM | A refunded gift among three: "Refunds and corrections **-$313.37**" is that giver's whole gift. Already flagged by the join note (item 5, "Also not covered"), still open: now with a failing test. | Three givers in one payout, giver 1's gift refunded before the payout; open the deposit. | `defect_blind_giving.py::test_i2_d3_*` | `authz` (`Deposits.view_deposit`), lead to decide. |
| I2-D4 | **HIGH** | The web process **as documented** writes every sign-in token to its log: `uvicorn 'giving.web.app:main' --factory ...` leaves uvicorn's access log on, which logs the client address and full path and query: `GET /c/<slug>/sign-in/giver/<token>` (whoever reads the log within the link's 15 minutes can sign in as that giver and see their giving, or pass an officer's first step), `/give/return/<gift>?session_id=cs_...`. The program's own middleware avoids exactly this; the process undoes it (S10; S15 "no standing access"). | Run the app with `uvicorn.Config` as `docs/self-host/run.md` says (the test reads the command from the doc), request a sign-in link address, read the `uvicorn.access` log. | `defect_access_log.py` | `ops`/`web`: `--no-access-log` in `run.md`, `setup.md`, `install.md` and any service file, or a log config in `main`. |
| I2-D5 | LOW | Every answer under `/static/`, error pages included (404 `/static/other.css`, 405 `PUT /static/site.css`), carries `Cache-Control: public, max-age=3600`; the middleware promises `no-store` except for the stylesheet. | `GET /static/other.css`. | `defect_web_edges.py::test_i2_d5_*` | `web` (`middleware._headers`). |
| I2-D6 | LOW | The step-up `next` keeps `..` segments: `/c/A/church/../../B/church/settings` passes `_safe_next` and the officer is sent to church B's page after the code (same site, so not an open redirect off the site; the page is "not found" without a B session). | Sign in as officer, post step-up with that `next`. | `defect_web_edges.py::test_i2_d6_*` | `web` (`routes/signin._safe_next`). |
| I2-D7 | LOW | Adding a fund named with a NUL character gives the 500 page (Postgres refuses NUL in text). | Officer, fresh code, `POST /c/<slug>/church/funds` with `name=Fund\x00Name`. | `defect_odd_input.py` | `ledger` (`create_fund`) or `web` (`checked_form` refusing NUL in any field). |
| I2-D8 | LOW | Signing off month `9999-12` gives the 500 page (the next month is year 10000: `ValueError`). | Officer, fresh code, `POST /c/<slug>/church/sign-off` with `month=9999-12`. | `defect_odd_input.py` | `reconcile` (`_require_month`) or `web`. |

Seen and **not** counted as defects (already decided or documented):

* A deposit holding one gift shows its amount (gift less fee): the bank statement shows it
  anyway (join note item 5, point 1). The oracle's targets are the gifts' own amounts, which
  this figure does not give exactly.
* After `rotate-key`, `authorizations.text_sealed` (and the other append-only sealed columns)
  stay under the old key, which is kept to open them (`vault-givers.md` 3.2). The month test
  checks that only those columns are left.
* `/hooks/<unknown church>/...` answers 404 and a known church with a bad signature 400, with
  the same body: the status tells whether a church id exists (documented in `routes/hooks`).
* 405 for a known path and 404 for an unknown one give the same body but different status
  codes (and Starlette's `Allow` header): the routes are public in the source anyway.
* While an unsigned flood fills a church's webhook limit, the processor's signed posts are
  answered 429 (join note item 8; catch-up covers them).

## 5. What I could not test, and why

* **Changing a repeating gift's date**: Manage My Giving offers amount, card or bank account
  and covered fee only; there is no date change to test (the brief listed it).
* **The second-officer step, settling an unknown gift, resending a statement, the alerts
  list, the church data export, the QR code**: being built in parallel by another builder.
  `ROUTES` in `test_cross_church_routes.py` and the POST classification in
  `separation/blindness.py` will **fail** when those routes merge, by design: whoever merges
  must describe each new route there (how to fill its address, its form, and whether it is a
  read or a change). That is the protection working.
* **Real Stripe**: recordings and the nightly run need a Stripe test account (not allowed).
  The zero-dollar replay proves what `StripeProvider` would send, not what Stripe does with it.
* **Restore from backup, upgrade from a previous release**: nothing to restore or upgrade
  from yet.
* **The reviewer role** in the blindness walk: off by default; the leader, bookkeeper and
  officer are walked.
* **Statement emails and receipts to givers** hold amounts by design (to the giver); the walk
  checks only emails to church users.
* **The oracle** tries sums and differences of up to three distinct figures. Larger
  combinations, ratios, and inference from timing or from outside knowledge are not tried.
* Webhook rate limits under a real flood from many addresses were not simulated beyond the
  existing web tests.

## 6. Checks

`bash scripts/check.sh` on a fresh throwaway cluster (no `GIVING_TEST_DATABASE_URL`): the
result is in the report that goes with this note (it is run on the hand-back commit). The
`defect_*.py` files are not collected. Added test time: about 100 s (mostly the `long`
simulations); the whole suite ran in about 8 minutes on this machine.

**A flaky existing test, seen once.** On the first fresh-cluster run,
`tests/integration/checkout/test_checkout_flows.py::test_the_return_page_holds_no_connection_while_the_processor_is_asked`
failed (`[1, 1] == [2, 2]`). It counts the session pool's connections in use
(`pool_size - pool_available`) once before and during the return page; psycopg's pool takes a
returned connection back in a worker thread, so for a moment after the test before it a
connection still counts as in use, and the "idle" figure is too high. It failed reliably
after some e2e tests (for example `test_giver_journeys.py -k never_comes`) and never alone.
I did not change it (not mine). `tests/e2e/conftest.py` now waits, after each e2e test, until
the pool has every connection back (at most two seconds), after which the two together pass
every time. The test itself should measure the idle count only once the pool has settled
(owner: `checkout`'s tests); a test that sometimes fails is a top-priority bug (section 4).
On a cluster reused across runs, `db/bootstrap.py:38` shows as missed (the known
environment-only line, i1-web note section 9).
