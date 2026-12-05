# 0023. Typed church settings and one fee-rate rule

Status: Accepted, 2026-12-05 (D26). Phase 0 review B2, L9, L10. Replaces the "JSON objects"
part of note 0020 item 13.

## Context

`tenant_settings` held free JSON for profile, features and fee rates; P05, P08 and P11
would each have read it their own way, and nothing said which fee rate applies in which
rate-check state.

## Decision

`contracts.settings`: `FeeRates`, `Features`, `ChurchProfile`, `Limits` (and
`authz.ChurchPolicy`), each with a versioned JSON form whose reader refuses unknown,
missing and mistyped keys. The database checks the version key, the limits, the time zone
and the small-group floor. The verified nonprofit rate stays in `rate_check`;
`fee_rate_for(method, funding, settings, rate_check)` returns it only when the state is
`verified`. The small-group threshold has a floor of 3 that no church policy can lower
(the review suggested allowing 1 with an officer's recorded decision; the project lead
chose a hard floor). The profile holds church-level data only.

## Consequences

A setting is validated on every read and write. A new shape is a new JSON version.
