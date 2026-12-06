# Keys

## How the keys fit together

- **Master keys** (`GIVING_MASTER_KEYS`) live only in the program's environment and in two
  password managers. They wrap each church's data keys.
- Each church has its own **data keys** in the database, wrapped by a master key: a *seal*
  key (locks names, emails, processor keys, authenticator secrets, notes) and an *index* key
  (lets the program find a giver by email without storing the email). A value sealed for one
  church will not open as another.

**Losing every copy of the master keys makes every church's sealed data unreadable, for
good** (S27). Keep two copies with two different people. Rehearse getting the key back once
a year (the weekly restore test in `backup-restore.md` already uses it).

## Rotating a church's seal key

Do it at least once a year, and at once if a key may have been seen.

```sh
python -m giving rotate-key SLUG
```

It makes a new seal key (from then on everything new is sealed with it, and the step is
written to the church's audit log), then re-seals every value it can, package by package,
in small batches. It prints how many values are still under an older key. If it is
interrupted, run

```sh
python -m giving rotate-key SLUG --resume
```

which only carries on re-sealing; nothing is ever half-written, and a value changed while
the rotation ran is never overwritten. Some values can never be rewritten because their
tables are append-only (permission texts givers agreed to, audit notes, statements): their
old keys stay in the database, retired, for as long as those rows are kept.

## Rotating a church's index key

```sh
python -m giving rotate-index-key SLUG
```

One transaction: a new index key, every index recomputed, the old key retired. Sign-in
requests made under the old key are dropped (the person asks again).

## A new master key

1. Make a new key (`configure.md`), give it the next number, and add it **in front of** the
   old one: `GIVING_MASTER_KEYS=2:<new>,1:<old>`. Restart. New data keys are now wrapped by
   version 2.
2. For every church: `python -m giving rewrap-keys SLUG`. It prints how many keys it
   re-wrapped; run again, it re-wraps none.
3. Only when every church shows `keys re-wrapped: 0`, remove the old key from the setting
   and from the password managers. Dropping the lowest version also resets the counters
   kept across churches (sign-in limits), which is harmless.
