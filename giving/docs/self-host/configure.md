# Configure

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

The program reads its settings from environment variables, all starting `GIVING_`. They are
checked before anything starts; a wrong one stops the program with a message that names the
setting, never its value. An unknown `GIVING_` variable is refused too, so a misspelt name
cannot quietly leave a default in place. Nothing secret is ever printed.

| Setting | Needed | What it is |
|---|---|---|
| `GIVING_ENVIRONMENT` | yes | `production`; `trial` for practice mode with pretend money (`trial.md`); `development` or `test` for programmers |
| `GIVING_DATABASE_URL` | yes | `postgresql://giving_app:...@host:port/db`: the program's login |
| `GIVING_OWNER_DATABASE_URL` | for `setup-database` and `migrate` | the `giving_owner` login; only migrations use it. Leave it out of the running program's environment |
| `GIVING_ADMIN_DATABASE_URL` | for `setup-database`, `restore`, `restore-check` | a superuser login; unset it afterwards |
| `GIVING_BACKUP_DATABASE_URL` | for `setup-database` (to make the login) and `backup` | the read-only `giving_backup` login (`backup-restore.md`). Only in the backup timer's environment |
| `GIVING_OPERATOR_EMAIL` | for `create-church` | your own email address, the operator's. `create-church` refuses this exact address as a church's contact address (a guard against a slip, not a protection: any other address of yours passes). The contact address is the one place outside the officers that is always told of a change of where the gifts go, so the church must give you one that someone at the church reads |
| `GIVING_PG_BIN` | no | the folder holding `pg_dump` and `pg_restore`, when they are not on the `PATH` |
| `GIVING_POOL_MIN_SIZE`, `GIVING_POOL_MAX_SIZE` | no | database connections (default 1 and 10). The program uses at least two per job runner and two per web request handled at once |
| `GIVING_MASTER_KEYS` | yes | the key vault's master keys: `1:<base64 of 32 random bytes>`, or several, `2:...,1:...`; the highest number wraps new keys. See `keys.md` |
| `GIVING_PUBLIC_BASE_URL` | yes | the address people use, `https://` and a host with no path and no trailing `/`, for example `https://giving.example.test`. Every form must come from this origin |
| `GIVING_WEB_THREADS` | no | requests the web process handles at once (default 40). Its pool holds at least two connections for each |
| `GIVING_JOB_WORKERS` | no | jobs sharing the web process's pool (default 0: the job runner is its own process) |
| `GIVING_MAIL_FILE` | no | an absolute path: where this build's console mail sender writes each email. Without it the text of each email is discarded (it is still recorded as sent) |

## Things that are refused on purpose

- A database login that is a superuser, can bypass row security, can make roles or
  databases, owns anything, belongs to another role or carries stored settings. (So the backup
  login can never be the program's login.)
- A public address that is not plain `https://` with a host and nothing after it.
- Master keys that are not valid (wrong length, repeated version, not base64), and master keys
  that are not this database's: every command and the web process compare each master key with
  the check value stored when the database first saw it, and refuse a different one before
  doing anything (`keys.md`).
- Any live processor key, of any kind, and any account in live mode: this version is not ready
  for real money (ADR 0041). No setting changes that.
- In practice mode (`trial`), any real processor; outside it, the pretend processor. A database
  first opened in practice mode is never opened by a real program, and the reverse.
- A mail file that other accounts can read.
- The processor library's debug log (`STRIPE_LOG`): it would write request bodies.

## Making a master key

On the machine that will run the program, with nobody watching the screen:

```sh
.venv/bin/python -c 'import base64, secrets; print("1:" + base64.b64encode(secrets.token_bytes(32)).decode())'
```

Put the output straight into the password manager and into the program's environment file
(readable only by the account that runs the program). It must never be in the repository, in a
backup of the database, in a chat or in an email. `keys.md` says how to keep two copies safely.

## The mail file

In this build no email leaves the machine (decision D21): each one is written to
`GIVING_MAIL_FILE`. An email's text can hold a giver's name or a sign-in link that works for 15
minutes, so the program creates the file readable and writable by its own account only (`0600`)
and refuses to write to one that others can read. Never make it the program's log and never
show it on a shared screen.

**What this means for the churches.** Until a real email sender exists, "the officers are told"
and "the church is told" mean a line in this file, on your machine: you must pass each email on
by hand, or nobody reads it. This includes sign-in links, alerts and the notices of anything the
operator did.
