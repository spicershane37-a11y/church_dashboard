# Install

## What you need

- A Linux machine you control, with **Python 3.13** and **PostgreSQL 16**.
- A password manager for three things: the two database passwords and the master key.
- A second, separate place for backups (see `backup-restore.md`).
- No transaction-mode connection pooler (such as PgBouncer in transaction mode) between the
  program and the database: the jobs hold locks on a connection for a whole run.

## 1. Get the code and its locked packages

```sh
cd giving
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt
```

`--require-hashes` refuses any package whose fingerprint differs from the lock file.

The program is run from its source folder; nothing is installed as a package. Every
command in these guides is run from the `giving/` folder with `PYTHONPATH=src` set
(`export PYTHONPATH=src`, or `Environment=PYTHONPATH=src` in a systemd unit whose working
directory is `giving/`). Without it, `python -m giving` answers "No module named giving".

## 2. Make the database (once, as a PostgreSQL superuser)

Every database is made in three steps, in this order:

1. **Roles.** Two logins: `giving_owner` (owns the tables; used only to apply migrations)
   and `giving_app` (the running program). Choose a long random password for each and keep
   them in the password manager.
2. **The database**, owned by `giving_owner`, then **hardened** (large objects switched
   off for everyone; row security cannot cover them).
3. **The migrations**, applied as `giving_owner`.

Steps 1 and 2:

```sh
export GIVING_ADMIN_DATABASE_URL='postgresql://postgres:<superuser password>@127.0.0.1:5432/postgres'
export GIVING_OWNER_DATABASE_URL='postgresql://giving_owner:<owner password>@127.0.0.1:5432/giving'
export GIVING_DATABASE_URL='postgresql://giving_app:<app password>@127.0.0.1:5432/giving'
.venv/bin/python -m giving setup-database
```

`setup-database` makes (or resets) the two roles with the passwords in the two URLs,
creates the database named in them, hardens it and applies every migration. Unset
`GIVING_ADMIN_DATABASE_URL` afterwards: nothing else needs a superuser.

Step 3 on its own (every upgrade does this):

```sh
.venv/bin/python -m giving migrate
```

## 3. Configure

Set the variables in `configure.md`. Then check:

```sh
.venv/bin/python -m giving health
```

It must say `ready: yes`. Every job is `overdue` until the jobs have run once.

## 4. The first church

```sh
.venv/bin/python -m giving create-church test-church --name 'Test Church' --time-zone America/New_York
.venv/bin/python -m giving invite-officer test-church --name 'First Officer' --email 'officer@example.test'
```

The first command prints the church's id; the church is `pending`. The second invites its
first officer (their name and address are sealed at once; the command prints only an id).
The officer then asks for a sign-in link on the church's page, enrols an authenticator app,
fills in the church's profile, connects the processor account (three steps on the settings
screen), opens the church for giving there, and checks the switches on the "Off switches"
screen. The web process must be running for that (`run.md`, "The web process").

**Words for the shell history.** The officer's name and address passed on the command line
stay in your shell's history. Clear that line afterwards (`history -d`) or start the
command with a space where your shell is set to skip those.

## 5. Start the web process and the jobs

See `run.md`. In short: run the web process (`python -m giving serve`, never
`uvicorn` directly: `run.md` says why, behind your HTTPS proxy), and run `python -m giving run-due` every minute from a timer
(systemd or cron); it runs each job only when it is due.
