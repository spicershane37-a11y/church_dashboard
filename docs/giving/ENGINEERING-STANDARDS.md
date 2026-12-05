# Giving Platform: Engineering Standards

Written 2026-12-05 for Shane. Companion to `docs/giving/PLAN.md`.

Shane, 2026-12-05: the giving platform will be open source with a free shared service, so it must be built to
the standard of the best long-established open source projects, the kind that earned their reputation before
AI coding tools. "For the CRM it is just us, so it is not a big deal to go fast. For this, since we are making
it open to everybody and letting people build on it, it needs to be the top standard of development, safety
and security."

This document is that standard. It was written by studying how those projects actually work: their rule
books, their test suites, their security policies, and what went wrong for them. Every rule below names the
project it comes from. Sources are at the end. Nothing here is built yet.

How to read the status notes: rules are quoted from the projects' own current pages, read on 2026-12-05. The
research did not go back to archived 2018 copies, so "they did this in 2018" is not confirmed for every rule;
"they do this today, and have for years" is.

---

## 1. The honest starting point

**Every one of these projects assumes something this project does not have: a person who can read the code and
judge it.**

Zulip's rule for contributors is that the answer to "why is this an improvement?" must never be "I'm not
sure. The AI did it", and it closes such changes without review. Django, curl, Python itself and the Linux
kernel have published rules in the same spirit: say what tool was used, and a named human is accountable for
every line.

This platform will be written by AI agents directed by someone who is not a programmer. That gap cannot be
closed by better instructions to the agents. It can only be covered by **independent checks that do not
depend on trusting the author**, stacked on top of each other, and by **outside human experts at fixed
points**. That is what sections 5 and 9 are for, and it is why this will be slower and cost more than the CRM.

Three things follow, and the rest of the document depends on them:

1. No change is approved by the agent or session that wrote it.
2. Tests are treated as the product. A feature without the tests in section 4 does not exist.
3. No real church's money goes through the shared service until an outside expert has reviewed the parts that
   matter (section 9).

---

## 2. The projects studied

| Project | Since | Why it is a model | What we take |
|---|---|---|---|
| **SQLite** | 2000 | The most thoroughly tested software in wide use: about 590 times more test code than program code | Crash and failure testing; "a bug is not fixed until a test shows it"; a written release checklist |
| **Django** | 2005 | The reference for a well-run Python web project | The review checklist; nobody approves their own work; the security policy; the deprecation policy |
| **Zulip** | 2015 | Open source, a hosted service and self-hosting, run by a small Python team, with famous developer documentation | Coverage that only goes up; database change rules; small commits; the security model page |
| **curl** | 1998 | One maintainer's discipline over 25 years; top OpenSSF badge | Security write-ups for every flaw; documentation in the same change; release rhythm |
| **PostgreSQL** | 1996 | Slow, reviewed, reliable | Changes wait and get reviewed; clear support promises; suspicion of assumptions about other systems |
| **Liberapay** | 2015 | Open source recurring donations on Stripe, in Python and Postgres. The closest thing to our scheduler. | Record the payment before asking Stripe; rules enforced in the database; a self-check every 10 minutes; donor privacy levels |
| **Kill Bill** | 2010 | Open source billing and payments | The "unknown outcome" state; one clock for all time-based code; a clean processor interface |
| **Open Collective** | 2015 | Open source fundraising with a ledger | Whole cents; daily ledger checks; extra review for payment and private-data changes; a warning about encryption choices that cannot be changed later |
| **CiviCRM, GiveWP, WooCommerce Stripe, Ghost** | 2005 to 2013 | Long-running donation and payment tools | Mostly lessons from their security failures (section 10) |
| **Bitwarden** | 2016 | Open source, hosted and self-hosted, with published outside audits since 2018 | Publish outside reviews; design so a stolen database is useless |
| **Signal** | 2014 | Keeps almost nothing, and publishes what it can hand over when legally asked | A public page saying exactly what the operator can produce |
| **Let's Encrypt** | 2015 | A free, critical service run by a nonprofit | The off switch; fast public incident reports; transparency |
| **GitLab** | 2011 | Open source, multi-tenant, and public about its failures | Backups are only real if restores are tested |
| **OpenSSF badge, OWASP ASVS, NIST, CISA** | 2015 onward | Written checklists that predate AI tools | The security baseline in section 3 |

