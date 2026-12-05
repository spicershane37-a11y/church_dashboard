# 0001. The code lives in giving/, self-contained

Status: Accepted, 2026-12-05 (D1 in `docs/giving/BUILD.md` section 1).

## Context

Shane has not asked for a new repository, but the code may move to its own repository later.

## Decision

All giving code lives in `giving/` with its own `pyproject.toml`, documents, tests and licence. Nothing outside `giving/` is touched except `docs/giving/`, and the two repository-level files GitHub requires to be at the root: `.github/workflows/giving.yml` and the pull request template.

## Consequences

It can be lifted out with its history (`git filter-repo --subdirectory-filter giving`). The workflow and template will need to move with it.
