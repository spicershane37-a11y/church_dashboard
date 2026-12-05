# Giving Platform: Payment Processor Brief

Researched 2026-12-05 at Shane's request, in two rounds. Companion to `docs/giving/PLAN.md`. Prices are public
list prices read on that date. They are not quotes. This is research, not advice; the church confirms every
number with the provider, in writing, before relying on it.

About 75 providers were looked at across both rounds: every card and bank processor a single church could
plausibly sign up with, plus the church giving platforms as a price benchmark.

Status words: **checked twice** means the provider's own page was opened a second time and the wording
confirmed. **Read once** means one researcher opened the provider's page. **Secondary** means a review site or
reseller, not the provider. **Not confirmed** means we could not find or open it.

---

## 1. The short answer

1. **Stripe stays the processor to build on.** It is the only one that passes every requirement below, for
   cards and bank gifts, with one account.
2. **Cards: one real alternative, Helcim.** It can save roughly $400 to $800 a year per $100,000 if most gifts
   are on debit cards, and nothing if most are on rewards credit cards. Three things must be confirmed in
   writing first (section 7).
3. **Cards: the cheapest on paper, Dharma, fails a safety rule.** It cannot give a key that takes gifts
   without also allowing refunds.
4. **Bank gifts: GoCardless is about 30% cheaper than Stripe, and fails a safety rule.** Its key can change
   where payouts go.
5. **Nothing one church can sign up for matches Planning Center Giving's flat 30 cents on bank gifts.**
   Planning Center gets that price as a very large platform on Stripe, and charges a monthly subscription on
   top. It is cheaper than building when gifts are large and few, and dearer when they are small and many.
6. **The saving from switching processors is small next to the saving from moving givers from card to bank.**
7. **A new risk for any "interchange-plus" processor:** the federal cap on debit card fees was struck down in
   court in October 2026. Debit costs may change within weeks (section 6).

**Recommendation.** Build stage one on Stripe behind a small interface. After six to twelve months of real
giving, look at the church's actual mix of cards. If it is debit-heavy and Helcim has answered the three
questions well, switching the card side is a contained job.

---

## 2. What every candidate had to pass

Shane, 2026-12-05: it must be automatable, with no manual steps in normal running.

| # | Requirement |
|---|---|
| 1 | The church holds its own account. Payouts go to the church's bank. No account of Shane's anywhere. |
| 2 | **Fully automatable.** A hosted payment page so card and bank numbers never touch our system; a saved card or bank account can be charged later on our own schedule; we are told automatically when a gift fails or is disputed; a free test mode. |
| 3 | **A key that can take a gift but cannot refund, pay out or change the bank.** This is what keeps "never touches the money" true in software. |
| 4 | Workable at $50,000 to $300,000 a year, with no large monthly fee. |
| 5 | Accepts a church, ideally one covered by its denomination's group exemption. |

Requirement 2 rules out Zelle, bank bill pay, and collecting through the church's own bank by uploading files.
They are free or nearly free, but someone has to match every payment by hand and sees every name and amount.
They stay available as something a church can mention to givers; the platform does not depend on them.

---

## 3. Cards

### 3.1 How card pricing works

Every processor pays the card networks a fee on each gift and adds its own. **Flat-rate** processors (Stripe,
PayPal, Square) charge one price whatever the card. **Interchange-plus** processors pass the network fee
through and add a published markup.

