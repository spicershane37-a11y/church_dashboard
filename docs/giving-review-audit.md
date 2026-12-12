# Giving tool: review readiness audit

Reviewed December 12, 2026, against local branch `codex/church-demo`, based on `claude/inspiring-gates-79ar6p` (`312de1b`). Website polish changes are separate; no giving code or provider settings were changed in this audit.

## Decision for the pastor meeting

Present this as a **working prototype for evaluation with pretend money**, with a proposed future pilot. Do not present it as an operational replacement or a proven payment system. The existing recurring gifts should remain untouched on the current provider. The proposed new-giver route must remain on the current provider until the new tool passes its readiness gates.

The public website demo currently links to the church's real Breeze pages, with a warning. It does not host or activate this giving application.

## What the repository actually contains

| Area | Evidence in code | What can responsibly be claimed |
|---|---|---|
| Web application | `giving/src/giving/web/app.py`, `web/routes/giving.py`, `web/routes/manage.py`, `web/routes/church.py` | FastAPI server and HTML screens exist for giving, managing gifts, and church administration. It is a separate application, not the static website. |
| One-time gifts | `giving/src/giving/checkout/service.py`, `providers/stripe_provider.py`, `ledger/`, `webhooks/` | Checkout creation, return processing, signed webhook processing, ledger states and adjustments are implemented. End-to-end real-provider behavior remains unverified. |
| Recurring gifts | `giving/src/giving/scheduler/service.py`, `charging.py`, `runner.py`, `resolver.py` | The application owns the recurring schedule and charge jobs, including authorization records, due dates, retry rules and unknown-outcome resolution. This is ongoing payment infrastructure to operate, not merely an embedded giving button. |
| Processor support | `giving/src/giving/contracts/states.py` (`ProcessorName`); `providers/factory.py` | Only Stripe and the built-in fake processor are implemented. An abstraction for future providers is not support for another provider. |
| Live-payment guard | `giving/src/giving/providers/keys.py`, especially `refuse_live` and `check_api_key` | Live keys and live-mode accounts are explicitly rejected. The code accepts restricted test keys; no configuration setting enables real money. |
| Email and receipts | `giving/src/giving/notify/delivery.py`, `ConsoleSender`; `ops/compose.py` | Receipt, sign-in, alert and statement workflows exist, but the only sender writes to a stream/file. No working delivery to donors' inboxes is provided. |
| Accounting and privacy | `giving/src/giving/reconcile/`, `authz/`, `vault/`, `integrity/`; PostgreSQL migrations | Deposit matching, permissions, encrypted fields, integrity controls and audit mechanisms exist. Their existence is not independent security assurance. |
| Legacy coexistence | No Breeze references found in `giving/src/giving` during this audit | No implemented Breeze sync, old-recurring migration, or combined legacy/new annual statement workflow was established. Coexistence needs an operational reconciliation plan; do not promise automatic synchronization. |

## Evidence and limits of validation

- Read the architecture, implementation entry points, recurring-payment code, live-key enforcement, email sender, practice setup, and representative existing tests.
- Successfully syntax-compiled all **183 runtime Python files** using Python 3.13, without running the app or writing bytecode into the project. This is a syntax check, not a functional or security test.
- This workspace has Python 3.13 available, but no project virtual environment, no `pytest` for that interpreter, and no PostgreSQL binaries found in the standard location. No giving application tests were rerun and no practice server was started in this audit.
- Existing tests cover relevant scenarios: `giving/tests/unit/providers/test_providers_keys.py`, `tests/integration/checkout/test_checkout_flows.py`, `tests/ops/test_trial.py`, and `tests/ops/test_trial_walk_through.py`. These are code artifacts inspected, not fresh passing results.
- `docs/giving/FINAL-REPORT.md` reports a previous full run of **6,501 passed, 36 skipped**. Treat that as a historical builder report; this audit does not reproduce or certify that result.
- The README and final report explicitly state that development and testing used a fake processor only, and that the 28 assumptions listed in `giving/docs/dev/verify-with-stripe.md` have not been validated against real Stripe test mode. This audit did not contact Stripe or independently establish account state.

## Demo preparation needed

The built-in practice mode is the appropriate demonstration path (`giving/docs/self-host/trial.md`). It uses the actual app with fake funds and visibly labels pages and messages “Practice mode. No real money moves.” It requires Python dependencies, a separate PostgreSQL database, encryption keys, HTTPS, an initialized practice church, an officer, an authenticator enrollment, a fund, and the pretend processor setup.

