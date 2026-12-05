# 0007. Money is whole cents; rates are basis points

Status: Accepted, 2026-12-05 (D7 in `docs/giving/BUILD.md` section 1).

## Context

Floating point drifts. Open Collective and others learned to use whole cents (M1).

## Decision

Money is an `int` number of US cents (`Cents`, never negative; `SignedCents` where negative is possible). Rates are `int` basis points. US dollars only. `fee_for` rounds half up as Stripe states; `gross_up` finds the smallest total whose net covers the gift. Integer arithmetic only.

## Consequences

A test fails the build if a float, `Decimal`, `math` or true division appears in the money paths. Database money columns are `bigint`.
