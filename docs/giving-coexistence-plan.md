# Giving alongside the current platform

Prepared December 12, 2026 for Shane's church-review planning. This is a proposed operating plan, not a payment launch approval. No provider account was accessed or changed during this review.

## The recommendation to present

**Keep every existing recurring gift exactly where it is. Introduce the proposed giving tool separately, first with pretend money and then, only after readiness checks and church approval, for a small group of new givers.** The website redesign can proceed without changing how donations are processed.

Suggested pastor-facing wording:

> Your existing automatic gifts can continue on the current service. Nobody has to sign up again, and we will not cancel or move existing recurring gifts. We would first demonstrate the new giving tool with pretend money. If the church wants to pursue it and it passes technical and operational review, new givers could use it while existing givers keep their current arrangements. The church would retain ownership of its accounts and receive reports from both systems.

This deliberately changes the older plan's destination. `docs/giving/PLAN.md` section 6.8 anticipated eventually moving donors and closing Tithely. The current request makes coexistence the baseline; there is **no automatic migration, shutdown date, or target to move existing recurring donors**. Any later voluntary migration would be a separate approved project.

## What is established, and what is still uncertain

| Evidence in the repository | What can be said now |
|---|---|
| The website uses `https://lakelandfamilychurch.breezechms.com/give/online`; its content capture identifies Breeze ChMS. `docs/WEBSITE-BACKEND.md` says Breeze is currently used. | A Breeze-branded giving link exists in the project. The church must confirm it is still correct and identify the actual product/account administering recurring gifts. |
| Older giving plans and processor comparisons call the incumbent Tithely. | Do not assume Breeze membership software, Tithely giving, their subscriptions, and the payment processor are interchangeable. Confirm which contracts keep current recurring gifts running before considering any cancellation. |
| `giving/README.md` and `docs/giving/FINAL-REPORT.md` explicitly say the build is not ready for real money, was tested with a fake processor, has not been verified against Stripe test mode, and refuses live keys. | Demonstrate a prototype, not a production payment service. Existing test-count claims are historical build reports, not independently rerun evidence in this planning review. |
| The same sources say email is written to a local file only. | Sign-in links, receipts, notices, and alerts cannot yet be described as delivered to real donor inboxes. |
| The code search found no Breeze/Tithely-specific integration in `giving/src/giving`. The off-switch runbook says to point givers to another way to give. | Do not promise automatic legacy synchronization, combined statements, migrated schedules, or an automatic redirect when giving is stopped. These require implementation and testing if desired. |
| `giving/docs/runbooks/year-end.md` and `giver-stop-or-change.md` identify missing printed statements and a missing steward cancellation screen. | Assisted cancellation and donors without email require a supported process before a public recurring-giving launch. |

The specific contents of the old processor research were not checked against current provider websites in this review. Do not present its rates, eligibility conclusions, legal statements, or cost savings as verified current facts.

## Website routing

Keep one top-level **Give** navigation item. It opens a simple choice page; it must not silently replace the old giving link everywhere.

| Person's situation | Proposed choice and destination |
|---|---|
| Already gives automatically through the current service | **Manage existing recurring giving** — the church-confirmed current-provider management destination. Prominent reassurance: “Your existing automatic gift continues. No action is needed.” |
| Wants to make a new gift after the new service is approved | **Give through our new giving page** — the new service, labeled with its name so the receipt and account are recognizable. |
| Has a recurring gift in the new service | **Manage giving on the new platform** — the new tool's own self-service page. |
| Is unsure which service they use, or needs help | **Help with giving** — the church's designated steward/contact. Avoid collecting donation details in a general public contact form. |
| Uses cash, check, or another existing method | Preserve approved instructions and access. A new web service is not a requirement to give. |

Before launch, keep the real gift route on the existing service. Any prototype giving link must say **Try the demo — no real money** and open an isolated practice environment. Never style the demo as a functioning donation checkout.

For the pilot, publish the new destination only to the selected participants. Widen the new-gift CTA after pilot approval. Keep existing links, bookmarks, QR codes, text-to-give numbers, and email links working; changing the website alone does not control all donor entry points.

“New gift” does not necessarily mean “new donor.” An existing donor may want to make an extra one-time gift. An existing one-time donor may also want to create a recurring gift. Route by what the donor intends and which service owns their existing schedule, not by guessed identity, email address, or membership status.

## Preventing duplicate recurring gifts

The two systems will not automatically know each other's schedules. Duplicate protection inside the new scheduler does not prevent someone creating a second schedule on a separate platform.

Proposed new recurring setup wording:

> Already giving automatically through our existing service? That gift will continue. Creating a schedule here will create an additional recurring gift. To manage your existing gift, use “Manage existing recurring giving,” or ask our giving team for help.

