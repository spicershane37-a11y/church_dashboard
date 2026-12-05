# 0022. The cross-package API is part of the frozen contracts

Status: Accepted, 2026-12-05 (D25 in `docs/giving/BUILD.md` section 1). Phase 0 review B1.

## Context

Phase 0 froze the provider, vault, authz, audit and email interfaces but not the functions
one package calls on another (ledger, tenancy, givers, provider factory, email queueing,
rate limits, sign-in, scheduler, checkout, webhooks, reconcile). Eleven builders working at
once would each have invented them, differently.

## Decision

Every cross-package call is a typed `Protocol` in `src/giving/contracts/`, with its rules in
the docstring, including who is the only writer of each table. `docs/dev/package-contracts.md`
lists, for P01 to P11, I1 and I2, what each implements, what it may call and what it must
never do, and answers the shared questions once (who creates the processor customer, who
writes gift events, who sets the effective date, how emails are queued, how webhooks find
their church, pagination, what identifies a session). FakeProvider's scenario vocabulary
(`contracts.fake_provider`) lets tests in P05 to P08 be written before P04 is merged.

## Consequences

Builders code against the Protocols and use stubs until merge. A Protocol that turns out
wrong stops the builder; it is not worked round.
