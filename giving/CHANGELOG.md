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

### Added in the remaining screens

- A change that lets more people see who gave, or hides fewer totals, is now proposed by
  one officer and approved by a different one within three days, and every officer is
  emailed at each step. Officers can ask the payment processor about a gift whose outcome
  was never confirmed, and what the processor says is recorded exactly; nothing is ever
  charged from that page. Givers can have a copy of a statement emailed, and the giving
  steward can send one from a giver's record. Officers can see past alerts. The church can
  download its own data, with names only for the steward. Setting up an authenticator app
  now shows a QR code made on our own server. All wording is a draft.

### Changed in the follow-ups after the join

- A deposit is shown by fund only once the totals of its gifts are published, and only if
  neither it nor what stays hidden around it comes from fewer givers than the church's
  threshold; the decision is stored and never changes. Refunds in a deposit are shown apart
  only when they come from enough givers; otherwise they are counted in their funds. A
  completed giving page whose payment already failed is canceled at the processor and
  closed; payments held because a cancel was not confirmed are asked about again (hourly,
  then daily) and released the moment they are final. The database refuses a repeating gift
  on a closed fund and closing a fund with live repeating gifts. Operators: a webhook flood
  also delays the processor's signed posts. To verify with Stripe: cancelling the payment
  of a completed checkout page.

### Tested end to end

- Every giver journey, a church's month and repeating gifts over months were run through
  the real pages, jobs and command line; church separation was checked on every route and
  blindness by a walk of every page. Eight defects were found and are fixed (below).

### Changed in the second fix round

- **The web process is started with `python -m giving serve`.** It runs with no access
  log, which wrote every emailed sign-in link into the log; if the program is started any
  other way it switches that log off itself and refuses to start while one is on. Every
  guide uses the new command.
- **Totals count only money already paid into the church's bank**, are brought up to date
  once a month by default (a church may choose after each deposit, which a second officer
  must approve), and each update adds whole deposits, never part of one. This keeps the
  totals and the deposits from being subtracted from each other to find one person's gift.
- A gift whose charge could never be confirmed, and that later shows as paid, is now
  recorded on the day the processor took it, with a receipt and an alert to the officers;
  nothing is charged again. Officers can also ask the processor about it from the settle
  page for 120 days.
- A giver may have three copies of a statement emailed a day (it was three an hour).
- Proposed privacy changes are kept in their own table that only the database's own
  functions write; it refuses an approval by the proposer, and both officers must still be
  active officers when it is approved.
- The church's data download adds the deposits by fund (only where the deposit screen
  shows them) and the month sign-offs, and for the steward the repeating gifts (no payment
  details) and the refunds and other corrections.
- Smaller fixes: error pages are never cached; the code page's return address cannot climb
  to another church's address; any form field with a control character or over 2,000
  characters is refused plainly; signing off an impossible month is refused plainly; an
  officer who loses a race to close a fund gets plain words; a test that sometimes failed
  now counts database connections exactly.

### Changed in the third fix round

- **Money that arrives for a gift we had not recorded as paid stops that gift.** If the
  processor takes money that names one of our gifts but cannot be recorded as that gift
  (for example a charge we were told never arrived), the money is recorded for a person to
  look at, the officers are told, and that gift and its date are never charged again: the
  database itself refuses another try.
- **A giver can move a repeating gift to another day** in Manage My Giving. The new day
  never brings a second gift in the same month (or week, or two weeks) and never comes
  sooner than the date shown: if a gift was already taken this time, the new day starts next
  time. The page shows the exact date of the next gift before the giver agrees, and the
  permission they agree to names it.
- **Each month's total is the money in the deposits dated in that month.** A deposit is no
  longer split across two months, so a month-end deposit can no longer be subtracted from
  the totals to find what one or two people gave. The totals page and the church's data
  download say "deposited in". A giver's own year-end statement is still by the date of
  each gift.
- Only the giving steward can say what happened to a payment that is no gift (for example a
  giver who paid twice), with a reason that is recorded first; officers and the bookkeeper
  see only that a deposit has something to explain. Once explained, the deposit matches and
  its gifts are counted.
- The security model explains how sign-in links are kept out of logs and other sites, and
  what risk remains.

### Security (hardening fix A, DRAFT)

- Changing the processor account that receives a church's gifts now needs a second officer
  and a 72-hour wait (or 7 days when no other officer can approve), with every officer and
  the church's contact address told at each step; repeating gifts are paused and their givers
  told when it takes effect. The database refuses any other way.
- New officers start after 24 hours and everyone is told; the second person on a change must
  have been an officer for a week and not been brought in by the proposer in the last 30
  days. The contact address and the privacy policy follow the same rules.
- The operator can add an officer only to a church that has none, after 72 hours, with a
  cancel link sent to the contact address; every operator command is written to the
  church's record.
