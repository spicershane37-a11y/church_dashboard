# A Gift Did Not Go Through

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** When the system emails that a gift failed.

**Who:** Nobody, usually. The giver has been told.

## Steps

1. Read the alert's title. "A gift will not be tried again" (code `gift_failed_final`) means no more tries will be made; anything else means the system will try again on its own (up to 10 days after the date it was due).
2. Do **not** try to charge the giver again by hand.
3. If the giver contacts you, tell them they can update their card in **Manage My Giving**; the next gift will use it.
4. If the alert says the result was never confirmed (code `outcome_never_confirmed`), an officer finds that gift's payment in the processor's dashboard, then settles it on **Gifts waiting on a person**.

**If it goes wrong:** Two charges for one gift are worse than none: when unsure, wait and ask.
