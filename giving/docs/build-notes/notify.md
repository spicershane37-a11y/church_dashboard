# P11 Messages and statements (`notify/`): hand-back

Builder: one Claude Opus 5.5 session, 2026-12-05, Phase 1. Branch
`worktree-agent-a4d0f029d4720b5ec`, built on the foundations at `77ed73f`. Not pushed; no
pull request.

**Note on the starting point.** The worktree was created from `main` (`c629936`), which has
no `giving/` folder. The branch had no commits of its own, so it was moved to `77ed73f`
(the Phase 0 brief commit on `claude/inspiring-gates-79ar6p`) before any work. The
coordinator then confirmed that base. Nothing outside this worktree was read for writing,
changed or committed.

## 1. What was built

| File | What it is |
|---|---|
| `src/giving/notify/templates.py` | Every word of every email in one place: one template per `TemplateKind`, version `draft-1`, subject `[DRAFT] ...`, body opening with the DRAFT line; failure and alert wording for every code; the statement text with the required sentence. Pure functions. |
| `src/giving/notify/outbox.py` | `Outbox`: the `EnqueueEmail` every package calls. Checks parameters (ids and codes of the right shape), recipient kind per template, that a giver is only sent their own record; de-duplicates; opens the address with a `SEND_MESSAGE` decision; seals address and parameters; one row per officer for `officers`. |
| `src/giving/notify/delivery.py` | `Delivery`: sends due emails one per transaction under `FOR UPDATE SKIP LOCKED`, rendered from the current rows; retries then gives up; wipes sign-in tokens; never sends a link past its lifetime; marks a statement sent. `ConsoleSender`, the only sender (D21). |
| `src/giving/notify/statements.py` | `Statements`: prepare one giver's year, the whole year (`issue_year`, refused before the year ends in the church's zone), corrections after a refund or return (`correct_for_giver`), `mark_printed`, `open_statement` (behind a decision). |
| `src/giving/notify/summary.py` | `queue_monthly_summary`: the officers' monthly copy of the audit chain head (review L7). |
| `src/giving/notify/deps.py` | `NotifyDeps` (the other packages' APIs, given at start-up), `LinkBuilder` and `BaseUrlLinks`, the system principal and the one `SEND_MESSAGE` check. |
| `src/giving/notify/repository.py` | Every SQL statement notify runs. Writes only `outbox_emails` and `statements`. |
| `tests/unit/notify/test_notify_templates.py` | Wording rules on every template and on the source (DRAFT, no em or en dash, line length), each draft's content, properties for amounts, cleaning and statement totals. |
| `tests/unit/notify/test_notify_params.py` | Parameter shapes for every kind, refused free text, links. |
| `tests/integration/notify/fakes.py`, `conftest.py` | Small fakes of `GiversApi`, `LedgerApi`, `TenancyApi`, `decide`, `seal`/`open_sealed` (real AES-GCM, church and purpose bound), a recording sender; helpers that write rows through the shared factories. |
| `tests/integration/notify/test_notify_outbox.py` | Queueing: sealed, de-duplicated (also under a race), right recipient only, decision required, erased givers, separation. |
| `tests/integration/notify/test_notify_delivery.py` | Sending every kind, profile gate, retries, tokens, two workers, separation, console sender. |
| `tests/integration/notify/test_notify_statements.py` | The PLAN 6.7 set, totals against the ledger, X sees only X, corrected versions, replaced versions, print, download, monthly summary. |

## 2. What was not built, and why

- **No real mail sender.** Decision D21: the console sender only. A real sender must use
  the outbox row id as the message id (see 7).
- **Resending a statement** (the steward's `RESEND_STATEMENT`): the de-duplication key of a
  statement email is its statement id (`DEDUPE_PARTS`), so the same version cannot be
  queued twice. Needs a contract decision (3, item 6).
- **A printable large-type page** of a statement: `open_statement` returns the exact sealed
  text; laying it out for print is I1's page.
- **The jobs themselves** (run `deliver_due` per church every few minutes, the monthly
  summary, January's `issue_year`, `correct_for_giver` after an adjustment): I1's command
  line and scheduler call them (7).
- **Monthly summary counts** (how many look-ups this month): the contract's parameters are
  only `month`, `head_seq`, `head_hash`.

## 3. Contract problems

1. **`EnqueueEmail` has nowhere to put its dependencies.** It is a free function's
   signature, but queueing needs `GiversApi`, `decide`, the policy, `seal` and the ledger.
   Notify provides `Outbox(deps)`, an object whose `__call__` is exactly `EnqueueEmail`.
   There is no module-level `notify.enqueue_email`; the integrator hands the instance to
   every package that queues email.
2. **No contract opens a church user's address.** `USER` and `OFFICERS` recipients need
   it; `AuthApi` has no such function. Notify reads `users` and `user_roles` and opens
   `users.identity_sealed` (purpose `user.identity`) itself, only after `decide` allows
   `SEND_MESSAGE` on `Resource(USER, ref=user id)`. It assumes the sealed JSON is
   `{"name": ..., "email": ...}`, as for givers; `contracts.vault` says so only for givers.
   Suggest P09 confirms the shape, or a `read_user_identity` is added to a contract.
3. **P11's "may call" list is too short.** Notify also needs `TenancyApi.get_policy`
   (`decide` takes a policy), `TenancyApi.get_settings` (the church's zone, to refuse a
   year that has not ended), `GiversApi.get_giver` and `get_payment_method`, and reads of
   tables other packages write: `tenants` (its own row), `users`, `user_roles`,
   `schedules`, `login_tokens`, `givers` (the list for the year-end run) and `audit_log`
   (the head). All are reads; none is written.
4. **Fan-out has one return value.** For `OFFICERS`, `Outbox` returns the first new row's
   id, or `None` if every officer already has it **or the church has no active officer**
   (then nothing is queued, silently). An alert with nobody to receive it may need a
   fallback (the church's contact mailbox?) decided by Fable.
5. **`StatementLine` does not say which adjustments count.** Notify assumes the line is the
   gift's total after **every** adjustment, whatever its date, so a refund in the next year
   corrects the earlier year's statement (PLAN 6.7). The test fake implements exactly that.
6. **Statement resend** (2 above): `DEDUPE_PARTS[YEAR_END_STATEMENT] = ("statement_id",)`.
7. **No contract names the web addresses** an email links to. Notify defines `LinkBuilder`;
   I1 supplies it (`BaseUrlLinks` lays them out as `<base>/c/<slug>/...`; I1 may change).
8. **`EmailSender` "must not log the body"** versus D21's console sender: the console sender
   writes the full body (it has to, for a developer to click a sign-in link) with the
   address masked, to a stream given at start-up that must not be the program's log.

## 4. Assumptions other packages must share

- **P02.** `get_giver(...).status` is `erased` for an erased giver (notify then sends and
  states nothing). `read_identity` refuses a decision that redacts name or email.
- **P03.** `statement_lines` as in 3.5: succeeded gifts with `effective_date` in the year,
  `amount_cents` = `total_cents` (gift plus covered fee) plus all adjustments, lines at or
  below zero left out, `fund_id` one of `list_funds(include_archived=True)`. Notify refuses
  (`InvalidInput`) a line from another year, at or below zero, or of an unknown fund.
  `authorization_text` returns the exact text accepted.
- **P05 and P06.** Queue `schedule_confirmation` / `schedule_changed` **after** the
  schedule's `authorization_id` is set: the outbox refuses an authorization that is not the
  schedule's own. Queue `gift_receipt` only for a succeeded gift (otherwise it is given up
  as `gift_not_succeeded`). The failure notice reads `gifts.next_attempt_on` when it is
  sent, so set it in the same transaction as queueing.
- **P09.** Sign-in tokens are URL-safe base64 of 20 to 200 characters; queue the link in
  the same transaction as the `login_tokens` row; a queued link older than
  `LOGIN_LINK_LIFETIME` is cancelled, never sent; the token is wiped from the outbox once
  the email is sent, given up or cancelled.
- **P10.** `decide(SYSTEM principal labelled "notify", SEND_MESSAGE, Resource(GIVER_RECORD,
  owner_giver_id=...) or Resource(USER, ref=...), policy)` allows with no redaction. Notify
  refuses anything else.
- **Everyone.** Parameters are exactly `TEMPLATE_PARAMS`, ids as canonical UUID text,
  `subject_id` as `[A-Za-z0-9_.:-]{1,64}`, `day` a real `YYYY-MM-DD`.

## 5. The proofs

Each protection was removed in a scratch copy of `giving/` (one textual change) and the
named tests run there; each failed. Script: `remove.py` in the session scratchpad (copy,
replace, run). All 26 rows: **test failed with the protection removed**.

| Protection removed | Test that failed |
|---|---|
| repeat check before opening the address | `test_the_same_email_is_never_queued_twice` |
| `on conflict do nothing` on insert | `test_two_transactions_queueing_the_same_email_make_one_row` |
| owner check (a giver gets only their own record) | `test_a_giver_is_never_sent_another_givers_record` |
| confirmation's authorization must be the schedule's | `test_a_confirmation_copies_only_the_schedules_own_authorization` |
| recipient kind per template | `test_each_kind_goes_only_to_its_kind_of_recipient` |
| decision's redactions ignored | `test_an_address_is_opened_only_with_a_plain_allow` |
| decision not checked at all | same |
| erased giver still emailed | `test_an_erased_giver_is_sent_nothing` |
| "one church's transaction" check loosened | `test_notify_works_only_inside_one_churchs_transaction` |
| unknown code / impossible date not turned into `InvalidInput` (a real bug the test found first) | `test_parameters_that_are_not_ids_and_codes_are_refused` |
| receipt rendered before the profile is complete | `test_no_receipt_is_rendered_before_the_church_profile_is_complete`, unit twin |
| token kept after sending | `test_a_sign_in_links_token_is_wiped_once_sent` |
| expired link still sent | `test_a_sign_in_link_past_its_lifetime_is_never_sent_and_its_token_is_wiped` |
| `skip locked` removed (second worker waits) | `test_two_workers_never_send_the_same_email` (tightened after this experiment first passed) |
| row lock removed entirely | same |
| replaced statement version still sent | `test_a_version_replaced_before_it_went_out_is_never_sent` |
| printed statement also emailed | `test_a_statement_is_printed_once_and_only_its_latest_version` |
| unchanged statement made again | `test_the_plan_statement_set` |
| statements before the year ends | same |
| statement opened with a redacting decision | `test_a_kept_statement_opens_only_with_a_decision_that_shows_name_and_amounts` |
| older version marked printed | `test_a_version_replaced_before_it_went_out_is_never_sent` (added after this experiment first passed) |
| ledger lines not checked | `test_the_ledger_lines_are_checked` |
| data can add a line (`clean` does nothing) | `test_a_fund_name_cannot_forge_a_line_or_a_header`, `test_data_can_never_add_a_line` |
| required sentence left out | `test_the_plan_statement_set`, `test_a_statement_lists_every_gift_the_total_and_the_required_sentence` |
| DRAFT line left out | `test_every_email_is_marked_draft_and_plain` |
| sender failures retried for ever | `test_a_sender_that_fails_is_tried_again_then_given_up` |

PLAN 6.7 statement set (`test_the_plan_statement_set` and neighbours): 11:50 p.m. on
December 31 in New York counts in 2026; a bank gift begun December 30 and taken January 5
counts in 2026; a refund in March 2027 gives a corrected 2026 statement; a returned bank
gift is left off; 104 weekly gifts over 2025 and 2026 (52 + 52); a changed email gets the
statement at the new address; every statement total equals that giver's ledger sum (straight
SQL) and the sum of its listed lines; all statements of a year equal the year's giving; X's
statement holds only X's name and gifts; running the year again and sending again changes
nothing.

## 6. Check results

`bash scripts/check.sh` (fresh throwaway PostgreSQL 16, Python 3.13.18):

```
== ruff check                     All checks passed!
== ruff format --check            153 files already formatted
== mypy --strict src              Success: no issues found in 54 source files
== bandit -q -r src               (no output)
== pip-audit                      No known vulnerabilities found
== pytest --cov --cov-branch      927 passed
                                  TOTAL 2846 statements, 0 missed, 512 branches, 0 partial: 100%
== core/ and db/ alone            TOTAL 351 statements, 0 missed, 84 branches, 0 partial: 100%
All checks passed.
```

Notify alone (`pytest tests/unit/notify tests/integration/notify --cov=src/giving/notify
--cov-branch`): 118 passed; 799 statements, 194 branches, 100% line and branch. No
`pragma: no cover`, no new dependency, no change outside the package's own files.

## 7. For the integrator

```python
deps = NotifyDeps(
    givers=givers_api, ledger=ledger_api, tenancy=tenancy_api,
    decide=authz.decide, seal=vault.seal, open_sealed=vault.open_sealed,
    links=BaseUrlLinks(base_url, slugs),          # or I1's own LinkBuilder
)
enqueue_email = Outbox(deps)                     # hand this to P05, P06, P07, P08, P09
delivery = Delivery(deps, ConsoleSender(stream), clock=clock, vault=key_vault)
statements = Statements(deps, enqueue_email)
```

- Jobs, each in the church's own `tenant_tx` (`deliver_due` opens its own, one per email):
  `delivery.deliver_due(pool, tenant_id)` every few minutes for each church (pending ones
  too: officers' sign-in links); `queue_monthly_summary(enqueue_email, conn, "YYYY-MM", ...)`
  once a month; `statements.issue_year(conn, year, ...)` in January (refused before the year
  has ended in the church's zone; safe to run again); `statements.correct_for_giver(conn,
  giver_id, ...)` whenever an adjustment is recorded for that giver.
- At start-up: the `ConsoleSender` stream is a developer's terminal, **never the program's
  log** (bodies carry names, amounts and sign-in links). There is no other sender.
- If a real sender is ever added: pass `OutgoingEmail.outbox_id` as the message id. A send
  that succeeds and then fails to commit leaves the row queued and it is sent again.
- `Outbox` must be called with the church's `tenant_tx`; in any other transaction it
  refuses (`NotFound`).
