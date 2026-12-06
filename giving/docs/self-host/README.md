# Running your own copy

**Status: written for this build, not yet tried by a fresh reader (Phase 3 R4).** Nothing
here is ready for real money. There is no live processor key, no deployment and no email to
anyone real in this build; the guide says what a real copy will need, and marks what is not
built yet.

This guide is for the person who runs the program for one church or several (the
*operator*). It does not need a programmer, but it does need someone comfortable with a
terminal, a database and a password manager. Church volunteers use the runbooks in
`../runbooks/` instead.

| Page | What it covers |
|---|---|
| [install.md](install.md) | What you need, the database, the first church |
| [configure.md](configure.md) | Every setting, what it means, what is refused |
| [run.md](run.md) | The command line, the jobs and how often they run, health |
| [backup-restore.md](backup-restore.md) | Backups, the weekly restore test, getting a copy back |
| [upgrade.md](upgrade.md) | Installing a new release safely |
| [keys.md](keys.md) | The master key, rotating a church's keys, losing a key |
| [off-switches.md](off-switches.md) | Turning giving, recurring charges or mail off |
| [alerts.md](alerts.md) | What to do when an alert arrives |

## Rules that do not bend

1. The program logs in to the database as `giving_app`, which owns nothing and cannot get
   round row-level security. It refuses to start as anything stronger.
2. The master keys are kept outside the database and outside backups of the database. Lose
   them and every church's sealed data (names, emails, processor keys) is gone for good.
3. The operator has no web login. Everything the operator does is a command, and each one
   that touches a church is written to that church's own audit log.
4. There is no setting that turns a security check off. If something is refused, find out
   why; do not look for a way round it.