---

## 3. The standard

### 3.1 Money rules

| # | Rule | From |
|---|---|---|
| M1 | Money is whole cents. Never a decimal. | Open Collective |
| M2 | A gift record is never edited once it has succeeded. A refund or correction is a new record. Every status change is kept in a history that can only be added to. | Liberapay |
| M3 | The database itself refuses bad states: a schedule cannot have two gifts for the same date; amounts must be positive; a succeeded gift's amount cannot change. These are rules in Postgres, not just in code. | Liberapay |
| M4 | **Write our own payment record first, then ask Stripe**, with a label built from that record's number. If we ask twice, Stripe answers with the first result. | Liberapay; Stripe's own guidance |
| M5 | A charge whose result we could not learn is marked **unknown**. It is never retried blindly. A job asks Stripe what happened, on a schedule. If it still cannot tell, a person decides. | Kill Bill |
| M6 | Only one worker runs the scheduler at a time, enforced by a database lock. | Liberapay |
| M7 | A self-check runs continuously and compares our records with themselves and with Stripe. Every payout is matched to the cent. A mismatch stops the month from being signed off and alerts the church. | Liberapay; Open Collective |
| M8 | All time-based code reads one clock that tests can move. | Kill Bill |
| M9 | The scheduler re-checks, at the moment of charging, that the gift is still wanted: not paused, not cancelled, payment method still valid. | Liberapay |
| M10 | The software never routes money. Each church is the merchant on its own account. This is the one design choice every failed donation platform lacked. | Gratipay, Liberapay and Open Collective Foundation, the hard way |

### 3.2 Security rules

**Keeping churches apart (the shared service)**

| # | Rule | From |
|---|---|---|
| S1 | Every record carries its church. The database enforces separation itself (Postgres row-level security, switched on and forced on every church-owned table). The program's database login is not the owner of the tables and cannot switch the rule off. | Postgres documentation; Supabase; OWASP ASVS 8.4.1 |
| S2 | If the program forgets to say which church it is working for, the database returns nothing. It fails closed. | OWASP |
| S3 | For **every** page and address in the system, an automated test tries to reach another church's data and must fail. The list of pages is read from the program itself, so a new page cannot be forgotten. | OWASP ASVS; GiveWP's leaks |
| S4 | "Who may see individual gifts" is decided in one place in the code, not repeated in each screen. | Liberapay (which repeats it, and regrets nothing yet); GiveWP (which leaked) |

**Keys and identities**

| # | Rule | From |
|---|---|---|
| S5 | Only restricted Stripe keys are accepted: able to take a gift, unable to refund, pay out or change the bank. A full-power key is refused. The program refuses to start with a key that can do more. | `PLAN.md`; Stripe's key guidance |
| S6 | Each church's key is locked with its own lock, and those locks are held by a separate key service, not in the database. A key copied into another church's record will not open. Rotation is built in from the first day. | Bitwarden; Open Collective's regret |
| S7 | Only the worker that talks to Stripe can unlock a key. Every unlock is written to that church's log. | Stripe; Let's Encrypt |
| S8 | Giver names and emails are locked the same way, per church. Looking up a giver by email uses a scrambled form. **A stolen copy of the database shows no usable keys and no names.** | Bitwarden; Signal |
| S9 | Stripe is told to accept each key only from our servers' addresses. | Stripe access policies |
| S10 | Nothing secret or personal is written to logs. A test runs a whole gift from start to finish and searches the logs for keys, emails and names. | OWASP; Open Collective |

**Signing in**

