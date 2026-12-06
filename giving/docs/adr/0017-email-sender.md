# 0017. Email goes through an EmailSender interface; nothing leaves the machine in this build

Status: Accepted, 2026-12-05 (D21 in `docs/giving/BUILD.md` section 1). **Amended by 0042**:
the console sender writes each email to `GIVING_MAIL_FILE` (created owner-only) or discards
its text, never to the console or the log; in practice mode every email is marked practice.

## Context

No email may reach a real person during the build.

## Decision

`contracts.email.EmailSender`. This build ships a sender that writes to the outbox table and the console only. Every email is an outbox row first, de-duplicated by key.

## Consequences

Swapping in a real sender later is one implementation of the interface.