| Card type | Network fee today | Status |
|---|---|---|
| Debit card from a large bank | 0.05% + 21 cents + 1 cent | Read once (Federal Reserve). About to change; see section 6. |
| Debit card from a small bank or credit union (Visa, religious organizations) | 0.65% + 15 cents, $2 at most | Read once (one bank's table) |
| Visa credit, charity and religious organizations | 1.35% + 5 cents | Read once. Two banks' published tables list churches (category 8661) as eligible. One also requires IRS 501(c)(3) recognition and payout within two days. Visa's own document gives the rate but no list. |
| Mastercard and Discover charity rates | Charities only (category 8398). A church pays ordinary rates, about 2% to 2.6% + 10 cents. | Read once |
| Network assessments | About 0.14% + 2 cents, plus $8 to $16 a month | Secondary |

So a debit gift costs the processor pennies and a rewards credit gift costs over 2%. A flat 2.2% is cheap for
credit and dear for debit. **Whether interchange-plus saves money depends on what cards the congregation uses,
and nobody knows that yet.**

### 3.2 Every card processor examined

"Auto" is requirement 2. "Safe key" is requirement 3. Yearly cost is the model in 3.3 at $100,000.

| Processor | Price model | Card price | Monthly | Auto | Safe key | Yearly cost, debit-heavy | Yearly cost, credit-heavy | Status |
|---|---|---|---|---|---|---|---|---|
| **Stripe, nonprofit** | Flat | About 2.2% + 30 cents | $0 | Yes | **Yes** | $2,500 | $2,500 | Rate is secondary; everything else checked twice |
| **Helcim** | Interchange-plus | + 0.50% + 25 cents | $0 | Yes | **Yes** | $1,727 | $2,493 | Checked twice |
| Helcim, if its recurring fee applies | | + another 0.4% | | | | $2,127 | $2,893 | Checked twice |
| **Dharma** (nonprofit) | Interchange-plus | + 0.10% + 11 cents | $15, plus gateway | Partly | **No** | $1,367 | $2,133 | Secondary. Site blocked twice. |
| Payment Depot | Interchange-plus | + 0.20% and up | About $20 | Unknown | Unknown | $1,417 at best | $2,183 at best | Secondary; low end assumed |
| Payline Data | Interchange-plus | + 0.35% + 10 cents | Not published | Partly | Unknown | About $1,667 | About $2,433 | Read once; monthly fee assumed |
| Paysafe | Interchange-plus | + 0.50% + 10 cents | $7.95 | Unknown | Unknown | $1,672 | $2,439 | Read once |
| PayPal charity / Braintree | Flat | 1.99% + 49 cents, or 2.19% + 29 cents | $0 | Yes (Braintree) | PayPal no; Braintree untested | $2,480 | $2,480 | 1.99% + 49 checked twice |
| Stax | Subscription | 15 cents | $99 to $199 | Partly | Unknown | $2,315 | $3,081 | Read once |
| Adyen | Interchange-plus | + 0.60% + 13 cents | Minimum bill, amount not published | Yes | **No** | Unknown | Unknown | Read once |
| PayJunction | Custom | "As low as 1.49% + 15 cents" | Unknown | Yes | Possibly | Unknown | Unknown | Read once; needs a quote |
| Stripe, standard | Flat | 2.9% + 30 cents | $0 | Yes | Yes | $3,200 | $3,200 | Checked twice |
| Chase | Flat | 2.9% + 25 cents | Unknown | Yes | **No** | About $3,150 | About $3,150 | Secondary |
| Forte (CSG) | Flat | 2.95% + 25 cents | Small | Unknown | Unknown | About $3,200 | About $3,200 | Secondary |
| Elavon | Flat | 3.30% + 30 cents | $0 | Yes | Possibly | $3,600 | $3,600 | Read once |
| Square | Flat | 3.3% + 30 cents online, no nonprofit discount | $0 | Yes | **No** | $3,600 | $3,600 | Read once |
| PaySimple | Flat plus subscription | 2.9% + 30 cents | $89.95 | Unknown | Unknown | Over $4,000 | Over $4,000 | Read once |
| Finix (direct) | Subscription | 15 cents | $250 | Yes | Unknown | $4,127 | Higher | Read once |
| Moov | Interchange-plus | + 0.60% + 15 cents | $500 minimum | Yes | Unknown | $7,061 | Higher | Read once |
| Authorize.net | Gateway only | Adds $25 a month + 10 cents to another processor | $25 | Partly | **No** | | | Read once |
| iATS (Deluxe) | Quote | About 2.5% to 3.2% + 26 cents | Not disclosed | Partly | Unknown | | | Secondary |
| Checkout.com | Quote | Advertises "free for charities"; US terms unknown | $0 | Yes | Unknown | | | Not confirmed |
| Fiserv CardPointe, Clover Connect | Quote | Quote | About $20 to $50 | Yes | **No** | | | Quote only |
| Heartland, Global Payments, Worldpay, TSYS | Quote | Quote | Quote | Unknown | Unknown | | | Quote only |
| Nuvei/Paya, Shift4, Bluefin, Xplor, EMS, Durango, Maverick, Fortis, BlueSnap, USAePay, National Processing, Cybersource, NMI | Quote | Unknown | Unknown | Unknown | Unknown | | | Quote only or not reachable |
| Rainforest, Tilled | Platform only | | | | | | | **Excluded.** They exist to make someone a platform. |

What small nonprofits are typically quoted for interchange-plus, from review sites: a markup of 0.20% to 0.50%
plus 10 to 25 cents, with $0 to $25 a month. Secondary.

### 3.3 The cost model

Yearly card cost at an average $100 gift. These are estimates. They assume the Visa charity rate is obtained;
without it, **every interchange-plus option loses to Stripe on credit-heavy giving.**

**70% debit, 30% credit**

| Processor | $50,000 a year | $100,000 | $300,000 |
|---|---|---|---|
| Stripe, nonprofit | $1,250 | $2,500 | $7,500 |
| Helcim | $901 | $1,727 | $5,007 |
| Helcim with its recurring fee | $1,101 | $2,127 | $6,207 |
| Dharma | $811 | $1,367 | $3,567 |
| Payline | $991 | $1,667 | $4,347 |
| Paysafe | $921 | $1,672 | $4,652 |
| PayPal / Braintree charity | $1,240 | $2,480 | $7,440 |
| Stax | $1,789 | $2,315 | $5,595 |

**50% debit, 50% credit, at $100,000:** Helcim $2,009 (or $2,409 with its recurring fee); Dharma $1,650;
Payline $1,950; Stripe $2,500.

**20% debit, 80% rewards credit, at $100,000:** Helcim $2,493 (or $2,893); Dharma $2,133; Payline $2,433;
Stripe $2,500.

Stripe's flat rate also wins on gifts of $25 or less at any mix, because the others' per-gift fees weigh more
on small gifts.

**Reading it.** At $50,000 a year the best possible saving is about $300 to $450. At $100,000 it is $400 to
$1,100, and only for a debit-heavy congregation. The larger figures belong to Dharma, which fails the safe-key
rule.

### 3.4 The contenders in detail

**Helcim.** The only alternative that passes all five requirements on paper.

- Key levels (**checked twice**): "Positive Transaction" allows "purchase, capture, and withdraw". Refund and
  reverse need the higher "Admin" level. Round two read "withdraw" as the name for pulling a bank gift from a
  giver, not sending money out. Helcim should confirm that in writing.
- **+0.4% recurring fee** (**checked twice**): "You pay +0.4% each time a customer is charged in a billing
  cycle through Recurring Payments or recurring invoices", and "it doesn't apply to your other Helcim tools".
  Our scheduler would charge through the ordinary payment interface, so it probably does not apply. Helcim's
  page does not say so outright. This decides whether Helcim is worth it.
- It tells us automatically about card payments only. Bank gift failures, disputes and refunds made by hand
  would have to be checked by asking repeatedly.
- By default it deposits the full amount and takes its fees as a separate withdrawal, which makes matching
  each deposit harder.
- No monthly fee, no contract.
- **It runs a partner program that pays developers "a portion of Helcim's revenue earned on each
  transaction".** Shane must not join it, or any referral scheme from any processor.

**Dharma.** Lowest price found, a real merchant account in the church's name, a long record with nonprofits.
But both of the gateways it offers fail the safe-key rule: one copies the full rights of whoever made the key,
and the other's keys are all-or-nothing. Choosing Dharma would mean accepting that the software's key could
issue refunds. Its monthly fees also cancel most of the saving below about $100,000 a year. Its prices could
not be read from its own site on either attempt.

**PayPal charity rate and Braintree.** About the same price as Stripe. No documented way to stop a PayPal key
from refunding. Braintree might allow it through user roles, but its own setup guide tells you to use a full
administrator, so it would have to be tested. Braintree's bank gifts are not in its ready-made checkout.

**Payline, Paysafe, PayJunction, Payment Depot.** Interchange-plus with published or partly published
markups. Each might beat Stripe for a debit-heavy church. None has confirmed monthly fees and a confirmed safe
key. Worth a written quote only if Helcim falls through.

**Stripe on interchange-plus.** Stripe offers it only by negotiation "for businesses with large processing
volumes", with no stated threshold. Not realistic at this size. **Not confirmed** either way.

---

## 4. Bank gifts

### 4.1 Every bank option examined

| Option | Price per gift | Monthly | Auto | Safe key | Yearly cost on $100,000 at $150 average | Status |
|---|---|---|---|---|---|---|
| **Stripe** | 0.8%, $5 at most. Failed gift $4. Dispute $15. | $0 | **Yes** | **Yes** | $827 | Checked twice |
| **GoCardless** | 0.5% + 5 cents, $5 at most. Failed gift $5. | $0 | Yes | **No** | $567 | Checked twice |
| **Helcim** | 0.5% + 25 cents, $6 at most, in its legal fee schedule. Its pricing page says 0.5% + 50 cents, $8 at most. | $0 | Partly | Yes | $700 | Checked twice; **the two pages disagree** |
| Braintree | 0.75%, $5 at most. Failed $5. Dispute $5. | $0 | Partly | Untested | $784 | Read once |
| ACHQ | "From $0.15" per gift, price set case by case | $39 to $99 (secondary) | Partly | No | Unknown | Read once; plan prices secondary |
| Rotessa | About 35 cents after a monthly tier. Failed gift $30. | $17 to $94 | Partly | No | About $980 | Read once |
| Forte (CSG) | Only reseller prices: 25 cents + 0.60%, or 85 cents flat | $2.50 to $30 | Unknown | Unknown | About $924 | Secondary |
| PaySimple | 1% + 30 cents | Possibly $89.95 | Unknown | Unknown | Over $1,200 | Read once |
| Authorize.net eCheck | 0.75%, no cap | $25, plus $10 minimum | Partly | **No** | About $1,070 | Read once |
| Square | 1%, $1 to $5 | $0 | **No** | No | | Read once |
| Adyen | 40 cents flat | Minimum bill, amount not published | Yes | No | Unknown | Read once |
| Increase | 50 cents | Varies | No hosted page | Unknown | | Read once |
| Dwolla | Quote | Reported $250 and up | No hosted page | No | | Secondary |
| Plaid Transfer | Quote, 12-month contract | Contract | Yes | Unknown | | Read once |
| Moov | | $500 minimum | No hosted page | Unknown | | Read once |
| Modern Treasury, Column, Finix, Checkbook | Quote, or $2,000 a month | High | | | | Read once |
| Paya, iATS, Green.money, SeamlessChex, Actum, VeriCheck, Payliance, National ACH | Quote | Unknown | Unknown | Unknown | | Quote only |
| Stripe "instant bank payments" | 2.6% + 30 cents | $0 | Yes | Yes | $2,800 | Checked twice. Dearer than a card. |
| Trustly, Aeropay, Mastercard, Link Money, Visa (instant pay-by-bank) | Quote; Visa's is not live in the US | | | | | Quote only |
| Mercury and similar business bank accounts | | | **No.** Cannot charge a saved bank account. | | | Read once |
| The church's own bank (Chase's price) | $25 for 25 a month, then 25 cents | Yes | **No.** Manual. | | About $393 | Read once. Excluded. |
| Zelle, bank bill pay | $0 | | **No.** Manual. | | $0 | Excluded |

