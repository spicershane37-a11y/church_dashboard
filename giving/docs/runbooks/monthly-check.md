# Monthly Check

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screens named here are the web layer's, being built alongside; where one is not there yet, the operator can do the step from the command line (`../self-host/run.md`).

**When:** Each month, after the month's last payout has arrived (usually by the 5th).

**Who:** An officer (two, if the church's policy asks for two sign-offs).

## Steps

1. Sign in with your link and your authenticator code.
2. Open **Deposits**. Every payout of the month should say *matched*. A payout that says *mismatch* shows the difference to the cent.
3. For a mismatch: open it. Each line the books cannot explain (a processor fee, a reserve, a re-sent payout) can be acknowledged with a reason and a short note. Each acknowledgement asks for a fresh code and is logged.
4. Open **Access log**. Read who looked at what this month. Every look at a giver's name has a reason. Anything you do not recognise: stop and use *Something Looks Wrong*.
5. Compare the chain head printed at the bottom of the log with the one in this week's summary email. They must agree.
6. Open **Month sign-off** and sign. If it refuses, it says why: usually a payout still pending, or the payouts not pulled since the month ended (wait a day).

**If it goes wrong:** If the deposit numbers will not match after a week, write down the payout's id (not any giver's name) and ask the operator to run `checks`.
