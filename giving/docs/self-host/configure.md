# Configure

The program reads its settings from environment variables, all starting `GIVING_`. They are
checked before anything starts; a wrong one stops the program with a message that names the
setting, never its value. An unknown `GIVING_` variable is refused too, so a misspelt name
cannot quietly leave a default in place. Nothing secret is ever printed.

| Setting | Needed | What it is |
|---|---|---|
| `GIVING_ENVIRONMENT` | yes | `production`, `development` or `test` |
| `GIVING_DATABASE_URL` | yes | `postgresql://giving_app:...@host:port/db`: the program's login |
| `GIVING_OWNER_DATABASE_URL` | for `migrate` | the `giving_owner` login; only migrations use it. Leave it out of the running program's environment |
| `GIVING_ADMIN_DATABASE_URL` | for `setup-database` | a superuser login, used once to make the roles and the database; unset it afterwards |
| `GIVING_POOL_MIN_SIZE`, `GIVING_POOL_MAX_SIZE` | no | database connections (default 1 and 10). The program uses at least two per job runner and two per web request handled at once |
| `GIVING_MASTER_KEYS` | yes | the key vault's master keys: `1:<base64 of 32 random bytes>`, or several, `1:...,2:...`; the highest number wraps new keys. See `keys.md` |
| `GIVING_PUBLIC_BASE_URL` | yes | the address people use, `https://` and a host with no path and no trailing `/`, for example `https://giving.example.test`. Every form must come from this origin |
| `GIVING_WEB_THREADS` | no | requests the web process handles at once (default 40). Its pool holds at least two connections for each |
| `GIVING_JOB_WORKERS` | no | jobs sharing the web process's pool (default 0: the job runner is its own process) |
| `GIVING_MAIL_FILE` | no | an absolute path: where this build's console mail sender writes each email. Without it the text of each email is discarded (it is still recorded as sent) |

## Things that are refused on purpose

- A database login that is a superuser, can bypass row security, can make roles or
  databases, owns anything, belongs to another role or carries stored settings.
- A public address that is not plain `https://` with a host and nothing after it.
- Master keys that are not valid (wrong length, repeated version, not base64).
- The processor library's debug log (`STRIPE_LOG`): it would write request bodies.

## Making a master key

On the machine that will run the program, with nobody watching the screen:

```sh
.venv/bin/python -c 'import base64, secrets; print("1:" + base64.b64encode(secrets.token_bytes(32)).decode())'
```

Put the output straight into the password manager and into the program's environment file
(readable only by the account that runs the program). It must never be in the repository,
in a backup of the database, in a chat or in an email. `keys.md` says how to keep two
copies safely.

## The mail file

In this build no email leaves the machine (decision D21): each one is written to
`GIVING_MAIL_FILE`. An email's text can hold a giver's name or a sign-in link, so protect
the file like the database: readable only by the account that runs the program, never the
program's log, never shown on a shared screen.