| # | Rule | From |
|---|---|---|
| S11 | Church officers and stewards sign in with a passkey or an authenticator app. Email links alone are not enough for them. | NIST SP 800-63B: "Email SHALL NOT be used for out-of-band authentication" |
| S12 | Givers may use an emailed link: single use, short-lived, limited attempts, and the same answer whether or not the email is known. | OWASP |
| S13 | Sensitive actions (seeing an individual record, exporting, changing a key) ask the officer to confirm again. | OWASP ASVS |

**Records of who did what**

| # | Rule | From |
|---|---|---|
| S14 | Each church has its own log of who looked at what, built so that changing any past entry is detectable. The church can download it. The program cannot edit or delete it. | Let's Encrypt; Signal |
| S15 | The operator has no standing access to live data. Any emergency access is logged in the affected church's log and the church is told. | Bitwarden; GitLab |
| S16 | A public page states exactly what the operator could hand over if legally required, and what it could not. | Signal ("Big Brother" page) |

**The supply chain and the build**

| # | Rule | From |
|---|---|---|
| S17 | Few outside libraries. Each one justified, checked to be real and established, and locked to an exact version with a fingerprint. AI tools have been measured inventing library names about one time in five; attackers register those names. | OpenSSF guide for AI code assistants |
| S18 | Automated scans on every change: types, style, known-vulnerable libraries, common security mistakes, leaked secrets. A clean scan is not proof of safety; it is a floor. | Django; Zulip; SQLite's caution |
| S19 | No test-only libraries and no test back doors in what is released. No switch that turns off signature checking, ever. | GiveWP's worst flaw; WooCommerce Stripe |
| S20 | No live secrets in the build system. Build steps pinned to exact versions. Releases signed. | OpenSSF Scorecard; the 2024 xz back door |

**When something goes wrong**

| # | Rule | From |
|---|---|---|
| S21 | An off switch for all giving and one per church, tested regularly. | Let's Encrypt (stopped issuing within two minutes in 2020) |
| S22 | A security policy file: a private way to report a problem, a reply within 3 working days, a fix target of 90 days, severity levels. Revealing who gave what is rated **high**. | Django; curl |
| S23 | Every security flaw gets a public write-up after it is fixed: what it was, which change introduced it, which change fixed it. | curl |
| S24 | Churches running their own copy are warned ahead of a security release. | Django; CiviCRM |
| S25 | No bug bounty. curl ended its bounty in January 2026 because genuine reports had fallen below 5% amid AI-generated junk. Reports must come with a working demonstration. | curl |
| S26 | Backups are restored automatically every week into a scratch system and checked. Someone is named as responsible. Backups cannot be deleted from the live system. | GitLab's 2017 outage: three of four recovery methods failed |
| S27 | Losing the master key would make every church's locked data unreadable. Its protection and recovery are written down and rehearsed. | Research finding |

### 3.3 Change rules: what "done" means

No change is accepted unless every line is true. This becomes the checklist on every change.

1. It is one idea, small enough to read in one sitting (about 300 lines of program code at most). *Zulip; Linux.*
2. Tidying is separate from behaviour changes. *Zulip.*
3. It passes all tests and could go live on its own. *Zulip; Django.*
4. A bug fix comes with a test that failed before the fix. *Django; SQLite.*
5. New code has tests, including tests that the wrong thing is refused. *Zulip.*
6. Money, permission and church-separation code stays at 100% test coverage. Coverage elsewhere never drops. *Zulip.*
7. No existing test was weakened or removed without a written reason. *Python's rule for AI-assisted work.*
8. Every automated scan is clean, with no new "ignore this" marks without a stated reason. *Django; Zulip.*
9. The notes are updated in the same change. A follow-up "docs later" is not accepted. *curl.*
10. The change log has an entry in plain words. *Keep a Changelog.*
11. A database change is safe to apply while the previous version of the program is still running, can be run twice without harm, and has its own test. *Zulip.*
12. The message on the change says why, and names the AI tool that wrote it. A named human signs off. *Django; Linux kernel.*
13. **It was reviewed by a different AI model in a fresh session, told to find faults, not to approve.** Each finding is answered one by one. *Django and curl: nobody approves their own work.*
14. If it touches money, sign-in, church separation, keys, statements or permissions, it is also queued for the next outside expert review. *Zulip; PostgreSQL; Open Collective.*
15. Any new library is justified, real, and locked. *OpenSSF.*
16. Any design decision is recorded as a short numbered note that is never deleted, only marked "replaced". These notes are the memory that AI sessions do not have. *Nygard, 2011.*

