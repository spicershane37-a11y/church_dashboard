# Giving Platform: The Plan

Written 2026-12-05 for Shane. Built on `docs/giving/LEGAL-RESEARCH.md` (read its summary first) and on
`docs/GIVING-PLAN.md`, which this replaces where they differ.

**Nothing here is built. Nothing is decided. Nothing goes live without Shane's yes and the church's yes.**
This is not legal or tax advice.

Shane's direction, 2026-12-05:

- The church opens its own Stripe account and applies for the nonprofit rate. The platform takes over from
  there. Church matters are the church's to decide.
- Build what the church asks for. Present choices; do not assume a yes.
- Build it so it is easy to change later, for this church and for others.
- Shane makes $0, ever, and never touches the money.
- Heavily tested before anything is live.
- Giving data may need to stay blind. Blind by default; the church has the final say.

## Decisions so far

| Date | Decision | Who |
|---|---|---|
| 2026-12-05 | The church opens its own Stripe account and applies for the nonprofit rate. Church matters are left to the church. | Shane |
| 2026-12-05 | Recurring gifts run on our own schedule, not Stripe's subscription tool. | Shane |
| 2026-12-05 | Each church gets its own copy of the service. No shared service. | Shane |
| 2026-12-05 | Shane pays for hosting. | Shane |
| 2026-12-05 | The aim is to build it, prove it works, and hand it to the church. Once the church does not need Shane, he steps back. | Shane |
| 2026-12-05 | Stripe is not assumed. Other processors are being compared on price and on whether they can keep the same safety rules: `docs/giving/PROCESSORS.md`. Result after two rounds and about 75 providers: build stage one on Stripe, the only one that passes every requirement; Helcim is the one alternative worth written questions; Planning Center Giving is the ready-made price to compare against. |
| 2026-12-05 | The platform must be fully automatable. No manual steps in normal running. Zelle, bill pay and bank file uploads are not part of the design. | Shane |

| 2026-12-05 | **Two stages.** Stage one: Lakeland Family Church only, its own copy, Shane pays. Stage two, only if stage one works: offer it free to other churches. How (open source that each church runs itself, or a shared service run by a small nonprofit) is decided then, with an attorney. Shane wants nothing from it; the aim is that more of each gift reaches the church. | Shane |
| 2026-12-05 | Build so stage two is not blocked: every record is tagged with its church from day one, so the same code can run as one copy per church or as a shared service. | Shane |

| 2026-12-05 | **Open source, plus a free shared service.** All code is open source. Churches may use one free shared service (one system, many churches) or run their own copy. This replaces "each church gets its own copy" as the main offer. Lakeland Family Church is still first. | Shane |
| 2026-12-05 | **Built to the standard of the best long-established open source projects**, because it is open to everyone and others will build on it: code, notes, security, testing. Slower and more careful than the CRM. The standard is being written from a study of such projects: `docs/giving/ENGINEERING-STANDARDS.md`. It also reports that a nonprofit, ChurchApps, already runs a free open source shared giving service on churches' own Stripe accounts; talking to them comes before building the shared service. | Shane |

| 2026-12-05 | **Build our own, from the ground up.** ChurchApps does good work and Shane is glad to support it, but he is not copying it and it does not change the plan: there is room for more than one free tool, and building it himself lets him think it through and build it better. A friendly conversation with ChurchApps is welcome at any point but is not a gate. | Shane |

| 2026-12-05 | **Build with about ten Opus builders at once**, from a build document written by Fable, which makes the decisions and does the final review. `docs/giving/BUILD.md`. Pretend money only; nothing goes live. | Shane |

Open items the shared-service decision creates (parts 1.4 and 1.6 below were written before it and will be
revised): who the operator is in law (Shane personally, or a small nonprofit or a sponsor organization); how
each church's Stripe key and records are sealed from the others and, as far as possible, from the operator;
the California and Hawaii platform laws; and terms between the service and each church. The money rule is
unchanged: each church has its own Stripe account and bank, and no key can move money.

What "Shane pays for hosting" and "hand it to them" mean for the design: the hosting account is set up so it
can be handed over without rebuilding anything. Either it is opened in the church's name from the start with
Shane's card on it, or it is opened by Shane and transferred at handover. The first is simpler and means the
live keys and giving records never sit in an account that is Shane's. Part 1.2 and 1.4 assume the first.

## Read this first: four things that change the earlier plan

1. **Do not use Stripe's subscription tool (Stripe Billing) for recurring gifts.** It charges 0.7% of recurring
   volume. On a recurring card gift that makes the church's cost 2.2% + 0.7% + 30 cents, the same as Tithely
   today. On a recurring bank gift it makes it 1.5%, worse than Tithely's 1% + 30 cents for any gift over $60.
   Recurring gifts are most of the money. So the platform runs its own schedule. That is the largest piece of
   building and testing in this plan.
2. **Shane should hold no login to the church's live Stripe account.** Stripe's "Developer" role can refund,
   pay out and create full-power keys. Stripe has test-only roles ("Sandbox") that cannot see or touch the
   live account. Shane uses those. The live system runs on a limited key the church creates.
3. **One copy per church, not one shared service.** A single hosted service for many churches is the natural
   thing to build and the one design that puts duties on Shane personally (see part 1.6).
4. **The nonprofit rate is not guaranteed and not permanent.** Stripe calls it a "Preview Service" and does
   not publish the rate. The plan has to be worth doing even if Stripe says no, and has to notice if Stripe
   later takes the rate away.

## Is it worth doing? The honest numbers

Per gift, list prices checked 2026-12-05. The nonprofit card rate is reported by third parties, not by Stripe.

| Gift | Tithely today | Own Stripe, nonprofit rate | Own Stripe, standard rate | Saved at nonprofit rate |
|---|---|---|---|---|
| $100 by card | $3.20 | about $2.50 | $3.20 | about $0.70 |
| $100 by bank | $1.30 | $0.80 | $0.80 | $0.50 |
| $500 by bank | $5.30 | $4.00 | $4.00 | $1.30 |
| $1,000 by bank | $10.30 | $5.00 | $5.00 | $5.30 |

What it costs to run: hosting and a database (about $15 a month), an email-sending service (small or free at
this size), and possibly Stripe's fraud tool (see part 2, step 7). Bank gifts cost $4 when they fail and $15
when disputed. Linking a bank account instantly costs $1.50 once per giver; the slower way is free.

