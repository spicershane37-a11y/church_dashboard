# Giving Plan: The Church's Own Giving Tools on Stripe

Written 2026-12-05. A plan for Shane to present to church leadership. Nothing here is built and nothing is
decided. This is not legal or tax advice. Before any of it goes live, a CPA or attorney who works with churches
and the district office should look it over.

**Update, later on 2026-12-05:** the researched plan is now `docs/giving/PLAN.md`, with the law behind it in
`docs/giving/LEGAL-RESEARCH.md`. Where they differ from this page, they win. Main changes: recurring gifts
use our own scheduler (Stripe's subscription tool adds 0.7%), Shane holds no live Stripe login, and each
church runs its own copy.

**Decision today (Shane, 2026-12-05):** keep Breeze and the Tithely giving page for now. Plan a move to the
church's own Stripe account, with our own giving tools, and present it to the church.

## Why do it

1. **Lower fees.** Tithely takes 2.9% + 30¢ on cards and 1% + 30¢ on bank gifts. Stripe's nonprofit rate is
   reported at about 2.2% + 30¢ on cards. Stripe's standard bank rate is 0.8%, $5 at most.
2. **Our own tools.** Recurring gifts, a percent of income instead of a dollar number, gifts that follow
   payday.
3. **Private by design.** We decide who can see what. The church does not need to know what each person gives.

## Part 1: Getting the Stripe nonprofit rate

Stripe's rules, from its own help pages:

- The organization is "registered as a nonprofit and has valid tax documentation confirming that status".
- "At least 80% of your Stripe payment volume comes from tax-deductible donations." Membership fees, tuition,
  ticket sales, registration fees and auction payments do not count. **So this account is for gifts only.**
  Camp fees, event registrations and sales stay somewhere else.
- Stripe decides at its own discretion. The rate is not published and the program can change with 30 days'
  notice.

Not confirmed: whether the discount applies to gifts made before approval (one source says no), the nonprofit
bank rate, and the American Express rate (reported as 3.5%).

### Who does what

**Shane cannot be the account holder, and should not type in anyone's personal details.** Stripe requires a
representative with real authority over the organization (pastor, treasurer or board officer). That person
gives their own name, birth date, home address and Social Security number, and should do so themselves from
their own login. Shane gets added afterwards as a team member, prepares everything else, and sits with them
while they do it.

### Steps

1. **Church gathers its papers.**
   - Legal name and EIN, exactly as the IRS has them.
   - Proof of tax-exempt status. A Nazarene congregation is most likely covered by the denomination's group
     exemption and has no letter of its own. Ask the district office or the General Secretary for a copy of
     the group ruling letter and a letter confirming this church is included.
   - If Stripe can't match the name and EIN, the church can ask the IRS for a "147C" letter (800-829-4933).
2. **Pastor or treasurer opens the Stripe account** as the representative. Business type: nonprofit.
3. **Finish setup:** church bank account, website address, and the short name givers will see on their bank
   statement.
4. **Add Shane** as a team member (see Part 3 for which kind).
5. **The account owner signs in and sends Stripe's "Non Profit pricing" request** with the account ID, the
   EIN, the exemption papers, and a statement that more than 80% of volume is tax-deductible gifts.
   https://support.stripe.com/contact/email?email=true&subject=Non+Profit+pricing
6. **Wait for Stripe's yes** (reported as 3 to 5 business days) before moving any giver over.

### Things to know about bank gifts on Stripe

- A bank gift takes about 4 business days to arrive.
- A failed bank gift costs the church $4. A disputed one costs $15, and bank disputes can't be contested.
- Stripe limits the size of bank gifts per gift and per week and doesn't publish the limits. Ask Stripe to
  raise them before a large gift is expected.

## Part 2: Percent-of-income giving

Shane's idea: a giver picks a percent, not a number, and the gift happens each time they are paid.

What the research found:

- **Connecting to payroll software (ADP and others) is not open to a church.** The services that do it sell to
  banks and lenders, price by quote, and none could be shown to allow deposits into a charity's account.
- **No church giving product does this today.** Tithely and the rest offer fixed recurring gifts only.

Three ways to get there, simplest first. Each one is a step, and we stop wherever givers stop asking for more.

| Step | How it works | Cost | Main risk |
|---|---|---|---|
| 1. Percent calculator | The giver types their pay and a percent on their own phone. Only the resulting gift amount leaves the phone. It becomes a normal recurring gift on their payday schedule. | Stripe's bank fee only | Drifts when pay changes. A yearly "is this still right?" reminder helps. |
| 2. Paycheck split | The giver tells their own employer to send a percent of each check to the church's bank account. | Nothing | Employers or banks may refuse an account the employee doesn't own. Deposits arrive under the employer's name, so matching them to givers for tax statements is by hand, and whoever does it sees each amount. |
| 3. Bank-linked giving | The giver links their bank through Stripe. The system spots each paycheck and gives the percent. | About 30¢ per giver per month, $1.50 per link, plus the bank fee | See below. |

Step 3 is the closest to the idea, and it has three real problems:

- **The law on changing amounts.** When an automatic bank payment changes from one time to the next, the
  giver must be told the amount 10 days ahead, unless they agree up front to a range ("between $50 and $400")
  and are told only when a gift falls outside it. We would use the range.
- **Guessing wrong.** Stripe shows only an amount and a description for each bank line. A bonus, a tax refund
  or a transfer could look like a paycheck. The safe design asks the giver to confirm which deposit is their
  pay, and caps each gift.
- **Trust.** Whoever runs the system can technically read the giver's bank activity. That is a lot to ask.

**Suggested:** build step 1 first. Offer step 3 later only if givers want it.

## Part 3: Keeping giving private

The aim: nobody at the church sees what a person gives unless that person's own record needs fixing.

### What the law needs

- For any single gift of $250 or more, the giver needs a written statement from the church before they can
  claim it: the church's name, the amount, and a line that nothing was given in return except "intangible
  religious benefits". One yearly statement covering all gifts is fine. Email is fine.
- Send statements by January 31.
- Nothing found requires a person to read the amounts. A system can prepare and send the statements in the
  church's name. Have a CPA confirm this.
- Keep giving records at least 4 years. Many advisers say 7.

### Who sees what

| Who | Sees |
|---|---|
| Giver | Their own gifts and statements, any time |
| Giving steward (one person, one backup) | Individual records, only to fix a problem. Every look is logged. |
| Pastor and staff | Totals by fund and by month. Never names. |
| Treasurer or bookkeeper | Deposit totals by fund. Never names. |
| Audit committee | Totals, the log of who looked at what, and spot checks through the steward |
| Shane | The test system only. No access to live giving. |

### How the system keeps to that

- The giving database holds a random ID for each giver, the amount, date and fund. Names live in Stripe only.
- Card and bank numbers never touch our system. Stripe's own payment form collects them.
- Year-end statements are made and emailed by the system. It records that each was sent, not what it said.
- **Stripe's own website shows names and amounts to almost every kind of team member**, including the
  view-only kind. So only the steward and the account owner get a Stripe login. Everyone else uses our totals
  screen.
- Totals are hidden when fewer than three people gave to a fund in a period, so one person can't be picked out.
- The percent a giver chose is never shown to the church. A gift divided by a known percent gives away income.

### Where this may not hold

- **The Nazarene Manual.** Older editions say "The pastor shall have access to all records of the local
  church". The current wording was not checked. If it still says this, software can't take that right away.
  The pastor can choose not to look, and the board can make that the church's practice.
- **The yearly audit** has to trace some gifts end to end. That goes through the steward, and is logged.
- **Disputes and refunds** need someone to see the gift in question.
- Some churches tie membership or leadership to giving. If this one does, the board decides what is shared.
  A yes or no ("gives regularly") is enough for most purposes.

## Order of work

1. Now: nothing changes. Breeze and Tithely stay.
2. Meeting: present this plan. Get the answers below.
3. Church gathers its tax papers. Pastor or treasurer opens Stripe and applies for the rate.
4. Build the giving page on a test system: one-time and recurring gifts, funds, statements, the totals screen.
   Tested only with Stripe's test cards.
5. CPA or attorney review. Leadership sees every screen and every word and says yes.
6. Go live next to Tithely, not instead of it. Givers move over one at a time, when they choose. Each has to
   enter their card or bank again. Tithely is switched off only after the last recurring giver has moved.
7. Add the percent calculator. Later, if asked for, bank-linked giving.

## What leadership must decide

1. Does the church want its own giving tools at all? Online giving total and card share will show the saving.
2. Who is the Stripe account holder: pastor, treasurer or a board officer?
3. Is giving kept private from the pastor, and does the district agree?
4. Who is the giving steward, who is the backup, and who appoints them?
5. Is any giving information used for membership or leadership, and in what form?
6. How long are records kept: 4 years or 7?
7. Who reviews the plan: a CPA, an attorney, the district treasurer?

## Sources

- Stripe nonprofit rate: https://support.stripe.com/questions/fee-discount-for-nonprofit-organizations ,
  https://support.stripe.com/questions/nonprofit-pricing-program , https://fundraiseup.com/support/stripe-nonprofit-rate/
- Stripe account representative: https://support.stripe.com/questions/beneficial-ownership-requirements-for-nonprofit-organizations
- Stripe bank payments and prices: https://docs.stripe.com/payments/ach-direct-debit , https://stripe.com/pricing
- Stripe bank linking: https://stripe.com/financial-connections , https://docs.stripe.com/financial-connections/transactions
- Stripe team roles and reports: https://docs.stripe.com/get-started/account/teams/roles ,
  https://docs.stripe.com/reports/payout-reconciliation
- Changing-amount notice rule: https://www.consumerfinance.gov/rules-policy/regulations/1005/10/
- Payroll services: https://docs.pinwheelapi.com/docs/product-deposit-switch , https://partners.adp.com/gettingstarted
- IRS: https://www.irs.gov/pub/irs-pdf/p1771.pdf , https://www.irs.gov/pub/irs-pdf/p1828.pdf
- Nazarene Manual (2013 edition): https://2013.manual.nazarene.org/index/treasurer/
- Who should know what people give: https://www.churchlawandtax.com/manage-finances/charitable-contributions/who-should-know-what-people-give/
- Florida breach law: http://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0500-0599/0501/Sections/0501.171.html
