# 0001: Plan and listen before rebuilding the dashboard

Date: 2026-11-30. Status: accepted.

## Context

The dashboard was built in January 2026, before Shane had a role at Lakeland Family Church, and has not
changed since. It is a single-PC PySimpleGUI app over CSV files with no tests. The WHM CRM made the same move
from that shape to FastAPI, Postgres and React in 2026, so the path is known. Nobody at the church has yet said
they need the dashboard, and the church's first ask is a website refresh.

## Decision

Shane, November 30: don't rebuild yet. Hold discovery meetings first, bring the repo up to the WHM standard in
small steps (docs, tests, CI, cleanup), and rebuild only when one of the triggers in `docs/PLAN.md`, Phase 3, fires.

## Consequences

No platform work until the church confirms a need. The website refresh and a clickable demo come first and do
the explaining. When a rebuild does happen it follows the CRM's order (Postgres mirror of the CSVs, then
FastAPI, then React, then an app) so nothing is built twice.
