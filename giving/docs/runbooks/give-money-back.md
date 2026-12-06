# Give Money Back

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** A mistake or a double gift.

**Who:** An officer, in the processor's dashboard. This software never refunds.

## Steps

1. Find the payment in the processor's dashboard (search by date and amount, or by the payment id from the *unmatched payment* alert).
2. Refund it there, in full or part.
3. Do nothing here: the system learns of the refund from the processor, records it against the gift, and corrects the giver's statement.
4. Check next day that the gift shows the refund.

**If it goes wrong:** If the refund does not appear within a day, ask the operator to run `run-job events_catch_up`; it must end `ok`.
