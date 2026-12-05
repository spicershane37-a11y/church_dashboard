# 0006. Few dependencies, locked with hashes

Status: Accepted, 2026-12-05 (D6 in `docs/giving/BUILD.md` section 1). Tool versions and transitive dependencies: note 0029.

## Context

AI tools invent package names about one time in five, and attackers register them (ENGINEERING-STANDARDS S17).

## Decision

Runtime: fastapi, uvicorn, psycopg[binary,pool], jinja2, python-multipart, cryptography, stripe, pyotp, itsdangerous. Development: pytest, pytest-cov, hypothesis, mutmut, ruff, mypy, bandit, pip-audit, httpx. Locked with `pip-compile --generate-hashes` into `requirements.txt` and `requirements-dev.txt`, installed with `--require-hashes`. Any other library needs a new note and Fable's yes.

## Consequences

The package is not installed (no build backend is a dependency); tools put `src/` on the path. pip-tools and pre-commit are used as tools but are not locked dependencies (see note 0020).
