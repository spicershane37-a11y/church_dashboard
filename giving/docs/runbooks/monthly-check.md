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
4. Open **The record of who did what**. Read who looked at what this month. Every look at a giver's name has a reason. Anything you do not recognise: stop and use *Something Looks Wrong*.
5. Check the record against the weekly email. The weekly email ("Record check") gives an entry number and a fingerprint. The record page shows the current head and the head as of the last weekly email: the entry number and fingerprint shown for the last weekly email must equal the ones in your email. The current head is newer on any working day; that is normal.
6. Open **Sign off a month** and sign. If it refuses, it says why: usually a payout still pending, or the payouts not pulled since the month ended (wait a day).

**If it goes wrong:** If the deposit numbers will not match after a week, write down the payout's id (not any giver's name) and ask the operator to run `checks`. If the fingerprints in step 5 differ, stop: use *Something Looks Wrong*.
