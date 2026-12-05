# Decisions after the Phase 1 reviews

Made by the project lead on 2026-12-05/06 after eleven package reviews (`reviews/*.md`) and the consolidated
gap list (`contract-gaps.md`). These are binding for the fix phase. Where this file is silent, follow the
recommendation in `contract-gaps.md`; where that is silent, follow the reviewer's proposed fix.

## Rules that apply everywhere

- **R1. Nothing fails silently.** Any charge, message, deposit line or job step the system cannot finish
  raises an alert to the church's officers and is counted by the daily self-check. A final "failed" outcome
  with no alert is a bug.
- **R2. One stuck item never blocks the ones behind it.** Every sweep, catch-up and delivery loop isolates
  each item's failure, records it, alerts under R1, and continues. An item that stays stuck is set aside
  after a bounded number of tries.
- **R3. A double charge is worse than a missed gift.** Whenever the two trade off, miss the gift and tell
  the giver and the officers.
- **R4. Record the money first.** When a payment is known to have happened, the gift's money is recorded
  before anything that can refuse (saving a method, sending mail, activating a schedule). A later refusal
  never undoes or hides the record.
- **R5. No database transaction stays open across a call to the processor.** Commit our own row, call,
  then record the answer in a new transaction.
- **R6. Tests use the real neighbouring package, not a stand-in, wherever one now exists.** A stand-in that
  accepts anything (any audit action, any decision) is not allowed; shared strict fakes live in
  `tests/fixtures/`.
- **R7. Every protection has a test that fails without it**, proven by removal. Each reviewer's list of
  "tests that still passed with the protection removed" must be closed: add the test, or delete the
  redundant protection and say why.

## Money and dates

1. **A gift's date is when the money was taken, by the processor's clock.** `PaymentFacts` gains
   `succeeded_at`; cards use the charge time, bank gifts follow the policy in `effective_date_for`. Never the
   time we handled the message.
2. **Timed-out charges.** Within 20 hours: replay the identical request with the same key. After that: look
   the payment up by our attempt id with **48 hours** of slack on both sides of our clock. If still not
   found, the gift is marked **failed (outcome never confirmed)**, is **never retried automatically**, the
   giver and officers are told, and the schedule carries on at its next due date. A person may re-run it
   deliberately. There is no automatic "never sent, charge again" path.
3. **The scheduler runs only for today**, by the injected clock in the church's zone. It refuses any other
   date. A missed due gift may be charged at most 3 days late, measured from the real date; the daily
   ceiling is per real day. Missed beyond that: skipped, giver and officers told.
4. **A failed gift waiting for a retry expires** 10 days after its due date.
5. **Checkout:** one processor customer per giver, created under a lock before the hosted page. `start` is
   two transactions (R5). Completion records the money first (R4). A different method kind than expected is
   recorded as an unmatched payment with an alert, not dropped.
6. **The amount the processor took must equal the gift's total.** If not: unmatched payment, alert.
7. **Late bank failures** go through the scheduler's `record_failure` only. The webhooks package keeps no
   retry rules of its own.
8. **Deposit matching:** a resolved unmatched payment explains exactly one line of the same amount, once.
   Each charge line's gross must equal its gift's total and net must equal gross less fee. A payout whose
   status changes after its month is signed raises an alert and reopens the question for an officer.
   Processor lines the books cannot explain (reserves, the processor's own adjustments, re-sent failed
   payouts) can be acknowledged by an officer with a reason code, a sealed note and a fresh code; audited.
9. **The rate check** locks its row. A gift under 500 cents is never "clean" for verifying the rate.
10. **Fee rate limits:** card percent at most 5%, card fixed at most 100 cents, bank percent at most 2%,
    bank cap at most 1,000 cents. Refused above that.
11. **Statements:** not issued for a year while any gift dated in that year is still pending or processing.
    Any correction to a gift re-issues the statement for the gift's year, whether the statement was queued
    or sent; a queued one is replaced, never sent stale. A failed statement email is retried and then
    alerted, never abandoned. All refunds, returns and lost disputes count, whatever their date.