### 4.2 Yearly cost, including a 1% failure rate

| | $100,000 at $150 average | $100,000 at $50 average | $300,000 at $150 | $300,000 at $50 |
|---|---|---|---|---|
| Stripe | $827 | $880 | $2,480 | $2,640 |
| GoCardless | $567 | $700 | $1,700 | $2,100 |
| Helcim | $700 | $1,100 | $2,100 | $3,300 |
| Braintree | $784 | $850 | $2,350 | $2,550 |
| Planning Center Giving (with its subscription) | About $387 | About $1,004 | About $1,004 | About $2,688 |
| Tithely today | $1,201 | $1,600 | $3,600 | $4,800 |

Helcim beats Stripe only when the average gift is above about $83.

### 4.3 The contenders in detail

**Stripe.** One account for cards and bank. Its hosted page shows the giver's authorization, stores proof, and
answers the giver's bank when the bank asks for that proof. Automatic notices for every outcome. A test mode
with fake bank accounts for every kind of failure. The church could ask Stripe for a lower bank price; nothing
suggests a small account would get one.

**GoCardless.** Cheapest confirmed automatable price, about 30% under Stripe. Good automatic notices and test
mode. Three problems:

- Its ordinary access key can add a new payout bank account, which becomes the default unless told otherwise
  (**read once**, from its own interface documentation). No way to switch that off was found. That is the one
  power the plan refuses to hold.
