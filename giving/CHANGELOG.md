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

### Being phased out

Nothing yet.
