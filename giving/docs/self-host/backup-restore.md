# Back up and restore

**Standard S26:** backups are restored automatically every week into a scratch system and
checked; someone is named as responsible; backups cannot be deleted from the live system.

## What to back up, and what never to put with it

| Thing | How | Where |
|---|---|---|
| The database | `pg_dump --format=custom` as `giving_owner`, at least daily | a separate machine or service the live system cannot delete from |
| The master keys | by hand, when they change | two password managers held by two different people; **never** with the database backups |
| The settings (without the keys) | a copy of the environment file with `GIVING_MASTER_KEYS` removed | with the runbooks |

A database backup without the master keys shows no names, no emails and no processor keys:
that is the point. A backup **with** the keys beside it is as dangerous as the live system.

## Backing up

```sh
pg_dump --format=custom --file=giving-$(date -u +%Y%m%d).dump \
  'postgresql://giving_owner:<owner password>@127.0.0.1:5432/giving'
```

Keep at least 35 daily copies (the deposit check looks back about a month) and one per month
for seven years (giving records). Encrypt them at rest.

## The weekly restore test

Every week, on a scratch machine:

1. Make empty roles and a database there (`setup-database` with scratch passwords, but do
   **not** let it migrate: restore instead), then
   `pg_restore --no-owner --role=giving_owner --dbname=<scratch url> giving-<date>.dump`.
2. Set the scratch copy's `GIVING_MASTER_KEYS` to the real keys (from the password manager,
   on that machine only) and run `python -m giving health`, `verify-audit` and `checks`.
3. Write down the date, who did it and the three results. Destroy the scratch copy.

A restore that has not been tested is not a backup.

## Getting a copy back after a loss

1. Turn giving off for every church (`off-switches.md`) if the live system is still up.
2. Restore the latest good backup into a fresh database (step 1 above, on the real machine).
3. Run `migrate` (a no-op unless the backup predates the program), then `health`,
   `verify-audit` and `checks`.
4. Run `run-job events_catch_up` and `run-job payouts`: the processor holds what happened
   since the backup, and the catch-up records it.
5. Turn giving back on. Tell the churches what happened and for how long.