So: on $100,000 a year given by card, the saving is about $700 a year before running costs. **The bigger
saving is moving regular givers from card to bank, and that is where the platform should steer people.** If
the church's online giving is small, the money case is thin and the reasons to build are the tools Tithely
does not offer and control of privacy. The church needs its real numbers (yearly online giving, share by
card) to decide. That question is already on the list in `docs/OPTIONS.md`.

---

## Part 1. Architecture that keeps Shane out of the money

### 1.1 The rule in one sentence

Money goes from the giver, through Stripe, to the church's bank account. The platform only tells the church's
own Stripe account what to charge, and writes down what happened.

```
Giver's card or bank
        |
        v
   Stripe (the church's own account; the church is the merchant)
        |                                  ^
        | payout, automatic                | "charge $50 for the General Fund"
        v                                  | (limited key: can start a gift, cannot refund,
Church's bank account                      |  pay out, or change the bank)
                                   The platform (the church's copy)
```

There is no account of Shane's anywhere in this picture, and no place where money waits.

### 1.2 Who owns what

| Thing | Owner | Shane's access |
|---|---|---|
| Stripe account | The church. An officer the church chooses is owner and representative. A second officer is an administrator. | Test-only role (Sandbox Admin). **No live role.** |
| Bank account | The church, in its legal name | None |
| Hosting and database | The church's own account with the host, paid by the church's card | See 1.4 |
| Web address | The church | As today for the website |
| Email-sending service | The church's account, sending from the church's domain | Setup help only |
| Live Stripe keys | Created by a church officer in the Stripe dashboard, pasted by that officer into the church's hosting | Never sees them |
| The code | Shane keeps the copyright. The church gets a written, permanent, free license. (Part 7.) | Writes it |
| Giving records | The church | None in normal running (part 5) |

If Shane wants to cover the hosting cost, the clean way is a gift to the church, and the church pays the host.
Then nothing depends on Shane's card and no church ever pays Shane anything.

### 1.3 The keys

The live system uses **restricted keys**. Each permission is off unless turned on. The church officer creates
two, following a checklist the setup page gives them.

**Key 1, "Giving page"** (takes gifts):

| Permission | Setting |
|---|---|
| Checkout Sessions, PaymentIntents, SetupIntents | Write |
| Customers, Payment Methods | Write |
| Mandates, Events | Read |
| Charges | **Read only** (refunds live under "Charges: Write") |
| Payouts, Transfers, Top-ups | **None** |
| Connect and external (bank) accounts, Account settings | **None** |
| Balance settings, Balance transfers | **None** |
| Application fees, Issuing, Treasury | **None** |
| Webhook endpoints | **None** (the officer adds the webhook address in the dashboard) |
| Everything else | None |

**Key 2, "Reconcile"** (checks deposits; reads only):

| Permission | Setting |
|---|---|
| Balance, Balance transactions, Payouts, Charges, Disputes, Report runs, Files | Read |
| Everything else | None |

What the platform therefore **cannot** do, even if its code were wrong or stolen: issue a refund, send a
payout, change the bank account, move money to another Stripe account. Refunds are made by a church officer in
the Stripe dashboard; the platform sees them afterwards and corrects its records.

A test in the automated suite proves this on every change: it uses a key built the same way in a Stripe
sandbox and checks that refund, payout, transfer and bank-account calls are refused (part 6.3). One row of
Stripe's permission table (creating a refund) could not be read during research, so this test is the proof.

### 1.4 Shane's access to the running system

Two honest levels. The church picks.

| | Level A: simple | Level B: strict (recommended once past the pilot) |
|---|---|---|
| Shane's login to the church's hosting | Yes, as a member | No |
| How new code goes live | Shane deploys | Shane publishes a release. A church officer presses "deploy" on a page that shows what changed. |
| Can Shane read the live database or keys? | Technically yes. Stated in the privacy policy, covered by the written agreement, logged by the host. | Not in normal running. A church officer can grant access for a stated reason and a set time, and it is logged. |
| Can Shane move money? | No, in both. The keys cannot. | No |

In both levels there is one thing software cannot remove: whoever writes the code is trusted not to hide
something in it. The defences are that the church can have anyone review the code, releases are small and
described in plain words, and the keys cannot move money whatever the code does.

### 1.5 How a gift flows

1. The giver picks amount, fund and how often on the church's giving page (our page, on the church's site).
2. They are sent to **Stripe's own hosted checkout page** to enter a card or connect a bank. Card and bank
   numbers never touch our system. This is also the lowest level of card-security paperwork for the church.
3. Stripe tells our system what happened by a signed message (a webhook). The webhook, not the return page,
   is what we trust.
4. We record the gift and send the receipt.
5. Stripe pays the church's bank on its automatic schedule.
6. When each payout lands, the reconcile job matches it, gift by gift, to the cent (part 6.5).

For a recurring gift, step 2 also saves the payment method with the giver's written authorization. After that
our scheduler asks Stripe to charge it on each due date.

### 1.6 Other churches, without Shane ever in the flow

| Option | What it is | Verdict |
|---|---|---|
| **A. One copy per church** | Each church has its own Stripe account, its own hosting account, its own web address, its own keys, its own database. Same code, different settings file. | **Recommended.** Shane supplies code and a setup guide. He holds no church's keys or data. |
| B. Stripe App that hands out the key | A small listed app that, when a church installs it, makes the limited key with exactly the right permissions. Still one copy per church. | Later, if more than a handful of churches join. Shane (or better, a church body) becomes an app publisher and signs Stripe's developer agreement. An attorney should read that agreement first. |
| C. One shared service Shane runs | Churches sign up; one server holds every church's key and data. | **Not recommended.** No money touches Shane, but he would hold many churches' keys and giving data, could count as a "charitable fundraising platform" in California and Hawaii (registration, yearly fees and reports, even when free), as a service provider under bank-network and card-security rules, and would likely fall outside the volunteer protection law. |
| D. Stripe Connect | Stripe's product for platforms. | **Never.** Stripe's terms make the platform liable for the connected accounts' disputes and refunds "regardless of whether fees are charged". |

Option A is not a handicap. "The platform" is one codebase that every church's copy runs; improvements reach
every church by updating its copy. What it costs is a setup step per church (about an hour with the guide) and
a small hosting bill each church pays itself.

Rules that hold for every church:

