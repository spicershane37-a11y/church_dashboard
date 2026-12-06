# 0000. Record decisions as numbered notes

Status: Accepted, 2026-12-05 (BUILD.md decisions D1 to D23 (2026-12-05) in `docs/giving/BUILD.md` section 1).

## Context

Most of this code is written by AI sessions that do not remember earlier sessions. Long-lived projects keep the reasons for their choices where the next person will find them (Nygard, 2011; ENGINEERING-STANDARDS 3.3 item 16).

## Decision

Every design decision is a short numbered note in `docs/adr/`, in the form Context, Decision, Consequences, Status. Notes are never deleted; a replaced note is marked "Replaced by NNNN". Notes 0001 to 0019 record decisions D1 to D23 of `docs/giving/BUILD.md` section 1; closely related decisions share a note. Note 0020 onwards record choices made while building; notes 0021 to 0031 record the decisions taken after the Phase 0 review (D24 to D37); notes 0032 to 0040 record the decisions taken after the Phase 1 reviews (D38 to D46); notes
0041 and 0042 record the hardening fixes (no live keys before Gate A; the amendments of the
fix rounds).

## Consequences

A reviewer or a new session can find why something is the way it is. Changing a decision means writing a new note, not editing history.
