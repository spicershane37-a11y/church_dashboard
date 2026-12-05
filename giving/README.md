# Giving

An open-source giving platform for churches: one-time and recurring gifts, receipts and
year-end statements, deposit checks to the cent, and giving that is blind by default.
Each church is the merchant on its own Stripe account; this software never holds or moves
money, and the key it uses cannot refund, pay out, transfer or change a bank account.

## Status: not ready for anyone's money

- **Not yet independently reviewed.** No outside security or payments expert has looked at
  this code. That review (Gate A in `docs/giving/ENGINEERING-STANDARDS.md` section 9) comes
  before any real money.
- **Not for real money. Pretend money only.** Everything here runs on a fake payment
  processor and Stripe's test mode. There are no live keys, no deployment, and no email to
  any real person.
- **Mostly not built yet.** This is Phase 0 of the build in `docs/giving/BUILD.md`: the
  foundations (money arithmetic, clock, database schema and separation between churches, the
  contracts every package is built against, tooling and tests). Gifts, schedules, sign-in,
  receipts and the web pages are Phase 1 and later.
- All giver-facing wording is a **draft** until a church approves it.

## Who it is for

Churches that want their own giving tools, starting with Lakeland Family Church, and later
any church, either on a free shared service or running their own copy. Developers and
reviewers: start with `docs/architecture.md`.

## Running the checks

See `docs/dev/setup.md`. In short, from this folder:

```
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt -r requirements-dev.txt
scripts/check.sh
```

The tests need PostgreSQL 16; they start a throwaway local server by themselves.

## Documents

| Document | What it is |
|---|---|
| `LICENSE` | GNU Affero General Public License, version 3 or later |
| `SECURITY.md` | How to report a security problem |
| `CONTRIBUTING.md` | How to contribute, the definition of done, the rules for AI-written code |
| `GOVERNANCE.md` | Who decides, and how forks may use the name |
| `CHANGELOG.md` | What changed, and what is being phased out |
| `CODE_OF_CONDUCT.md` | How we treat each other |
| `docs/architecture.md` | The parts, the path a gift takes, where churches are kept apart |
| `docs/security-model.md` | The security model in plain words, including what the operator can see |
| `docs/threat-model.md` | The threats considered and how each is answered |
| `docs/adr/` | Numbered decision notes |
| `docs/dev/` | Developer guide: set-up, testing, change rules, database change rules |
| `docs/self-host/` | Running your own copy (not written yet) |
| `docs/user/` | Treasurer and steward guides (not written yet) |
| `docs/runbooks/` | Step-by-step pages for church volunteers (not written yet) |
| `docs/release-checklist.md` | The release checklist |
| `docs/support-policy.md` | What is supported and for how long |
| `docs/build-notes/` | Hand-back notes from each build phase and package |

The planning documents this build works from are in `docs/giving/` at the top of the
repository: `BUILD.md`, `ENGINEERING-STANDARDS.md`, `PLAN.md`, `LEGAL-RESEARCH.md`,
`PROCESSORS.md`.

## Licence

AGPL-3.0-or-later. Every source file starts with `SPDX-License-Identifier: AGPL-3.0-or-later`.
The licence may still change to MIT before the code is made public (decision D2).
