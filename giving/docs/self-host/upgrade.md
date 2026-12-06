# Upgrade

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

Every release says in `CHANGELOG.md` what changed. The project's rule for contributors is that a
database change must be safe to apply while the previous release is still running
(ENGINEERING-STANDARDS 3.3 item 11). That is a rule each change is reviewed against, not a
tested promise; read the release notes for anything that says otherwise.

1. Read the release notes. If they mention a security fix, upgrade the same day.
2. Take a backup and check it: `backup`, then `restore-check` on it (`backup-restore.md`).
3. Install the new code beside the old one and its locked packages
   (`pip install --require-hashes --no-deps -r requirements.txt`).
4. Apply the migrations with the **new** code and the owner login:
   `.venv/bin/python -m giving migrate`. The runner stops and changes nothing if an applied
   migration file was edited or is missing.
5. Stop the timer that runs `run-due`, switch to the new code, restart the web process, start
   the timer again.
6. `.venv/bin/python -m giving health` must say `database: ok` and `migrations: current`.
   After the next run of the timer it must say `ready: yes` (no job failing or overdue);
   `checks` should look as it did before.
7. If the release notes say so (this one does: `keys.md`, "After upgrading to this version"),
   run `rewrap-keys` for every church.

If step 4 fails, nothing was changed (each migration runs in one transaction): keep running the
old release and report the message. Never edit a migration file to make it apply.

## Upgrading to migration 0012 (the confirming review's fixes)

Migration 0012 is **not** safe while the previous release runs: stop the web process and the
timer before step 4, and start them only on the new code. Then:

- run `setup-database` once more, with the URLs in use now and the superuser login (it sets
  each login's password to the one in its URL, so use the ones in use): it takes the
  program's locks away from every other login and limits the backup login
  (`backup-restore.md`);
- every sign-in link and session made before the upgrade stops working (they are now stored
  under a key the key vault holds): everyone signs in again;
- set `GIVING_OPERATOR_EMAIL` (`configure.md`) before the next `create-church`;
- accounts already in use keep taking gifts (the migration lists them); every later change of
  account goes through the new rules (`runbooks/change-the-account.md`).

## Upgrading to migration 0013 (the integrity round, DRAFT)

Migration 0013 is **not** safe while the previous release runs: stop the web process and the
timer before step 4, and start them only on the new code. Before starting them, for every
church (`status` lists them), with the master keys in the environment:

    .venv/bin/python -m giving upgrade-integrity SLUG

It gives the rows that exist now their keyed MACs (it trusts the database as it stands at that
moment: run it straight after `migrate`), seals every older value again bound to its row, and
writes `operator.access` to the church's record. It prints what it sealed; a row whose older
MAC does not check is named as `REFUSED` and the command exits 1: do not start the program for
that church until you know why (`runbooks/something-looks-wrong.md`). Sessions and sign-in
links made before the upgrade stop working: everyone signs in again. Run again, it seals
nothing.

