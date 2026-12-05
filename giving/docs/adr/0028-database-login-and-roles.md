# 0028. The program's login cannot change its powers; nobody makes themselves a steward

Status: Accepted, 2026-12-05 (D33, D34). Phase 0 review M1, L2, L3, L6, Q5. Extends note
0020 items 3 and 18.

## Decision

The pool refuses a login that is a superuser, has BYPASSRLS, CREATEROLE or CREATEDB, owns
any object, is a member of any role (for example `giving_owner`; NOINHERIT does not stop
switching to it) or has stored per-role settings. It releases advisory locks when a
connection is returned. EXECUTE on functions is revoked from PUBLIC by default; large-object
creation is revoked by `bootstrap.harden_database`. A `user_roles` row for `steward` needs a
`granted_by` that is another user: an officer cannot make themselves a steward.

## Consequences

A church with one officer needs a second before anyone can be a steward.
