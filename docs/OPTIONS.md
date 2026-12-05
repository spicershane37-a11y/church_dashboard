# Options for the Church: Website, Records, Giving

Written 2026-12-05 for Shane's first meeting with church leadership. Nothing here is decided. Prices are public
list prices checked on 2026-12-05, not what the church actually pays. Confirm every number before quoting it.

**Update, later on 2026-12-05 (Shane):** keep Breeze for now (Option A). Plan the move to the church's own
Stripe giving tools and present it to the church: `docs/GIVING-PLAN.md`.

## Where things stand

- The church has no one to run its website or its tools. It let its web manager go. The pastor makes some
  edits but has neither the time nor the training.
- Shane is taking this over as a volunteer and will pay for any server and database the church needs.
- The church uses Breeze (now sold as Tithely Church Management) and gives through a Tithely giving page.
- The redesigned website is built (`website-mockup/`) and is ready for the church to look at.

## The same in every option

1. **The new website replaces Webflow.** It is plain files. Hosting is free or a few dollars a month.
   Webflow with a content manager lists at about $25 to $39 a month.
2. **Shane makes the edits.** The pastor sends a text or an email; the change is made and shown to him before
   it goes live.
3. **A small backend receives the website forms** (visit message, prayer request). It saves each one and tells
   the right person. Shane pays for it: on Render, a small web service plus a small database is roughly $15 a
   month (check current Render prices).
4. **The website does not care which option is chosen.** It only talks to the backend
   (`docs/WEBSITE-BACKEND.md`). The choice can change later without touching the site.

## Option A: Keep Breeze, connect to it

The church keeps paying for Breeze. The backend passes website forms into Breeze as a person plus a tag, and
reads events from Breeze so they are typed once.

| | |
|---|---|
| Church pays | Breeze, about $72 a month (about $864 a year). Giving fees as today. |
| Church saves | Webflow and the web manager. |
| Good | Least to build. Nothing changes for staff who already use Breeze. Giving, statements and registration forms keep working. |
| Not so good | They pay for a tool nobody has time to run. Breeze has limits: website forms can't be dropped into Breeze forms, there are no change alerts, and giving totals can't be read out. |
| Choose it if | Someone at the church really uses Breeze every week, or Breeze turns out to cost far less than list price. |

## Option B: Replace Breeze, keep the giving page

Shane builds only the parts of Breeze the church uses: people, events and sign-ups, forms, and follow-up
reminders. The church cancels the $72 plan and keeps Tithely's free giving plan, if Tithely allows giving on
its own for an account that came from Breeze (ask them).

| | |
|---|---|
| Church pays | Nothing monthly. Giving fees as today. |
| Church saves | About $864 a year for Breeze, plus Webflow and the web manager. |
| Good | Built around how this church works. Website, forms, events and follow-up live in one place, the way the WHM site and CRM do. No money handling to build. |
| Not so good | Shane is the support desk. People records have to be moved out of Breeze carefully. It must still work when Shane is away, so every part needs a short how-to a volunteer can follow. |
| Choose it if | The church uses only a few parts of Breeze. This is the likely case, but ask first. |

## Option C: Replace everything, giving included

Option B, plus the church takes gifts through its own payment account (Stripe is the usual choice) on its own
website instead of Tithely.

What Tithely takes today, and what a direct account would take:

| Per gift | Tithely | Stripe, standard | Stripe, nonprofit rate (by application) |
|---|---|---|---|
| Card | 2.9% + 30¢ | 2.9% + 30¢ | about 2.2% + 30¢ |
| American Express | 3.5% + 30¢ | 2.9% + 30¢ | about 3.5% |
| Bank transfer (ACH) | 1% + 30¢ | 0.8%, $5 at most | 0.8%, $5 at most |

What that means in dollars:

