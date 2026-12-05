# Giving Platform: Legal and Regulatory Research

Researched 2026-12-05 for Shane. Companion to `docs/giving/PLAN.md`.

**This is research, not legal or tax advice.** It tells a CPA and an attorney what to look at; it does not
replace them. Nothing here is built, nothing is live, and no account has been opened.

How it was done: nine research passes, each reading the law, the regulation or the vendor's own page where it
could, then a second pass that re-opened the most important sources and checked the quotes. Each item below
is marked:

- **Checked twice**: the source was opened and the wording confirmed on the second pass.
- **Read once**: a researcher opened the primary source; not re-checked.
- **Secondary**: from a law firm, vendor or commentator, not the rule itself.
- **Not confirmed**: we could not open the rule (paywall, blocked site) or no rule exists. Do not rely on it.

Scope note (Shane, 2026-12-05): church matters are the church's to decide. Section 6 lists what the Nazarene
Manual says so the church has it in front of them. It does not limit the design. The software keeps those
choices as settings so any church can set them its own way.

---

## Summary

### Nothing found stops the project

No law found makes this illegal, requires a license for Shane, or requires the church to register with the
state. Three things could slow it down, and all three are the church's errands:

1. **Proof of tax-exempt status for Stripe's nonprofit rate.** Lakeland Family Church was not found by name in
   the IRS's public list of exempt organizations. That is normal for a church under a denomination's group
   exemption, and it does not affect the church's tax status. But Stripe wants paper. The church should ask the
   Nazarene General Secretary's office for its 501(c)(3) letter early. Nobody could confirm that Stripe accepts
   a group exemption letter; we found no report either way.
2. **The nonprofit rate is not a promise.** Stripe now calls it a "Preview Service", decides "in its sole
   discretion", does not publish the rate, and can change it. It covers cards only. The plan must work at the
   standard rate too.
3. **Stripe Billing would eat the saving.** Stripe's own subscription tool charges 0.7% of recurring volume on
   top. On cards that cancels the whole nonprofit discount; on bank gifts it nearly doubles the fee. So
   recurring gifts need our own scheduler. That is more to build and more to test.

### What keeps Shane at "$0, never touches the money"

The law looks at who **receives or controls** money, not at who gets paid. Being unpaid is not the shield.
Staying out of the flow is. Shane stays outside every regime we looked at as long as all of these hold:

| Rule | Why |
|---|---|
| The church owns the Stripe account, the bank account, and every other account. A church officer is the Stripe owner and representative. | Federal and Florida money transmitter law turn on receiving money. Stripe's terms require the bank account to be in the account holder's own name. |
| **No Stripe Connect, ever, in any form.** | Stripe's Connect terms make a platform "responsible for all Activity on its Connected Accounts", jointly and severally, "regardless of whether fees are charged". |
| Shane holds **no live Stripe login**. Sandbox (test) roles only. | Stripe's "Developer" role can refund payments, pay out the balance and create full-power keys. "Administrator" can change the bank account. |
| The live system uses a **restricted key the church creates**, with no access to payouts, transfers, bank details or refunds. | A restricted key can be limited permission by permission. A full secret key cannot. |
| Shane is **never paid or reimbursed by anyone**, and the church pays its vendors directly. | Keeps him a volunteer under the federal Volunteer Protection Act and outside Florida's "professional solicitor" definition. |
| **Each church runs its own copy** on accounts it owns. Shane does not run one shared service for many churches. | A shared hosted service could make Shane a "charitable fundraising platform" (California, Hawaii), a Nacha third-party service provider and a PCI service provider, and puts many churches' keys in his hands. None of these involves money, but each puts duties on him personally. |
| No tip, fee or "cover the fee" share for anyone but the church. | Obvious, but it is also what regulators went after in 2026. |

### What the software must do because the law says so

- A receipt for every gift and a yearly statement, each with the church's legal name, date, amount and the
  sentence that nothing was given in return other than intangible religious benefits.
- Gifts only on this account. No tickets, fees or sales.
- Funds come from a list the church controls. No free-text "give to" box.
- A written authorization for every recurring gift (bank or card), a copy to the giver, kept two years after
  the gift ends, and an easy way to stop online.
- Card and bank numbers go straight to Stripe. Our system never sees or stores them.
- No passwords, no ID numbers, no health notes, no location data in our database.
- "Cover the fee" is optional, unticked by default, says "about", and says the church gets all of it.
- Text messages only with consent, and "stop" honored for good.

### What needs a professional before go-live

Short list here; full list in section 9. A **CPA** should confirm the receipt wording, the date used for bank
gifts at year end, how "cover the fee" is receipted, and how long records are kept. An **attorney** should
review the authorization wording, the volunteer agreement between Shane and the church, the privacy policy,
and (before any other church joins) the California and Hawaii platform laws.

---

## 1. Federal tax

### 1.1 Receipts and statements

**What it says.** A giver cannot deduct any single gift of $250 or more without a written acknowledgment from
the church showing the amount, whether anything was given in return, and, if only intangible religious
benefits were given, a statement saying so (IRC 170(f)(8); Treas. Reg. 1.170A-13(f)). For **every** cash gift
of any size the giver needs a bank record or a written note from the church showing the church's name, the
date and the amount (IRC 170(f)(17); Treas. Reg. 1.170A-15). Email counts as written.

IRS Publication 1771 (Rev. 11-2023), **checked twice**:

- An acknowledgment can be sent "electronically, such as via an email addressed to the donor", and "letters,
  postcards, or computer-generated forms" are acceptable.
- "Separate contributions of less than $250 will not be aggregated."
- One yearly summary can cover many gifts.
- "Charities typically send written acknowledgments to donors no later than January 31." That is custom. The
  legal deadline is the earlier of the day the giver files or the due date of the return.
