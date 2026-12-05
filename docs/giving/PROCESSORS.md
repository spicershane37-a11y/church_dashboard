# Giving Platform: Is Anything Cheaper Than Stripe?

Researched 2026-12-05 at Shane's request. Companion to `docs/giving/PLAN.md`. Prices are public list prices
read on that date. They are not quotes. This is research, not advice; the church confirms every number with
the provider, in writing, before relying on it.

Three questions were asked: who is cheaper for cards, who is cheaper for bank gifts, and which of them can
keep the plan's safety rules (above all, a key that can take a gift but cannot refund, pay out or change the
bank).

How to read the status words: **checked twice** means the provider's own page was opened a second time and the
wording confirmed. **Read once** means one researcher opened it. **Not confirmed** means we could not.

---

## Summary

1. **No processor we could build on is much cheaper than Stripe's nonprofit rate for cards.** The one that can
   be (Helcim) wins only when most gifts are on debit cards, and only if two things are confirmed in writing.
2. **For bank gifts, one provider is clearly cheaper (GoCardless), and free ways exist (Zelle, bank bill
   pay)**, each with a real cost in work or privacy.
3. **A ready-made church tool undercuts all of it on price.** Planning Center Giving lists 2.15% + 30 cents on
   cards and a flat 30 cents on bank gifts. This repo's own rule is to buy before building, so the church
   should see this number before deciding to build. It does not offer the things Shane wants to build
   (blind-by-design, percent of income), and whether it has a monthly charge at the church's size was not
   confirmed.
4. **Only Stripe is confirmed to support every safety rule in the plan.** Helcim comes closest among the
   others. Several well-known processors cannot issue a key that takes payments without also allowing refunds.
5. **Recommendation:** build stage one on Stripe, behind a small interface so the processor can be changed.
   Publish free "give by Zelle or bill pay" instructions only if the church accepts that someone will see
   those names and amounts. Keep Helcim and GoCardless as written questions for later. Show the church the
   Planning Center numbers first.

### Cost per gift

| Gift | Tithely today | Stripe, nonprofit rate | Planning Center Giving | Helcim (debit card) | GoCardless |
|---|---|---|---|---|---|
| $100 by card | $3.20 | about $2.50 | $2.45 | about $1.20 | does not take cards |
| $100 by bank | $1.30 | $0.80 | $0.30 | $1.00 | $0.55 |
| $500 by bank | $5.30 | $4.00 | $0.30 | $3.00 | $2.55 |
| $1,000 by bank | $10.30 | $5.00 | $0.30 | $5.50 | $5.00 |

Helcim's card figure is for a regulated debit card and is an estimate: network cost of about 45 cents (the card fee plus
network assessments) plus Helcim's 0.50% + 25 cents. A rewards credit card on Helcim costs more than Stripe's nonprofit rate.

---

## 1. Cards

### 1.1 What cards really cost underneath

Every processor pays the card networks a fee per gift, then adds its own. Flat-rate processors (Stripe,
PayPal, Square) hide the difference. "Interchange-plus" processors (Helcim, Dharma) pass the network fee
through and add a published markup.

| Card type | Network fee | Status |
|---|---|---|
| Debit card from a large bank | 0.05% + 21 cents, plus 1 cent | Read once (Federal Reserve). See the warning below. |
| Visa credit, charity and religious organizations | 1.35% + 5 cents | Read once. Churches (category 8661) are listed as eligible in one bank's published table, not in Visa's own document. |
| Mastercard and Discover charity rates | Charities (category 8398) only. A church pays ordinary rates, about 2% to 2.6% + 10 cents. | Read once |
| Network assessments | About 0.14% + 2 cents per gift | Secondary |

So a debit card gift costs the processor pennies, and a rewards credit card gift costs more than 2%. A flat
2.2% is a bargain on credit and expensive on debit.

**Warning.** The research reports that in October 2026 a federal appeals court upheld striking down the debit
fee cap, with effect expected in mid-December 2026, and that nobody yet knows what replaces it. Read from
secondary sources only. **Not confirmed.** Debit costs could move in either direction. A church on
interchange-plus carries that change directly; a church on a flat rate does not.

