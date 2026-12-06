# Give Money Back

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screens named here are the web layer's, being built alongside; where one is not there yet, the operator can do the step from the command line (`../self-host/run.md`).

**When:** A mistake or a double gift.

**Who:** An officer, in the processor's dashboard. This software never refunds.

## Steps

1. Find the payment in the processor's dashboard (search by date and amount, or by the payment id from the *unmatched payment* alert).
2. Refund it there, in full or part.
3. Do nothing here: the system learns of the refund from the processor, records it against the gift, and corrects the giver's statement.
4. Check next day that the gift shows the refund.

**If it goes wrong:** If the refund does not appear within a day, ask the operator to run `run-job events_catch_up`.
