# Giving

An open-source giving platform for churches: one-time and recurring gifts, receipts and
year-end statements, deposit checks to the cent, and giving that is blind by default.
Each church is the merchant on its own Stripe account; this software never holds or moves
money, and the key it uses is checked so that it cannot refund, pay out, transfer or change a
bank account.

## Status: not ready for real money

- **Built and tested on a pretend processor only.** Every part described in
  `docs/architecture.md` exists and is tested (gifts, repeating gifts, sign-in, receipts and
  statements, deposits, totals, the record of who did what, the operator's command line, the web
  pages), but only ever against a fake payment processor (`FakeProvider`) that imitates Stripe.
- **Unverified against real Stripe.** Nothing has been run against a real Stripe account, even
  in test mode. What must be confirmed first is listed in `docs/dev/verify-with-stripe.md`.
- **Written by AI.** The code, the tests and the reviews so far were written by AI builders and
  AI reviewers, working under one person's direction. No outside human has reviewed it.
- **Not ready for real money. Gate A comes first.** An outside human review of the scheduler,
  the deposit matching and the key handling (Gate A in `docs/giving/ENGINEERING-STANDARDS.md`
  section 9) must come before any real money. Until then the program refuses every live
  processor key (ADR 0041); no setting turns that off.
- **No email leaves the machine.** Emails are written to a file the operator reads
  (`docs/self-host/configure.md`).
- All giver-facing wording is a **draft** until a church and its attorney approve it.

To see it work, use practice mode: the real program on a built-in pretend processor, with
pretend money (`docs/self-host/trial.md`).

## Who it is for

Churches that want their own giving tools, starting with one church, and later any church,
either on a free shared service or running their own copy. Developers and reviewers: start with
`docs/architecture.md`.

## Running the checks

See `docs/dev/setup.md`. In short, from this folder:

```
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt -r requirements-dev.txt
scripts/check.sh
```

The tests need PostgreSQL 16; they start a throwaway local server by themselves. The whole run
takes about 25 minutes.

## Documents

| Document | What it is |
|---|---|
| `LICENSE` | GNU Affero General Public License, version 3 or later |
| `SECURITY.md` | How to report a security problem |
| `CONTRIBUTING.md` | How the code was written, and what is asked of contributors |
| `GOVERNANCE.md` | Who decides, and how forks may use the name |
| `CHANGELOG.md` | What changed |
| `CODE_OF_CONDUCT.md` | How we treat each other |
| `docs/architecture.md` | The parts, the path a gift takes, where churches are kept apart |
| `docs/security-model.md` | The security model in plain words, including what the operator can see |
| `docs/threat-model.md` | The threats considered and how each is answered |
| `docs/adr/` | Numbered decision notes |
| `docs/dev/` | Developer guide: set-up, testing, change rules, database change rules, what to verify with Stripe |
| `docs/self-host/` | Running your own copy, practice mode, backups, keys |
| `docs/runbooks/` | Step-by-step pages for church volunteers |
| `docs/user/` | Treasurer and steward guides (not written yet; the runbooks cover the tasks) |
| `docs/release-checklist.md` | The release checklist |
| `docs/support-policy.md` | What is supported and for how long |
| `docs/build-notes/` | Hand-back notes from each build phase and package |

The planning documents this build works from are in `docs/giving/` at the top of the
repository: `BUILD.md`, `ENGINEERING-STANDARDS.md`, `PLAN.md`, `LEGAL-RESEARCH.md`,
`PROCESSORS.md`. They are outside this folder; if the folder is published on its own, they must
go with it or the references to them must be removed.

## Licence

AGPL-3.0-or-later (`LICENSE`; copyright in `NOTICE`). Every Python and SQL source file starts
with `SPDX-License-Identifier: AGPL-3.0-or-later`; the HTML templates and the stylesheet are
covered by the same licence through `NOTICE`. The licence may still change to MIT before the
code is made public (decision D2).