- A double payment refunded at the processor settles by itself; stewards explain the rest
  on a new "Payments waiting for a decision" screen.
- Audit entries carry a keyed MAC under a per-church key; verify-audit checks it; entries
  dated in the future are refused.
- One failing item no longer stops a scheduler or resolver run.
- A new sign-in link retires older ones; only wrong authenticator codes count toward the
  limit; a webhook with two signature headers is refused.

### Changed in hardening fix B (operations and documentation)

- **Backups that hold every row.** `python -m giving backup` uses a read-only backup login,
  checks every table's rows against the database and keeps nothing partial; `restore` goes only
  into a new database and never resets a password; `restore-check` restores, checks the audit
  chains, the keys and every sealed value, and drops the copy. Put both on timers.
- **No live processor keys.** Every live key and live account is refused until the outside
  review (Gate A); the settings screen offers test mode only (ADR 0041).
- **Practice mode.** `GIVING_ENVIRONMENT=trial` runs everything on a built-in pretend processor
  with pretend money; every page and email says so; a practice database and a real one never mix.
- **Master keys checked first.** A wrong master key is refused before anything is done; the
  wrapping key is derived from the master key (run `rewrap-keys` once for every church).
- **Jobs, health and checks tell the truth.** A job fails when an item inside it failed;
  `health` is ready only when no job is failing or overdue; `checks` checks every church even
  when one fails.
- **Wording.** The repeating-gift permission names the button the giver presses; three statement
  copies a day; the covered fee is said to pay the processor; a church's mail switch never stops
  sign-in links or alerts; the switch email says which switch, which way and who.
- `list-users`; `reset-authenticator` needs `--identity-confirmed`. The mail file is owner-only.
- The self-host guide, runbooks, README and project pages were rewritten to match the program;
  a test checks every command and page they name.
- Migration 0010 (`master_key_checks`, `installation`).

### Changed at the join of hardening fixes A and B (DRAFT)

- **Gifts in someone else's name.** A gift or repeating gift given on the give page by
  someone not signed in as the address's giver is that giver's only once they say so. Its
  receipt has a link to confirm it and a plain "This was not me" link. Until then Manage My
  Giving shows it only as "Is this yours?", it cannot be changed there, and it is not on the
  year-end statement. "This was not me" takes it off their giving for good, stops a repeating
  gift, blocks the card saved with it and tells the officers without an amount.
- **People, not addresses.** The small-group rule counts people: gifts paid with the same
  card or bank account are one person (the processor's fingerprint, kept only as a keyed
  hash), and the church's own officers, stewards and bookkeepers are not counted. Applied to
  the totals, the deposit splits and so the export. What it still cannot catch is written in
  the threat model (T23).
- **Plain words on the church screens.** Every status, kind, reason and record entry is shown
  in plain words from one table; "cancelled" is spelled one way; the card rate is shown as a
  percent.
- `restore-check` checks the keyed MACs of the restored record. A live key is refused when a
  change of account is asked for, never after the wait; practice mode follows the same
  account and officer rules.
- New runbook: changing the account that receives gifts. The officer, monthly-check and
  giver runbooks describe the new rules, the payments to explain and the record page's two
  chain heads.
- Tests: the mutation review's open MEDIUM gaps closed, a driven two-transactions harness for
  races, the two remaining redundant-layer pairs tested each way, the test client imported in
  one place, and two order-dependent tests made exact.
- Migration 0011 (`gift_claims`; `gifts.payer_key`; `users.giver_email_bidx`).

### Security (fixes after the confirming review, DRAFT)

- Nobody can be the "second officer" on a change if they and the officer who asked for it
  are linked in the last 90 days: either brought the other in, gave the other a role or
  reset the other's authenticator, directly or through anyone else.
- Every change of the account that receives a church's gifts waits at least 72 hours after
  its emails have really been handed to the mail sender (7 days with no second officer, 14
  days after an officer was removed, never while the contact address is changing or within
  30 days of a change of it). The waits run on the database's clock, not the program's.
- Every email announcing such a change, a change of the contact address, or the removal of
  an officer carries a "Stop this change" link that works once, without signing in. The
  contact address never changes at once: 7 days, the old address told.
- Removing, disabling or lowering an officer waits 24 hours after every officer (that one
  too) and the contact address are emailed; an officer leaving is at once and announced.
  Officers removed in the last 30 days still hear of every change of account or contact.
- Sessions and sign-in links are stored under a key the key vault holds; an account is
  charged only if the program, not the database, made it active; deliveries are recorded
  with a keyed MAC. The program's database password alone can no longer move the money.
- The record of who did what is anchored under a keyed MAC: a cut tail or a missing MAC is
  reported; the weekly digest (now also to the contact address) mails the head and the
  sealed count, and `verify-audit --expect-head --expect-count` compares with it.