### 3.4 Notes and documentation

The standard: a stranger can understand what it does, run it, and safely change it, from the notes alone.
*Zulip and SQLite.*

Present from the first day:

| Document | For whom |
|---|---|
| Read-me: what it is, who it is for, its honest status ("not yet independently reviewed") | Everyone |
| Licence, and a licence line in every file | Everyone |
| Security policy | Anyone who finds a problem |
| How to contribute, including the AI rules | Contributors |
| Who decides, and how forks may use the name | Contributors, other churches |
| Change log, and a list of things being phased out | Churches running it |
| How it is built: the parts, the path a gift takes, where churches are kept apart | Developers, reviewers |
| The threats considered and how each is answered | Reviewers |
| The security model in plain words, including what the operator can and cannot see | Churches |
| Decision notes, numbered | Future developers and AI sessions |
| Developer guide: set-up, testing, change rules, database change rules | Developers |
| Run-your-own-copy guide: install, upgrade, back up, restore, lock down | Churches |
| Treasurer and steward guides | Church volunteers |
| Runbooks (the list in `PLAN.md` part 7) | Church volunteers, the operator |
| Release checklist | The operator |
| What is supported and for how long | Churches |

Comments in the code explain why, not what. Words givers see live in one place and are approved by the church.

### 3.5 Releases and support

- A written release checklist, followed by hand every time. *SQLite keeps about 200 items; curl has a fixed procedure.*
- A steady rhythm with a quiet period before each release when only fixes go in. *curl.*
- A plain promise of what stays compatible and which versions get security fixes. *Django; PostgreSQL; Go.*
- The shared service and self-run copies get security fixes on the same day. *Zulip.*
- An upgrade from the previous release is tested on every change. *Zulip.*

---

## 4. The test standard

Everything in `PLAN.md` part 6 stands. This adds what the study showed is missing or should be stricter.

| Kind of test | What it proves | From |
|---|---|---|
| **Crash at every step** | The scheduler is stopped before recording, after recording, during the call to Stripe and after it. On restart no gift is charged twice and none is lost. | SQLite |
| **Every way Stripe can fail** | Timeout, refusal, wrong answer, slow answer, answer after we gave up. Each has a test. | SQLite; PostgreSQL's 2018 lesson about trusting another system's error reports |
| **Tests that check the tests** | A tool makes small deliberate mistakes in the money code and confirms that some test notices each one. This catches tests that run the code but check nothing, the usual weakness of machine-written tests. | Mutation testing |
| **Tests over all inputs** | For fee sums, rounding, schedule dates and deposit matching: thousands of generated cases, not a handful of examples. | Property-based testing |
| **Two workers at once** | Exactly one charge per gift per date. | Liberapay |
| **Several items in every loop** | Let's Encrypt's 2020 bug hid because tests only ever had one item. | Let's Encrypt |
| **Church separation** | The tests in rule S3, plus: the database refuses when no church is set; two churches in a row on one database connection never see each other. | OWASP; Postgres documentation |
| **Blindness** | Each role, each screen, each download: no individual amount or name unless that role is allowed. | `PLAN.md`; GiveWP |
| **Recorded Stripe conversations** | Real answers from Stripe's test mode, saved with secrets stripped, replayed in tests. A check fails the build if any live key or real email appears in them. | Liberapay |
| **Nightly against Stripe's real test mode** | The recordings have not gone stale. | Liberapay |
| **Upgrade** | The last release's data upgrades cleanly. | Zulip |
| **Restore** | Last night's backup restores and the totals match. | GitLab |

Rules for the suite: it runs fast, it never touches the internet except the nightly run, and a test that
sometimes fails is a top-priority bug, not something to rerun. *Zulip.*

---

## 5. Standing in for the missing expert