- The church faces no penalty for not sending one, but the giver loses the deduction.
- No Social Security number is needed.

No rule requires a signature or a person to review amounts. **Read once** (full text of both regulations).

**Design.** Software may write and send receipts and statements in the church's name. Every receipt and every
statement carries the full wording, so the $250 line never has to be worked out. Statements go to every giver,
not only large ones. Corrected statements go out after a refund or a returned bank gift. The system logs what
was sent, when and to which address.

**CPA?** Yes, once, to approve the wording.

### 1.2 New for 2026 gifts

**What it says.** From tax year 2026, people who do not itemize may deduct up to $1,000 ($2,000 joint) of cash
gifts (IRC 170(p) as amended by P.L. 119-21). Itemizers lose the first 0.5% of income (IRC 170(b)(1)(I)).
Overstating the new deduction carries a 50% penalty (IRC 6662(l), read once). Receipt rules did not change.
The $1,000 and $2,000 figures, the 2026 start and the 0.5% floor were **checked twice** in the statute text.

**Design.** Nothing changes in the receipt. But the statement sent in January 2027 is the first one that
matters to almost every giver, so accuracy and reaching everyone matter more.

### 1.3 Gifts only (quid pro quo)

**What it says.** If a giver pays more than $75 and gets something back, the church must give a written
disclosure and a value estimate (IRC 6115), with a $10 per gift penalty (IRC 6714). Purely religious benefits
are exempt. **Read once.**

**Design.** This account and page take gifts only. Then every receipt uses the same sentence, the disclosure
rule never applies, and Stripe's "80% donations" test for the nonprofit rate is safe. Event fees and sales
stay elsewhere.

### 1.4 "Cover the fee"

**What it says.** No IRS guidance exists. **Not confirmed.** The reasoning: the church is the merchant, the
giver pays the whole amount to the church, and Stripe's fee is the church's own cost. So the whole amount is
the gift, provided the extra is voluntary. Church Law & Tax and Bloomerang say the same (secondary).

**Design.** One charge for gift plus extra. The receipt shows one total. We store the split for the church's
books. **CPA?** Yes.

### 1.5 Which date counts

**What it says.** Card gifts count in the year of the charge (Pub 526, **checked twice**: "Contributions
charged on your bank credit card are deductible in the year you make the charge"). A mailed check counts when
mailed (Treas. Reg. 1.170A-1(b)). **There is no IRS rule for bank debits.** The closest is the pay-by-phone
rule: the date the bank pays. **Not confirmed.**

**Design.** Store when the giver clicked, when the card was charged, and when the bank debit happened. Never
use the date Stripe paid the church. Use the church's time zone so a late December 31 gift does not slide into
January. In December, tell givers that bank gifts take days and a card gift is safer for the year end.
**CPA?** Yes, to set the bank-gift date rule in writing.

### 1.6 Designated funds

**What it says.** A gift earmarked for a named person is not deductible (Pub 526, **checked twice**: "You
can't deduct contributions to specific individuals"). The test is whether the church has "full control of the
donated funds, and discretion as to their use" (Rev. Rul. 62-113, read as quoted in an IRS letter ruling).
Under Florida law the church's own wording on the page can become part of the gift's terms (Fla. Stat.
617.2104 defines "gift instrument" to include "an institutional solicitation"; whether that statute governs
ordinary designated funds is **not confirmed**).

**Design.** The church controls the fund list. No free-text designation. Each fund has a plain description.
The page carries a short sentence that the church keeps final say over how gifts are used. Benevolence and
missions funds are never shown with a person's name.

**Attorney?** Yes, for the discretion sentence.

### 1.7 Records and audits

**What it says.** A church must keep records "sufficient to show" receipts and keep them available to the IRS
(Treas. Reg. 1.6001-1). IRS Pub 1828 suggests at least four years; no law sets a number. The special church
audit protections (IRC 7611) do **not** apply when the IRS is looking at a giver's return, so the church can
be asked to confirm a person's gifts. Bankruptcy trustees also subpoena giving records (11 U.S.C. 548(a)(2)
protects gifts up to 15% of income or consistent with past giving). **Read once.**

**Design.** "Blind" can mean staff do not see amounts. It cannot mean nobody at the church can produce the
records. The church owns the data and can export it without Shane. Nothing is deleted automatically.
Default retention is 7 years, as a church setting. (The denomination's own schedule lists contribution records
as permanent; the church chooses.)

### 1.8 Proving tax-exempt status

**What it says.** Churches are exempt automatically and need no IRS letter (IRC 508(c)(1)(A)). The IRS's
public search does not list churches covered by a group ruling by name. IRS data shows Church of the Nazarene
Inc (Lenexa, Kansas) as the central organization of group exemption **1588** (**checked twice**, from the IRS
exempt organization file). **"Lakeland Family Church" was not found by name in the Florida file** (checked
twice; the only Lakeland entries under 1588 are two Haitian Nazarene congregations). The group exemption procedure was replaced in January
2026 by Rev. Proc. 2026-8 (**checked twice**), which says a church's exemption is unaffected by whether it is
on a group list (read once).

Letter 147C (IRS, 800-829-4933) proves the EIN and legal name only. It is not proof of exemption.

**Design.** None for the software. For the church: find the EIN and exact legal name, request the 501(c)(3)
letter from the General Secretary's office, and have both before applying to Stripe. See `PLAN.md` part 2.

### 1.9 Things the giving page should not take

Stock, crypto, donor-advised fund grants and IRA distributions each have their own paperwork and must not get
the standard receipt (Pub 526; Pub 590-B). **Design:** card and bank gifts from the giver's own money only. A
line on the page tells people to call the office for anything else.

### 1.10 Forms Stripe sends

Stripe issues Form 1099-K to the church if volume passes $20,000 and 200 payments (Stripe's own statement;
informational only). Churches file no Form 990 and report no givers to the IRS. **Read once.**

---

## 2. Moving money: is Shane a money transmitter, processor or payment facilitator?

### 2.1 Federal

**What it says.** A money transmitter is someone who provides "the acceptance of currency, funds, or other
value that substitutes for currency from one person and the transmission of currency, funds, or other value
that substitutes for currency to another location or person by any means" (31 CFR 1010.100(ff)(5)(i)(A)). The
definition excludes a person who only "provides the delivery, communication, or network access services used
by a money transmitter" ((ff)(5)(ii)(A)). FinCEN's 2019 guidance says suppliers of "tools (communications,
hardware, or software) that may be utilized in money transmission ... are engaged in trade and not money
transmission" (FIN-2019-G001, section 4.5.1(b)). **Checked twice.**

The same guidance says the rules apply to those who accept and transmit value "regardless of whether they
operate for profit". So being unpaid does not help. Not accepting money is what matters.

**Design.** Charges are created on the church's own Stripe account. Stripe moves money from the giver to the
church's bank. Shane's code only sends instructions. No account of Shane's, no holding balance, no "collect
then forward", no feature that pays money out of the church's Stripe balance to anyone else.

**Attorney?** A one-paragraph sign-off is enough while the design holds. Required if anything changes.

### 2.2 Florida

**What it says.** A money transmitter "receives currency, monetary value, a payment instrument ... for the
purpose of acting as an intermediary to transmit", and "the term includes only an intermediary that has the
ability to unilaterally execute or indefinitely prevent a transaction" (Fla. Stat. 560.103). A license is
needed to do this "for compensation" (560.204(1)). Unlicensed activity is a felony scaled by dollar amount
(560.125). Florida has no exemption for someone who collects on behalf of the payee, so even briefly holding
church money would be dangerous. **Checked twice.**

**Design.** Same as federal. Shane never holds money, even for a day, even as a favor.

### 2.3 Other states

The model law most states now use turns on "receiving money for transmission" and excludes "the provision
solely of online or telecommunications services". California's regulator has said in writing that passing on
payment instructions is not money transmission. **Read once.** A full 50-state check was not done. **Design:**
no change; each church has its own Stripe account and bank.

### 2.4 Card network rules

**What it says.** Visa defines a payment facilitator as one that "contracts with an Acquirer to deposit
Transactions, receive settlement from, or contract with an Acquirer on behalf of a Sponsored Merchant" (Visa
Core Rules, October 2026). A software provider that does not store, process or transmit card data does not
register with Visa. **Read once.** Mastercard's rules could not be opened. **Not confirmed.**

