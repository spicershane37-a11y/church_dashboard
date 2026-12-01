# 0002: Breeze is the system of record

Date: 2026-12-01. Status: accepted. Changes the Phase 3 path in ADR 0001.

## Context

Lakeland Family Church runs its people, giving and events through Breeze ChMS. This repo's desktop dashboard
keeps its own CSV copy of attendance and offerings, and the original Phase 3 plan would have moved those CSVs
into a new Postgres database, which would make two sources of truth.

## Decision

Shane, December 1: "everything runs through breeze so we need to easily integrate with that." Breeze holds the
church's data. What we build reads from Breeze or writes to Breeze through its API, and keeps no second copy of
people, giving or attendance. The Breeze API key lives only on a server, never in a browser or in git.

## Consequences

No Postgres mirror of the dashboard CSVs. A future backend is a thin bridge to Breeze, read-only first. Giving
totals have no API read, so leadership giving numbers come from Breeze reports or an export. Breeze outages and
its 15-minute event cache become our limits too. `docs/BREEZE-INTEGRATION.md` has the layers.
