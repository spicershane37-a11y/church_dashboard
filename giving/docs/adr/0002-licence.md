# 0002. Licence: AGPL-3.0-or-later

Status: Accepted, 2026-12-05 (D2 in `docs/giving/BUILD.md` section 1). **Amended by 0042**:
the licence line is on every Python, SQL and script file; the HTML templates, the stylesheet
and the documents are covered by `NOTICE` instead.

## Context

Shane's aim is that nobody can put a fee-taking middleman back in. AGPL makes anyone who runs a changed version as a service publish their changes; MIT would not (ENGINEERING-STANDARDS section 6).

## Decision

AGPL-3.0-or-later. The full text is in `LICENSE`. Every source file starts with `SPDX-License-Identifier: AGPL-3.0-or-later`; a test checks it.

## Consequences

Shane may switch to MIT before the code is public; that would be a new note and a mechanical change of headers. Contributions are signed off (DCO), with no contributor agreement.