- The church pays its own vendors. Nobody pays or repays Shane.
- No list or directory of churches, and no giving page that looks like a third-party service.
- Each church writes or approves its own words. The platform ships neutral defaults.
- A church collects only for itself.
- Before the second church: the attorney questions on California and Hawaii (`LEGAL-RESEARCH.md` 4.3).

### 1.7 Built to be changed

The first church is Nazarene, in Florida, on Stripe, with Breeze. None of that is baked in.

- **A church profile**, one file per church: legal name, address, contact, funds and their descriptions, every
  word the giver sees, fee rates, time zone, how long records are kept.
- **A policy section** in that profile: who may see individual gifts, whether an audit role exists, how many
  people sign off the monthly check, the small-group threshold. These are the choices that differ by church
  and by denomination.
- **Feature switches**: cover-the-fee, bank gifts, card gifts, each recurring schedule, the percent
  calculator, text reminders. Off until the church asks.
- **All giver-facing words in one place**, versioned, so the church can read and approve every sentence and a
  change of wording is not a change of code.
- **Thin edges.** The payment processor sits behind one small interface, and so does any export to church
  software (Breeze today). The core (gifts, schedules, funds, statements, checks) does not know which is used.
- **Numbered database changes**, never edited after release, and short decision records in `docs/adr/`.
- Same stack as the rest of this repo's plans: Python (FastAPI), Postgres, plain web pages, Render.

---

## Part 2. The church's setup page