- It does not take US cards, so the church would run two providers.
- It advertises "a 25% discount on some transaction fees for eligible charities and nonprofits" without saying
  which fees. Its US dispute fee is not published.

**Helcim.** A key that can pull a gift but not refund. But no automatic notice when a bank gift fails, two
different published prices, and one search result suggested its bank interface is still in limited release.
**Not confirmed.**

**ACHQ.** The only flat per-gift price with an interface and a good test mode. But it shows no hosted
authorization page, which would put collecting and storing each giver's authorization, and answering banks'
proof requests, on the church and on our code. Worth one quote. Not a basis for the design.

---

## 5. The church platforms, as a benchmark

These are not candidates under requirement 1. They are the prices to beat, and the reason to ask whether
building is worth it.

| Platform | Cards | Bank | Monthly | Status |
|---|---|---|---|---|
| **Planning Center Giving** | 2.15% + 30 cents | 0% + 30 cents | **By gifts per month: 10 free, 75 for $15, 200 for $32, 500 for $69, 1,000 for $115, 1,500 for $179, unlimited for $239** | Rates checked twice; tiers read once |
| Tithely (the church today) | 2.9% + 30 cents | 1% + 30 cents | | Read once |
| Subsplash | | 1% | Subscription | Read once |
| Vanco | | 1% + 45 cents | $0 to $54 | Read once |
| Zeffy | 0%, asks the giver for a tip | | $0 | Read once |
| Pushpay, Givelify, Givebutter, Donorbox | 2.5% to 3.5% range | | Varies | Read once |