Layered so that no single check has to be trusted.

| Layer | What it catches |
|---|---|
| 1. A second AI model reviews every change, adversarially, in a fresh session | Mistakes the author cannot see in its own work |
| 2. Tests that check the tests (mutation testing) on money, permissions and separation | Tests that prove nothing |
| 3. Tests over all inputs | Edge cases nobody thought of |
| 4. Crash and failure tests | Double charges, lost gifts |
| 5. Coverage that cannot drop | Untested new code |
| 6. Automated scans | Known classes of mistake |
| 7. Stripe's own limits: a key that cannot move money | The case where every layer above failed |
| 8. Shane's checks (below) | Drift from what was asked |
| 9. Outside human experts at fixed points (section 9) | What only an experienced person sees |

**What Shane checks, without reading code:**

- The description of every change, and the names of its tests, which must be plain sentences about behaviour
  ("a schedule set for the 31st runs on the last day of February").
- That the second model's findings were each answered.
- That no test was removed or loosened. The tools flag this.
- The release checklist, by hand.
- The numbers: every payout matched, every month.

Automated review findings are never applied automatically. Each is read and answered. *Django's objection to
AI review is that it is noise; here it is a substitute for a missing person, so it must be handled with care.*

---

## 6. Licence, name and contributions

Shane: "I am not trying to have anything here. I am just trying to plumb the middleman out."

| Choice | Recommended | Why |
|---|---|---|
| Licence | **AGPL-3.0** | Anyone may use, change and run it, free. But anyone who runs a changed version as a service must publish their changes. A company cannot take it, close it and sell a fee-taking service on top. Plausible moved from MIT to AGPL in 2020 after exactly that happened to them. |
| Alternative | MIT | Simplest and most permissive, used by ChurchApps and ChurchCRM. Allows closed, fee-taking copies. |
| Contributions | Sign-off on each change (the "DCO"), not a signed contract | The Linux kernel's way. No paperwork, no one company owning everything. |
| The name | Held by the operating organization, with a short policy: a changed copy that charges fees may not use the name | Mozilla; Plausible |

Shane decides. If the goal is that nobody can put a middleman back in, AGPL does that and MIT does not.

---

## 7. Who operates the shared service

The research is firm on one point: **the operator should be an organization, not Shane personally.** Shane
would be its unpaid volunteer. Reasons:

- The federal volunteer protection law protects a volunteer **of an organization**. Operating a service in
  his own name puts him outside it.
- The organization, not Shane, signs the agreement with each church, holds any insurance, and carries the
  state registrations and the card-security and bank-network roles described in `LEGAL-RESEARCH.md`.
- Free hosting credits and nonprofit rates almost always require a registered nonprofit.
- It is the only way Shane can step back. Mastodon (2025) and others show what happens when a project and a
  person are the same thing.

| Option | Cost and effort | Shane can step back? | Notes |
|---|---|---|---|
| Shane personally | None | No | Not recommended |
| **A small new nonprofit** | Florida filing $70, yearly report $61.25, IRS short form $275 (if income stays under $50,000 a year). **Florida requires at least three directors.** | Yes, if the board is real | Two existing church-software nonprofits are the precedent. Describe its purpose as serving churches, not as writing software; the IRS has refused the latter. |
| A sponsor organization (a "fiscal sponsor") | They take 5% to 10% of money raised | Partly | Whether any accepts a project that runs a live service holding church data was not confirmed. One large sponsor dissolved in 2024 with seven months' notice to 600 projects. |
| An existing church body (the district, or Lakeland Family Church as a ministry) | Low | Yes | Depends on their willingness to carry the responsibility |
| **Join or contribute to an existing nonprofit that already does this** | Lowest | Yes | See section 8 |

Running costs, estimated from public prices: about $15 to $45 a month for one church, $65 to $90 for ten,
$200 to $350 for a hundred. Insurance for a tiny technology nonprofit is a guess of $1,000 to $3,000 a year
until a broker quotes. The research's judgement is that people, not servers, are the real cost: at least 4 to
10 volunteer hours a month for upgrades, security fixes, support and the January statement season.