A single web page for whichever officer the church chooses. (Earlier notes called this "Pastor Rick's wizard".
Per Shane, the church decides who does it. The church may want to know that the Nazarene Manual, paragraph
127, limits a pastor's access to church financial accounts, and that the treasurer is the usual fit.)

### 2.1 How the page behaves

- One step on screen at a time. Large type. A big "Done, next" button. A "Call Shane" line on every step.
- **It collects nothing.** Tick marks are saved only in that person's own browser. Nothing they type on Stripe
  passes through our page.
- Anything we already know is shown ready to copy, with a "Copy" button.
- **Personal details are entered on Stripe's own site by the officer, alone.** The page says so in plain words.
  Shane never types them, sees them, or holds a copy.
- It can be printed as a checklist.

### 2.2 What we can fill in ahead of time

| Item | Value | Status |
|---|---|---|
| Public name | Lakeland Family Church | Known |
| Legal name | Exactly as the IRS has it | **Church to supply.** Often differs from the public name. |
| EIN | | **Church to supply** |
| Address | 101 West Main Street, Suite 150, Lakeland, Florida | From the website. Church to confirm, with ZIP. |
| Website | lakelandfamilychurch.com | Known |
| Support email | admin@lakelandfamilychurch.com | From the website. Church to confirm. |
| Support phone | | Church to supply |
| Business type | Nonprofit organization | Suggested |
| Industry | Religious organizations | Suggested. Be accurate; do not pick "charity" to chase a rate. |
| What you do | "Lakeland Family Church is a Church of the Nazarene congregation. This account receives tithes and offerings from our members and friends. Nothing is sold." | Draft for the church to approve |
| Name on givers' statements | LAKELAND FAMILY CH | Suggested. Clear names prevent "I don't recognize this" disputes. |
| Nonprofit request message | See step 8 | Draft |

### 2.3 The steps and their words

Draft wording. The church approves every word before anyone sees it.

**Start**

> **Set Up Online Giving**
> This takes about 40 minutes, in two sittings. You will need a few papers first. We will tell you where to
> find each one. You can stop and come back any time.
>
> You should be someone the church has chosen to look after this account, such as the treasurer.

**Step 1. Find The Church's Tax Number**

> You need two things, exactly as the IRS has them:
> 1. The church's legal name.
> 2. The church's tax number (EIN). It has nine digits, like 12-3456789.
>
> **Where to look:** the letter the IRS sent when the number was issued, a payroll tax form, or the church's
> bank papers.
>
> **Can't find it?** Call the IRS at 800-829-4933, weekdays 7 to 7. Say: "I need a 147C letter for our
> church." They will ask who you are. They can read you the number and mail or fax the letter.
>
> Write the name down letter for letter. Even a comma matters.

**Step 2. Ask For The Tax-Exempt Letter**

> Our church is tax-exempt as part of the Church of the Nazarene. The denomination's office gives each church
> a letter that says so.
>
> **Ask for it here:** [the General Secretary's 501(c)(3) letter form]
> You will be asked for the church's name, tax number and district (Florida District).
>
> Ask now. It may take a while to arrive. You need it for step 8, not before.

**Step 3. Get A Bank Paper**

> Stripe will ask for the bank account that gifts are paid into. It must be the church's own account, in the
> church's legal name.
>
> Have ready: the routing number and account number, and one of these: a voided check, a bank statement, or a
> letter from the bank.

**Step 4. Tell The Board**

> Opening this account is a church decision. If your board has not already agreed to it, ask before you go on.
> (Each church decides what approval it needs. Keep a note in the minutes.)

**Step 5. Open The Stripe Account**

> Go to stripe.com and choose "Start now". Use a church email address that more than one officer can reach.
>
> Stripe will ask about the church. Copy these in:
> [each prefilled item with a Copy button]
>
> **Then Stripe will ask about you.** Your name, birth date, home address and the last four digits of your
> Social Security number. Stripe asks this of one responsible person at every organization. It is not a credit
> check and the church's money does not become yours.
>
> **Type these yourself, on Stripe's page. Do not give them to Shane or anyone else. Nobody should be looking
> over your shoulder.**

**Step 6. Lock The Door**

> 1. Turn on two-step sign-in for yourself. Stripe will walk you through it. A passkey or the code app on your
>    phone is best.
> 2. In Settings, Team: turn on "Require two-step authentication".
> 3. Add one more church officer as an Administrator. If you are ever away, they can get in.
>
> Do not share your sign-in with anyone.

**Step 7. A Few Settings**

> We will go through these together on the phone. Each takes a minute.

| Setting | Choose | Why |
|---|---|---|
| Payouts | Automatic, daily | Needed so each deposit can be checked gift by gift |
| Bank debit classification | "Don't classify any transactions as goods" | Gifts must not be labelled as purchases |
| Link | Off | Simpler screens for givers; fewer accessibility problems |
| Link instant bank payments | Off | Costs more than a card at the nonprofit rate |
| Adaptive pricing, invoices | Off | Not needed; each adds a fee |
| Stripe's own receipt emails | Off | The platform sends the church's own receipts |
| Fraud tool (Radar) | **Radar Lite, chosen before January 22, 2027** | On that date Stripe starts charging accounts left on the old plan. Ask Stripe whether Lite stays free on the nonprofit rate. |
| Statement name | LAKELAND FAMILY CH | So givers recognize the charge |

**Step 8. Ask For The Nonprofit Rate**

> Sign in to Stripe first. Then open this link: [Stripe's nonprofit pricing request form]
> Attach the letter from step 2 and paste this message. Fill in the blanks.

> We are Lakeland Family Church, a local congregation of the Church of the Nazarene, and we are applying for
> nonprofit pricing.
>
> Account ID: ________ (Settings, Business, Account details)
> Registered email: ________
> EIN: ________
>
> More than 80% of the payment volume on this account will be tax-deductible donations. This account is used
> only for tithes and offerings. We sell nothing through it.
>
> Churches are tax-exempt under section 501(c)(3) without an individual IRS letter (IRC 508(c)(1)(A)). We are
> covered by the Church of the Nazarene's IRS group exemption, number 1588. Attached: the denomination's
> letter confirming our church is included, and our IRS letter showing our legal name and EIN.
>
> Please also tell us:
> 1. The exact rates for ordinary cards, American Express and international cards.
> 2. Whether Radar Lite and 3D Secure remain free at this rate.
> 3. Whether fees will still appear on each charge, or be billed separately.
> 4. The date the rate takes effect.

**Step 9. Give Shane A Test Seat**

> In Settings, Team, invite Shane with the role **Sandbox Admin**. This lets him build and test with pretend
> money. He cannot see or change anything real. Do not choose any other role.

**Step 10. Wait, Then Tell Us**

> Stripe usually answers within one to two weeks. They will email you.
> When they do, come back to this page and press **Stripe Said Yes** (or **Stripe Said No**). Type the date and
> the rates from their email.
>
> You are done for now. Thank you. Nothing is switched on yet.

**Later, at go-live** (a separate short page): create the two limited keys from a tick list that matches part
1.3 exactly, add the webhook address, and paste each into the church's hosting. The page checks each key
before accepting it: a key that starts with `sk_` (full power) is refused with the words "This key can do too
much. Please make a restricted key."

### 2.4 Plan for a no, or a slow yes

The research found no report, either way, of Stripe accepting a group exemption letter from a church that is
not listed by name with the IRS. If Stripe says no: ask what document would do, go back to the denomination,
and try again. Giving on the platform can still start at the standard rate if the church wants it (bank gifts
are cheaper than Tithely at any rate). The discount is reported not to be applied backwards.

---

## Part 3. Knowing when Stripe approves

### 3.1 What Stripe exposes

**There is no switch to read.** The research checked the account object, the list of webhook events, and the
changelog. Stripe's own rate for an account appears only in the dashboard (Settings, Plans and fees) and in
the email Stripe sends. So a watcher cannot ask Stripe "are we approved?".

What a watcher **can** see is the fee Stripe actually took on each real gift.

### 3.2 The design: a person says yes, the system checks it is true, and keeps checking

Four states, shown on the church's admin page:

`Not applied` → `Applied (date)` → `Church says approved (date, rates)` → `Verified on real gifts (date)`

and one alarm: `Rate no longer matches`.

1. **The officer presses "Stripe Said Yes"** and enters the date and rates from Stripe's email. Costs nothing,
   cannot be wrong about what Stripe said, and keeps Shane out of the church's email.
2. **The system verifies on real gifts, by itself.** For each new card gift it reads the fee Stripe took. It
   only judges "clean" gifts: US dollars, a US Visa, Mastercard or Discover card, no currency conversion. It
   compares the fee with what the entered rate predicts, using Stripe's rounding (half a cent rounds up). On
   a $10 gift: 52 cents at 2.2% + 30, 59 cents at 2.9% + 30. After two clean gifts in a row match, the state
   becomes Verified. No "canary" payment is needed, because real gifts do the job. If a week passes with no
   clean gift, the page suggests an officer make an ordinary small gift by card.
3. **A daily check keeps watching.** If a clean gift ever stops matching, the alarm state shows and the church
   officers are emailed. This catches Stripe ending the program or the church drifting below the 80% test.
4. **Until Verified, "cover the fee" uses the standard rate.** It never assumes a discount nobody has seen.

Traps the design handles:

- **The fee arrives late.** On new Stripe accounts the fee is filled in after the payment succeeds. The system
  waits for Stripe's `charge.updated` message instead of reading it at once.
- **The fee may read zero.** Stripe can move accounts with special pricing to "standalone fees", where each
  charge shows a fee of zero and the real fees are billed in a lump. If the system sees zero, it says
  "Stripe is billing fees separately" and falls back to Stripe's fees report a few days later. It never reads
  zero as "free".
- **Test mode cannot prove it.** Nothing says Stripe's sandbox shows a discounted rate. The checker is tested
  with made-up fee records (part 6.6).
- The checker uses only amount, card brand, card country and fee. It never needs to know who gave.

### 3.3 "Switched on" is still a human decision

Approval of the rate does not turn anything on. Going live is the written checklist in part 6.9, with Shane's
yes and the church's yes. The rate state is one line on that checklist.

---

## Part 4. Giving features, in order

Each stage stands alone. The church can stop after any one. Nothing in a later stage is built until the
church asks for it.

| Stage | What the giver gets | What it needs underneath |
|---|---|---|
| 0. Foundations | Nothing visible | The ledger, funds, webhook handling, the deposit check, receipts, roles, the test suite |
| 1. One-time gifts | Give once, by bank or card, to a fund. A receipt by email. | Stripe hosted checkout |
| 2. Recurring gifts | Weekly, every two weeks, twice a month, monthly. "Manage My Giving": see, change, pause, stop. | Our scheduler; written authorizations; failure emails |
| 3. Cover the fee | An optional box | Correct arithmetic; honest words |
| 4. Statements | A yearly statement by email or print; download any time | The CPA's sign-off on wording and dates |
| 5. Percent calculator | "I am paid $X every two weeks and want to give Y%." Works out the amount on the giver's own device and sets up an ordinary recurring gift. | Nothing new. A yearly "is this still right?" note. |
| 6. Confirm each gift | For people whose pay changes: a reminder on payday, they confirm the amount, it is taken. | A saved bank account under a standing authorization |
| 7. Bank-linked giving | The system sees the paycheck land and gives the percent | The most private data and the most to keep safe. Only if givers ask. See `docs/GIVING-PLAN.md`. |

### 4.1 One-time gifts

- Amount buttons and a typed amount. A sensible minimum (suggest $5) and a maximum, set by the church.
- Fund from the church's list. No free-text box.
- **Bank is shown first and explained in one line:** "Giving from your bank costs the church less."
- A review step before leaving for Stripe: "You are giving $50 to the General Fund, one time. Change or
  Continue."
- Bank gifts show as "on its way" for about four business days, then "received". A bank gift is never counted
  as received until Stripe says so.
- Protection against card thieves testing stolen numbers on the page: Stripe's hosted page has its own
  checks; ours adds a rate limit, a minimum amount, and an "off" switch.

### 4.2 Recurring gifts

Why our own scheduler: Stripe Billing's 0.7% (see "Read this first"). What that means we must build well:

- **One row per due gift**, with a rule in the database that a schedule cannot have two gifts for the same
  date. A double charge would need two rows, and the database refuses the second.
- **A fixed request label** for each attempt, so that if we ask Stripe twice for the same gift, Stripe answers
  with the first result and charges once.
- **Write down, then ask.** We record that we are about to charge before calling Stripe, so a crash in the
  middle is found and finished, never repeated.
- **Once a day**, with a daily ceiling on the total, set by the church. If the run would exceed it, it stops
  and tells the officers.
- **A pause switch** for all recurring gifts, one click, for the officers.
- **Retries.** Bank: only for "not enough money", at most twice. Card: a few spaced tries on soft declines
  only. Never after "stop", "revoked", "closed" or "unauthorized". An email to the giver after every failure,
  with a link to fix it. No silent catching up of missed gifts.
- **Month ends.** A gift set for the 31st runs on the last day of shorter months. Shown to the giver when they
  set it up.
- Stripe is building a tool that would run retries for saved cards and bank accounts without Billing. It is in
  private preview with no price. Look again when it is released.

The giver's authorization (required by the bank and card rules) is its own clearly labelled box with a tick
and a button. A copy is emailed and can be printed. We keep the exact wording they saw for as long as the gift
runs plus two years. Draft wordings for the attorney are in section 4.4.

Stripe's hosted page shows its own standard bank wording, which mentions "services" and "30 days notice". Our
page shows the church's plain terms first, so the giver has read the real promise (stop any time) before they
see Stripe's.

### 4.3 Cover the fee

> ☐ Add about $0.81 to help with processing costs, so the church receives about the full $100.
> (Shown for a $100 bank gift. A card gift at the standard rate would show about $3.30.)
> This is optional. All of it goes to Lakeland Family Church.

- Unticked by default. The same offer for bank and card.
- The sum: `(gift + fixed fee) / (1 - rate)`, rounded up to the cent, using the rate for the method chosen and
  the verified account rate (part 3). The word "about" is there because the exact fee depends on the card.
- One charge. One total on the receipt.
- The split is stored for the church's books.

### 4.4 Wording drafts for the attorney

Plain, short, large. Brackets are filled in by the system. **Drafts only.**

**Receipt (every gift)**

> Thank you. Lakeland Family Church received your gift.
> Date: [date]. Amount: $[amount]. Fund: [fund]. Paid by: [bank or card].
> No goods or services were provided in exchange for this gift, other than intangible religious benefits.
> [Legal name], [address]. Questions: [phone], [email].

**Repeating bank gift**

> **Permission For A Repeating Bank Gift**
> I, [name], give Lakeland Family Church permission to take $[amount] from my [bank] account ending in [last
> four], [every week on Sunday], starting [date], until I stop it.
> If a date falls on a weekend or holiday, the gift may be taken the next business day.
> If the church ever needs to change the amount or the date, it will tell me in writing first: 10 days ahead
> for the amount, 7 days ahead for the date.
> **To stop or change this gift:** use the Manage My Giving link in any email from the church, or call
> [phone]. Please do this at least 3 business days before the next gift. I can also ask my bank to stop a
> payment.
> I own this account or am allowed to use it.
> Today is [date]. By ticking the box and pressing Start My Gift, I am signing this. A copy will be emailed
> to me. I can ask for a paper copy.

**Repeating card gift**

> **Permission For A Repeating Card Gift**
> I, [name], give Lakeland Family Church, [address], [phone], permission to charge my [brand] card ending in
> [last four], or the card that replaces it, $[amount] [every month on the 1st], starting [date], until I
> stop it.
> **To stop:** use the Manage My Giving link in any receipt, or call [phone].
> If a charge does not go through, the church will email me. It will not keep trying.
> Today is [date]. By ticking the box and pressing Start My Gift, I agree. I will get a receipt after each
> gift.

**Saved bank account, confirm each gift (stage 6)**

> I give Lakeland Family Church permission to keep my bank account ending in [last four] on file. Nothing is
> taken unless I press Give Now and confirm the amount. I can remove this account at any time in Manage My
> Giving or by calling [phone].

**Giving page footer**

> Gifts are made to Lakeland Family Church and are tax-deductible as the law allows. Gifts to a named fund are
> used for that purpose. If that need is met or ends, the church may use the gift where it is most needed.
> Online giving is for adults, or for students with a parent's permission.
> Giving from a retirement account, a donor-advised fund, or with stock? Please call the office.

### 4.5 Statements

- One statement per giver per year: every gift with date, amount and fund, and the required sentence.
- Sent to **every** giver in January, by email, with a printable large-type version. The church prints and
  posts for anyone without email.
- Dates: card gifts by charge date; bank gifts by the rule the CPA sets; always in the church's time zone.
- A gift that was refunded or came back is left off. If a statement already went out, a corrected one follows.
- We keep a copy of what was sent, when and to which address.
- A December notice on the giving page: "Bank gifts take a few days. To count for this year, give by card, or
  give by bank before December [date]."

---

## Part 5. Blind by default, and the church's decisions

### 5.1 What "blind" means here

Staff and leaders see totals. They do not see what a person gives. **It does not mean the records do not exist
or that nobody can ever produce them.** The church must be able to answer a giver, the IRS, an auditor or a
court. The privacy policy has to say exactly that, in plain words, and must not promise more.

### 5.2 Where the data lives

| Data | Where | Why |
|---|---|---|
| Card and bank numbers | Stripe only | We never see them |
| Name, email, postal address | **Stripe only** (the Stripe customer record) | Our database then holds no names. A copy of it tells a thief nothing about who gave. |
| Gift amount, date, fund, status | Our database, against a random giver number | Needed for totals, checks and statements |
| A scrambled form of the email | Our database | Only to find the right giver when they sign in. It cannot be turned back into the email. |
| The authorization each giver agreed to | Our database (wording, version, time) and Stripe (their own record) | Required to be kept |
| Passwords, ID numbers, birth dates, notes, location | **Nowhere** | Not needed; each would raise the stakes of a break-in |

Statements and receipts are put together at the moment of sending: amounts from our database, name and
address fetched from Stripe for that one giver, then sent. We keep a record that it was sent and a sealed copy.

Givers sign in with a link emailed to them. No passwords.

### 5.3 Who sees what (defaults; every line is a setting)

| Role | Sees | Notes |
|---|---|---|
| Giver | Their own gifts, schedules and statements | |
| Leaders and staff | Totals by fund and by period | A total is hidden when fewer than three people gave to it in that period, so nobody can be picked out |
| Bookkeeper | Each deposit broken down by fund, fees and corrections | No names |
| Giving steward (one person and a backup, named by the church) | An individual's record, to fix a problem or answer that giver | Must type a reason. Every look is logged. |
| Reviewers (audit) | The totals, the log of who looked at what, and a sample of records through the steward | Off unless the church turns it on |
| Shane | Test data only | See 1.4 |

The log of who looked at what cannot be edited, and the church's officers get a monthly summary of it.

> **Note, 2026-12-06 (build, fix round 2).** "Totals by fund and by period" now means: totals of money **already
> paid into the bank**, brought up to date **once a month** by default (a church may choose "after each
> deposit", which a second officer must approve). Each update adds whole deposits, never part of one, and
> waits until at least three new givers are in it. This keeps the totals screen and the deposits screen from
> being subtracted from each other to find one person's gift. Money not yet in the bank appears on the
> totals screen later. What can still be worked out is listed in
> `giving/docs/build-notes/fix-round-2.md` (for example, a deposit that holds the end of one month and the
> start of the next).
>
> **Note, 2026-12-06 (build, fix round 3).** A month's total now means **the money that reached the bank in
> deposits dated in that month**: all of a deposit's money is counted in the month (and year) the deposit is
> dated, never split across two months. A gift made on 31 December and deposited on 3 January is in January's
> total of the next year. This closes the month-end case above. A giver's own year-end statement is still by
> the date of each gift (the tax rules need that). See `giving/docs/build-notes/fix-round-3.md`.

**A hole to know about:** the Stripe dashboard shows names and amounts to nearly every kind of user, including
"View only". The blind design holds only if very few people have a Stripe login. Refunds and disputes need
one. Everyone else uses the platform's totals screens.

### 5.4 What blindness cannot do

- It cannot hide records from a subpoena, an IRS question about a giver, or the church's own duty to keep
  records.
- It cannot, by software alone, take away access that a church's own rules give someone. (For this church, the
  Nazarene Manual says the pastor "shall have access to all records of the local church". The church can
  adopt a practice of not looking; the system can log if anyone does. That is the church's call.)
- It does not cover the person who writes the code, unless the church chooses Level B in 1.4.

### 5.5 Decisions for the church

1. Is giving kept blind from the pastor and staff? If so, by what church policy?
2. Who is the giving steward, who is the backup, and who appoints them?
3. Who holds Stripe logins? (Fewest possible.)
4. May reviewers open a sample of individual records each year?
5. Is a simple yes or no ("gives regularly") ever needed, for example for nominations, and who may ask for it?
6. How long are records kept?
7. Level A or Level B for Shane's access?

---

## Part 6. Test strategy

Nothing goes live until every layer below is green and the checklist in 6.9 is signed.

### 6.1 Ground rules

- **No real giver data in any test, ever.** All test givers are invented and look invented ("Test Giver 014",
  `giver014@example.test`). Fixtures are generated from a fixed seed so every run is the same.
- **Tests run blind too.** A check fails the build if any real-looking name, email or live Stripe ID appears
  in a fixture, a log or a screenshot.
- **Shane never presses a real button on the live account to test.** Live tests are done by church officers
  with their own money (6.8).
- Money is whole cents everywhere. No decimals that can drift.
- Every bug found gets a test before it gets a fix.
- Tests run on every change. A red test blocks release.

### 6.2 The layers

| Layer | What it proves | Uses |
|---|---|---|
| 1. Unit | Each sum and rule is right | No network |
| 2. Simulated time | The scheduler behaves over years | Our own clock, fast-forwarded |
| 3. Fake messages | We handle everything Stripe can tell us, in any order | Signed made-up webhooks |
| 4. Stripe sandbox | It really works against Stripe | The church's sandbox, pretend money |
| 5. Permission | Nobody sees or does what they should not | Every role against every screen and address |
| 6. People | Real givers can use it | Older volunteers, phones, large text |
| 7. Live pilot | It works with real money, small and watched | Church officers, then a few givers |

### 6.3 Money and key safety tests

- **The key cannot move money.** In the sandbox, with a key built from the same checklist the church uses:
  refund, payout, transfer, bank-account change and top-up calls must each be refused. This is the standing
  proof of "never touches the money". It runs on every change and before every release.
- The setup page refuses a full-power key.
- The code contains no call to any payout, transfer, refund or Connect address. A check scans for them.
- Fee arithmetic: for thousands of amounts and every rate, the church nets at least the intended gift and the
  extra is never more than a cent above the exact figure.
- Rounding matches Stripe's stated rule on known examples.

### 6.4 Scheduler tests (simulated time)

Stripe's "test clocks" do not help here: they drive Stripe's subscriptions, do not collect bank debits, and
allow only three customers each. So the scheduler takes its clock from a setting, and tests wind it forward.

- Three simulated years of weekly, two-weekly, twice-monthly and monthly gifts: every due gift happens exactly
  once. Includes the 29th, 30th and 31st, February in a leap year, the clock changes in March and November,
  and New Year's Eve in the church's time zone.
- **Crash at every step.** The run is killed before recording, after recording, during the call to Stripe and
  after it. On restart: no gift is charged twice and none is lost.
- Run the same day twice, and two runs at once: one charge each.
- Stripe is down or slow: gifts wait and are picked up; nothing is doubled.
- Pause, resume, change amount, change date, cancel on the due day, cancel while a bank gift is on its way.
- The daily ceiling stops the run and alerts.
- Retries: only the allowed reasons, only the allowed number, never after a stop or revoke.
- A card replaced by the bank carries on; a blocked bank account stops the schedule and emails the giver.

### 6.5 Deposits, to the cent

For every payout: the gifts, less fees, refunds, disputes and returned gifts, must equal the amount that
reached the bank. Not close. Equal.

- Made-up payouts covering every kind of line: gift, fee, refund, part refund, dispute lost, dispute won,
  dispute fee, bank gift returned after it had "succeeded", failed-payment fee, a negative payout where Stripe
  takes money back from the bank.
- In the sandbox: real test gifts, a real test payout, and the same check.
- By fund: fund totals plus fees plus corrections equal the payout.
- If a payout does not match, the month cannot be signed off and the officers are told which line is off.
- A yearly total that ties to the form Stripe sends the church (1099-K).
- If the church wants it: two people sign off each month's check in the system.

### 6.6 Messages from Stripe (webhooks)

- A message with a bad signature, an old timestamp, or the wrong secret is refused.
- The same message twice changes nothing the second time.
- Messages out of order (success before "processing", refund before success) end in the right state.
- A missed day is filled in from Stripe's event list.
- Every outcome Stripe can report for a card and for a bank gift has a test, including the awkward ones: the
  bank gift that fails days later, the dispute on a gift already paid out, the refund made in the dashboard.
- The rate checker (part 3): made-up fee records for the nonprofit rate, the standard rate, American Express,
  an international card, a fee of zero, and a late fee.

### 6.7 Sandbox, permissions, statements, people

**Stripe sandbox matrix.** Stripe's test cards and bank accounts cover: success; declines (general, no funds,
expired, wrong code); a card that needs extra verification; disputes won and lost; a refund that fails; bank
account closed, no funds, not authorized, disputed; bank verification by small deposits, including failing it.
Each has a scripted test from the giving page to the ledger.

**Permission tests (the blind proof).**

- For every role and every screen, address and export: a table of what must and must not come back. The test
  walks the whole table. A new screen without a row fails the build.
- Staff and leader roles never receive an individual amount or name, in a page, a download, an error message
  or a web address.
- Small-group hiding: totals with one or two givers are hidden, and cannot be worked out by subtracting one
  total from another.
- The steward must give a reason, and the look appears in the log. The log cannot be changed or deleted.
- A copy of the database contains no names, emails, addresses, card or bank numbers. A test dumps it and looks.
- Server logs contain no names, amounts tied to a person, or keys.

**Statement tests.**

- A set of invented givers with known answers, including: a gift at 11:50 p.m. on December 31; a bank gift
  started in December and taken in January; a refund in the next year; a returned bank gift; a giver with 104
  weekly gifts; a giver who changed email.
- Every statement total equals the sum of that giver's gifts in the ledger and in Stripe.
- All statements for a year add up to the year's giving.
- The required sentence is on every one. Checked by test, and the wording by the CPA.
- A dry run of the real year-end, checked by hand by the steward for a few givers who agree, before any are
  sent.

**People tests.** Five or more older volunteers give a pretend gift on their own phone while someone watches
quietly. Large text, a screen reader, a keyboard only, a slow connection. Every word read aloud by a church
leader before approval.

**Safety tests.** Rate limits hold. The page refuses a flood of tiny gifts. No outside scripts on giving
pages. The "off" switch works and sends givers to the Tithely page.

### 6.8 Rollout beside Tithely

Tithely stays on throughout. Givers move one at a time, when they choose.

| Stage | Who | Real money? | Passes when |
|---|---|---|---|
| A. Sandbox | Shane | No | All automated layers green for two weeks of changes |
| B. Show and read | Church leaders | No | They have used every screen and approved every word |
| C. Professional review | CPA, attorney | No | Their questions in `LEGAL-RESEARCH.md` section 9 are answered in writing |
| D. Officer test | Two church officers, own money | Yes, small | Each of: a card gift, a bank gift, a recurring gift through two cycles, a stop, a refund made in the dashboard, a failed card. One payout matched to the cent. Receipts correct. |
| E. Pilot | 5 to 10 givers who volunteer | Yes | Two full months, two monthly checks signed, no unexplained cent, and the pilot givers say it was easy |
| F. Open | Anyone who chooses | Yes | Offered beside Tithely. Recurring givers are helped across one by one, and their Tithely gift is stopped the same day the new one starts. |
| G. First year end | Everyone on the platform | | Statement dry run checked by hand, then sent |
| H. Tithely off | | | Only after the last recurring giver has moved and a year-end has gone cleanly. The church decides. |

Moving saved cards from Tithely in bulk is possible in theory but depends on Tithely, and saved schedules do
not move at all. Plan on each giver setting up again, with help.

### 6.9 Go-live checklist

Signed on paper or by email by Shane and by the church. No box is assumed.

- [ ] Church leadership has asked for this, in writing, and it is in the minutes.
- [ ] The church's Stripe account is open, with two officers, two-step sign-in required, automatic payouts.
- [ ] Shane's only Stripe role is Sandbox Admin. Checked on the Team page by an officer.
- [ ] Live keys are restricted keys created by an officer from the checklist. The key-safety test passes.
- [ ] Nonprofit rate: state is ________ . (Not required to go live. Recorded so nobody assumes.)
- [ ] Fraud tool plan chosen. Bank debit classification set. Link off.
- [ ] Hosting, database, domain and email accounts are in the church's name, with two officers on each.
- [ ] All automated tests green on the exact version being released.
- [ ] Stages A to D passed (for the pilot) or A to E passed (for opening).
- [ ] CPA has approved receipt and statement wording and the bank-gift date rule.
- [ ] Attorney has reviewed the authorizations, privacy policy and volunteer agreement.
- [ ] Volunteer agreement signed. Board approval recorded.
- [ ] Insurance agent has answered in writing.
- [ ] Privacy policy published and matches what the system does, line by line.
- [ ] The church's one-page fraud procedure for bank gifts is adopted.
- [ ] Every runbook in part 7 has been walked through by a church volunteer, not Shane.
- [ ] Backup restored successfully in a test.
- [ ] The "off" switch has been tried.
- [ ] Giving steward and backup named.
- [ ] **Shane: yes.** Date ________
- [ ] **The church: yes.** Name, office, date ________

---

## Part 7. Running it when Shane is away

### 7.1 The principle

The church must be able to run it, pause it, and walk away from it without Shane. Every account is the
church's. Two officers can get into each. The way back to Tithely is one switch.

### 7.2 Runbooks

One page each, large type, numbered steps, written for a volunteer. Each is tested by having a volunteer follow
it cold.

| Runbook | When |
|---|---|
| Monthly Check | Each month: match deposits, read the access log, sign off |
| A Giver Wants To Stop Or Change | Any time. Same day. |
| A Gift Did Not Go Through | When the system emails |
| Give Money Back | A mistake or a double gift. Done in Stripe by an officer. |
| A Giver Disputed A Gift | When Stripe emails. Bank disputes cannot be fought; card disputes can. |
| Send A Statement Again | A giver asks |
| Year End | December notice, January statements |
| An Officer Is Changing | Add the new person, remove the old, update Stripe's named representative within 7 days |
| Turn Giving Off | Anything looks wrong. One switch. Givers are sent to the Tithely page. |
| Something Looks Wrong | Suspected break-in: who to call, tell Stripe within 48 hours, the 30-day notice rule |
| Stripe Sent An Email | What each common Stripe email means and whether to act |
| Update The Software | How a new release is approved and installed |
| Get The Data Out | Export everything the church owns, any time |
| Leave The Platform | How to stop using it cleanly and keep the records |
| Yearly Chores | Card-security form in Stripe, review the fraud procedure, test a backup, check who has logins |

### 7.3 If Shane is unavailable

- **A day or a week:** nothing needs him. Gifts, receipts and the daily run carry on.
- **Something breaks:** Turn Giving Off. Givers use Tithely. No money is at risk, because money never sits
  with the platform.
- **For good:** the church holds every account and the code license. Another volunteer or a paid developer
  can pick it up from the docs, or the church follows Leave The Platform.
- A sealed envelope in the church safe: where each account is, who the two officers are, recovery codes, and
  this page.

### 7.4 The written understanding between Shane and the church

An outline for the church's attorney to draft. One or two pages. Approved by the board and kept with the
minutes.

1. Shane is an unpaid volunteer. He receives no pay, fee, tip, commission or reimbursement, now or later, and
   has no claim on any church money.
2. The church owns every account and all giving records. Shane's access is limited, logged and can be ended
   at any time.
3. Shane has no access to the live Stripe account and (at Level B) none to live giving records.
4. What goes live is approved by the church. Shane does not publish words that speak for the church.
5. Shane keeps the copyright in the code and gives the church a permanent, free license to use and change it.
   The church may hand it to anyone it hires.
6. The software is provided as it is, with care but without guarantee. The church has had its own CPA and
   attorney review it.
7. Shane keeps church information private and tells the church at once of any suspected security problem.
8. Either side can end the arrangement. Shane hands over cleanly.
9. The church confirms with its insurer how volunteers are covered.
10. If Shane sits on the board, he steps out of votes about this.

Shane should also check, for himself, that nothing in his agreements with his other work gives anyone else a
claim on code he writes for the church.

### 7.5 The church's one-page bank fraud procedure (draft)

Bank-network rules since June 2026 ask every organization that takes bank debits to have a short written
procedure, reviewed yearly. Nacha says it can be simple. A draft for the church to adopt:

> 1. Every bank account is checked by Stripe before first use.
> 2. Two-step sign-in is required for everyone with a Stripe login.
> 3. The payout bank account is changed only by two officers together, after a phone call to the bank on a
>    number we already know.
> 4. Each month an officer reviews returned and disputed bank gifts and notes anything odd.
> 5. An unauthorized return is looked into the same week.
> 6. This page is reviewed each January. Signed: ________

---

## Part 8. Open questions

### For Shane

1. One copy per church (recommended) or a shared service? This is the decision with the most consequences.
2. Level A or Level B for your own access to the live system?
3. Who pays the church's hosting: the church directly, with a gift from you if you wish (recommended), or you?
4. Are you related to anyone on the church staff, or on the board? (It affects who should vote and sign.)
5. Does any agreement from your other work reach code you write on your own time?
6. Should the code be public, private, or shared only with churches that ask?

### For the church (Pastor Rick and the board)

1. Does the church want its own giving tools at all? What is given online in a year, and how much by card?
2. Which officer opens and owns the Stripe account, and who is the second?
3. The church's exact legal name and EIN. Is the church incorporated in Florida, and under what name?
4. Is giving kept blind, from whom, and by what policy? (Part 5.5 has the full list.)
5. Which funds are offered online?
6. Is "cover the fee" wanted?
7. Which CPA and which attorney review this?
8. What does the church's insurance say about volunteers and about online giving?

### For the district or denomination (asked by the church)

1. The 501(c)(3) letter: how long does it take, and can the church be added to the IRS list by name?
2. Is district giving worked out on gifts before or after processing fees?
3. Any view on keeping individual giving private from the pastor by board policy?
4. Is there a denominational giving processor or rate the church should know about? (None was found.)

### For Stripe (asked by the church, mostly inside the nonprofit request)

1. Is the denomination's group letter accepted?
2. Exact rates, including American Express and international cards.
3. Is the fraud tool still free at the nonprofit rate?
4. Will fees be shown on each charge or billed separately?
5. Do amounts added to cover fees count toward the 80% donation test?
6. Does a gift fit the bank-debit terms' "satisfies an obligation" wording?
7. Bank debit limits for a new account.
8. Is there an accessibility report for the hosted checkout page?

### For Tithely (asked by the church)

1. Can giving stay on the free plan while the new platform runs beside it?
2. Will Tithely export saved cards and bank accounts to the church's Stripe account, and at what cost?

### For a CPA and an attorney

The full lists are in `LEGAL-RESEARCH.md` section 9.

### Still unknown after research

- Whether Stripe accepts a group exemption letter (no report either way).
- The real nonprofit rates for American Express and international cards.
- Whether Stripe's sandbox ever shows a discounted fee.
- The exact text of several bank-network rules (paywalled).
- Whether California or Hawaii would treat a free, church-hosted tool as a platform.
- Whether a Florida church is covered by the state breach law. We plan as if it is.
