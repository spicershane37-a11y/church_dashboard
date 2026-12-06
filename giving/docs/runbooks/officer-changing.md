# An Officer Is Changing

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** Someone joins or leaves the officers, or an officer lost their authenticator app.

**Who:** An existing officer; the operator for the only officer's lost app.

## Steps

1. Invite the new person on **People and roles**; grant them *officer*. Only an officer can do this. The new officer starts **24 hours later**, not at once: every officer and the church's contact address get an email at once, and any officer can cancel it on **People and roles** until then. (Only the church's very first officer starts at once.)
2. Tell the new officer where to sign in: `/c/<church address>/church/sign-in` on the church's giving address (not the givers' sign-in page). They ask for a link there and set up an authenticator app once the 24 hours have passed.
3. Remove the leaving officer's *officer* role (or disable their account) on **People and roles**. This is not at once: it takes effect **24 hours** after every officer (the leaving one too) and the church's contact address have been emailed, and any officer, or anyone with the "Stop this change" link in that email, can stop it meanwhile. An officer who leaves removes their own role, which is at once, and everyone is emailed. For 30 days a removed officer still gets every email about changing where the gifts go or the contact address, with its stop link, and any change of where the gifts go asked for in those 30 days waits at least 14 days.
4. Within 7 days, update the processor's named representative in its dashboard.
5. If an officer lost their authenticator and another officer can sign in, that officer asks for a reset on **People and roles**. Like a removal it is not at once: it takes effect **24 hours** after every officer (that officer too) and the contact address have been emailed, and anyone with the "Stop this change" link can stop it. Until then nothing changes; afterwards that officer sets up again from a sign-in link, and they keep getting every email about changes all along (a reset never takes anyone out of the emails). An account change asked for within 30 days of a reset waits at least 14 days. If the church's **only** officer lost it, the operator resets it, but only after *Before a reset* below.

## Who can be the second person

Changing where the gifts go, the church's contact address, or a privacy setting that shows
more needs a **second officer**. The second officer must have been an officer for at least
7 days, must not be the one who asked for the change, and must not be linked to that person
in the last **90 days**, either way: neither invited, made officer (or gave any role to), or
reset the authenticator of the other, directly or through anyone else. So a new officer
cannot approve their inviter's change for 90 days, nor can the inviter approve the new
officer's, nor can someone the new officer brought in. With no such officer, the change waits
**7 days** instead. Either way, a change of where the gifts go takes effect at least **72
hours** after every officer and the contact address have been emailed (not after it was
asked for: the wait starts when the emails have gone out), and a change of the contact address
at least **7 days** after; each email has a "Stop this change" link that works once, without
signing in. Any officer can also cancel it on the settings page.
A steward is made only by an officer of at least 7 days who did not bring the new steward in
(and was not brought in by them) in the last 30 days.

## When the contact address keeps stopping a change

DRAFT. The church's contact address (a board member's mailbox, read by someone who is not an
officer) can stop any change with the link in its email. A stop from the contact address
**pauses** the change: it is cancelled, the officers get "The church's contact address
stopped a change", and they can propose the same change again.

If the mailbox is lost, or in the wrong hands, and it keeps stopping a change the officers
need (a new account because the old one is closed, or a new contact address because the old
one is gone):

1. Talk to the board first, on a number you already had. Most stops are someone being
   careful. Do not go on until you know why the address stopped it, or that nobody at the
   church controls that mailbox any more.
2. Propose the change again, and have a **second officer who is not linked to you** (see
   *Who can be the second person*) approve it each time.
3. If the same change (the same new account, or the same new address) is stopped from the
   contact address **three times**, each time after it was approved this way, within 180
   days, the third stop does not cancel it. It is **held**, and takes effect **30 days**
   after everyone has been emailed that it is held. Everyone, the contact address too, gets
   "A change stopped three times will take effect in 30 days" **every week** until then.
4. An officer can still stop a held change (with their own link, or **Cancel** on the
   settings page); the contact address cannot.

What this does not cover, plainly: **a church with one officer** never gets a second
approval, so its changes stay stoppable by the contact address forever. Such a church whose
contact mailbox is lost or hostile needs the operator: invite a second officer first (if
the one officer can still sign in), or, if not, follow *When the church has no officer left*
below after the operator has confirmed, as in *Before a reset*, that the church really wants
this. The operator cannot change the contact address alone either.

## When the church has no officer left (the operator)

If every officer has left (every officer account is disabled), the operator adds a new one
with `python -m giving invite-officer SLUG --name 'First Officer' --email 'officer@example.test'`.
The program refuses this while the church has any officer account that is active or invited
and not yet signed in: officers invite officers, and an officer who lost their app is reset
instead (below). The operator's officer starts **72 hours** later. The church's contact
address gets an email at once with a link to the page **Cancel the new officer**, where one
button cancels it; nothing else is needed. The command prints who was emailed; if it says
nobody, stop and ask the church to add a contact address first. Every operator command that touches a church,
this one included, is written to the church's record as the operator's access
(**The record of who did what**).

## Before a reset (the operator)

A phone call or an email saying "I am the treasurer and I lost my phone" is the classic way to
take over an account. Before running `reset-authenticator`, the operator:

1. Does **not** use any phone number or address given in the request itself. Calls back the
   church on a number the operator already had (the church's profile, or the church's own
   public listing), and asks for the person by name.
2. Confirms the request with a second church leader the operator already knows (a pastor, a
   board member), on a number or address the operator already had.
3. Checks that the church's profile has a contact address: the reset is announced there. If
   there is none, asks the church to add one before going on, or notes that nobody else will
   hear of the reset.
4. Finds the officer's id with `python -m giving list-users SLUG` (ids, statuses and roles; no
   names): it is the one active user with the role *officer*.
5. Runs `python -m giving reset-authenticator SLUG USER_ID --identity-confirmed`, and writes
   down, in the operator's own notes (never in the program), the date, who was called back and
   who confirmed.

The command refuses without `--identity-confirmed`, resets only a church's only officer, and
says whether the church's contact address was told.

**If it goes wrong:** Two officers at all times: never leave the church with one. A church set up with one officer should invite its second before it opens for giving.
