# Developer set-up and testing

Everything here runs offline except installing packages and `pip-audit`. All commands are
run from the `giving/` folder.

## What you need

- **Python 3.13** or later (decision D3 as changed by D24; `requires-python = ">=3.13"`).
  The lock files are resolved on 3.13 and CI runs 3.13.
- **PostgreSQL 16** server binaries (`initdb`, `pg_ctl`, `postgres`). On Debian or Ubuntu:
  `apt-get install postgresql-16`. They are found with `pg_config --bindir`, or at
  `/usr/lib/postgresql/16/bin`, or wherever `GIVING_PG_BIN` points.
- `psql` is handy but not required.

## Install

```
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt -r requirements-dev.txt
```

`--require-hashes` makes pip refuse any file whose fingerprint differs from the lock.
`--no-deps` is safe because the lock files list every dependency.

## Run the checks

```
scripts/check.sh           # everything in BUILD.md 2.2, exactly as CI runs it
scripts/check.sh --fast    # ruff, format, mypy and pytest only
```

Or one at a time:

```
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy --strict src
.venv/bin/bandit -q -r src
.venv/bin/pip-audit
.venv/bin/pytest -q
.venv/bin/pytest --cov --cov-branch
```

Coverage fails under 100% overall, and `scripts/check.sh` also checks `core/` and `db/` at
100% line and branch on their own.

## The test database

The tests need a PostgreSQL 16 server where they can act as a superuser. They:

1. use `GIVING_TEST_DATABASE_URL` if it is set (a superuser URL; this is what the GitHub
   workflow does, with a `postgres:16` service container), **or otherwise**
2. start a throwaway cluster themselves with `scripts/dev-postgres.sh`, and remove it at
   the end of the run.

Then they create the two roles (`giving_owner`, `giving_app`) with random passwords, create a
fresh database owned by `giving_owner`, apply the migrations as `giving_owner`, run, and drop
the database. If no PostgreSQL can be found the database tests **fail**; they are never
skipped.

Every database, in tests and anywhere else, is made in three steps, in this order:
`bootstrap.create_database` (as a superuser), `bootstrap.harden_database` (as a superuser
**connected to the new database**: it revokes large-object creation from PUBLIC), then the
migrations as `giving_owner`. The program then logs in as `giving_app`, and the pool refuses
the login if it could get round row security (decision D33).

### scripts/dev-postgres.sh

Starts a cluster in a temporary directory, listening only on `127.0.0.1` on a free port,
with `trust` authentication (reachable only from this machine, fake data only), and prints
the URL to use:

```
scripts/dev-postgres.sh start     # prints: export GIVING_TEST_DATABASE_URL=postgresql://...
eval "$(scripts/dev-postgres.sh start)"
.venv/bin/pytest -q               # reuses the running cluster: faster for repeated runs
scripts/dev-postgres.sh status
scripts/dev-postgres.sh stop      # stops it and deletes the directory
```

**Running as root** (for example in a cloud container): PostgreSQL refuses to run as root,
so the script runs the server as an unprivileged user, `postgres` by default
(`GIVING_PG_USER=someone` to change it). That user must exist; on Debian and Ubuntu the
PostgreSQL package creates it. The script records its state in
`$TMPDIR/giving-dev-postgres.state` (`GIVING_PG_STATE_FILE` to change it).

**With Docker instead:**

```
docker run --rm -d --name giving-pg -e POSTGRES_PASSWORD=dev-only -p 127.0.0.1:5432:5432 postgres:16
export GIVING_TEST_DATABASE_URL=postgresql://postgres:dev-only@127.0.0.1:5432/postgres
```

## Property tests

Hypothesis runs 200 random examples per property by default. CI sets
`HYPOTHESIS_PROFILE=ci`: 2000 examples, derandomized, so a CI failure always reproduces.

## Updating the locked dependencies

Only the libraries allowed in decision D6 may appear in `requirements.in` and
`requirements-dev.in`. pip-tools is used to lock them but is not itself a locked dependency
(decision note 0006). Use exactly this version, so that every lock is made by the same tool:

```
.venv/bin/pip install pip-tools==7.7.0
.venv/bin/pip-compile --generate-hashes --allow-unsafe --strip-extras -o requirements.txt requirements.in
.venv/bin/pip-compile --generate-hashes --allow-unsafe --strip-extras -o requirements-dev.txt requirements-dev.in
```

Run the compile on Python 3.13 so CI and the lock agree. Review every new or changed
package name in the diff.

## Optional pre-commit hooks

`.pre-commit-config.yaml` runs ruff, the format check and mypy from `.venv`. pre-commit is
not a project dependency. Use exactly `pre-commit==4.7.0` (installed outside the project's
virtual environment, for example with `pipx install pre-commit==4.7.0`), then from the
repository root: `pre-commit install --config giving/.pre-commit-config.yaml`.

**These two tools are the only unlocked packages.** A development virtual environment that
has them installed is therefore not byte-for-byte the CI environment; CI (which installs only
the two lock files) is the reference. `scripts/check.sh --fast` also skips bandit, pip-audit
and coverage; run the full `scripts/check.sh` before handing work back.

## Rules to know before changing anything

- `CONTRIBUTING.md`: the definition of done and the rules for AI-written code.
- `database-changes.md`: how to change the schema.
- `src/giving/contracts/` and `migrations/0001_initial.sql` are frozen after Phase 0.