**Correction to the first version of this document:** it said Planning Center Giving had no monthly charge.
It has the subscription shown above. Its page's "no monthly minimums" refers to processing.

How Planning Center does it: its site says "All online donations are powered by Stripe", and Stripe's own
case study says it runs on Stripe Connect and handles over $600 million a month, more than half by bank. The
flat 30 cents appears to be a price Stripe gives at that scale, supported by subscription income. That reading
is an inference; neither company states it. A single church cannot get that price by asking.

What this means for the church: for about 60 gifts a month averaging $150, Planning Center would cost roughly
$400 a year for bank gifts against Stripe's $830. For about 170 gifts a month averaging $50, it would cost
more than Stripe. It also would not do the things this project is for: giving kept blind by design, and
percent-of-income giving.

---

## 6. Risks that cut across the choice

**The debit fee cap.** The research read the court's opinion: a federal appeals court decision filed October
26, 2026 (*Corner Post v. Board of Governors*, Eighth Circuit) upheld striking down the 21-cent cap on debit
fees and sent the rule back to be rewritten. By the opinion's own timetable it takes effect about December
17, 2026 unless someone asks for a rehearing. The cap is still in force today. One law firm reads the result
as no cap at all until a new rule is written. (**Read once.**) If debit fees rise to the level of today's
uncapped debit cards, every interchange-plus option costs about $580 more per $100,000 on a debit-heavy mix.
Helcim and Dharma would still beat Stripe; Helcim with its recurring fee would not. A church on Stripe's flat
rate is not exposed to this at all.

**The Visa charity rate is not automatic.** It needs the processor to file the church under the right
category and accept its proof of tax-exempt status. Whether any processor accepts the denomination's group
exemption letter is **not confirmed for any of them**, Stripe included.

**Holds and closures.** Stripe, Helcim, PayPal and Square are all "master merchant" arrangements: the church
is a sub-account, and the provider can hold money or close the account under its terms. A traditional merchant
account (Dharma, Payline) is more stable but slower to open and may ask an officer for a personal guarantee.
If anyone signs one, it is a church officer, never Shane.

**Two providers.** Cards on one and bank gifts on another doubles the accounts, keys, test suites and
runbooks the church has to keep.

---

## 7. What would have to be confirmed, in writing, by the church

**Helcim** (the only one worth pursuing now):

1. Is the +0.4% recurring fee charged when our own software charges a saved card or bank account through your
   payment interface, or only on your Recurring Payments tool and recurring invoices?
2. At the "Positive Transaction" access level, can a key send money out of our account or change our deposit
   bank in any way?
3. Which category will you file a church under, do you pass through Visa's charity and religious rate, and do
   you accept a church covered by its denomination's group exemption?
4. Which bank gift price applies: 0.5% + 25 cents capped at $6, or 0.5% + 50 cents capped at $8?
5. Is the bank gift interface generally available? How do we learn that a bank gift failed?
6. Can fees be shown per gift on each deposit?
7. What are your payout timing and reserve terms for a new church account?

**Stripe** (inside the nonprofit request already drafted in `PLAN.md`): Will you quote a lower or flat price
for bank gifts? Can the $4 failed-gift fee be waived?

**GoCardless** (only if the church wants a second provider for bank gifts): Can a key be issued that cannot
add or change payout bank accounts, or can such changes be held until an owner approves them? Does the
nonprofit discount cover US bank gifts? What is the US dispute fee?

