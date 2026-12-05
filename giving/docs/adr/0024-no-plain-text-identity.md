# 0024. No names, emails or free words in plain text in long-lived columns

Status: Accepted, 2026-12-05 (D27). Phase 0 review B3, B4. Replaces note 0020 item 12.

## Context

The authorization text names the giver, the bank and the last four digits, and the
steward's typed reason would usually name a person. Both were plain text in append-only
columns, so a copy of the database showed names and they could never be removed.

## Decision

Authorization text is stored sealed (`authorization.text`) with its key version, the
SHA-256 of the plaintext and the wording version. A bank's name is sealed. Every "why" is a
code from `contracts.reasons`, listed in the database; a person's own words are sealed
(`audit.reason_note`) and only the sealed bytes enter the audit hash. Audit `actor_id`,
`subject_id` and `data` cannot hold spaces or `@`. A guard test fails if any text column
whose name suggests identity or free words exists outside a short, justified allow-list.

## Consequences

Erasing a person never needs to edit an append-only row. Reading a reason note needs the
church's key and leaves an audit entry.
