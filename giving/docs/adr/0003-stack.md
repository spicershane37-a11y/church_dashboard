# 0003. Python, FastAPI, PostgreSQL 16, server-rendered pages, no third-party scripts

Status: Accepted, 2026-12-05 (D3 in `docs/giving/BUILD.md` section 1). The Python version is replaced by note 0021 (3.13 or later).

## Context

The rest of this repository's plans use the same family. A small project reviewed by non-specialists needs a stack that is simple to read.

## Decision

Python (3.12 or later; the locks and CI use 3.13), FastAPI, PostgreSQL 16, Jinja2 pages rendered on the server, small plain JavaScript, and no scripts from third parties on any page.

## Consequences

No front-end build tool. Content security policy can forbid all outside sources. Stripe's hosted checkout is reached by redirect, not embedded.
