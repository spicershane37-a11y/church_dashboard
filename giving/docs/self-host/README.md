# Running your own copy

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

**Status.** Written for this build and followed from nothing by the hardening builders (see
`../build-notes/hardening/fix-B.md`); not yet tried by a volunteer outside the project. The
program refuses live processor keys, sends no real email (each one is written to a file you
pass on by hand), and has run only against a pretend processor. To try it with pretend money,
start with `trial.md`.

This guide is for the person who runs the program for one church or several (the
*operator*). It does not need a programmer, but it does need someone comfortable with a
terminal, a database and a password manager. Church volunteers use the runbooks in
`../runbooks/` instead.

| Page | What it covers |
|---|---|
| [trial.md](trial.md) | Practice mode: everything with pretend money, step by step |
| [install.md](install.md) | What you need, the settings, the database, the first church |
| [configure.md](configure.md) | Every setting, what it means, what is refused |
| [run.md](run.md) | The command line, the jobs and how often they run, health |
| [backup-restore.md](backup-restore.md) | Backups, the weekly restore check, getting a copy back |
| [upgrade.md](upgrade.md) | Installing a new release safely |
| [keys.md](keys.md) | The master key, rotating a church's keys, losing a key |
| [processor-key.md](processor-key.md) | The restricted key to make at the processor, and what a stolen one could do |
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