## Blind giving

12. **Totals** come only from one standard breakdown per church (fund by calendar month, rolled up to
    quarter and year). No free date ranges, no caller-built tables. Ended periods are shown with the
    small-group rule. The period in progress is published as snapshots; a new snapshot is published only
    when at least the threshold number of distinct givers have given since the last one, and cells are
    hidden so that no difference between two snapshots, or between any shown figures, isolates a group
    under the threshold. Giver counts used for hiding must be exact, never lower bounds.
13. **Deposits** are shown as totals by fund per deposit, never gift by gift, never with names. Individual
    lines are for the steward only, with a reason, logged.
14. **Opening a name.** A `Decision` is bound to the church, the principal, the action and the one resource
    it was made for, and can be minted only by `authz`. `read_identity` checks the binding. A test fails if
    any code outside `authz` constructs an allowing `Decision`.
15. **The steward's look-up is logged in its own committed transaction before the name is returned.**
16. **The steward role:** granted by one officer to a different person, takes effect after 24 hours, every
    officer is emailed at once, and any officer can cancel it in that time. Role rows are written only
    through a database function that writes the audit entry in the same statement; the program's login has
    no direct insert, update or delete on `user_roles`.
17. **The audit chain head** is printed in every email to officers and in a weekly digest, so a cut is
    noticed within a week, not a month. Audit rows are inserted only through a database function that
    stamps the time and sequence itself; the program cannot backdate.
18. **A church's policy cannot remove** an officer's right to manage settings, to use the off switch, or to
    manage roles.
19. **Exports:** names only to the steward role, with a reason. The audit export shows giver ids, not names.

## Sign-in

20. The session token is replaced when the authenticator code is confirmed. "Code confirmed" is its own
    column, separate from step-up.
21. Five wrong codes lock that user for 15 minutes, are recorded, and alert the officers.
22. Asking for a sign-in link does the same work whether or not the email is known: the request is written
    to a queue and a worker does the sealing and sending.
23. **Lost authenticator:** another officer resets the user, audited, all officers emailed. A church's only
    officer can be reset only by the operator from the command line, with notice to the church's contact
    address.
24. The sign-in package supplies the re-indexer and re-sealer for its own table, so keys can rotate.
25. Cookie path is `/c/<slug>`.

## Churches, keys and the processor

26. Creating a church also creates its first data keys, in the same transaction.
27. A church cannot be activated without at least one active officer. With none, alerts go to the profile's
    contact address.
28. Suspended and closed churches are still visited by the jobs that resolve, record and reconcile; they are
    never charged.
29. **The key-safety probe** tries every money-moving route the processor has (both refund routes, payouts,
    transfers, top-ups, balance transfers, bank accounts, issuing, treasury) and accepts only a refusal that
    states the permission is missing. Anything else leaves the account pending.
30. The processor library's logger is fixed at WARNING or above at start-up, with a test.
31. Events without an object id, or of kinds we do not handle, are recorded as skipped and never block.
32. A webhook's signature is checked before anything is audited. Opening a key to check a signature is not
    an audit event; opening it to act is. Unsigned posts are rate-limited per church and per address.
33. Bank accounts: instant verification only in this build. An account awaiting micro-deposits is refused
    with a plain message.
34. Archiving a fund is refused while it has active schedules.
35. Switching giving off skips that day's recurring gifts; they are not caught up. The switch screen says so.
    The global switch is recorded in every church's audit log.
36. "Kept as new gift" is removed until a flow creates a real gift.
37. One-time bank gifts rely on the processor's own mandate wording, flagged for the attorney.
38. The card authorization wording is changed to match the retry rules. All wording remains DRAFT.
39. Audit action names and their allowed data keys live in one registry in `contracts/`; every package's
    audit calls are checked against it by a test.

## What needs a real Stripe test account (not this build)

The 19 assumed behaviours in `providers.md`, the bank-failure shapes, idempotency replay, the probe, the
event list. Each is marked in code with `# VERIFY-WITH-STRIPE:` and listed in one document,
`docs/dev/verify-with-stripe.md`.