Require explicit confirmation that the new schedule is intended to be additional or that no existing schedule covers it. Show the amount, frequency, first charge date, and that this action does not cancel any other arrangement before authorization. A checkbox is communication, not proof that the legacy account has no schedule.

Do not import saved credentials or recreate schedules, cancel old gifts, or claim payment-method portability. If a donor later asks to move, use a separate, church-approved assisted process: identify the actual legacy schedule, confirm its next/in-flight charge, have the donor authorize cancellation there, verify its effective date, then authorize a deliberate new start date. A same-day change alone is insufficient protection against an already initiated charge. A disputed or possibly duplicate charge must be investigated before asking the donor to pay again.

## Ownership and day-to-day operation

The proposed arrangement in `docs/giving/PLAN.md` sections 1.2–1.4 is a useful starting point, subject to church agreement:

- Church officers own the processor, bank, domain, hosting, email, and data accounts; appoint a primary and backup owner with independent access.
- Church officers enter their own identity and bank information and create live credentials if/when launch is approved. Shane's planned processor access is test-only.
- Name a giving steward and backup for donor help, and a treasurer/bookkeeper for reconciliation. Document who can issue refunds through the processor and who approves them.
- Document who operates the app, responds to incidents, applies updates, restores backups, and pays hosting and email costs. Funding the service does not need to mean personally owning church accounts.
- Explain operator access accurately. “Blind by default” is a software access design, not a guarantee that a server administrator cannot access data. The final build report explicitly describes privileged-operator limitations.
- Do not promise perpetual free support or zero ongoing cost without a written support and succession plan. Decide what happens if Shane is unavailable.

Donors manage each schedule in the platform where they created it. Do not offer a single combined “Manage my giving” page unless it truly supports both. When donors cannot access the new tool, a trained person must have a tested way to honor pause/cancellation requests without turning off every donor's schedule. The current runbook says that individual assisted screen is missing; resolve this before public recurring use.

## Reporting across two systems

Choose the authoritative church contribution record before pilot launch. Breeze may remain that record if its verified capabilities and the church's workflow support it, but the repository does not establish a working bridge. A controlled export/import or manual reconciliation process may be adequate initially; automation should follow a proven mapping.

Proposed minimum accounting controls:

1. Keep source ledgers distinct. Identify each imported gift by **source platform + source transaction ID**, with fund, amount, effective date, status, fee, refund/return, and payout reference where available. Map donors through a reviewed crosswalk; do not merge solely by email or household name.
2. Reconcile each platform independently to its processor payouts and then to the church's bank. A gross donation, processor net payout, and an inter-account transfer are not three donations. Track outstanding bank payments, reserves, fees, returns, disputes, and delayed adjustments.
3. Combine approved totals by fund only after source reconciliation, with a consistent fund mapping and reporting calendar/time zone. Clearly distinguish gross giving, fees, net receipts, and cash received. Privacy-suppressed aggregates cannot substitute for a complete authorized financial reconciliation.
4. Retain source transaction IDs and corrections so a re-import cannot count a gift twice. Re-import a sample export during testing and prove the count and totals do not change.
5. Have the treasurer sign off both systems monthly, including known timing differences and open exceptions. Review first deposits closely during the pilot.
6. Decide who issues annual contribution statements. If both services issue their own, each must clearly describe its scope, and donors who used both must know to expect two. If the church issues one combined statement, test duplicate suppression, refunds, anonymous/unclaimed gifts, household attribution, year boundaries, and corrections before enabling it. Do not count both the source gift and its imported copy.

This combined-reporting workflow is a proposed requirement. Existing deposit checks in the new tool do not establish that it can reconcile the old provider or produce a consolidated statement.

## Fees and payout questions

Savings should be calculated from the church's actual volume, number of transactions, gift size, payment-method mix, and recurring share. Request a current provider statement and written new-provider pricing through an authorized officer, keeping donor-level details out of the presentation.

Compare the full annual cost: processing, monthly platform charges that must remain to preserve recurring gifts, hosting, database, email, monitoring, support, independent review, failed payments, disputes, refunds, and any nonprofit qualification conditions. During coexistence, costs can overlap. Do not claim that cancelling Breeze is safe merely because a different Tithely plan is advertised as free.

Confirm payout timing, first-payout delays, reserves/holds, bank settlement and return timing, nonprofit eligibility and approval, card/ACH availability, bank limits, and fees for failed or disputed payments in writing. The church should be able to afford an initial payout delay. No estimated discount is a launch assumption.

## Phases and acceptance conditions

