# The processor key

> **Not ready for real money.** This software has been built and tested only against a
> pretend payment processor. An outside human review (Gate A) must come before any real
> money, and the program refuses live processor keys until then.

Each church connects its own Stripe account with a **restricted key** (it starts `rk_`). In
this version only a **test** key (`rk_test_`) is accepted: live keys of every kind are refused
on the settings screen and whenever a stored key is opened (ADR 0041). A secret key (`sk_`) is
always refused: it can refund and pay out.

None of this has been checked against a real Stripe account in this build. Every line below is
what the program's code asks Stripe for; `docs/dev/verify-with-stripe.md` lists what must be
confirmed with a real test account before anyone relies on it.

## The permissions to give the key

| Stripe resource | Permission | Why the program needs it |
|---|---|---|
| Checkout Sessions | Write | make the hosted payment page; read it back when the giver returns |
| PaymentIntents | Write | charge a saved card or bank account for a repeating gift; read and cancel a payment; search for a payment by its attempt |
| Customers | Write | one processor customer per giver |
| PaymentMethods | Write | read a saved method; detach it when a giver removes it |
| SetupIntents | Read | read the saved method of a repeating gift set up for later |
| Charges | Read | read a payment's charge (its outcome and fee) |
| Events | Read | catch up on events whose webhook did not arrive |
| Payouts | Read | pull and match each deposit |
| Balance transactions | Read | the lines of each deposit |
| Disputes | Read | record a dispute and its outcome |
| Refunds | Read | record a refund made in the dashboard |
| Everything else | None | in particular no refunds, payouts, transfers, top-ups, balance transfers, bank accounts, connected accounts, issuing or treasury |

When the officer presses "Check the key and use this account", the program tries every route
that could move money out of the account (refunds, payouts, transfers and the rest) and uses the
key only if Stripe refuses each one for lack of permission. It does this again every day; a key
that has grown more powerful stops the church taking gifts and alerts its officers.

## What a stolen key could still do

The key cannot send money anywhere but the church's own account, refund or pay out. But anyone
holding it could, until the church replaces it:

- charge any giver's saved card or bank account, any amount (the money goes to the church);
- make payment pages in the church's name;
- read each Stripe customer's billing name, email and the last four digits of a card;
- cancel payments that are still in progress;
- detach saved payment methods, so repeating gifts start failing.

If a key may have been seen: turn giving off (`runbooks/turn-giving-off.md`), roll the key in
Stripe's dashboard, add the new restricted key on the settings screen, and follow
`runbooks/something-looks-wrong.md`.

## Limiting where the key works

Stripe can accept a restricted key only from listed network addresses. Set this to the address
of the machine that runs the program when you make the key (Stripe's dashboard, the key's
settings). This build does not check it; it is the church's or the operator's setting at Stripe.