| Gift | Tithely | Direct, nonprofit rate | Saved |
|---|---|---|---|
| $100 by card | $3.20 | $2.50 | $0.70 |
| $500 by bank | $5.30 | $4.00 | $1.30 |
| $1,000 by bank | $10.30 | $5.00 | $5.30 |

So the saving is real but small: about 0.7% of card giving, and more on large bank gifts. On $100,000 a year
given by card that is about $700. We don't know the church's online giving total, so we can't say more yet.
Moving regular givers from card to bank saves more than changing processors does, and that can be done on
Tithely today.

| | |
|---|---|
| Good | Lower fees. Full control of the giving page. Room for tools Tithely doesn't offer (see below). |
| Not so good | This is the one part where a mistake costs trust. We would own receipts, year-end giving statements, failed and expired cards, refunds, recurring gifts, fund choices, text-to-give, and moving every recurring giver over by hand (each one must re-enter their card or bank). The nonprofit rate is by application, needs proof of tax-exempt status, and is not guaranteed. |
| Choose it if | Online giving is large enough that the fee saving matters, or the church wants a giving tool Tithely can't do. Do it last, after B has run well for a while. |

A middle path: free giving platforms such as Zeffy charge the church nothing and ask the giver for an
optional tip instead. Worth a look only if fees are the whole goal. It is one more outside tool, and it is
not built around tithing.

### Giving a percentage of income

Shane's idea: let someone give a share of each paycheck instead of a fixed number, set up once.

Ways it could work, simplest first:

1. **Percent calculator, fixed gift.** The giver types their pay and a percent; the page sets up a recurring
   gift for that amount on their payday schedule. Works on any option, even with Tithely. Does not follow
   raises or uneven pay.
2. **Paycheck split at the employer.** Most payroll systems, ADP included, let an employee send a percent of
   each check to a second bank account. A giver could point that at the church's account. Free and truly
   percent-based, but the church's bank sees a deposit with no clear name on it, so matching gifts to givers
   for year-end statements is manual. Some employers don't allow it.
3. **Bank-linked giving.** The giver links their bank; the system sees each paycheck land and gives the
   percent. Needs Option C, a bank-link service that charges per connection, and careful handling of very
   private data. The most to build and to keep safe.

Start with 1 if anyone at the church wants this. Treat 2 and 3 as ideas until a giver asks.

## What I would suggest

1. Show the church the new website and get a yes on it. That is the first ask, and it saves money on its own.
2. Stand up the small backend for the two forms.
3. Find out what the church pays for and what it uses (questions below). Then pick A or B. From what we can
   see from the outside, B is likely.
4. Leave giving on Tithely for now. Come back to C once the giving total is known and B is steady.

## Questions for the meeting

1. What does the church pay each month for Breeze, Webflow, and anything else: texting, streaming, an app,
   email, the domain?
2. Who opens Breeze in a normal month, and to do what?
3. Where do the website's visit messages and prayer requests go today, and who answers them?
4. About how much is given online in a year, and how much of it by card?
5. Who is the account owner for Breeze, Tithely, Webflow and the domain? Shane will need access.
6. Does the church have its tax-exempt letter on file (its own, or under the Church of the Nazarene)?
7. What is the one thing that is hardest for the office today?

## Sources

- Tithely pricing and fees: https://get.tithe.ly/pricing and
  https://help.tithe.ly/hc/en-us/articles/7442621160087
- Tithely Church Management (formerly Breeze): https://www.capterra.com/p/132513/Breeze-ChMS/pricing/
- Stripe nonprofit rate and rules: https://support.stripe.com/questions/fee-discount-for-nonprofit-organizations
  and https://www.givelively.org/resources/create-activate-and-manage-a-stripe-account
- Webflow pricing, May 2026: https://help.webflow.com/hc/en-us/articles/51059955082387
- Zeffy and Givebutter fee models: https://givebutter.com/blog/givebutter-for-churches and
  https://www.zeffy.com/compare/zeffy-vs-vanco
