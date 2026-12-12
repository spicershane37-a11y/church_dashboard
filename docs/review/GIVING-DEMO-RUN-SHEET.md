# Giving demonstration run sheet

Prepared December 12, 2026. This is a rehearsal plan, not permission to accept payments.

## Opening statement

“Your existing recurring gifts stay exactly where they are. Nobody needs to sign up again. This is a separate prototype we can evaluate for future new gifts. Everything shown today uses pretend money.”

## Ten-minute walkthrough

1. **Context (1 minute).** Show the proposed two routes: new gifts, and managing an existing recurring gift on the current provider. Explain that the church must confirm its current provider and management link before any routing change.
2. **One-time gift (2 minutes).** Use a fictional giver, choose $25 and General Fund, review the amount, then choose “Pay with a pretend card.” Show the confirmation. No card details or bank credentials are needed.
3. **Recurring gift (2 minutes).** Show the amount, frequency, first date and authorization wording. Explain that this creates a new schedule; it does not import or replace a schedule on the old platform.
4. **Manage giving (2 minutes).** Demonstrate the sign-in link workflow, then review, change, pause and stop a fictional schedule. State that emails are currently local previews and require the operator’s help.
5. **Church view (2 minutes).** Show the fictional fund, totals and transaction records. Explain pending versus settled gifts. Use a prepared payout example if available: the pretend processor’s payouts follow the clock and are not immediate.
6. **Decision (1 minute).** Ask whether they want to explore the tool further. Do not combine website design approval with approval to launch giving.

## Before presenting

- Complete the actual officer setup and authenticate both required officers through the application’s normal process.
- Configure the fictional profile and fund, connect the fake processor, activate the practice church and turn giving on.
- Rehearse the donor and church-admin screens visually; a passing integration test is not a completed live rehearsal.
- Keep sign-in links, authenticator setup secrets and private mail files off shared screens. Show only a redacted receipt example.
- Prepare a backup walkthrough after successful rehearsal. Label screenshots as practice mode.
- Keep the live public website’s existing-giving links separate from this demonstration.

## Current rehearsal state

An isolated PostgreSQL practice database and separate test database are running in the Cloud environment. All 16 migrations applied. A fictional church and first officer exist; the practice app serves its sign-in page and passes `/ready`. Application dependencies were installed from the hash-locked files. The practice setup and safeguards suite passed 44 tests; recurring and management verification passed another 26, for 70 targeted passing tests.

Visual rehearsal is pending authenticated access to the private Cloud preview. The practice church has not yet been opened for giving. No real processor credentials, donor records, or existing schedules are involved.

## Production questions kept separate

Real email delivery, actual Stripe test-mode verification, outside payment/security review, account custody, support coverage, backup/restore rehearsal, two-system reconciliation and annual-statement handling remain prerequisites for a real-money proposal. See `../giving-review-audit.md` and `../giving-coexistence-plan.md`.