**Planning Center** (if the church is weighing buy against build): What would Giving cost a month at our
number of gifts? Does it work without moving our people records? Who can see individual gifts?

**Dharma, Payline, PayJunction** (only if Helcim falls through): a full written fee schedule for a church,
and whether any access key can be made unable to refund.

---

## 8. What this means for the build

1. **Stage one is built on Stripe.** No change.
2. **The processor sits behind one small interface**, so the card side or the bank side can be swapped. It
   must cover:
   - sending the giver to a hosted payment page, then confirming on our side;
   - charging a saved card or bank account on our schedule, with a label that prevents double charges;
   - receiving signed notices, and falling back to asking when a processor does not send them (Helcim);
   - listing each deposit's gifts with gross, fee and net, and coping when fees are taken separately (Helcim,
     and Stripe in some cases);
   - reporting what the processor can and cannot do;
   - **refusing to start if the key it was given can refund, pay out or change the bank**;
   - keeping each giver's authorization in the church's own records, whatever the processor keeps.
3. **The giving page steers people to bank gifts.** On any provider that saves more than a change of
   processor.
4. **Record the card type of every gift** (debit or credit, no card numbers). After six to twelve months the
   church will know its real mix, and the Helcim question can be answered with facts.
5. **Shane joins no partner, referral or revenue-share program**, with any processor, ever.

---

## 9. Sources

Cards

- Stripe: https://stripe.com/pricing , https://support.stripe.com/questions/nonprofit-pricing-program
- Helcim: https://www.helcim.com/pricing/ , https://www.helcim.com/recurring-payments/ ,
  https://legal.helcim.com/us/fee-disclosures/ ,
  https://devdocs.helcim.com/docs/creating-an-api-access-configuration ,
  https://devdocs.helcim.com/docs/webhooks.md , https://devdocs.helcim.com/docs/integration-partner-program
- PayPal and Braintree: https://www.paypal.com/us/webapps/mpp/merchant-fees ,
  https://www.paypal.com/us/enterprise/paypal-braintree-fees ,
  https://developer.paypal.com/braintree/articles/control-panel/users-roles/role-permissions
- Payline: https://paylinedata.com/credit-card-processing-pricing
- Paysafe: https://www.paysafe.com/us-en/small-business/interchange-plus-payment-program/
- PayJunction: https://www.payjunction.com/pricing
- Stax: https://staxpayments.com/pricing/ ; Finix: https://finix.com/pricing/direct-merchants ;
  Moov: https://moov.io/pricing/ ; Elavon: https://www.elavon.com/pricing.html ;
  Checkout.com: https://www.checkout.com/pricing
- Square: https://squareup.com/us/en/pricing , https://developer.squareup.com/docs/oauth-api/square-permissions
- Visa network fees: https://usa.visa.com/content/dam/VCOM/download/merchants/visa-usa-interchange-reimbursement-fees.pdf
- Which categories get which rate: https://www08.wellsfargomedia.com/assets/pdf/small-business/merchant/interchange-plus.pdf
- Debit fee rule: https://www.federalreserve.gov/paymentsystems/regii-about.htm ; commentary on the ruling:
  https://www.clarkhill.com/news-events/news/regulation-ii-debit-card-interchange-fee-cap-ruling/

Bank gifts

- GoCardless: https://gocardless.com/en-us/pricing/ ,
  https://docs.gocardless.com/docs/api-reference/creditor-bank-account.md
- Helcim: https://devdocs.helcim.com/docs/ach-payment-api , https://learn.helcim.com/docs/understanding-helcim-ach-payments
- ACHQ: https://achq.com/pricing/ , https://developers.achq.com/
- Rotessa: https://rotessa.com/pricing/ ; PaySimple: https://www.paysimple.com/pricing ;
  Increase: https://increase.com/pricing ; Plaid: https://plaid.com/pricing/
- Square bank accounts: https://squareup.com/help/us/en/article/5068
- Chase: https://www.chase.com/business/online-banking/ach-collections

Platforms

- Planning Center: https://www.planningcenter.com/pricing , https://www.planningcenter.com/giving ,
  https://stripe.com/customers/planning-center
- Vanco: https://www.vancopayments.com/egiving/pricing

Not confirmed anywhere above: Dharma's prices from its own site; whether any processor accepts a group
exemption letter; Stripe's real nonprofit rate; whether Helcim's recurring fee reaches our scheduler; what
debit cards will cost after the court ruling takes effect; the true price of any "quote only" provider.
