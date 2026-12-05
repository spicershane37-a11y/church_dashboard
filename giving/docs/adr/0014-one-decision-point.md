# 0014. One function decides who may see what

Status: Accepted, 2026-12-05 (D17 in `docs/giving/BUILD.md` section 1). Amended by 0034 (decisions bound to what they allow) and 0035 (totals).

## Context

GiveWP leaked donor names through screens that each made their own privacy decision (S4).

## Decision

`authz.decide(principal, action, resource, policy) -> Decision` is the only place a privacy decision is made. The default table is PLAN 5.3, as data in `contracts.authz`; each church's policy can widen or narrow it, role by role.

## Consequences

Every route and export asks `decide()`. Tests walk every role against every action.
