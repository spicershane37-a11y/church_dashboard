# Security model, in plain words

**Status:** a first version written with the foundations. It describes what the design
does; most of it is not built yet, and none of it has been independently reviewed.

## What we promise, and what we do not

We will say: the code is open; what was reviewed, by whom and when; what the operator can
and cannot see; that it has not been formally certified. We will not say "bank-level
security", "fully audited" or "nobody can ever see your giving".

## Money

- The church is the merchant on its own Stripe account. Money never passes through this
  program or anyone running it.
- The program refuses a full-power Stripe key. It accepts only a restricted key, and proves
  that the key cannot refund, pay out, transfer or change the bank account before a church
  can go live. The database refuses to mark an account active otherwise.
- Refunds are made by a church officer in Stripe's own dashboard, never by this program.

## Keeping churches apart

The database itself keeps each church's records apart (see `architecture.md`). If the
program forgets to say which church it is working for, the database shows nothing.

**What separation does not hide (accepted, review L4):** the program's database login can
see PostgreSQL's own statistics, which count the rows in each table across all churches
(for example "40,000 gifts in total"). It cannot see any row, any value, or which church a
count belongs to. Per-column statistics, which could show values, are hidden from it.

## Blind by default

- Staff and leaders see totals, not who gave what. A total from fewer than three givers is
  hidden. Each church can change these defaults in its policy.
- A named giving steward can open one giver's record to fix a problem, must type a reason,
  and every look is recorded in a log that the program cannot change or delete.
- Blind does not mean the records do not exist: the church must be able to answer a giver,
  the IRS, an auditor or a court.
- **The Stripe dashboard is a hole in "blind":** anyone with a login to the church's Stripe
  account can see every giver and amount. Churches should keep very few Stripe logins.

## What is stored, and how

- Card and bank numbers: never. Only Stripe's reference, the brand, the last four digits,
  and whether a card is debit or credit.
- Givers' names and emails: sealed (encrypted) with a key that belongs to that church, which
  is itself locked by a master key held outside the database. A sealed value copied to
  another church will not open. Looking a giver up by email uses a keyed scramble of the
  email that cannot be turned back.
- Stripe keys and webhook secrets: sealed the same way.
- Webhook messages: only the event id, type and object reference; never the body.
- Sign-in links and sessions: only a hash of the token. Authenticator codes work once.
- The wording each giver agreed to (which names them and their bank): sealed, with its
  fingerprint. A bank's name: sealed.
- Reasons ("why did the steward look?"): a code from a fixed list; anything a person typed
  is sealed. The record of who did what holds ids and codes, never names or sentences.
- A stolen copy of the database should show no usable keys and no names.

## What the operator can and cannot see

The operator of a shared service **cannot be fully blind**: to run recurring gifts the
service must unlock each church's key, and to send statements it must unlock names. The
honest target: nothing readable in a stolen database or in logs; no standing access to live
data; every emergency access recorded in the affected church's own log and the church told.
Whoever controls what code runs could still read. A church that cannot accept that should
run its own copy.

What the operator could hand over if legally required will be listed here, exactly, before
the shared service exists (ENGINEERING-STANDARDS S16). Not yet written.

## Reporting a problem

See `../SECURITY.md`.
