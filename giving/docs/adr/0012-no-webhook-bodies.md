# 0012. Webhook bodies are not stored

Status: Accepted, 2026-12-05 (D15 in `docs/giving/BUILD.md` section 1).

## Context

Processor event bodies carry names and emails.

## Decision

Store only the event id, type and object reference; fetch the object from the processor when acting on it.

## Consequences

`provider_events` has no body column. Acting on an event costs one extra read from the processor.