| Phase | What is presented or done | Evidence required to advance |
|---|---|---|
| 1. Design review now | Website prototype and a separate pretend-money giving walkthrough; gather replacement content and leadership priorities. | Church understands that the giving prototype is not connected to real payments. Record whether they want to pursue it and who will own decisions. |
| 2. Verify and prepare | Confirm the incumbent accounts and management links; review actual costs; resolve accounting and support workflows; verify processor integration in test mode. | Resolve the 28 behaviors listed in `giving/docs/dev/verify-with-stripe.md`; implement and verify real email; independent security/payment review and Gate A; tested backups, alerts, access controls, and donor support. Do not bypass live-key refusal. |
| 3. Officer pilot | Only after approval, church officers test small, explicitly authorized live gifts. Keep old recurring gifts unchanged. | Exercise card and bank flows, pending/failed/unknown outcomes, receipts, a full matched payout, recurring through two cycles, pause/change/cancel, authorized refund, and operational rollback. Set amounts and incident thresholds in advance; do not deliberately create a real dispute just to test. |
| 4. Small voluntary pilot | Proposed 5–10 participants with no duplicate legacy schedule; existing donors participate only if a clearly intentional extra gift is appropriate. | Proposed two complete months and two signed reconciliations, no unexplained differences or duplicate/unapproved charges, usable donor self-service and support, documented feedback, and a statement dry run. Longer schedules need enough cycles, not merely elapsed weeks. |
| 5. New-giver availability | New gifts can use the new tool; existing recurring donors keep their current setup indefinitely. | Church signs off the pilot, staffing, reporting, expenses, and public wording. Continue regular checks on both systems. |

The numbers and durations above are proposals, adapted from the older plan, not promises of a launch date. Independent review and actual processor results may change them.

## Rollback without disturbing existing donors

A rollback affects the new tool only. Keep the incumbent service and its schedules untouched.

- Stop new enrollment and change the new-gift CTA back to the approved existing giving route or a clear help message. This website change must be implemented and tested; the repository does not demonstrate automatic fallback.
- If charging safety is in question, an authorized officer stops the new scheduler/giving using the appropriate switches. Hiding a link alone does not stop recurring payments.
- Record the last known successful charges and all pending/unknown outcomes. Reconcile with the processor before proposing manual replacement gifts or re-enabling anything. A switch cannot reverse a charge already initiated.
- The current off-switch documentation says missed recurring gifts are skipped permanently, not caught up. Leadership must understand and approve that behavior and donor communications; do not promise queued gifts will resume automatically.
- Keep reconciliation, incident notices, donor support, refunds where authorized, and record retention operating as needed. Do not casually disable all mail: that can block sign-in and delay notices, depending on the switch scope.
- Give donors a clear explanation of any interrupted new-platform schedule. Do not automatically establish replacement schedules on the old platform. Resuming after investigation requires an explicit decision about future dates and unresolved attempts.

## Questions for the pastor and treasurer

1. What exact service currently runs automatic gifts, and what links do donors use to manage them? Which paid accounts are necessary to keep those schedules operating?
2. Is the agreed objective new-giver adoption with indefinite coexistence? Are voluntary migrations out of scope for now?
3. Who owns giving decisions, donor support, bookkeeping, account administration, and backup responsibility?
4. Which features matter enough to justify operating custom software: simpler giving, privacy, recurring controls, cost, reporting, or something else?
5. What is the current annual volume, transaction count, card/bank mix, and full cost? Can the treasurer provide aggregate figures?
6. Which system should hold the church's contribution record? One annual statement or clearly labeled separate statements? Who signs off monthly totals?
7. What privacy practice do the pastor, treasurer, board, and denomination expect? Who needs individual records for support, audit, or church policy?
8. Who will obtain the independent technical review and approve payment wording/accounting practices? What budget and timeline are realistic?
9. Can two officers and 5–10 willing participants support a limited pilot after readiness is proven?
10. What level of ongoing support, response time, and handover does the church require before relying on this service?

## Source documents reviewed

- `website-mockup/content/_summary.md` and the website's giving links: public-site snapshot and current project routes, not current account verification.
- `docs/WEBSITE-BACKEND.md`: Breeze relationship and unresolved subscription questions.
- `docs/GIVING-PLAN.md`: historical intent to keep current tools while considering a new system.
- `docs/giving/PLAN.md`, especially 1.2–1.4 and 6.8–6.9: ownership and older rollout proposals; superseded here where migration conflicts with the latest user request.
- `docs/giving/PROCESSORS.md`: dated research and explicitly unconfirmed rates, not current quotes.
- `giving/README.md`, `docs/giving/FINAL-REPORT.md`, `giving/docs/dev/verify-with-stripe.md`: prototype status and verification gaps.
- `giving/docs/self-host/trial.md`, `giving/docs/self-host/off-switches.md`: practice isolation and switch semantics.
- `giving/docs/runbooks/monthly-check.md`, `year-end.md`, `giver-stop-or-change.md`, `turn-giving-off.md`, `leave-the-platform.md`: operational workflows and disclosed missing capabilities.

No live donor records, provider credentials, payment accounts, or production systems were used to prepare this plan.
