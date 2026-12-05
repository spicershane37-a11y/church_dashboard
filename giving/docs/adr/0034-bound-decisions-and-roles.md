# 0034. Decisions bound to what they allow; roles written by the database

Status: Accepted, 2026-12-06 (D40; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

`Decision` was a public dataclass naming nothing: a hand-made one opened any giver (review vault-givers F1, authz F12). The program's login could write `user_roles` and `audit_log` with no trace and backdate entries (authz F6, F7); one officer could make a sock-puppet officer grant them steward (F5).

## Decision

Decisions 14-19. An allowing `Decision` names its church, principal, action and resource and carries a proof only `contracts.authz.mint_decision` makes; only `giving.authz` calls it (a source scan); `require_decision_for` is the check every consumer runs. A steward role takes effect 24 hours after it is granted, every officer is emailed, any officer can cancel it; `user_roles` is written only by the `SECURITY DEFINER` functions `role_grant`/`role_remove`, which write the audit entry in the same statement. Audit rows are appended only through `append_audit`, which takes the church from the transaction, refuses an entry dated more than 5 minutes before the church's latest and stamps `recorded_at` with the database clock. The steward's look-up is logged in its own committed transaction before the name is returned. No policy removes the officers' settings, off switch or roles (`POLICY_FLOOR`). Names in the church export only for the steward role with a reason; the audit export keeps giver ids.

## Consequences

Decided differently from the letter of decision 17: the program still passes `occurred_at` from its injected clock (decision D8, so tests can move time) and it remains the hashed time; the database adds `recorded_at` (not hashed, so the 0001 chain stays valid) and refuses backdating beyond a 5-minute allowance. The program's own login can still write a plausible entry dated now: that is inherent and is stated on the security model page. Amends note 0014.
