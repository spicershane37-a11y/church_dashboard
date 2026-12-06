# Send A Statement Again

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** A giver asks for their statement.

**Who:** The giver, or the giving steward.

## Steps

1. Best: the giver signs in to **Manage My Giving** with an emailed link. There they can open and print the statement, or press "Email me a copy of my YYYY statement" (up to three copies a day).
2. If they cannot: the giving steward opens **Steward: open one giver's record** for that giver (the reason is logged) and presses "Email a copy of the YYYY statement". It goes to the giver's email on record.
3. On paper: the giver prints it from **Manage My Giving**. The steward has no way to print a giver's statement in this build (not built yet; listed for the maintainer in `../build-notes/hardening/fix-B.md`).

**If the statement is short:** gifts given while the giver was not signed in wait for them to say they are theirs; the statement says how many. Ask the giver to answer "Is this yours?" in **Manage My Giving** (or use the link in each receipt): a corrected statement then follows by itself. Do not answer for them.

**If it goes wrong:** If the address on record is wrong, the giver updates it themselves after signing in.
