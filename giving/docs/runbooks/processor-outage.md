# The Payment Processor Is Down

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** Givers report that the payment page will not open ("The payment page could not be opened"), or the processor's status page reports an outage.

**Who:** An officer; the operator for the checks.

## Steps

1. Check the processor's own status page. If it is down, nothing on our side can fix it.
2. Decide whether to turn giving off (*Turn Giving Off*). Leaving it on is safe: a page that cannot open takes nothing. Turning it off shows givers a plain message instead of an error, but skips that day's repeating gifts for good.
3. Repeating gifts due during the outage are tried by the hourly run; a charge whose result could not be learned is never tried twice by itself. Declined ones are tried again for up to 10 days after the date they were due.
4. When the processor is back, the operator runs `checks` and `run-job events_catch_up` (it must end `ok`), and looks at **Gifts waiting on a person** for any charge whose result is still unknown.
5. An officer settles each gift on **Gifts waiting on a person** only after finding its payment (or no payment) in the processor's dashboard.

**If it goes wrong:** Two charges for one gift are worse than none: when unsure, wait and ask. Tell givers who ask that nothing was taken if the page never opened.