What the service needs in writing with each church (for an attorney to draft): terms of use; data terms (the
church owns its data, the service only processes it); what security it promises and no more; notice of a
breach within 72 hours; export at any time; at least 12 months' notice before any shutdown; "best effort"
availability; no fee and no warranty.

---

## 8. Something Shane should know before building: this partly exists

The research found an existing project very close to the idea, and a second pass checked the main points on
its own pages. Each line is marked.

**ChurchApps (Live Church Solutions)**

| Point | What its own pages say | Status |
|---|---|---|
| What it is | "Tax-exempt 501(c)(3) organization", "501(c)(3) ministry since 2012" | Checked twice |
| Price | "100% free of charge". "Free forever — no tiers, no trials". | Checked twice |
| Open source | Yes. Most of its code is under the MIT licence. | Checked twice |
| Size | Its site shows "14,764+" churches served. Its own figure; cannot be checked. | Checked twice as displayed |
| Whose Stripe account | "Each church connects its own payment gateway. Card data never touches ChurchApps servers." | Checked twice |
| Its fee | "B1 adds zero fees on donations ... nothing goes to us." | Checked twice |
| Bank gifts | Yes, "with instant verification" | Checked twice |
| Who can reach the live system | "Production server access limited to two board members" | Checked twice |
| Breach notice | "Notify affected churches within 72 hours" | Checked twice |

Where it differs from this plan:

| | ChurchApps | This plan | Status |
|---|---|---|---|
| Stripe key | The church pastes its "Secret Key". Restricted keys are not mentioned on the setup page. | Restricted key only; cannot refund, pay out or change the bank | Checked twice |
| How keys are locked | Encrypted before storing. Its sample settings show a single encryption key for the whole system; that it is one lock for all churches is an inference, not verified. | One lock per church, held in a separate key service | Partly confirmed |
| Recurring gifts | Stripe's subscriptions (Stripe adds 0.7%) | Own scheduler, no added fee | Checked twice that it uses subscriptions |
| Cover the fee | Offered, and the church can switch on "automatically forces users to cover the transaction fees" | Always optional and unticked | Checked twice |
| Blind by default | Nothing found on who inside a church can see individual gifts | Central to the design | Not found |
| Security policy file | Not found in the main code repository | Required from day one | Not found |
| Notice before the service closes | Not found in its terms | 12 months | Not found |

**ChurchCRM**, another open source church project (MIT), is reported to have accepted design proposals in
October 2026 for self-hosted giving using "least-privilege" Stripe keys. That work is happening now.

**What this means.** It does not make the plan pointless: the differences above are exactly the things Shane
cares about (lower cost on recurring gifts, a key that cannot move money, blind giving). But it changes the
choices:

1. **Build new**, to the standard in this document. Most control; most work; a second service for churches to
   choose between.
2. **Contribute to ChurchApps**: offer the restricted-key design, the own-scheduler design and the blind
   model to a nonprofit that already has the organization, the churches and the track record. Least liability
   for Shane, easiest to step back from. Depends on their agreeing, and it is a different code base (not
   Python).
3. **Talk to them first, then decide.** Costs one conversation. They have run a free shared giving service on
   churches' own Stripe accounts for years and will know things this research does not.

Recommendation: option 3. It should come before forming any organization, and it need not delay stage one
for Lakeland Family Church.

---

## 9. Gates: what must be true before each stage

| Stage | What | Must be true first |
|---|---|---|
| **1. Lakeland only** | One church, its own copy, test money first | Everything in `PLAN.md`, built to sections 3 to 5 here. The outside review in gate A. |
| **2. Open the code** | Repository made public | Every document in 3.4 present. Security policy live. Licence chosen. No secrets anywhere in the history. A conversation with ChurchApps and ChurchCRM has happened. |
| **3. An operator exists** | Nonprofit formed, or sponsor or partner agreed | Three directors or equivalent. Attorney has reviewed. The name, web address and code repository belong to the organization, not to Shane. At least two people can reach the live system. |
| **4. Shared service, by invitation, five churches at most** | First real use by other churches | Gate B. Signed agreements. Insurance answered. A cash reserve for 12 months of running costs. Each new church approved by hand. Churches in California and Hawaii wait until the organization has registered there. |
| **5. Open to any church** | | A year of stage 4 without an unexplained cent or a privacy failure. A second maintainer. |