**Design.** Each church is its own merchant. Card numbers only ever go into Stripe's own form.

### 2.5 Stripe's terms

| Topic | What Stripe says | Status |
|---|---|---|
| Connect platforms | A platform "is responsible for all Activity on its Connected Accounts, whether initiated by User or not", including disputes and refunds, "jointly and severally", and this applies "regardless of whether fees are charged". | **Checked twice** |
| Bank account | The account holder must be "the named account holder" of the payout bank account. | **Checked twice** |
| Developer role | Can "Create, view, refund payments", "Payout balance to external bank account", "Create, view, edit, and delete API keys", "Connect account to Connect platforms". Cannot "Add and edit bank account details". | **Checked twice** |
| Administrator roles | Can "Add and edit bank account details". | **Checked twice** |
| Sandbox roles | "They can't view or make changes to anything in your live account." | **Checked twice** |
| Keys from other businesses | Since September 30, 2024, integrations may not ask users for full secret keys. Restricted keys, OAuth or Connect only. | **Checked twice** |
| Restricted keys | Every permission defaults to none (**checked twice**) and is set one by one. Payouts, transfers, bank accounts and refunds can each be denied. | Read once. One row (creating a refund) was not seen in the table: **test it in a sandbox**. |
| Giving for others | "You may not accept donations on behalf of someone other than yourself." | Read once |

**Design.** As in the summary table. The exact permission list for the church's key is in `PLAN.md` part 1.

### 2.6 What would pull Shane in

Any one of these breaks the rule. None is in the plan.

- A Stripe account in Shane's name or his company's name.
- Payouts to any bank account Shane controls.
- Shane as the Stripe owner, representative or administrator, or as the IRS "responsible party" for the EIN.
- Stripe Connect of any kind.
- A full secret key on a server Shane controls.
- Shane accepting any payment, tip, fee or reimbursement from any church.

---

## 3. Bank and card payment rules

### 3.1 Regulation E (recurring debits from personal accounts)

**What it says** (12 CFR 1005.10, read word for word; official comments read on the CFPB site):

- Recurring debits "may be authorized only by a writing signed or similarly authenticated by the consumer.
  The person that obtains the authorization shall provide a copy to the consumer." Electronic signing counts.
- The duty is on the payee, which is the church.
- An authorization is valid "if it is readily identifiable as such and the terms ... are clear and readily
  understandable".
- It cannot be given by church staff on the giver's behalf from a phone call.
- **Recurring debit card gifts are covered too**, not only bank gifts.
- When a debit "will vary in amount from the previous transfer", the payee must send "written notice of the
  amount and date of the transfer at least 10 days before". The giver may instead choose to be told only when
  a gift falls outside an agreed range.
- A giver can always stop a payment through their own bank.
- Breaking these rules carries civil liability (15 U.S.C. 1693m).