### 1.2 The candidates

| Processor | Card price | Other fees | Status | Verdict |
|---|---|---|---|---|
| **Stripe, nonprofit** | About 2.2% + 30 cents (reported; Stripe does not publish it) | None monthly | Rate is secondary | The safe default |
| **Helcim** | Network fee + 0.50% + 25 cents (under $50,000 a month) | No monthly fee. **+0.4% on "Recurring Payments or recurring invoices"**; Helcim says it "doesn't apply to your other Helcim tools". | **Checked twice** | Cheaper for debit-heavy giving, if the 0.4% does not apply to charges our own scheduler makes |
| **PayPal, charity rate** | 1.99% + 49 cents. Advanced cards and Braintree: 2.19% + 29 cents (read once). | "Subject to eligibility, application, and pre-approval" | 1.99% + 49 cents **checked twice** | About the same as Stripe. Worse on small gifts. |
| **Dharma** | Network fee + about 0.10% + 11 cents | About $15 a month, plus a gateway at about $25 a month + 10 cents | **Not confirmed** (site blocked) | Monthly fees cancel the saving below roughly $150,000 a year |
| Square | 2.9% to 3.3% + 30 cents, no nonprofit discount | | Read once | No |
| Stax | $99 a month + 15 cents | | Read once | No, at this size |
| Adyen | Network fee + 0.60% + 13 cents, with a minimum monthly bill | | Read once | Built for large merchants |

### 1.3 The model

Estimated yearly card cost on $100,000 at an average $100 gift. Interchange-plus figures depend on the real
mix of cards, which nobody knows until the church looks.

| Mix of cards | Stripe nonprofit | Helcim | Helcim with the 0.4% recurring fee |
|---|---|---|---|
| 70% debit, 30% credit | $2,500 | $1,796 | $2,196 |
| 20% debit, 80% rewards credit | $2,500 | $2,562 | $2,962 |

Stripe also wins on gifts of $25 or less at any mix, because of Helcim's per-gift fee.

**What this means.** Helcim could save a debit-heavy church roughly $300 to $700 per $100,000. It could also
cost more. And it is weaker on the safety rules (section 3). It is worth two written questions, not a change
of plan.

---

## 2. Bank gifts

### 2.1 Providers

| Provider | Price per gift | Failed gift | Notes | Status |
|---|---|---|---|---|
| **Stripe** | 0.8%, $5 at most | $4 | Disputes $15 and final. Stripe keeps the giver's authorization. | Checked twice (earlier) |
| **GoCardless** | 0.5% + 5 cents, $5 at most | $5 | "A 25% discount on some transaction fees for eligible charities and nonprofits" (which fees is not stated). No US cards. Its own hosted page must be used, or a custom page costs $50 a month. | **Checked twice** |
| Braintree (PayPal) | 0.75%, $5 at most | $5 | Bank gifts are not in its ready-made checkout | Read once |
| Helcim | 0.5% + 50 cents, $8 at most | $5 | The recurring page shows "+ 0.4% recurring fee" beside the bank price | **Checked twice** |
| Square | 1%, $1 to $5 | | Cannot save a bank account for repeat gifts | Read once |
| Authorize.net | 0.75%, no cap, plus $25 a month | $3 | | Read once |
| Dwolla, Plaid, Moov and others | No public price, or minimums from $500 a month | | Not usable by one church | Read once |

### 2.2 The church's own bank

A bank can let the church pull gifts directly. One public price: Chase lists "$25 for the first 25 collections
per month, then $0.25 each". Others publish little. This is the cheapest per gift after free, but the church
then does everything Stripe does for it: checks each account, keeps each authorization, answers the bank's
challenges, and follows the bank-network fraud rules itself. Whoever runs it at the church sees every gift.
**Not realistic for a volunteer-built system.**

### 2.3 Free ways: the giver sends it

- **Zelle.** Usually free to receive, but it depends on the church's bank, and not every bank offers it on a
  business account. No way for software to connect. The gift arrives with a name and a memo.
- **Bank bill pay.** The giver sets up the church as a payee in their own bank's app, once or repeating. Free.
  Arrives as a deposit or a paper check.

