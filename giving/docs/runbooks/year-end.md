# Year End

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** December notice; January statements.

**Who:** An officer.

## Steps

1. Early December: remind givers that gifts must be made by December 31.
2. January: the system makes last year's statements by itself once every bank gift of the year has settled (usually by mid-January), and emails them. Each giver can also open and print theirs in **Manage My Giving**.
3. Check **Totals by fund** for the year once January's statements are out; a giver who asks about their statement is answered with *Send A Statement Again*.
4. A giver who says their statement is short: gifts given while they were not signed in are on it only once they say the gifts are theirs. The statement says how many are waiting and how to answer ("Is this yours?" in **Manage My Giving**, or the link in each receipt); once they answer, a corrected statement is sent by itself.
5. Givers without email: this build cannot make a paper statement for them (not built yet; listed for the maintainer in `../build-notes/hardening/fix-B.md`). Keep a list (outside the program) and tell the church's treasurer before January 31.

**If it goes wrong:** If statements have not appeared by January 20, ask the operator to run `checks`.
