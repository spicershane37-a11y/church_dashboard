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
- Sign-in links, sessions and the "Stop this change" links: only a keyed MAC of the token,
  under a key the key vault holds (migration 0012). A copy of the database cannot be used to
  sign in, and a row written into it by someone without the master keys is not a session.
  Authenticator codes work once.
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
an authenticator code, always. The link's token is 32 random bytes; we store only its keyed
MAC (a key the vault holds), never the token or a bare hash of it.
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

### Who can do what alone (DRAFT, after the confirming review)

This list is meant to be honest, not reassuring. Five kinds of access are separate here; a
person can hold more than one. The program's own rules are in the database (migrations 0009
and 0012), so they bind whoever uses the screens; what they cannot bind is whoever can write
the database or run other code.

**One officer, through the screens.** Cannot move the church's money quietly. A different
payment account is used only after a second officer who is *not linked* to the proposer
approves it (neither brought the other in, granted the other a role or reset the other's
authenticator, directly or through anyone else, within 90 days), and then at least 72 hours
after every officer, every officer removed in the last 30 days and the church's contact
address have been emailed (7 days when no second officer could approve; 14 days if an officer
was removed within 30 days; never while the contact address is being changed, nor within 30
days of a change of it). Each of those emails carries a "Stop this change" link that works
once, without signing in, until the change takes effect. An officer cannot remove, disable or
lower another officer at once: that waits 24 hours after everyone (the officer too) was
emailed, and anyone can stop it. The contact address never changes at once: 7 days after the
old address is emailed with its stop link. **The church is told:** every step, by email to
every officer and the contact address, which the church's own mail switch never holds back.

**Two officers acting together.** Software cannot tell two accounts from two people. Two
officers who are not linked in the record can move the money: it takes at least 72 hours after
every officer and the contact address were emailed with stop links, and the givers of
repeating gifts are asked to set them up again only 7 days after it took effect. **The church
is told:** every step, at the contact address too, which is why that address should be read
by someone who is not an officer (a board member). Stripe also emails the account's owner
about payouts, and the church's bank deposits stop.

**The program's database login (`giving_app`), without the master keys.** It can read every
row the program can (sealed values stay sealed), and call the database's change functions in
any officer's name. It **cannot**: make a session or a sign-in link (they are stored as keyed
MACs); make an account active that the program will charge (the provider factory opens a key
only with the activation MAC the change-applying job writes, under the church's key, after it
has checked the MAC the mail sender wrote for every alert the wait counted); start a wait by
marking alerts sent (the wait counts only deliveries the sender recorded with its MAC); or
rewrite the record unseen (see below). It **can**: stop or delay changes, stop alerts from
going out (which also stops the changes they announce), mark a gift's claim confirmed, change
job state, and anything else the program's login may write. **The church would see:** changes
that never take effect, a missing weekly digest, and (if it forges records) the officers and
the contact address get "A payment account was refused" or "A change is waiting because an
alert could not be proven sent".

**The database owner or superuser, without the master keys.** Everything above, and it can
write any table directly, including the record. It still **cannot** make the MACs above, so
it cannot make gifts flow to another account and cannot forge a session. It can delete or cut
the record of who did what, but not unseen: the newest MACed entry is anchored under a MAC
(migration 0012), and `verify-audit`, the daily check and `restore-check` refuse a cut tail, a
missing MAC or a bad anchor. **What it can still do:** keep an old copy of the anchor and
everything up to it, and later put that back and cut everything after it; only the head and
count in the weekly digest email (kept outside the server: `verify-audit --expect-head
--expect-count`) show that. It can also stop the program, delete data, or stop mail.

**The operator with the master keys (whoever runs the server).** This is inherent: with the
master keys and the database, the operator can do everything the program can, so everything
any officer can do, and more: read every name, address and gift; make sessions; compute any
MAC; send or withhold any email; move the church's money to another account and erase the
traces from the database. No software stops that; only their conduct, the law, choosing
someone you trust, or running your own copy. **What the church would still see:** the
emails already delivered (the contact address and the officers keep them); Stripe's own
emails to the church about its account and its payouts; the bank deposits stopping or
changing; givers' card statements naming the merchant. Until real email is sent, every email
of this build lands in a file on the server, so "the church is told" means the operator
passes it on: a church that cannot accept that should run its own copy.

The operator's own commands are bounded too: `invite-officer` works only for a church with
no officer account at all (none active and none invited), and for a church that had officers
the new one starts after 72 hours with the contact address emailed a link that cancels it;
`create-church` needs a contact address that is not the operator's own; every command that
touches a church, including `backup`, `restore-check`, `run-job` and a resumed key rotation,
writes `operator.access` to that church's record, which its officers can read. A person who
changes the program, or works in the database directly, leaves no such entry.

The backup login (`giving_backup`) reads every row and writes nothing; it cannot take the
program's locks, is read only by default and may hold two connections. A backup file holds
sealed values still sealed, opened only with the master keys.

**What the operator could hand over if legally required (S16).** It follows from the list
above: everything the database and the master keys hold. The exact list must be written here
before any shared service exists. Today, for a self-hosted copy: the database and its backups (gifts by pseudonymous id, church profiles, processor references,
sealed values), the master keys (which open every sealed value), the mail file (every email's
text, including names and sign-in links) and the program's log (ids and codes only).

## Reporting a problem

See `../SECURITY.md`.
