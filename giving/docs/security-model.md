# Security model, in plain words

**Status:** describes what the program does now. Everything here is built and tested against a
pretend processor only; none of it has been independently reviewed, and nothing has run
against real Stripe. Not ready for real money: an outside human review (Gate A) comes first.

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
- In this version every live key and every account in live mode is refused (ADR 0041). The
  probe and the refusals have been tested only against imitations of Stripe's answers.
- What the key may do, and what a stolen key could still do (charge saved methods to the
  church's account, read names on Stripe's pages): `self-host/processor-key.md`.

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
- Totals count money that has reached the church's bank, each month by the deposits dated
  in it. A bank deposit's amount is on the church's bank statement anyway, so a deposit
  holding one gift tells that gift's amount (less the fee). This is inherent and accepted.
- A deposit that also holds a payment that is no gift (for example a giver who paid twice)
  is counted in no total until the steward explains that payment. Only the steward can, with
  a reason, and it is recorded; officers see only that the deposit has something to explain.
  Once it is explained, the deposit's gifts are counted, and the bank amount less those
  gifts tells the size of the extra payment (less the fee). Accepted by the lead (build
  notes, fix round 3, item 4).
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
- A stolen copy of the database should show no usable keys and no names. It still shows each
  pseudonymous giver's gifts (amounts, funds, dates), the church profiles and the processor's
  references.
- Master keys are never used directly: wrapping, the cross-church counters and the key check
  each use a key derived under its own label. A wrong master key is refused before anything is
  done (`self-host/keys.md`).
- Backups hold the sealed values sealed; reading them needs the master keys, kept apart. The
  backup login can read every row and write nothing (`self-host/backup-restore.md`).

## Sign-in links (for the outside reviewer)

**What is built.** A giver signs in with a link we email; a church user needs the link and
an authenticator code, always. The link's token is 32 random bytes; we store only its hash.
It works once and for 15 minutes. Opening the link does nothing by itself: the page it opens
shows a button, and only pressing that button (a form posted to us, with the token in the
form) signs the person in. So a mail scanner or a link preview that fetches the address does
not use the link up and does not sign anyone in. Asking for a link does the same work
whether or not the email is known, and links are limited per email and per network address.

**Why the token is still in the address.** Taking it out of the address entirely needs either
a part after `#` read by a script (our pages run no script: the content policy forbids it) or
a short code the person types (a different sign-in design). The lead decided to keep the
link as it is (fix round 3, item 5). What keeps the address from spreading:

- the program never writes the address of a request to its logs: our own request line names
  only the route's pattern, and the program **refuses to start** if the web server's access
  log would still write (`giving.web.serve`, `create_app`; build notes fix round 2, D4);
- every page is sent with `Referrer-Policy: no-referrer`, so the browser does not pass the
  address on to any other site, and with `Cache-Control: no-store`, so it is not kept in a
  shared cache;
- the token works once and for 15 minutes, and only through the posted form.

**What remains (residual risk, accepted).** The address, with the token, can still be seen:

- in the person's own email and browser history, on their device;
- by anything between the person and us that records full addresses: a proxy or load
  balancer **in front of** the program with its own access log turned on (`run.md` warns the
  person who installs it to turn that off), or a company or school network that inspects
  encrypted traffic;
- by a mail service or security scanner that follows links: it sees the page with the button,
  and could press it only by posting the form, which ordinary scanners do not do.

Someone who obtains an unused link within its 15 minutes can sign in as that giver (a giver
needs nothing else), and can then see that giver's own gifts and change or stop their
repeating gifts. They cannot see anyone else's giving. A church user's link alone is not
enough: their authenticator code is also needed. A typed code instead of a link would close
the address paths above; it is a change of design, flagged for a later decision.

## What the operator can and cannot see

The operator of a shared service **cannot be fully blind**: to run recurring gifts the
service must unlock each church's key, and to send statements it must unlock names. The
honest target: nothing readable in a stolen database or in logs; no standing access to live
data; every emergency access recorded in the affected church's own log and the church told.
Whoever controls what code runs could still read. A church that cannot accept that should
run its own copy.

### What the operator of a shared service can do (DRAFT, hardening fix A)

This list is meant to be honest, not reassuring. The operator is whoever runs the server, holds
the master key and can log in to the database as its owner or superuser.

* **Read everything.** With the master key and the database, the operator can open every
  sealed name, address and note, and read every gift. Nothing in the program stops this; only
  the operator's own conduct and the law do.
* **Run the operator commands.** Each command that touches a church (`verify-audit`, `checks`,
  key rotation, `reset-authenticator`, `list-users`, `invite-officer`, `unmatched` and the
  others) first writes an `operator.access` entry to that church's own record, which its officers can read.
  A person who changes the program, or works in the database directly, leaves no such entry.
* **Add an officer only to a church that has none.** `invite-officer` is refused while the
  church has an active officer. For a church with none (all officers gone), the new officer
  starts after 72 hours, and the church's contact address is emailed at once with a link that
  cancels it.
* **Reset an officer's authenticator**, as the recovery procedure in the runbooks describes;
  the church's contact address and officers are told.
* **Read the mail file.** Until real email is sent, every email (sign-in links, receipts,
  alerts) is written to a file on the server, so the operator can read sign-in links and use
  them. A church that cannot accept that should run its own copy.
* **Change the record of who did what, but not unseen.** The database owner could rebuild the
  chain; each entry the program writes also carries a keyed MAC under a key only the key vault
  opens, and the head of the chain is emailed to officers every week. Someone with both the
  database and the master key could still rebuild it with good MACs; the emailed head is then
  the only check, and only for entries older than that email.
* **Not move a church's money.** The processor key cannot refund, pay out or transfer
  (`threat-model.md` T1). Pointing a church at another processor account needs two officers
  and a wait, or a wait of 7 days with every officer and the contact address told (T19).
* **Read a backup.** The backup login (`giving_backup`) reads every row and writes nothing;
  a backup file holds sealed values still sealed, opened only with the master keys.

**What the operator could hand over if legally required (S16).** It follows from the list
above: everything the database and the master keys hold. The exact list must be written here
before any shared service exists. Today, for a self-hosted copy: the database and its backups (gifts by pseudonymous id, church profiles, processor references,
sealed values), the master keys (which open every sealed value), the mail file (every email's
text, including names and sign-in links) and the program's log (ids and codes only).

## Reporting a problem

See `../SECURITY.md`.
