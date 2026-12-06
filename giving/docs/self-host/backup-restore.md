# Back up and restore

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

**What is true today.** The program makes a complete, checked backup and can restore it into a
new database and check it, each with one command. Nothing runs these on its own: **you** put
`backup` and `restore-check` on timers (below). Nothing in the program stops someone with access
to the backup machine from deleting backups; keep them where the live system cannot delete
them. Name one person who reads the weekly result.

## What a backup holds, and what never goes with it

| Thing | How | Where |
|---|---|---|
| The database | `backup --file FILE` (below), at least daily | a separate machine or service the live system cannot delete from |
| The master keys | by hand, when they change | two password managers held by two different people; **never** with the database backups |
| The settings (without the keys) | a copy of the environment file with `GIVING_MASTER_KEYS` removed | with the runbooks |

A backup holds every church's **sealed** values (names, email addresses, processor keys,
authenticator secrets, notes) as sealed bytes. They open only with the master keys, which are
never in the database and so never in a backup. To read a backup you need the backup **and** the
master keys. A backup with the keys beside it is as dangerous as the live system. A backup
without the keys still shows every gift's amount, fund and dates under a random giver id, the
church profiles in plain text, and processor references: protect it like the database.

## The backup login

Every church table has row-level security that binds even the tables' owner, so a dump made as
`giving_owner` either stops at the first church table or, with `--enable-row-security`,
finishes with **no church rows at all** and still exits 0. The backup therefore uses its own
login, `giving_backup`, which `setup-database` makes when `GIVING_BACKUP_DATABASE_URL` is set:

- it may read every row of every table (`SELECT` and `BYPASSRLS`) and nothing else: it cannot
  write, owns nothing, cannot make roles or databases;
- it cannot take the program's locks (the advisory-lock functions are granted only to the
  program's and the owner's logins), cannot lock a row, and can lock a table only in the mode
  that blocks no read or write; it is read only by default, gives up waiting for a lock after
  5 seconds, is cut off after 10 minutes idle inside a transaction, and may hold 2
  connections. `setup-database` sets all of this, and run again it sets it on a database made
  before these rules;
- the program refuses to run as it (a login that bypasses row security is refused at start);
- only the `backup` command uses it.

**The risk.** Anyone with this password can read the whole database (sealed values stay sealed
without the master keys). Keep it in the password manager, set it only in the environment of
the backup timer, never in the web process's or the job runner's environment. The other way,
a superuser dump, carries the same risk and more (a superuser can change anything), so the
dedicated login is preferred.

To add it to a database made before this login existed, set `GIVING_BACKUP_DATABASE_URL`
(`postgresql://giving_backup:<backup password>@127.0.0.1:5432/giving`) beside the other two
logins and run `setup-database` again **on the same server** with the same passwords (it resets
the passwords of the roles in the URLs to the values given).

## Backing up

```sh
export GIVING_BACKUP_DATABASE_URL='postgresql://giving_backup:<backup password>@127.0.0.1:5432/giving'
.venv/bin/python -m giving backup --file /var/backups/giving/giving-20261206.dump
```

On a timer, name each file by its date, for example
`--file "/var/backups/giving/giving-$(date -u +%Y%m%d).dump"`.

What it does: in one read-only snapshot it counts every table's rows, runs `pg_dump` of that same
snapshot into `<file>.partial` (readable by your account only), reads the file back and counts
each table's rows in it. Only if every table is there with exactly the same count is the file
renamed to its name, and the command prints `checked: every table's rows are in the file` and
exits 0. Otherwise it **deletes** the partial file, prints `FAILED:` with the tables that differ,
and exits 1. It refuses (exit 3) an existing file name and any login that row security binds.

Needs `pg_dump` and `pg_restore` (PostgreSQL 16 client programs) on the `PATH`, or
`GIVING_PG_BIN` set to their folder.

**Check the exit code** in your timer and alert on anything but 0. Keep at least 35 daily
copies (the deposit check looks back about a month) and one per month for seven years (giving
records). Encrypt them at rest.

## The weekly restore check

```sh
export GIVING_ADMIN_DATABASE_URL='postgresql://postgres:<superuser password>@scratch-host:5432/postgres'
.venv/bin/python -m giving restore-check --file /var/backups/giving/giving-20261206.dump
```

Run it every week from a timer, on a scratch PostgreSQL server (or the live server: it makes its
own database and changes nothing else). It:

1. reads the file back and counts each table's rows;
2. makes a **new** database named `giving_restore_check_<random>` (a name that exists is
   refused) and restores into it as the superuser (a table with forced row security can be
   filled only by a role that bypasses it). Missing roles are made with **no login and no
   password**; roles that exist are not touched, so no live password is ever reset;
3. compares every table's row count with the file's;
4. then, acting as `giving_app` under the same row-level security as the program: checks the
   migrations are the program's, the master keys are this database's, every church's audit
   chain verifies, and every sealed value of every church opens with the master keys
   (processor keys are not opened here: only the processor part of the program opens them,
   and each opening is recorded);
5. drops the scratch database (`--keep` keeps it) and prints `result: ok` (exit 0) or each
   `PROBLEM:` (exit 1).

It needs the real master keys (`GIVING_MASTER_KEYS`) in its environment, on that machine only.
Write down the date, who read the result, and the result. A restore that has not been checked
is not a backup.

## Getting a copy back after a loss

1. Turn giving off for every church (`off-switches.md`) if the live system is still up.
2. Restore the latest good backup into a **new** database:

   ```sh
   .venv/bin/python -m giving restore --file /var/backups/giving/giving-20261206.dump --database giving_restored
   ```

   It refuses a database name that exists, checks every table's row count, and removes the new
   database if anything fails. It restores under the name `<name>_restoring` and gives the
   database its name only when it is complete and checked, so the name never holds a half-made
   copy; if the restore is killed part-way, run the same command again: it removes the
   half-made `_restoring` database first. Roles it had to make have no login.
3. Give the roles their passwords on that server. If the server is new, run `setup-database`
   there with the three URLs naming the new database (it sets the passwords and migrates). If
   the roles already exist on that server with the right passwords, there is nothing to do.
   Never run `setup-database` against a server with passwords other than its own.
4. Point `GIVING_DATABASE_URL` (and the owner and backup URLs) at the restored database. Run
   `migrate`, then `health`, `verify-audit` and `checks`.
5. Run `run-job events_catch_up` and `run-job payouts`: the processor holds what happened since
   the backup, and the catch-up records it. `checks` must list no `events_catch_up` failure.
6. Turn giving back on. Tell the churches what happened and for how long.
