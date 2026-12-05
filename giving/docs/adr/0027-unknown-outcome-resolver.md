# 0027. Resolving a charge whose outcome is unknown

Status: Accepted, 2026-12-05 (D32). Phase 0 review B9. **Partly replaced by 0033**: "not
found" after the window is now `NEVER_CONFIRMED` (failed, never retried automatically) and the
lookup reaches 48 hours either side of our clock. Replaces the
`find_payment_by_idempotency_key` method of note 0010's interface.

## Context

Stripe offers no lookup by idempotency key, keeps keys for about 24 hours, and its search
can lag. A resolver that read "none found" as "never sent" and retried with a new key could
charge twice.

## Decision

Within a configurable window (20 hours, at most 23) the resolver replays the identical
request with the same key, and only while the gift is still wanted: the processor returns
the stored result or performs it exactly once. Every payment carries our attempt id in its
metadata; after the window the resolver looks it up by that reference
(`find_payment_for_attempt`: found / not found / cannot tell). "Not found" counts as never
sent only after the window has passed; otherwise the attempt stays `unknown`, and after
three days a person decides. The rules are pure functions in `contracts.provider`.

## Consequences

**This rests on Stripe's documented behaviour and must be verified against Stripe's real
test mode before any real money** (BUILD.md section 8 list).