For a pastor presentation:

1. Prepare a dedicated practice installation with fictional donor data only. Keep it separate from the public website and any future live database.
2. Preconfigure the officer, fund and processor before the meeting. Show donor checkout, a recurring gift setup, Manage My Giving, a receipt preview, and the church's aggregate/deposit screens.
3. Explain that the receipt shown is a file preview, not delivered email. Officer sign-in also requires reading the practice mail file today; it is not yet a self-service demo for outside reviewers.
4. Prepare a known sample deposit rather than waiting during the meeting: practice payouts occur on the real clock around a day later; bank gifts settle over days.
5. Rehearse restarting and resetting the practice environment. The fake processor's in-memory state disappears when `serve` restarts, while database records persist; an old practice database can then produce reconciliation differences.
6. Capture a short backup walkthrough after the live rehearsal. Do not claim browser/mobile usability is verified until the running app has been checked.

## Gates before any real-money pilot

These are supported by the repository's own release constraints and observed omissions, not hypothetical requirements invented by this audit:

- Validate the real Stripe test-mode contract, including bank returns, webhook ordering, idempotency, restricted-key behavior, hosted checkout and payout reconciliation (`giving/docs/dev/verify-with-stripe.md`).
- Obtain the outside human payments/security review called **Gate A**, and independent review of the latest signed-manifest hardening. The final build report says that final fix has not had independent adversarial review.
- Implement and test real email delivery, including failures and delivery observability. Receipt and sign-in usability depend on it; integrity notices must not exist only on the server they monitor.
- Confirm the church's processor account ownership, authorized officers, bank control, funds, fee policy, privacy roles, consent wording, and legal/accounting review. Do not promise cost savings without actual existing fees and operating costs.
- Complete operational ownership: a primary and backup maintainer, monitoring, job health, key custody, backups and a tested restore, incident response, release process, and support for donors needing help.
- Resolve the final report's pilot gaps, including steward assistance with recurring gifts and statements, independent concurrency/recovery review, and volunteered runbook rehearsal (`docs/giving/FINAL-REPORT.md`, sections 8–11).
- Produce a current exact-commit test/release report. `giving/docs/release-checklist.md` is explicitly still a stub; release signing does not yet exist.
- Only after approval and Gate A should a separately recorded code change lift the live-key refusal. It must not be bypassed for a sales demonstration.

## Legacy donors and the new-giver proposal

For the presentation, show the desired future giving page as two clear routes: **Start a new gift** and **Manage existing recurring giving**. The latter keeps the current provider's link prominent. Tell existing recurring donors “No action needed—your current gift continues.” Confirm the actual legacy platform and management URL with the church; the repository points to Breeze, but no authenticated account configuration was inspected.

Do not import old schedules, recreate payment methods, cancel legacy gifts, or turn on a second schedule for an existing donor. If a donor later voluntarily changes systems, coordinate the old cancellation and new start date with explicit authorization and checks against double charging. The treasurer needs two-system monthly reconciliation and an agreed annual-statement process until combined reporting is implemented and verified. Changing a website link is not a recurring-payment migration.

## Subsequent rehearsal evidence — December 12, 2026

The earlier environment limitations above have been addressed for practice testing: Python 3.13, hash-locked runtime/dev dependencies and isolated PostgreSQL 17 containers are available. All 16 migrations applied to a dedicated practice database; a fictional church and first officer were created, and the app’s `/ready` and sign-in page respond successfully. The actual giving UI is still awaiting a visual setup/rehearsal.

Fresh verification: `tests/ops/test_trial_walk_through.py`, `tests/ops/test_trial.py`, and `tests/unit/providers/test_providers_keys.py`: **44 passed in 14.50 seconds** against a separate test database. These cover the practice setup-to-checkout path, fake payments and safeguards. This does not verify real Stripe behavior, real email delivery, or production readiness.

Recurring verification: `tests/e2e/test_repeating_and_manage.py` and `tests/e2e/test_recurring_over_time.py`: **26 passed in 126.62 seconds**. These use the real application with the fake provider to check recurring schedules over time, donor management, and statements. Combined with the practice/safeguards checks, **70 targeted tests passed**; this is not a full-suite rerun or real-provider certification.