Both cost nothing in fees. Both cost a volunteer an hour or two a month matching deposits to givers, and
**that person sees names and amounts**, which cuts against blind giving. The platform would only record these
gifts, from a bank export, so they appear on statements. Nothing about them touches Shane.

### 2.4 Yearly cost on $100,000 of bank giving (about 670 gifts averaging $150)

| Option | Fees per year | Hidden cost |
|---|---|---|
| Tithely | about $1,206 | |
| Stripe | about $830 to $890 | |
| Braintree | about $787 | |
| GoCardless | about $570 (about $436 if the discount applies) | A second provider beside the card processor |
| The church's own bank (Chase's price) | about $393 | Officer time; all the compliance work; not blind |
| Zelle or bill pay | $0 | Matching by hand; not blind |
| **Planning Center Giving** | **about $201** | Not our platform. See section 4. |

---

## 3. Can they keep the safety rules?

The plan rests on five things: card numbers never touch our system; **a key that can take a gift but cannot
refund, pay out or change the bank**; Shane has test access only; every deposit can be matched to the cent;
everything can be tested automatically.

| | Stripe | Helcim | Braintree | Stax | Square | Adyen | Authorize.net | GoCardless |
|---|---|---|---|---|---|---|---|---|
| Card numbers never touch us | Yes | Yes | Yes | Not confirmed | Yes | Yes | Yes | Bank only |
| Key that cannot refund | **Yes** | **Yes, with a doubt** | Possibly | Possibly | **No** | **No** | **No** | Refunds off by default |
| Key that cannot change the payout bank | Yes | Likely | Not confirmed | Not confirmed | Not confirmed | Not confirmed | Not confirmed | **No** |
| Test-only access for the developer | Yes | Yes (separate test account) | Yes | Not confirmed | Yes | Yes | Yes | Yes |
| Tells us when a bank gift fails or is disputed | Yes | **No** (card events only; we would have to keep asking) | Yes | Not confirmed | Yes | Yes | **No** | Yes |
| Each deposit itemized with fees | Yes | **Partly** (fees taken as a separate debit) | Partly | Not confirmed | Yes | Yes | No | Yes |
| Can save a bank account for repeat gifts | Yes | Yes | Yes | Not confirmed | **No** | Yes | Yes | Yes |

Details that matter:

- **Helcim's key levels** (**checked twice**): "Positive Transaction" allows "purchase, capture, and withdraw".
  Refund and reverse need the higher "Admin" level. **The doubt is the word "withdraw".** If it means sending
  money out, a charge-only key could still move funds. Helcim must answer before this is relied on.
- **Square, Adyen and Authorize.net** cannot separate taking a payment from refunding one. A key on our server
  could give money back. That breaks the rule.
- **GoCardless's** ordinary key can add a new bank account and make it the default for payouts. That is the
  exact power the plan refuses to hold.
- **Helcim runs a partner program that pays developers** "a portion of Helcim's revenue earned on each
  transaction", and an affiliate program. Shane must not join either. The same goes for any processor's
  referral scheme.
- Every one of these pays the church's bank directly. None puts Shane in the flow of money.

---

## 4. The ready-made benchmark

Planning Center Giving, from its own pricing page (**checked twice**):

- "2.15% + $0.30 per transaction via credit and debit cards"
- "0% + $0.30 per transaction via ACH bank transfer"
- "No setup fees, monthly minimums, or cancellation fees."

That is cheaper than Stripe's nonprofit rate on cards and far cheaper on bank gifts of any size. Recurring
gifts, statements, funds and text giving come with it. Nothing to build, test or maintain.

Not confirmed, and the church should ask:

- Whether Giving has a monthly subscription at the church's size. The pricing page shows tiers by number of
  monthly donations, with a free tier for very few.
- Whether it works without moving the church's people records out of Breeze.
- Who can see individual giving, and whether that can be limited.
- Who the processor is and in whose name the account sits.

What it does not do: the blind-by-design model in `PLAN.md` part 5, percent-of-income giving, or anything
else built around how this church wants to work. If fees are the main goal, this is the honest comparison. If
those tools are the goal, building still makes sense, and this is the price to beat.

