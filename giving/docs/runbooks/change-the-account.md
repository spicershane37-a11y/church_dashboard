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
   *In practice mode this step cannot be practised* (CONFIRM-3 Y12): the pretend processor
   gives every pretend key an account of its own, so pasting a key again proposes a
   different account (step 3), which waits. On a real install, a new key for the account
   already in use takes effect at once as written here.
3. **A different account**: it is only proposed. The account in use keeps receiving every
   gift. Every officer and the contact address get an email at once, and the settings page
   shows the proposal ("The account that receives your church's gifts is about to change").
4. A second officer opens **Settings and set-up** and approves it with a fresh code. It then
   takes effect at least **72 hours** after the approval's email has reached every officer
   and the contact address (the wait starts only once the emails have gone out; while
   outgoing mail is held, it does not run). If the church has no officer who can be the
   second person, it takes effect at least **7 days** after the proposal's email went out.
   It waits at least **14 days** if an officer was removed in the 30 days before, and not
   at all while the contact address is being changed, nor sooner than 30 days after the
   contact address last changed.
5. Until it takes effect, **any** officer can cancel it on the same page, and anyone with the
   "Stop this change" link in its emails (the contact address, every officer, an officer
   removed in the last 30 days) can stop it without signing in. Everyone is told.
6. Before it takes effect the program checks the key again: if it can now do more than take
   gifts, or reaches another account, or is live, the change is dropped and everyone is told.
7. When it takes effect, repeating gifts are paused (a saved card belongs to the old
   account). Seven days later every officer and the contact address get "The change of
   payment account is complete", and only then does each giver get an email asking them to
   give again on the give page.

**If it goes wrong:** If you get an email about a change nobody at the church asked for, press
its "Stop this change" link at once (or cancel it on **Settings and set-up**), then use
*Something Looks Wrong*. If you get "A payment account was refused" or "A change is waiting
because an alert could not be proven sent", someone may have changed the database behind the
program: call the other officers and the person who runs the service.
