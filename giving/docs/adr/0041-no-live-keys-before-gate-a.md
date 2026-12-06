# 0041. No live processor keys before Gate A

Status: Accepted, 2026-12-06 (hardening fix B item 2; R4 finding 4).

## Context

The README said "there are no live keys", but the settings screen offered "Live" and the program
stored a live restricted key as a pending live account (R4 finding 4). Nothing but the README's
words stood between a church and real money, and this software has not had the outside human
review that ENGINEERING-STANDARDS section 9 requires before any real money (Gate A). It was built
and reviewed by AI builders and AI reviewers under one person's direction, and has only ever run
against a fake processor.

## Decision

The program refuses anything live, everywhere a key can be entered or loaded, with one plain
message (`providers.keys.NOT_FOR_REAL_MONEY`): "This version is not ready for real money. Live
processor keys are refused until an outside human review (Gate A) is done."

- `providers.keys.check_api_key` refuses a live key of any kind (`rk_live_`, `sk_live_`,
  `pk_live_`) and an account in live mode, before any other check. It runs when an officer adds
  a key (`ProviderAccounts.add_account`) and whenever a stored key is opened (the factory).
- The settings screen offers test mode only and says why; the route refuses a live key or mode
  before anything else, so even a full-power live key gets the plain reason.
- `StripeProvider` refuses a live key when it is built (defence in depth).
- A probe that reports live mode never makes an account usable (`providers.accounts._usable`).

There is no setting, environment variable or flag that turns this off (BUILD.md 2.1 rule 6).
Lifting it is a code change, made only after Gate A, recorded in a new ADR that supersedes this
one, with the outside reviewer's report kept beside it.

A database CHECK was considered and not added: rows written before this ADR would need a
`NOT VALID` constraint, and every entry point is already covered by a test that fails without its
refusal (`fix-B.md`, removal proofs).

## Consequences

A self-hosted copy can take only test-mode keys (Stripe test mode, or practice mode on the
built-in pretend processor: `docs/self-host/trial.md`). The README, the self-host guide, the
runbooks and the user pages all say the software is not ready for real money and that Gate A
comes first.
