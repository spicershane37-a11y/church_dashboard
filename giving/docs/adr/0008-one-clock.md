# 0008. All time is UTC from one injected clock

Status: Accepted, 2026-12-05 (D8 in `docs/giving/BUILD.md` section 1).

## Context

Scheduler code must be tested over simulated years (M8). Statement years and due dates depend on the church's time zone.

## Decision

Instants are aware UTC `datetime` and `timestamptz`. Code reads time only from an injected `Clock` (`SystemClock`, `FakeClock`); dates are worked out in the church's zone with `local_date`. Database timestamp columns have no defaults.

## Consequences

A test and a ruff rule fail the build if anything outside `core/clock.py` reads the system time.
