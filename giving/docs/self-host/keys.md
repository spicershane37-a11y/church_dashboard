# Keys

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

## How the keys fit together

- **Master keys** (`GIVING_MASTER_KEYS`) live only in the program's environment and in two
  password managers. A master key is never used directly: three keys are derived from it, each
  for one purpose only: one wraps each church's data keys, one keys the counters kept across
  churches (sign-in limits), and one gives the **check value** stored in the database.
- Each church has its own **data keys** in the database, wrapped by a master key: a *seal* key
  (locks names, emails, processor keys, authenticator secrets, notes) and an *index* key (lets
  the program find a giver by email without storing the email). A value sealed for one church
  will not open as another.

**Losing every copy of the master keys makes every church's sealed data unreadable, for good**
(S27). Keep two copies with two different people. The weekly `restore-check`
(`backup-restore.md`) opens every sealed value with the keys, so it also proves the keys you hold
are the right ones.

## A wrong master key is refused

The first time the program opens a database with a master key version, it checks that the key
opens every church key wrapped by that version and then stores the version's check value. From
then on every command, and the web process, compares each master key it is given with that value
**before doing anything**, and stops with `error: master key version 1 is not the key this
database was set up with; nothing was done`. If you see that message, take the key from the
password manager again; do not try other keys on the live system.

A **new** version (a key change) wraps nothing yet, so opening the churches' keys proves
nothing about it: the program refuses to start with it until you confirm it by hand, after
checking the setting against the password manager's copy (below, "A new master key"). So a
mistyped new key is never recorded, and cannot wrap a church's new keys.

## Where the commands come from

Every command below is `.venv/bin/python -m giving` followed by the command, run from the `giving/` folder with the
settings of `configure.md` in the environment. `python -m giving status` lists every church's
address (its slug), one per line.

## Rotating a church's seal key

Do it at least once a year, and at once if a key may have been seen.

```sh
.venv/bin/python -m giving rotate-key SLUG
```

It makes a new seal key (from then on everything new is sealed with it, and the step is written
to the church's audit log), then re-seals every value it can, package by package, in small
batches. It prints how many values are still under an older key. If it is interrupted, run

```sh
.venv/bin/python -m giving rotate-key SLUG --resume
```

which only carries on re-sealing; nothing is ever half-written, and a value changed while the
rotation ran is never overwritten. Some values can never be rewritten because their tables are
append-only (permission texts givers agreed to, audit notes, statements): their old keys stay in
the database, retired, for as long as those rows are kept.

## Rotating a church's index key

```sh
.venv/bin/python -m giving rotate-index-key SLUG
```

One transaction: a new index key, every index recomputed, the old key retired. Sign-in requests
made under the old key are dropped (the person asks again).

## A new master key

1. Make a new key (`configure.md`), give it the next number, and add it **in front of** the old
   one: `GIVING_MASTER_KEYS=2:<new>,1:<old>`. Compare the setting character by character
   with the password manager's copy, then record the new version:
   `.venv/bin/python -m giving confirm-master-key 2`. Until then every command and the web
   process refuse to start with it. Then restart **both** the web process and the job
   runner's timer (every process that runs the program reads the setting only at its start).
   New data keys are now wrapped by version 2.
2. For every church (`status` lists them): `.venv/bin/python -m giving rewrap-keys SLUG`. It
   prints how many keys it re-wrapped; run again, it re-wraps none.
3. Only when every church shows `keys re-wrapped: 0`, remove the old key from the setting and
   from the password managers, and restart both again. A church key still wrapped by a version
   you removed makes the next start refuse with the version's number: put the old key back and
   finish step 2.

   **Dropping the lowest version ends every link and sign-in that is out there** (CONFIRM-2
   X8). The program's service key is made from the lowest version it holds, and every
   outstanding token is stored only as a MAC under it. When it changes, these stop working at
   once, everywhere: every session (everyone signs in again); every sign-in link not yet
   used; every **"Stop this change"** link of a change still waiting (the change can then be
   stopped only on the screens, by an officer); every "This is mine" / "This was not me" link
   in a receipt; and the contact address's "Cancel the new officer" link. The counters kept
   across churches (sign-in limits) also start again. So: before step 3, run `status` and,
   for each church, look at **Changes waiting** on its settings page. **Do not drop a version
   while any church has a change waiting**; wait until each has taken effect or been
   cancelled, or tell that church's officers and contact address that their stop links will
   stop working and that they must stop a change on the screens instead. Before removing a
   version, run `retire-master-key VERSION` (with every version still in the environment):
   it refuses the newest version and one still wrapping a church's keys, and for the lowest it
   lists, church by church, the sessions, sign-in links and stop links that will end, and
   refuses while any church has a change open. `--force` tells each such church's officers
   and contact address that earlier links no longer work and that a change is stopped on the
   screens. It changes nothing itself: then remove the version and restart. (DRAFT;
   `fix-integrity-2.md` section 7.)

## After upgrading to this version

Keys wrapped before this version were wrapped with the master key itself. They still open. Run
`rewrap-keys` once for every church to wrap them with the derived wrapping key; from then on the
master key is not used as a cipher key anywhere.

## The processor key

What key to make at the processor, what it lets the program do, and what a stolen one could still
do: `processor-key.md`.