**Gate A: outside review before any real money (stage 1).** A person with payments or security experience,
paid or volunteer, reviews the scheduler, the deposit matching and the key handling. Their report is kept.

**Gate B: outside review before the shared service (stage 4).** An independent security review of sign-in,
church separation and key handling. The report is published, as Bitwarden has done since 2018. Also a written
answer, from Stripe or a card-security assessor, on whether the operator counts as a "service provider" under
the card-security rules, and what that requires.

---

## 10. What went wrong for others

| What happened | Lesson |
|---|---|
| Gratipay closed (2017); Liberapay's processor cut it off (2018); Open Collective Foundation dissolved (2024), freezing 600 projects | Every failure was the organization that **held the money**. We never hold it. |
| Stripe closed a creator's account in 2024 after a first payment through Liberapay, calling it prohibited crowdfunding | The software must never look like, or act as, a route for money |
| GiveWP: a flaw rated 10 out of 10 in 2024, through a test library shipped in the product; donor names and emails leaked into public pages in 2025 | No test code in releases. Privacy is decided in one place and tested everywhere. |
| WooCommerce Stripe: order and payment details readable by strangers (2023) | The serious leaks in long-running projects were access mistakes, not broken cryptography |
| WooCommerce Stripe has a setting that skips signature checks in test mode | Never ship a bypass |
| Open Collective cannot fix an early weak encryption choice without re-locking every record | Build key rotation in from the start |
| GitLab, 2017: a deleted database, and three of four recovery methods did not work | Backups are restored on a schedule or they are not backups |
| Let's Encrypt, 2020: a bug that tests missed because they only ever used one item | Test with several |
| PostgreSQL, 2018: a wrong assumption about how the operating system reports a failure could silently lose data | Be suspicious of every assumption about how Stripe reports failure |
| The xz back door, 2024: planted by a patient, helpful-seeming contributor, only in the release files | Releases are built from the public code by an automatic process. A second maintainer is chosen with care. |
| curl ended its bug bounty in 2026 | Do not pay for reports |

---

## 11. Warnings

- **The operator can never be fully blind.** The service has to unlock each church's key to run recurring
  gifts and has to fetch names to send statements. The honest target: nothing readable in a stolen database
  or in logs, no standing access, and every emergency access visible to the church. Whoever controls what
  code is running could still read. A church that cannot accept that should run its own copy. The privacy
  page must say this plainly.
- **The Stripe dashboard is a hole in "blind".** The church is the merchant, so its Stripe dashboard shows
  every giver and amount to anyone with a login there. Liberapay documents its equivalent publicly. We must
  too, and advise very few Stripe logins.
- **The card-security rules may treat the operator as a service provider** to every church, because the
  service hosts the page that sends givers to Stripe. A church's bank could ask the operator for a formal
  attestation. This needs an answer before stage 4.
- **Offering both a shared service and run-your-own doubles the work** of upgrades and security fixes.
  Liberapay chose not to support self-hosting at all. If both are offered, the run-your-own path must be a
  first-class, tested path, because it is also the exit for any church if the service ever closes.
- **A stolen restricted key can still read giver details** from Stripe, even though it cannot move money.
- **One person cannot meet the top bar.** OpenSSF's highest badge requires two unrelated significant
  contributors; a formal security certification (SOC 2) is out of reach for a volunteer project. We do not
  claim either. Finding a second maintainer is a launch goal.

---

## 12. What we will and will not say publicly

We will say: open source; what was reviewed, by whom, and when, with the reports; what the operator can and
cannot see; that it has not been formally certified.

We will not say: "bank-level security", "fully audited", "nobody can ever see your giving", or anything else
that is not literally true.

---

## 13. Decisions for Shane

