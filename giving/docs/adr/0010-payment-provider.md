# 0010. The processor sits behind PaymentProvider; only restricted keys

Status: Accepted, 2026-12-05 (D11, D12 in `docs/giving/BUILD.md` section 1). Its lookup by idempotency key is replaced by note 0027.

## Context

Stripe is the only processor that meets every requirement today, but it is not assumed for ever (PROCESSORS.md). The key the program holds must not be able to move money (S5).

## Decision

`contracts.provider.PaymentProvider` with two implementations: `FakeProvider` (complete, used by all tests) and `StripeProvider` (hosted Checkout by redirect, saved methods charged off-session; no Billing, no Connect). The interface has no refund, payout, transfer or bank method, and a test fails if one is added. The program refuses keys starting `sk_` and refuses to activate a church whose key can refund, pay out, transfer or touch a bank account, as proved by `probe_capabilities()`.

## Consequences

The database also refuses an active account whose recorded capabilities are unsafe.
