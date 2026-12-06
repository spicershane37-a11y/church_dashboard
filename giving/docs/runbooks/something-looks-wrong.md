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
3. Shut out whoever may be inside: on **People and roles** an officer resets the authenticator of any account whose app or codes may be known, which ends that account's sessions at once, and disables any account that should not be there (an officer's account is disabled 24 hours after everyone is emailed; a reset is at once). If an email you did not expect announces a change of where the gifts go, of the contact address or of the officers, press its "Stop this change" link first. Turning giving off does not sign anyone out. To stop every sign-in link for a while, the operator turns the service-wide mail switch off (`../self-host/off-switches.md`); links asked for meanwhile wait and expire (15 minutes).
4. If the processor key may have been seen: roll it in the processor's dashboard, add the new restricted key on the settings screen, and tell the processor promptly.
5. If giver data may have been seen: call the church's attorney the same day. Notice deadlines differ by state and by kind of data, and may be as short as a few days.
6. Write down what happened, when, and who did what.

**If it goes wrong:** Do not delete anything: the audit log, the logs and the mail file are the evidence.