**Design.** A clearly labelled authorization box, a tick and a button, a copy by email and on screen, and a
stored record of the exact wording shown. Fixed recurring gifts need no notice before each one. For gifts that
change (the percent-of-income idea), the cleanest route is that **the giver confirms each gift**, so nothing
is taken without a fresh click. That should avoid the 10-day notices. **Attorney?** Yes, on that point and on
whether emailing the copy needs a separate consent to electronic records.

### 3.2 Nacha rules (the bank network)

The full rulebook is behind a paywall. What follows comes from Nacha's own summary pages and Stripe's terms.
Items marked **not confirmed** could not be read in the rule text.

- **Roles.** Stripe's ACH terms (updated September 30, 2026): "Stripe is operating as a Third Party Sender ...
  and you understand and accept your role as the Originator." The church must obtain authorizations and "must
  maintain data sufficient to provide or reconstruct any ACH Network Transaction authorization".
- **Authorization contents.** Account, amount or how it is worked out, timing, giver's name, a phone number
  for questions, the date, and how to cancel. (List from a processor's guide; exact wording **not confirmed**.)
- **Keep it** two years after the gift ends or is cancelled.
- **Account check.** The first use of a bank account online must be validated. Stripe's instant bank login or
  small test deposits do this.
- **Changes.** 10 days' notice of a changed amount, 7 days' notice of a changed date. (Stripe's docs state the
  7-day rule; the Nacha section is **not confirmed**.)
- **Retries.** A gift returned for insufficient funds may be retried at most twice; a gift returned as
  unauthorized, revoked or stopped may never be retried. (Stripe's own limit is two retries in 40 days.)
- **New in 2026.** Since June 22, 2026 every organization that originates debits must have written,
  risk-based procedures to spot fraud, reviewed yearly. Nacha says these "can be simple". Since March 20, 2026
  debits for online purchases of goods must be labelled "PURCHASE"; **gifts must not be**. Stripe has a setting
  for this.
- **Disputes.** A giver can dispute a bank debit for 60 days. On Stripe these are final, cost $15, and cannot
  be contested. A failed debit costs $4.
- **Return rates.** More than 0.5% unauthorized returns draws attention. In a small church one or two could
  cross that line, so a clear name on bank statements and prompt receipts matter.

**Design.** Use Stripe's hosted bank flow, which shows the mandate, records acceptance (time, IP address,
browser) and answers the bank's proof-of-authorization requests for us. Add the church's own plain gift terms
beside it, because Stripe's default wording talks about "services" and "30 days notice". Keep our own copy of
what was shown. One-click stop. A one-page fraud procedure for the church to adopt (template in the plan).

One oddity to raise with Stripe: its ACH terms have the church warrant that each debit "satisfies an
obligation or corrects an error". A gift is not an obligation. Probably boilerplate. Ask in writing.

**If Shane hosts for several churches,** he may count as a Nacha "third-party service provider" with the same
fraud-procedure duty. **Not confirmed.** Each church running its own copy avoids the question.

### 3.3 Card rules for recurring gifts

Visa Core Rules, October 2026 edition, read directly:

- Before saving a card the church needs the giver's "express informed consent" to terms that include amount,
  timing, how to cancel, the church's address and contact details, and the card's last four digits. Recurring
  terms must be shown "separately from the general purchase terms".
- "Provide a simple cancellation procedure, and, if the Cardholder's order was initially accepted online, at
  least an online cancellation procedure."
- No reminder is required before each charge in the US unless a trial is ending.
- After a declined recurring charge the church "must notify the Cardholder in writing and allow the Cardholder
  at least 7 calendar days to pay by other means".
- Soft declines may be retried up to 20 times in 30 days. Stop-payment codes may never be retried.

Mastercard: yearly gifts need a reminder beforehand (secondary; rule text blocked, **not confirmed**).

**Design.** The same authorization pattern as bank gifts. Email on every decline. Few, careful retries. Never
retry a hard decline. A reminder a week before any yearly gift.

### 3.4 Is "cover the fee" a surcharge?

A surcharge under Visa's rules is a fee "added to a Credit Card Transaction for the acceptance of a Credit
Card". A gift has no set price, and an optional extra offered the same way for bank and card is not a charge
for using a card. Florida's surcharge statute (501.0117) covers "a sales or lease transaction" and was held
unconstitutional by the federal appeals court for Florida in 2015; the Supreme Court declined review in 2017.
No card rule speaks to this directly, so this is reasoning, not a rule. **Not confirmed.**

**Design.** Optional, unticked, the same for bank and card, shown before paying, one total on the receipt.

### 3.5 Subscription laws

The FTC's 2024 "click to cancel" rule was struck down in July 2025 and nothing has replaced it. The federal
online subscription law (15 U.S.C. 8403) covers "goods or services sold". Florida's auto-renewal law (501.165)
covers service contracts. None appears to reach a gift. **Read once; an attorney should confirm.** We build
one-click cancellation regardless.

### 3.6 PCI (card data security)

**What it says.** The church, as the merchant, attests each year in the Stripe dashboard. With a page that
**redirects** to Stripe's hosted checkout, the simplest form (SAQ A) applies and the 2025 rule about
protecting the page from script attacks does not (PCI Council FAQ 1588, read word for word). With Stripe's
form **embedded** in our own page, the church must also confirm the page cannot be tampered with by scripts.

**Design.** Redirect to Stripe's hosted checkout for anything involving a card or bank number. Our own pages
carry no third-party scripts and a strict content security policy. The church officer signs the yearly form;
the plan includes a reminder.

---

## 4. Fundraising law

### 4.1 Florida

**What it says** (chapter 496, 2026 text): the registration and disclosure sections "do not apply to bona fide
religious institutions ... or persons or organizations who solicit or act as professional fundraising
consultants solely on behalf of those entities" (496.403). A church plainly meets the definition (496.404).
**Checked twice.**

- The church does not register.
- The "A COPY OF THE OFFICIAL REGISTRATION ..." sentence seen on many giving pages must **not** appear. It is
  not required and would imply a registration that does not exist.
- A "professional solicitor" is defined partly without the words "for compensation", but "a bona fide
  volunteer" is excluded, and so is anyone acting only for churches. Professional solicitors need a $50,000
  bond, so this matters.

**Design.** Shane stays a true volunteer: no pay, no reimbursement, churches only. Each church writes its own
appeal wording; the software ships neutral defaults. **Attorney?** A short written view on the volunteer
reading would be worth having before other churches join.

Florida's consumer protection law still applies: it covers "any nonprofit or not-for-profit person or
activity" and lists "donation" as a thing of value (501.203). So every statement on the page about fees, tax
and funds must be true.

### 4.2 Other states

Nearly every state exempts churches from charity registration, some after a one-time filing (statutes read for
California, New York and North Carolina; the rest from Harbor Compliance's table, secondary). Each church
outside Florida should check its own state. An unpaid software provider is outside the "professional
fundraiser" definitions we read, because they require compensation.

### 4.3 California and Hawaii platform laws

**This is the main legal reason not to run one shared service.**

California (Gov. Code 12599.9, read from a mirror of the official text) regulates a "charitable fundraising
platform", which includes anyone who "provides to charitable organizations a customizable internet-based
website, software as a service, or other platform that allows charitable organizations to solicit or receive
donations". **There is no compensation element.** A platform must register ($625 a year), report yearly, and
is treated as a trustee. Hawaii copied the definition, in force July 1, 2026 ($250 a year).

Both exclude "a charitable organization's own platform that solicits donations only for itself" and vendors
that solely provide technical services such as "internet application development".

Whether a free tool that each church hosts for itself falls inside or outside has no official guidance.
**Not confirmed.** California's exemption for religious organizations is written for the organization, not for
a third party serving it.

**Design.** Each church owns and runs its own copy: its own hosting account, web address, Stripe keys, privacy
policy. No shared directory of churches. No pages that look like Shane's service. Then each page is the
church's own platform and Shane is at most the developer. **Attorney?** Yes, before any California or Hawaii
church uses it, and ideally before any second church.

### 4.4 Fee disclosure

No federal rule covers donation fees. In March 2026, 22 state attorneys general wrote to GoFundMe objecting to
pre-selected tips that went to the platform (Florida did not sign). **Design:** opt-in, exact dollar figure
with "about", and a plain line that the whole amount goes to the church.

The right arithmetic: to leave the church with the intended gift, charge
`(gift + fixed fee) / (1 - percent rate)`, rounded up to the cent. The common shortcut of adding
`gift x rate + 30 cents` leaves the church 9 cents short on $100 and 85 cents short on $1,000.

### 4.5 What the giving page should show

Stripe's website checklist asks for contact details that are not just a form (phone and email), the address,
and a privacy policy. Donation-only accounts are excused from refund and shipping policies, but a short "gift
corrections" note is wise. Add the church's legal name and "tax-deductible to the extent allowed by law".

---

## 5. Privacy, security and messages

### 5.1 Florida breach law (Fla. Stat. 501.171)

**What it says.** Covered entities must protect "personal information", tell affected people within 30 days of
a breach, tell the state if 500 or more are affected, and face fines up to $500,000. A contractor holding the
data must tell the entity within 10 days. There is no private lawsuit. Whether a church is a "covered entity"
is unclear: the list ends "or other commercial entity". **Not confirmed. Treat the church as covered.**

"Personal information" means a name **plus** one of: Social Security or ID number; an account or card number
with its access code; medical information; health insurance number; biometric data; "any information regarding
an individual's geolocation"; or an email with its password. **A name with a gift amount and an email address
is not on the list.**

**Design.** Hold none of the listed items and a break-in to our database is not a "breach" under this law:

- No card or bank numbers (Stripe holds them).
- No passwords. Sign-in is by emailed link or passkey. This is also easier for older givers.
- No ID numbers of any kind.
- No free-text notes or memos on gifts (people write health details in them).
- No stored location, and short-lived server logs.

We still treat any break-in as serious. Stripe's terms require telling Stripe within 48 hours of an incident
likely to affect it. The plan includes a one-page incident sheet.

### 5.2 Other privacy laws

- Florida's Digital Bill of Rights says it "does not apply to ... a nonprofit organization" (501.703).
- No general federal privacy law reaches a church's giving records. The FTC Act and the children's privacy
  rule (COPPA) exclude nonprofits.
- A few states' privacy laws cover nonprofits (Colorado, Oregon, Delaware, New Jersey, Minnesota, Maryland and
  others), but only above tens of thousands of residents. No church of this size is close. (Secondary chart.)
- No Florida law makes giving records confidential, and they can be subpoenaed.

**Design.** The privacy policy must be exact about who can see amounts and must not promise that nobody ever
can. It must also be honest about the developer's technical access (see `PLAN.md` part 5). Stripe's data terms
require the church to have a privacy policy.

### 5.3 Email (CAN-SPAM)

The law covers messages whose "primary purpose" is "the commercial advertisement or promotion of a commercial
product or service" (15 U.S.C. 7702). Receipts, statements and failed-payment notices are not that. A plain
appeal to give is generally not either (secondary consensus). **Design:** two separate streams. Receipts and
statements carry nothing else. Any appeals or news are opt-in, with an unsubscribe link and the church's
postal address. Everything is sent from the church's own domain.

### 5.4 Text messages

- Federal law requires "prior express consent" for automated texts to cell phones (47 U.S.C. 227). The
  nonprofit exemptions cover the Do Not Call list and calling hours. They do not remove the need for consent.
- The opt-out rules changed on November 25, 2026: a sender may name "stop" and similar words as the way to opt
  out, and must act within ten business days.
- Florida's telephone law bars any further call or text to a "donor or potential donor" who has said stop
  (501.059(5)). That list must be permanent.
- Carriers now require each church to register its own ten-digit number. Shared short codes for giving were
  retired in 2025 and 2026.

**Design.** Texting is a later, optional feature. If built: the giver texts first or ticks an unticked box;
every message names the church and says how to stop; "stop" takes effect at once and forever; nothing is sent
outside 8 a.m. to 8 p.m. The church, not Shane, holds the texting account.

### 5.5 Accessibility

The Americans with Disabilities Act public accommodation rules "shall not apply to ... religious organizations
or entities controlled by religious organizations, including places of worship" (42 U.S.C. 12187). So this is
not a legal duty. It is still the right standard for an older congregation. **Design:** build to WCAG 2.2 AA.
The points that matter most here: large text and strong contrast, big buttons, a "check before you give"
step, no passwords, no short time-outs, and a phone number for help. Stripe publishes no accessibility report
that we could find; an outside review in 2026 traced most problems to Stripe's "Link" feature, so consider
turning Link off. Test the Stripe page at high zoom and with a screen reader before launch.

### 5.6 Children

The children's privacy rule does not reach a church. **Design:** the page says online giving is for adults, or
for students with a parent's permission. We never ask for a birth date.

### 5.7 Security baseline

Florida has no safe-harbor law (the 2024 bill was vetoed; later bills died). The best evidence of "reasonable
measures" is following a recognized short list such as the CIS Controls group 1 or NIST's small business
guide. The plan's version: the church owns every account, two-step sign-in everywhere, least access,
encrypted backups that are test-restored, and a written incident sheet.

---

## 6. Church polity (for the church to decide)

Shane's direction: leave church matters to the church. This section is information for church leadership, from
the current *Manual 2023* of the Church of the Nazarene (in force since January 2024; the next General Assembly
is June 2027). The three quoted sentences were **checked twice** against the official PDF. It does not
constrain the design.

| Manual says | Paragraph | What the church may want to decide |
|---|---|---|
| The treasurer receives all money, pays out only on board order, and reports monthly. | 146 | Who at the church is the Stripe account owner. The treasurer is the natural fit. |
| The pastor and immediate family may not count money or have "unrestricted access to financial accounts of the church" without written district approval. | 127 | Whether the pastor should hold a Stripe login at all. |
| "No fewer than two members ... shall count and account for all money received." | 139.22 | Whether two people check each month's online deposits against the giving report. Nothing addresses online gifts directly. |
| A yearly audit, reported to the district. | 139.23 | Whether the audit committee may open a sample of individual records. The denomination's audit memo assumes they can. |
| "The pastor shall have access to all records of the local church." | 125.15 | Whether giving is kept from the pastor by board policy and the pastor's choice. Software cannot remove a right the Manual gives. No ruling says whether "all records" includes individual giving. |
| Church officers support the church "with tithes and offerings". | 33 | Whether a yes or no answer is enough for nominations. |

The district is the Florida District (office in Winter Garden). The denomination's own form for the 501(c)(3)
letter is at `forms.nazarene.org/published/general-secretary/501c3.php`. No denomination-wide discounted
giving processor was found.

**Design.** Every one of these is a setting, not a hard rule in the code: who can see individual gifts, whether
an audit role exists, how many people sign off a month. Another denomination sets them differently.

---

## 7. Volunteer liability and ownership

### 7.1 Federal Volunteer Protection Act (42 U.S.C. 14501-14505)

**What it says.** A volunteer of a nonprofit is not liable for harm caused while acting within their role,
unless the harm came from willful or criminal misconduct, gross negligence or reckless misconduct. "Harm"
includes economic loss, so an honest software mistake is covered. A volunteer is someone who receives nothing
beyond reasonable expenses and nothing else worth more than $500 a year. **Checked twice.**

It does not:

- stop the church itself from suing the volunteer;
- remove the church's own liability;
- pay for a lawyer if someone sues anyway;
- cover gross negligence.

### 7.2 Florida (Fla. Stat. 768.1355)

Covers "personal injury or property damage" only, so it adds little for money or data problems. Its main
effect is to place responsibility on the organization. **Checked twice.**

### 7.3 Other churches

The federal Act protects a volunteer **of** an organization. If Shane only publishes code that another church
runs, he may not be that church's volunteer, and the software license's "as is, no warranty" terms do the
work instead. If he ran a shared service for them, neither would clearly protect him.

### 7.4 Who owns the code

An unpaid volunteer's work is **not** automatically the church's. Without a signed paper, Shane owns the code
(17 U.S.C. 201, 204). The cleaner arrangement: Shane keeps the copyright and gives each church a written,
permanent, free license. No standard open-source license can forbid someone else from charging fees with the
code; a rule like that needs a custom license or a private repository with written grants.

One thing for Shane to check himself: whether any agreement with his employer or other business could claim
code he writes on his own time.

### 7.5 The written understanding

Shane and the church should sign a short agreement, approved by the board and recorded in the minutes. Outline
in `PLAN.md` part 7. **Attorney?** Yes, to draft it.

### 7.6 Insurance

Typical church liability cover is for injury and property damage. A double charge or a data problem would
usually fall under cyber cover, if the church has it. Whether a volunteer is covered is not automatic.
**Design:** none. **For the church:** ask its insurance agent, in writing, before launch.

---

## 8. What threatens "$0 ever, never touch the money"

In order of how likely each is to happen by accident:

1. **Being given a normal Stripe login "to make things easier."** A Developer or Administrator seat on the
   live account lets a person refund, pay out, create full keys or change the bank. Sandbox roles only.
2. **Running one hosted service for several churches.** Convenient, and the natural thing to build. It
   concentrates keys and data with Shane and raises the California, Hawaii, Nacha and PCI questions above.
3. **Reimbursement.** Even a hosting bill paid back by a church makes Shane less clearly a volunteer. Each
   church pays its own vendors.
4. **Stripe Connect.** The obvious "many churches" tool, and the one thing that would make Shane contractually
   liable for other churches' disputes and refunds.
5. **Any feature that pays money out** of a church's Stripe balance to a person or another organization.
6. **A tip or fee line** added later to "cover costs".

None of these is needed for anything in the plan.

---

## 9. Questions for a CPA or attorney

### For a CPA who works with churches

1. Is the receipt and statement wording correct? (Wording in `PLAN.md`.)
2. Which date should a bank gift carry: the day the giver clicked, or the day their bank was debited? What
   should the December cut-off notice say?
3. When a giver adds an amount to cover the fee, is the whole amount receipted as the gift?
4. How long should giving records be kept: 7 years, or permanently as the denomination suggests?
5. Should processing fees be booked as one expense line, or spread across funds?
6. Is the church's district giving calculated before or after processing fees?
7. If Shane pays any church cost himself, how should the church acknowledge it?

### For an attorney

1. Review the four authorization wordings (one-time bank, recurring bank, changing amount, recurring card).
2. Does emailing the authorization copy need a separate consent to electronic records?
3. Does having the giver confirm each changing gift avoid the 10-day notice rule?
4. Draft the volunteer agreement between Shane and the church, including code license and data duties.
5. Review the privacy policy, especially who can see amounts and disclosure under a subpoena.
6. Is a Florida church a "covered entity" under the breach law, and is a volunteer its "agent"?
7. Confirm the reading of Florida's "professional solicitor" definition for an unpaid volunteer.
8. Review the sentence that the church keeps discretion over designated gifts.
9. **Before any second church:** do the California and Hawaii platform laws reach a free tool each church
   hosts itself? What changes if a church is in one of those states?
10. Confirm that no subscription or auto-renewal law reaches recurring gifts.

### For Stripe (asked by the church, in the nonprofit application)

1. Will Stripe accept the denomination's group exemption letter for a church not listed by name with the IRS?
2. What are the exact rates for the account: ordinary cards, American Express, international cards?
3. On the nonprofit rate, are Radar Lite, 3D Secure and the other "standard pricing" inclusions still free?
4. Will the account move to "standalone fees", where the fee is not shown on each charge?
5. Does an amount added to cover fees count toward the 80% donation test?
6. Does a gift satisfy the ACH terms' "satisfies an obligation" warranty?
7. What are the bank debit limits for a new account, and how are they raised?

---

## 10. Sources

Federal tax

- IRC 170, 6115, 6714, 7611, 508, 6033: https://www.law.cornell.edu/uscode/text/26/170 (and section numbers)
- Treas. Reg. 1.170A-1, 1.170A-13, 1.170A-15, 1.6001-1: https://www.ecfr.gov (title 26)
- IRS Pub 1771: https://www.irs.gov/pub/irs-pdf/p1771.pdf
- IRS Pub 526: https://www.irs.gov/pub/irs-pdf/p526.pdf
- IRS Pub 1828: https://www.irs.gov/pub/irs-pdf/p1828.pdf
- Rev. Proc. 2026-8 (group exemptions): https://www.irs.gov/pub/irs-drop/rp-26-08.pdf
- IRS exempt organization files: https://www.irs.gov/pub/irs-soi/eo_fl.csv , https://www.irs.gov/pub/irs-soi/eo_ks.csv
- IRS summary of 2025 law changes: https://www.irs.gov/newsroom/one-big-beautiful-bill-provisions
- Bankruptcy safe harbor: https://www.law.cornell.edu/uscode/text/11/548

Money movement

- 31 CFR 1010.100: https://www.law.cornell.edu/cfr/text/31/1010.100
- FinCEN FIN-2019-G001: https://www.fincen.gov/system/files/2019-05/FinCEN%20Guidance%20CVC%20FINAL%20508.pdf
- FinCEN FIN-2014-R009: https://www.fincen.gov/system/files/administrative_ruling/FIN-2014-R009.pdf
- Fla. Stat. 560.103, 560.125, 560.204: https://www.flsenate.gov/Laws/Statutes/2026/560.103
- Model state law: https://www.csbs.org/sites/default/files/2023-02/CSBS%20Money%20Transmission%20Modernization%20Act.pdf
- California opinion: https://dfpi.ca.gov/rules-enforcement/laws-and-regulations/opinion-letters-by-law-subject/sending-instructions-not-money-transmission/
- Visa rules: https://usa.visa.com/dam/VCOM/download/about-visa/visa-rules-public.pdf

Stripe

- Services Agreement: https://stripe.com/legal/ssa ; Connect terms: https://stripe.com/legal/connect ; ACH terms: https://stripe.com/legal/ACH
- Roles: https://docs.stripe.com/get-started/account/teams/roles
- Restricted keys: https://docs.stripe.com/keys/restricted-api-keys ; permissions: https://docs.stripe.com/keys/permissions-reference
- Plugins and keys: https://docs.stripe.com/stripe-apps/plugins/decide-migration
- Nonprofit pricing: https://support.stripe.com/questions/nonprofit-pricing-program
- Donations rule: https://support.stripe.com/questions/requirements-for-accepting-tips-or-donations
- Restricted businesses: https://stripe.com/legal/restricted-businesses
- Pricing: https://stripe.com/pricing , https://stripe.com/pricing/local-payment-methods , https://stripe.com/billing/pricing
- Bank debits: https://docs.stripe.com/payments/ach-direct-debit
- Website checklist: https://docs.stripe.com/get-started/checklist/website

Bank and card rules

- Regulation E: https://www.law.cornell.edu/cfr/text/12/1005.10 ; comments: https://www.consumerfinance.gov/rules-policy/regulations/1005/interp-10/
- EFTA liability: https://www.law.cornell.edu/uscode/text/15/1693m ; E-SIGN: https://www.law.cornell.edu/uscode/text/15/7001
- Nacha summaries: https://www.nacha.org/rules/meaningful-modernization ,
  https://www.nacha.org/rules/risk-management-topics-fraud-monitoring-phase-2 ,
  https://www.nacha.org/rules/risk-management-topics-company-entry-descriptions ,
  https://nacha.org/content/third-parties-ach-network
- PCI Council FAQ 1588: https://www.pcisecuritystandards.org/faqs/1588/
- FTC negative option notice: https://www.ftc.gov/news-events/news/press-releases/2026/03/ftc-seeks-public-comment-response-advance-notice-proposed-rulemaking-regarding-negative-option

Fundraising

- Fla. Stat. chapter 496: http://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0400-0499/0496/0496.html
- Fla. Stat. 501.203: https://www.flsenate.gov/Laws/Statutes/2026/501.203
- California regulations: https://oag.ca.gov/system/files/media/Cal-Code-Regs-titl-11-secs-314-323.pdf ; guidance: https://www.oag.ca.gov/charities/pl
- Hawaii: https://data.capitol.hawaii.gov/hrscurrent/Vol10_Ch0436-0474/HRS0467B/HRS_0467B-0001.htm
- State exemptions table (secondary): https://www.harborcompliance.com/information/religious-organization-exemptions
- Attorneys general letter: https://www.njoag.gov/attorney-general-davenport-demands-proof-that-gofundme-has-removed-plagiarized-charity-web-pages-and-stopped-hiding-fees/

Privacy, messages, accessibility

- Fla. Stat. 501.171: http://www.leg.state.fl.us/statutes/index.cfm?App_mode=Display_Statute&URL=0500-0599/0501/Sections/0501.171.html
- Fla. Stat. 501.703, 501.059: same site
- CAN-SPAM: https://www.law.cornell.edu/uscode/text/15/7702
- TCPA: https://www.law.cornell.edu/uscode/text/47/227 ; FCC opt-out rule: https://www.federalregister.gov/api/v1/documents/2026-21821.json
- CTIA messaging principles: https://api.ctia.org/wp-content/uploads/2023/05/230523-CTIA-Messaging-Principles-and-Best-Practices-FINAL.pdf
- ADA exemption: https://www.law.cornell.edu/uscode/text/42/12187 ; WCAG 2.2: https://www.w3.org/TR/WCAG22/
- Stripe data terms: https://stripe.com/legal/dpa
- CIS Controls group 1: https://www.cisecurity.org/controls/implementation-groups/ig1 ; NIST SP 1300: https://csrc.nist.gov/pubs/sp/1300/final

Church and volunteer

- Manual 2023: https://nazarene.org/manual/
- 501(c)(3) letter form: http://forms.nazarene.org/published/general-secretary/501c3.php
- Florida District: https://www.floridanaz.com/governance-and-policies
- Volunteer Protection Act: https://www.law.cornell.edu/uscode/text/42/14503 , https://www.law.cornell.edu/uscode/text/42/14505
- Fla. Stat. 768.1355: https://www.flsenate.gov/Laws/Statutes/2025/768.1355

---

## Verification note

After the nine research passes, the most important sources were opened again and the quotes compared.

| Group | Result |
|---|---|
| Stripe team roles | Confirmed word for word. The page calls its lists "some of what this role can do", so they may not be complete. |
| Stripe nonprofit page, Billing fee, bank debit fees, standalone fees | Confirmed word for word. The nonprofit page states no rate at all. |
| Stripe Connect terms, restricted keys, bank account rule, Preview Service clause | Confirmed word for word (terms dated September 28, 2026). The page on other businesses' keys says "Starting September 30, 2024, all plugin developers must use secure authentication methods (OAuth 2.0, restricted API keys, Stripe Connect)". |
| 31 CFR 1010.100, FinCEN FIN-2019-G001 section 4.5.1(b) | Confirmed word for word. |
| Fla. Stat. 560.103, 560.204, 496.403, 496.404, 768.1355 (2026 text) | Confirmed word for word. |
| Volunteer Protection Act, 42 U.S.C. 14503 and 14505 | Confirmed word for word. |
| IRS Pub 1771, Pub 526, Rev. Proc. 2026-8, IRC 170(p) and 170(b)(1)(I) | Confirmed word for word. |
| IRS exempt organization files (Kansas and Florida) | Confirmed: EIN 44-0552034, Church of the Nazarene Inc, group 1588. No Lakeland Family Church by name in the Florida file. |
| Nazarene Manual 2023, paragraphs 125.15, 127, 139.22 | Confirmed word for word from the official PDF. |

Not re-checked, and so resting on one reading: Regulation E and its comments, the Visa rules, the Nacha summary
pages, the California and Hawaii statutes, Fla. Stat. 501.171 and 501.059, and the PCI Council FAQ.
