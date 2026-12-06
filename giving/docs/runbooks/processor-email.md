# Stripe Sent An Email

**DRAFT.** Not yet walked through by a volunteer (PLAN 7.2). Screen names are the ones on the
church's pages (the church home page lists them all after you sign in at
`/c/<church address>/church/sign-in`).

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then. Practise these steps in
> practice mode (`../self-host/trial.md`).

**When:** The processor emails the church.

**Who:** An officer.

## Steps

1. Payout sent or paid: nothing to do; the system pulls it.
2. Dispute opened: see *A Giver Disputed A Gift*.
3. Verification or tax form needed: do it in the processor's dashboard.
4. Key or security notice: see *Something Looks Wrong*.
5. Outage or webhook failures: see *The Payment Processor Is Down*.
6. Anything asking you to sign in through a link: go to the dashboard yourself instead; it may be fake.

**If it goes wrong:** When unsure, forward it to the operator; do not click links in it.
