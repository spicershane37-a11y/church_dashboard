# Change The Account That Receives Gifts

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** The church moves to another processor account, or replaces the key of the one it
has.

**Who:** One officer asks; a second officer approves (see *An Officer Is Changing* for who
can be the second person).

## Steps

1. On **Settings and set-up**, add the new restricted test key, then its signing secret, then
   press the button to use it. A live key is refused at once, with the reason.
2. **A new key for the same account** (the processor says it is the account already in use):
   it is used at once. Every officer and the church's contact address get an email.
3. **A different account**: it is only proposed. The account in use keeps receiving every
   gift. Every officer and the contact address get an email at once, and the settings page
   shows the proposal ("The account that receives your church's gifts is about to change").
4. A second officer opens **Settings and set-up** and approves it with a fresh code. It then
   takes effect **72 hours** later. If the church has no officer who can be the second
   person, it takes effect **7 days** after it was proposed instead.
5. Until it takes effect, **any** officer can cancel it on the same page. Everyone is told.
6. Before it takes effect the program checks the key again: if it can now do more than take
   gifts, or reaches another account, or is live, the change is dropped and everyone is told.
7. When it takes effect, repeating gifts are paused (a saved card belongs to the old
   account): each giver gets an email asking them to give again on the give page.

**If it goes wrong:** If you get an email about a change nobody at the church asked for,
cancel it on **Settings and set-up** at once, then use *Something Looks Wrong*.
