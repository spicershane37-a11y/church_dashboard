# Something Looks Wrong

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** A suspected break-in: an access you do not recognise, a broken audit chain, a key alert, a processor key that may have been seen.

**Who:** An officer and the operator, together.

## Steps

1. Turn Giving Off (its own runbook).
2. Call the operator. Before anyone looks at anything, the operator copies the evidence somewhere safe and unchanged: the program's log, the mail file and a backup (`python -m giving backup --file FILE`). Then they run `verify-audit` and `checks`.
3. Shut out whoever may be inside: on **People and roles** an officer resets the authenticator of any account whose app or codes may be known, and disables any account that should not be there. For a bookkeeper or steward the reset is at once and ends their sessions. For an **officer**, a reset and a disabling are both changes: they take effect 24 hours after every officer (that officer too) and the contact address are emailed, and the officer keeps getting every alert meanwhile and after (CONFIRM-2 X3: a reset that took an officer out of the emails at once was how one officer could act unseen). If you need an officer's access to stop sooner, the operator turns the service-wide mail switch off (no sign-in links) and you call the other officers. If an email you did not expect announces a change of where the gifts go, of the contact address or of the officers, press its "Stop this change" link first. Turning giving off does not sign anyone out. To stop every sign-in link for a while, the operator turns the service-wide mail switch off (`../self-host/off-switches.md`); links asked for meanwhile wait and expire (15 minutes).
4. If the processor key may have been seen: roll it in the processor's dashboard, add the new restricted key on the settings screen, and tell the processor promptly.
5. If giver data may have been seen: call the church's attorney the same day. Notice deadlines differ by state and by kind of data, and may be as short as a few days.
6. If officers were told "A record failed its check" (`integrity_failed`): every change of the church is held, and gifts stop if the payment account in use is not the one the program signed. The operator runs `verify-audit SLUG` (it names what differs from the church's signed list, by part, never a value) and puts the rows back from a backup taken before the damage. If that cannot be done and every officer agrees the rows as they stand are right, the operator runs `recover-integrity SLUG`: everyone is told, and only 72 hours later can it finish (every open change is cancelled; propose again what you still want). Never ask the operator to run `upgrade-integrity` for this: it refuses.
7. Write down what happened, when, and who did what.

**If it goes wrong:** Do not delete anything: the audit log, the logs and the mail file are the evidence.
