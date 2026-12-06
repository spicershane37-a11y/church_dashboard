# Monthly Check

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** Each month, after the month's last payout has arrived (usually by the 5th).

**Who:** An officer (two, if the church's policy asks for two sign-offs).

## Steps

1. Sign in with your link and your authenticator code. If a page then asks for a fresh code at once, wait for the next code to appear in your app (they change every 30 seconds) and enter that one.
2. Open **Deposits**. Every payout of the month should say *matched*. A payout that says *mismatch* shows the difference to the cent.
3. For a mismatch: open it. Each line the books cannot explain (a processor fee, a reserve, a re-sent payout) can be acknowledged with a reason and a short note. Each acknowledgement asks for a fresh code and is logged.
4. Open **Payments waiting for a decision** (on the church home page). It lists payments the books hold as no gift: a giver who paid twice, or a payment that names no gift. It shows when each was seen and which deposit holds it, never an amount or a name. The steward explains each from that deposit's lines. A payment the processor shows refunded in full settles by itself once its deposit arrives. The month cannot be signed off while one is waiting.
5. Open **The record of who did what**. Read who looked at what this month. Every look at a giver's name has a reason. Anything you do not recognise: stop and use *Something Looks Wrong*.
6. Check the record against the weekly email. The weekly email ("Record check") gives an entry number and a fingerprint. The record page shows two lines: "The newest entry is number ..., code ..." (the record now, newer on any working day; that is normal) and "The last weekly email said entry number ... had code ...". That second number and code must equal the ones in your email.
7. Once a month, send the latest weekly email's three values (entry number, fingerprint, and "Entries sealed by the key vault") to the person who runs the service, and ask them to run, with your numbers in place of these examples: `python -m giving verify-audit SLUG --expect-head 120:3f2a9c0d1e4b5a6f --expect-count 98`. It must say "ok". It is the only check that catches someone who kept an old copy of the record and put it back: the record alone cannot show that (it is written down in the security model). If it says "DIFFERS" or "BROKEN", use *Something Looks Wrong*.
7. Open **Sign off a month** and sign. If it refuses, it says why: usually a payout still pending, or the payouts not pulled since the month ended (wait a day).

**If it goes wrong:** If the deposit numbers will not match after a week, write down the payout's id (not any giver's name) and ask the operator to run `checks`. If the number or code in step 6 differs, stop: use *Something Looks Wrong*.