- "This was not me" stops only that gift and blocks only the card it used; receipts in
  someone's name are limited to 10 a day per address; statements say how many gifts wait
  for confirmation.
- `invite-officer` only for a church with no officer account at all; `create-church` needs
  a contact address that is not the operator's (`GIVING_OPERATOR_EMAIL`); the commands say
  who was told; backup, restore-check, run-job and a resumed key rotation are recorded in
  every church they touch.
- The backup login can no longer take the program's locks, and is read only by default.
- Every church user's own gifts count as nobody toward the small-group rule.
- Repeating givers are asked to set up again only 7 days after an account change.
- A restore is renamed only when complete; a new master key version must be confirmed by
  hand (`confirm-master-key`).
- Guides: practice mode and the install guide now turn giving on; the practice walk-through
  is run by a test from the guide itself.

### Security (integrity round, after the second confirming review, DRAFT)

- Every fact security depends on now carries a keyed MAC only the key vault can make, bound to
  its church, purpose, row and every field that matters, and is checked each time it is used:
  sessions, sign-in links, stop links, each user's status, each role, the contact address,
  every proposed change and each of its steps, every queued email and the proof it was sent,
  account activations and the record's anchor. A row written, changed, copied or put back by
  someone with the database but not the master keys is refused, recorded and alerted to
  every officer and the contact address; a daily job checks them all. (CONFIRM-2 X1, X2.)
- Who an alert goes to never depends on a row someone could damage to silence it: a damaged
  change holds the other changes and is alerted, and the contact address is still told.
- Upgrading: after migration 0013, run `upgrade-integrity` once per church before starting
  the program (`self-host/upgrade.md`). Everyone signs in again.
- Every sealed value is bound to its table, column and row: one copied elsewhere does not
  open. Values sealed before are opened only where migration 0013 found them, and are
  re-sealed by the new one-time command `upgrade-integrity`.
- The job that makes changes take effect works out by itself who had to be told (every
  officer and the contact address when proposed and now, and officers removed, disabled or
  reset in the last 30 days), queues the alerts anyone is missing, and counts the wait from
  proven delivery to each of them; both the program's and the database's clock must agree.
- Every entry of the record carries the program's MAC, the database's own too; nothing takes
  effect while the record does not verify. (X6.)
- Resetting another officer's authenticator is a change like a removal: 24 hours, everyone
  told, stoppable; a reset officer is still told of everything. (X3.)
- A stop link's token is checked first; a real one is never refused, whatever others posted.
  Only posts that stop nothing are limited, per address and across every church. (X4.)
- A stop from the contact address pauses a change. The same change approved by two unlinked
  officers and stopped from the contact address three times is held 30 days instead, with a
  weekly email; the officer-changing runbook says how to recover. (X7.)
- An officer can invite an officer again on a real server: the database sets the start time
  from its own clock. A new test tier runs the sensitive flows on real clocks. (X5.)
- `backup` refuses a table it cannot read in plain words; `migrate` stops after a minute
  instead of waiting for ever on a table another session holds. (X11, X9 in part.)
- Guides corrected (X10); `keys.md` says exactly which links die when the lowest master key is
  dropped (X8).

### Security (integrity leftovers and the third confirming review, DRAFT)

- Each church's officers, roles, contact address, privacy policy, payment account in use and
  every change are now one signed list, signed again with every change the program makes and
  compared with the database before every decision. A deleted officer role, an older contact
  address or user status put back, a change revived by hand, or an old payment account made
  active again is refused, everything is held, and every officer and the contact address
  (as the last signed list names them too) are told. The weekly digest carries the list's
  version and fingerprint; `verify-audit --expect-manifest` checks it. (CONFIRM-3 Y1 to Y4.)
- The privacy policy and its proposals carry the program's MACs: a policy set round the
  program is never used (the church runs on the narrowest policy until two officers agree
  one). The lists earlier migrations wrote carry MACs too. (Y8.)
- `upgrade-integrity` runs once per church and only for churches that existed at migration
  0013. A new `recover-integrity` command (master keys, everyone told, 72 hours, open changes
  cancelled) is the way out when a church's records cannot be put back. (Y6, Y9.)
- The contact address's stop is held only on signed inputs. An integrity alert cannot be
  silenced by a row recorded first. (Y5, Y7.)
- Migration 0014 does what three earlier migrations meant on a database that already held
  churches (first activation times, accounts in use before 0012, where the record needs
  MACs). A new test tier upgrades a database built at earlier migration levels. No real
  install exists yet.
- `retire-master-key` says which sessions and links a master key's retirement ends, and
  refuses while a change is open unless forced, telling each church. (X8.)
- Not done: officer grants counted from proven delivery; the backup login's own session
  limits (PostgreSQL lets any login change them); an outsider using up an officer's sign-in
  requests for an hour (Y10).

### Being phased out

Nothing yet.
