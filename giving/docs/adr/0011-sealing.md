# 0011. Per-church data keys under a master key; givers' identity sealed

Status: Accepted, 2026-12-05 (D13, D14 in `docs/giving/BUILD.md` section 1).

## Context

A stolen copy of the database must show no usable keys and no names (S6, S8). Open Collective could not fix an early encryption choice without re-locking everything.

## Decision

Keys, webhook secrets, and each giver's name and email are sealed with AES-256-GCM under a per-church data key, wrapped by a master key held by a `KeyVault`. The church id, purpose and key version are bound in as associated data. Email look-up uses an HMAC blind index under a separate per-church key. Card and bank numbers are never stored; only the processor reference, brand, last four and funding. No postal address. Key versions and rotation exist from the start. This build ships `LocalKeyVault`.

## Consequences

The sealed-value format and associated data are fixed in `contracts.vault`.
