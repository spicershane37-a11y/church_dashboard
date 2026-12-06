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

**How long.** The whole suite takes about 20 minutes on a laptop-class machine (more with
coverage). It sits near one third for ten minutes or more: that is an exhaustive check of who
may see which deposit (`tests/property/authz/`), not a hang.

## Run the app on your machine

The program runs from `src/` (no package is installed), so set `PYTHONPATH=src`. With a
throwaway PostgreSQL (`scripts/dev-postgres.sh start` prints its superuser URL; use its
host and port below):

```
export PYTHONPATH=src GIVING_ENVIRONMENT=development
export GIVING_ADMIN_DATABASE_URL='postgresql://postgres@127.0.0.1:<port>/postgres'
export GIVING_OWNER_DATABASE_URL='postgresql://giving_owner:dev-owner-FAKE@127.0.0.1:<port>/giving_dev'
export GIVING_DATABASE_URL='postgresql://giving_app:dev-app-FAKE@127.0.0.1:<port>/giving_dev'
export GIVING_MASTER_KEYS="$(.venv/bin/python -c 'import base64, secrets; print("1:" + base64.b64encode(secrets.token_bytes(32)).decode())')"
export GIVING_PUBLIC_BASE_URL='https://localhost:8443'
export GIVING_MAIL_FILE=/tmp/giving-dev-mail.txt   # emails land here (outside the repository)
export GIVING_OPERATOR_EMAIL='operator@example.test'   # create-church refuses it as a contact
.venv/bin/python -m giving setup-database     # roles, database, hardening, migrations
unset GIVING_ADMIN_DATABASE_URL
.venv/bin/python -m giving create-church test-church --name 'Test Church' --time-zone America/New_York --contact-email 'board@example.test'
.venv/bin/python -m giving invite-officer test-church --name 'Test Officer 001' --email officer001@example.test
.venv/bin/python -m giving serve --host 127.0.0.1 --port 8000
.venv/bin/python -m giving run-due            # in another terminal, as often as you like
.venv/bin/python -m giving health
```

`/health` and `/ready` answer over plain HTTP, but the sign-in and session cookies are
`Secure`: to click through the screens, put a local HTTPS proxy on `localhost:8443` in front
of port 8000 (any you trust), or use the test client as `tests/web/support.py` does. A
development database has no processor of its own: to click through giving with pretend money,
use practice mode instead (`GIVING_ENVIRONMENT=trial` on a database of its own;
`docs/self-host/trial.md`). A database first opened in one mode refuses the other. These commands were run as written at the join of I1-web and I1-ops
(`docs/build-notes/join-web-ops.md`).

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
`$TMPDIR/giving-dev-postgres.state` (`GIVING_PG_STATE_FILE` to change it). On a shared
machine another person's state file may already be there: `start` then refuses, so point
`GIVING_PG_STATE_FILE` at a file of your own. The port is chosen free each time; to use a
fixed one, start your own server and set `GIVING_TEST_DATABASE_URL` instead.

**Leftovers and shared roles.** An interrupted run can leave a `giving_test_*` database behind;
drop it by hand (`dropdb`). The tests reset the passwords of the cluster-wide roles
`giving_owner`, `giving_app` and `giving_backup`: never point the tests at a server that also
holds a database you care about, even a development one.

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
