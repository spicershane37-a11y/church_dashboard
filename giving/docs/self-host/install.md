# Install

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

To try the program with pretend money first, follow `trial.md` instead; it uses the same steps
with `GIVING_ENVIRONMENT=trial`.

## What you need

- A Linux machine you control, with **Python 3.13** and **PostgreSQL 16** (server, and the
  client programs `pg_dump` and `pg_restore` for backups).
- A password manager for five things: the three database passwords (owner, program, backup),
  the PostgreSQL superuser password, and the master key.
- A second, separate place for backups (see `backup-restore.md`).
- No transaction-mode connection pooler (such as PgBouncer in transaction mode) between the
  program and the database: the jobs hold locks on a connection for a whole run.

## 1. Get the code and its locked packages

The code is published as a git repository.

> **TO BE SET BY THE MAINTAINER BEFORE PUBLISHING:** the repository address, the release
> tags, and how to check a release (a signed tag or a checksum file). Until then there is no
> release to check, and you get the code from whoever gave you access.

```sh
cd giving
python3 -m venv .venv
.venv/bin/pip install --require-hashes --no-deps -r requirements.txt
```

`--require-hashes` refuses any package whose fingerprint differs from the lock file.

The program is run from its source folder; nothing is installed as a package. Every command in
these guides is run from the `giving/` folder with `PYTHONPATH=src` set (`export
PYTHONPATH=src`, or `Environment=PYTHONPATH=src` in a systemd unit whose working directory is
`giving/`). Without it, `python -m giving` answers "No module named giving".

## 2. Configure

Every command reads its settings from the environment and checks them all before doing
anything. Set **all** of these first (each is explained in `configure.md`):

```sh
export PYTHONPATH=src GIVING_ENVIRONMENT=production
export GIVING_ADMIN_DATABASE_URL='postgresql://postgres:<superuser password>@127.0.0.1:5432/postgres'
export GIVING_OWNER_DATABASE_URL='postgresql://giving_owner:<owner password>@127.0.0.1:5432/giving'
export GIVING_DATABASE_URL='postgresql://giving_app:<app password>@127.0.0.1:5432/giving'
export GIVING_BACKUP_DATABASE_URL='postgresql://giving_backup:<backup password>@127.0.0.1:5432/giving'
export GIVING_MASTER_KEYS='1:<the key you made: configure.md, "Making a master key">'
export GIVING_PUBLIC_BASE_URL='https://giving.example.test'
export GIVING_MAIL_FILE=/var/lib/giving/mail.txt
export GIVING_OPERATOR_EMAIL='operator@example.test'   # your own address: configure.md
```

`setup-database` needs every one of them except the mail file and your own address; it reports
a missing one by name. `create-church` needs `GIVING_OPERATOR_EMAIL`: it refuses to make a
church whose contact address is that exact address. This only catches a slip of the keyboard;
it is not a protection (any other address of yours passes). The protection is that the
church gives you an address someone at the church reads.

## 3. Make the database (once)

```sh
.venv/bin/python -m giving setup-database
```

It does, in order:

1. **Roles.** `giving_owner` (owns the tables; used only to apply migrations), `giving_app`
   (the running program) and, with `GIVING_BACKUP_DATABASE_URL` set, `giving_backup` (reads
   everything, writes nothing; used only by `backup`). It makes them, or **resets their
   passwords** to the ones in the URLs: run it only against the server it is meant for.
2. **The database** named in the URLs, owned by `giving_owner`, then **hardened** (large
   objects switched off for everyone; row security cannot cover them).
3. **The migrations**, applied as `giving_owner`, then the backup login's read rights.

It prints the migrations applied and whether the backup login was made. Then:

```sh
unset GIVING_ADMIN_DATABASE_URL GIVING_OWNER_DATABASE_URL GIVING_BACKUP_DATABASE_URL
```

Nothing else needs a superuser. The owner login is needed again only by `migrate` (every
upgrade), and the backup login only by the backup timer: keep both out of the environment of the
web process and the job runner. The first command that opens the database records a check value
for each master key (`keys.md`): from then on a wrong master key is refused before anything is
done.

Then check:

```sh
.venv/bin/python -m giving health
```

It must say `database: ok` and `migrations: current`. It says `ready: NO` (and exits 1) until
the jobs have run once, because every job is overdue: that is expected now.

## 4. The first church

```sh
.venv/bin/python -m giving create-church test-church --name 'Test Church' --time-zone America/New_York --contact-email 'board@example.test'
.venv/bin/python -m giving invite-officer test-church --name 'First Officer' --email 'officer@example.test'
```

The first command prints the church's id; the church is `pending`. Its **contact address** is
required: every change of where the church's gifts go, of its officers or of this address is
always emailed there, with a link that stops it. Use an address of the church that someone
other than its officers reads (a board member), never yours. The second command invites the
church's first officer (their name and address are sealed at once; the command prints an id,
when the role takes effect, the officer's sign-in address, and who was emailed: for a new
church's first officer, nobody). It works only while the church has no officer account at all;
after that, officers invite officers.

**Words for the shell history.** The officer's name and address passed on the command line stay
in your shell's history. Clear that line afterwards (`history -d`) or start the command with a
space where your shell is set to skip those.

With the web process running (section 5), tell the officer, by a channel you trust, the address
where church users sign in:

    https://<your public address>/c/<church address>/church/sign-in

for example `https://giving.example.test/c/test-church/church/sign-in`. (The address without
`/church` is the givers' sign-in, which is a different page.) The officer:

1. asks for a sign-in link there and opens it from their email (the link works for 15 minutes);
2. sets up an authenticator app with the key the page shows, and enters a code;
3. fills in the rest of the church's profile on the settings screen. The contact address is
   already the one `create-church` was given; leave it as it is (a different one here is a
   change that waits 7 days, the old address emailed with a link that stops it);
4. adds a fund;
5. connects the processor account in three steps on the settings screen (`processor-key.md`
   says which key to make: a restricted **test** key in this version);
6. invites a **second officer** on the People screen (`runbooks/officer-changing.md`): a
   church must never be left with one, and every privacy change needs a second officer;
7. opens the church for giving on the settings screen ("Open the church for giving");
8. turns **Giving** on: on the **Off switches** screen, choose *On* under "Giving" and press
   "Save the switches". A new church's giving is off until then, and its give page says
   "Online giving is not available right now".

## 5. Start the web process and the jobs

See `run.md`. In short: run the web process (`python -m giving serve`, never `uvicorn`
directly: `run.md` says why) behind your HTTPS proxy, and run `python -m giving run-due` every
minute from a timer (systemd or cron); it runs each job only when it is due. After the first
round `health` says `ready: yes`.