---

## 5. What this changes in the plan

1. **Nothing about stage one's design.** Stripe remains the processor to build on. It is the only one
   confirmed against every safety rule, and its test tools are the best.
2. **The processor stays behind a small interface** (already in `PLAN.md` part 1.7). The research adds what
   that interface must cover so a church could switch later:
   - send the giver to a hosted payment page, then confirm on our side;
   - charge a saved card or bank account on our schedule, with a label that prevents double charges;
   - receive signed messages, and fall back to asking when a processor does not send them;
   - list each deposit's gifts with gross, fee and net, and say when fees are billed separately;
   - report what the processor can and cannot do;
   - **refuse to start if the key it was given is able to refund or pay out**;
   - keep the giver's authorization in the church's own records, whatever the processor keeps.
3. **Free bank giving is a church choice,** offered as plain instructions on the giving page, with gifts
   recorded from a bank export. Only if the church accepts that the person matching them sees names.
4. **Steering givers to bank gifts matters more than which processor.** On any provider, a $500 gift by bank
   costs a fraction of the same gift by card.

---

## 6. Questions for the church to send, in writing

**To Planning Center:** Is there a monthly charge for Giving at about ___ gifts a month? Can Giving be used
without moving our people records? Who can see individual gifts, and can that be limited? In whose name is the
payment account?

**To Helcim:**
1. Is the +0.4% recurring fee charged when our own software charges a saved card or bank account through your
   API, or only on your Recurring Payments tool and recurring invoices?
2. What does "withdraw" mean at the "Positive Transaction" API level? Can a key at that level send money out
   of our account in any way?
3. Which merchant category will you assign a church, and do you pass through Visa's charity rate?
4. Can fees be itemized per transaction on each deposit?
5. Do you accept a church covered by its denomination's group exemption?

**To GoCardless:** Does the nonprofit discount apply to US bank debit fees? What is the dispute fee? How do
you check a bank account before first use? Can an access key be limited so it cannot add or change payout
bank accounts?

**To the church's own bank:** Can the church receive Zelle on its account, and is there a fee or limit? What
does bill pay from a member's bank look like when it arrives?

**To any processor:** Do you accept a church with no IRS letter of its own? Can you hold funds or close the
account without notice, and under what conditions? Does anyone have to sign a personal guarantee? (If so, a
church officer, never the volunteer.)

---

## 7. Sources

- Planning Center: https://www.planningcenter.com/pricing
- Helcim: https://www.helcim.com/pricing/ , https://www.helcim.com/recurring-payments/ ,
  https://devdocs.helcim.com/docs/creating-an-api-access-configuration ,
  https://devdocs.helcim.com/docs/webhooks.md , https://devdocs.helcim.com/docs/integration-partner-program
- GoCardless: https://gocardless.com/en-us/pricing/
- PayPal and Braintree: https://www.paypal.com/us/webapps/mpp/merchant-fees ,
  https://www.paypal.com/us/enterprise/paypal-braintree-fees ,
  https://developer.paypal.com/braintree/articles/control-panel/users-roles/role-permissions
- Square: https://squareup.com/us/en/pricing , https://developer.squareup.com/docs/oauth-api/square-permissions ,
  https://developer.squareup.com/docs/cards-api/overview
- Stax: https://staxpayments.com/pricing/
- Chase: https://www.chase.com/business/online-banking/ach-collections
- Visa network fees: https://usa.visa.com/content/dam/VCOM/download/merchants/visa-usa-interchange-reimbursement-fees.pdf
- Which categories get which rate (one bank's table): https://www08.wellsfargomedia.com/assets/pdf/small-business/merchant/interchange-plus.pdf
- Debit fee rule: https://www.federalreserve.gov/paymentsystems/regii-about.htm
- Stripe sources are listed in `LEGAL-RESEARCH.md` section 10.

Not confirmed anywhere above: Dharma's prices; the debit-cap court ruling and what follows it; whether any
processor accepts a group exemption letter; Stripe's real nonprofit rate; most details for Stax, PayPal and
the smaller gateways.
