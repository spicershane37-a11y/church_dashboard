# Phase 1 builder brief (the same for every package builder)

You are one of eleven builders working at the same time, each on one package of an open-source, multi-church
giving platform. You work in your own git worktree. You cannot see the other builders' work and they cannot
see yours. The only things you share are the frozen contracts and the frozen schema.

## Read first, in this order

1. `docs/giving/BUILD.md` (repository root): sections 1, 2.1, 2.2, 4, 5 and your package's entry in section 6.
2. `giving/docs/dev/package-contracts.md`: what your package implements, what it may call, what it must never do.
3. `giving/docs/build-notes/phase0.md` section 6 and `giving/docs/build-notes/phase0-fixes.md`: what the
   foundations give you.
4. The modules in `giving/src/giving/contracts/` that your package implements or calls. Read the docstrings
   closely: they are the specification.
5. `giving/migrations/0001_initial.sql`: the tables, constraints and triggers you rely on.
6. `docs/giving/ENGINEERING-STANDARDS.md` sections 3 and 4, and `docs/giving/PLAN.md` for what the product does.

## Rules

- **Frozen:** `giving/src/giving/contracts/`, `giving/src/giving/core/`, `giving/src/giving/db/`,
  `giving/migrations/0001_initial.sql`, the fixtures in `giving/tests/fixtures/`, `pyproject.toml`, the
  requirements files, the check script and the workflow. Do not edit them. If one of them is wrong or
  missing something you need, do not work around it silently: write the problem in your hand-back under
  "Contract problems", and build the rest. If you truly cannot proceed, add what you need in your own
  package, clearly marked `# CONTRACT GAP:` with an explanation, and report it.
- **Your files only:** your package directory under `giving/src/giving/<package>/`, tests under
  `giving/tests/**/<package>/` (or files named `test_<package>_*.py`), and
  `giving/docs/build-notes/<package>.md`. Nothing else.
- Other packages do not exist yet in your worktree. Code against their Protocols in `contracts/`. In your
  tests, use small in-test fakes for the packages you call, or the shared fixtures. Never import another
  package's implementation.
- No new dependency. No network in tests. No real names, emails, keys or church data: fake data only, from
  the fixtures (`Test Giver 001`, `giver001@example.test`, `rk_test_FAKE...`).
- All time comes from the injected `Clock`. Money is `Cents`. Church data is touched only inside `tenant_tx`.
- Never add a switch, environment variable or test hook that skips a security check.
- Tests first for money, permission, separation and key code. Every protection you add gets a test that
  fails without it: prove it by removing the protection in a scratch copy and seeing the test fail, and list
  those proofs in your hand-back. Include negative tests. Use Hypothesis for anything with a wide input range.
- 100% line and branch coverage on your package.
- Every source file starts with `# SPDX-License-Identifier: AGPL-3.0-or-later`.

## Set-up

```
cd giving
python3 -m venv .venv && . .venv/bin/activate
pip install --require-hashes -r requirements-dev.txt     # see docs/dev/setup.md if this fails
bash scripts/check.sh                                     # must pass before you start and when you finish
```

`scripts/check.sh` starts its own throwaway Postgres. Other builders are running at the same time on the same
machine: the machine has 4 processors, so do not run the full check in a tight loop; run your own package's
tests while developing (`pytest tests/... -q`) and the full check at milestones and at the end. If the
throwaway Postgres fails to start because a port or directory is in use, read `scripts/dev-postgres.sh` and
give it a different port and data directory through the environment variables it supports.

## Commits

Small commits, one idea each, Conventional Commit titles (`feat(giving-<package>): ...`), on the branch your
worktree is on. Do not push. Do not open a pull request. Do not merge or rebase. End each commit message with
the attribution lines your session gives you.

## Hand-back

Write and commit `giving/docs/build-notes/<package>.md`:

1. What you built, file by file, in one line each.
2. What you did not build, and why.
3. Contract problems: anything in the frozen files that was wrong, missing or ambiguous, and what you did.
4. Every assumption you made that another package must share.
5. The proofs: each protection, the test that guards it, and that the test failed when it was removed.
6. Check results (paste the summary lines) and your package's coverage.
7. For the integrator: how to wire your package in, and anything that must be true at start-up.

Your final message: under 300 words. The branch name and last commit hash (`git rev-parse --abbrev-ref HEAD`,
`git rev-parse --short HEAD`), the worktree path, check results in numbers, contract problems, and what is
not done.