1. Talk to ChurchApps and ChurchCRM before building the shared service? (Recommended: yes.)
2. Licence: AGPL (keeps every copy open) or MIT (simplest)?
3. Who operates the shared service: a new small nonprofit, a sponsor, a church body, or an existing project?
4. Offer both the shared service and run-your-own, or one?
5. Who are the outside reviewers for gates A and B, and how are they paid if not volunteers?
6. Who could be a second maintainer?

None of these blocks stage one for Lakeland Family Church.

---

## 14. Sources

Engineering

- Django: https://docs.djangoproject.com/en/dev/internals/contributing/ ,
  https://docs.djangoproject.com/en/dev/internals/security/
- Zulip: https://zulip.readthedocs.io/en/latest/contributing/code-reviewing.html ,
  https://zulip.readthedocs.io/en/latest/contributing/commit-discipline.html ,
  https://zulip.readthedocs.io/en/latest/testing/philosophy.html ,
  https://zulip.readthedocs.io/en/latest/subsystems/schema-migrations.html ,
  https://zulip.readthedocs.io/en/latest/production/security-model.html ,
  https://zulip.readthedocs.io/en/latest/overview/release-lifecycle.html
- SQLite: https://www.sqlite.org/testing.html , https://www.sqlite.org/lts.html
- curl: https://curl.se/dev/secprocess.html
- Change log format: https://keepachangelog.com/en/1.1.0/
- Mutation testing: https://github.com/boxed/mutmut ; property-based testing: https://hypothesis.readthedocs.io/
- OpenSSF guide for AI code assistants: https://best.openssf.org/Security-Focused-Guide-for-AI-Code-Assistant-Instructions

Money

- Liberapay: https://github.com/liberapay/liberapay.com , https://liberapay.com/about/legal
- Kill Bill: https://docs.killbill.io/latest/userguide_payment.html , https://github.com/killbill/killbill
- Open Collective: https://github.com/opencollective/opencollective-api ,
  https://opencollective.com/foundation/updates/announcement-we-are-dissolving-open-collective-foundation-at-the-end-of-this-year
- Stripe: https://docs.stripe.com/keys/restricted-api-keys , https://docs.stripe.com/keys-best-practices ,
  https://docs.stripe.com/disputes/prevention/card-testing

Security

- Postgres row-level security: https://www.postgresql.org/docs/current/ddl-rowsecurity.html ;
  https://supabase.com/docs/guides/database/postgres/row-level-security
- OWASP ASVS: https://asvs.owasp.org/
- NIST SP 800-63B: https://pages.nist.gov/800-63-4/sp800-63b.html
- CISA Secure by Design: https://www.cisa.gov/securebydesign/pledge
- Bitwarden audits: https://bitwarden.com/help/is-bitwarden-audited/
- Signal: https://signal.org/bigbrother/
- Let's Encrypt 2020 incident: https://community.letsencrypt.org/t/2020-02-29-caa-rechecking-bug/114591
- GitLab 2017 outage: https://about.gitlab.com/blog/2017/02/10/postmortem-of-database-outage-of-january-31/

Operating model

- ChurchApps: https://github.com/ChurchApps , https://support.churchapps.org/docs/developer/architecture/giving ,
  https://support.churchapps.org/docs/b1-admin/donations/online-giving-setup
- ChurchCRM proposal: https://github.com/ChurchCRM/CRM/pull/10034
- Plausible on licences: https://plausible.io/blog/open-source-licenses
- Ghost: https://ghost.org/about/ ; Let's Encrypt: https://letsencrypt.org/about/
- IRS short form: https://www.irs.gov/instructions/i1023ez ; Florida fees: https://dos.fl.gov/sunbiz/forms/fees/

Not confirmed in the research: how these projects' rules read in 2018 specifically; the detailed criteria of
the higher OpenSSF badges; what an outside security review costs; whether a sponsor organization would accept
a live service; the history of the Liberapay and Gratipay shutdowns beyond summaries; which ChurchApps details in section 8 are marked
partly confirmed or not found.
