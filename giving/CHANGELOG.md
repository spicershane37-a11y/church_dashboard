# Change log

All notable changes, in plain words. Format: <https://keepachangelog.com/en/1.1.0/>.
Nothing has been released yet.

## [Unreleased]

### Added

- Foundations (Phase 0 of the build): the folder layout, licence, documents and tooling.
- Money arithmetic in whole cents: the processor fee, rounded half up as Stripe states, and
  "cover the fee", which finds the smallest total that leaves the church the full gift.
- One clock for all time, which tests can move.
- The database: every table, with rules the database itself enforces. Each church can see
  only its own records; with no church chosen, nothing is visible. A gift that has gone
  through can never have its amount, fund or giver changed. A schedule cannot have two gifts
  for one date. A month cannot be signed off while a deposit does not match. The record of
  who did what cannot be edited, and any change to it would show.
- The agreed interfaces every later part is built against.
- Checks that run on every change.

### Changed after the Phase 0 review

- The interfaces between all parts are now fixed in one place, with a map of who builds
  what and who may call what.
- No name, email, bank name or typed explanation is stored readable anywhere it would be
  kept for years; the wording a giver agreed to is kept locked, with its fingerprint.
- Stronger money rules in the database: one charge attempt at a time per gift, a gift's
  amount fixed once money is asked for, a recurring gift's first date never charged twice,
  rows can only point at the same giver's card and schedule, and a gift's history always
  matches its status.
- A church can only be switched on with a safe processor account; an officer cannot make
  themselves a steward; an authenticator code works once; a signed-off month's deposits are
  frozen.
- A charge whose result was lost is settled by asking the processor in a way that cannot
  charge twice (to be checked against Stripe's real test mode).
- Python 3.13.

### Changed after the Phase 1 reviews (fix phase and integration)

- Churches: a new church gets its data keys when it is made; jobs keep visiting suspended
  and closed churches, and skip a new church that was never active (it still gets its email);
  the settings log shows what a policy or fee change did; the time zone is fixed once a gift
  has succeeded; connecting a processor is three steps, and the key is probed with no
  database transaction held open. Widening who may see names needs a second officer, and
  every change to who may see what is told to the officers.
- Givers: a name is opened only with a decision made for that giver; erasing a giver removes
  their saved methods and wipes their address from emails not yet sent; a card of another
  processor customer is refused; each giver has one processor customer, made before their
  first page; key rotation skips values that will not open and never overwrites a concurrent
  change; a new master key can re-wrap a church's keys; every sealed column can now be
  re-sealed under a new key, deposit notes and email addresses included.
- Ledger: gifts are dated by the processor's time; a payment of another amount, another live
  payment, a second attempt after money, a second checkout page and corrections beyond the
  gift are refused; a payment that needed the giver and went through late is recorded; an
  officer can settle an unknown charge; a run can never overwrite what the resolver found;
  totals come from a recorded-time breakdown.
- Providers: the key probe tries every money route; events Stripe sends about objects
  without an id no longer break webhooks or catch-up; the test processor behaves like Stripe
  in the cases the reviews found.
- Checkout records a payment before saving the giver's method and alerts the officers if the
  method cannot be saved; starting a gift no longer holds a database transaction open while
  the processor is asked; the hourly sweep handles each page separately and sets aside one
  that keeps failing; repeating gifts refuse wording that differs from what the giver was
  shown. The card and bank permissions both say a failed gift may be tried again within
  10 days of its due date (DRAFT wording).
- Scheduler: runs only for the church's today; a charge whose result was lost is never
  charged again; retries expire 10 days after the due date; skipped gifts are told to the
  giver and the officers.
- Webhooks: the signature is checked before any key is opened; events we do not act on are
  recorded as skipped; one stuck event or account no longer stops catch-up; late failures go
  through the scheduler's rules only; every failed event is alerted.
- Deposits: officers can acknowledge processor lines and reopened payouts, with a sealed note
  and an audit entry; a payout that fails after its month is signed reopens the question;
  a month is signed only after a complete payout pull, even a month with no payout.
- Sign-in: confirming a code replaces the session; five wrong codes lock a user for 15
  minutes and tell the officers; asking for a link does the same work for any address; a
  lost authenticator can be reset by another officer; a disabled user is never brought back,
  and inviting the address again makes a new account.
- Totals come only from published snapshots; deposits are shown by fund; every showing read
  and every refusal is logged before anything is shown; steward grants wait a day and alert
  officers.
- Statements wait for bank gifts to settle, are corrected while queued, and are never sent
  twice or abandoned; one failing email no longer stops the others; officers' emails show the
  record check; an alert to a church with no officer goes to its contact address.

### Added in the integration (the web pages and operations)

- Web: the first working pages. Givers give once or repeatedly by bank or card on the
  processor's own page, review the exact permission first, and manage their own gifts,
  repeating gifts and statements after signing in by emailed link. Church officers sign in
  with a link and an authenticator code and see totals, deposits by fund, month sign-off, the
  nonprofit rate, items set aside, people and roles, the off switches and the record of who
  did what; only the giving steward may open one giver's record, with a reason, and every
  look is written down first. Every page carries strict security headers and an
  anti-forgery check; any page of another church is simply "not found". The checkout return
  page no longer holds a database transaction while it asks the processor. All wording is a
  draft.
- Operations: `python -m giving` sets up the database, creates churches, invites officers,
  rotates keys (resumably), checks audit chains, runs the jobs (each church isolated, one
  runner per job, failures set aside and alerted) and turns giving, recurring charges or
  mail off for one church or all, every change written to the church's own log. A payment
  that needed the giver and later succeeds or fails now moves its attempt too, and the daily
  check flags any gift and attempt that disagree. Refusals are logged as `access.denied`.
  Jobs know when a church first became active. A charge that failed is canceled at the
  processor before its gift may be tried again with a new payment; one that cannot be shown
  canceled keeps the gift from being retried and alerts the officers. Self-host guide and
  DRAFT runbooks written.
- Joined: the web pages and the command line share one set of settings and one wiring. A
  checkout page whose payment failed is canceled at the processor before its gift is marked
  failed for good, and money taken after all is recorded. A gift held because its payment
  could not be shown canceled is listed among the items that need a person and counted by
  the daily check until the processor settles it. A deposit from fewer givers than the
  church's privacy threshold shows only its bank total, so no single gift can be read from
  it. A fund with live repeating gifts cannot be closed. Officers see church users' names on
  the people screen (each showing is written down), and have an off-switch screen. The
  processor's correctly signed messages no longer count against the webhook rate limit.

### Being phased out

Nothing yet.
