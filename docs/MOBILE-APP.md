# Mobile App: Should Lakeland Family Church Have One?

Research date: 2026-11-30. Prices are approximate and change often; several are third-party estimates. Confirm
before budgeting. Sources are linked inline.

## Update 2026-12-01

The church already runs on **Breeze ChMS** (giving, and possibly people, attendance and events) and streams
sermons to **YouTube**. So: no new giving or management vendor is needed, the vendor comparison below is
background only, and Breeze's own features (event registration, member access) are the first place to look
before building anything. See `docs/WEBSITE-TODAY.md`.

## The short answer

Probably not a custom native app, at least not first. For about 100 people with an older-skewing congregation,
these reach more people for less work:

1. A mobile-friendly website as the home base (the refresh they already asked for).
2. A vendor's giving tool with easy recurring bank (ACH) giving, and a person helping families set it up.
3. YouTube as the permanent sermon archive, plus a free audio podcast feed.
4. A weekly email, and texts kept for urgent news.

If the church still wants an app after that, a vendor's app (Planning Center's Church Center, Tithely,
Subsplash) beats a custom build. A custom build earns its place only for things vendors don't do well; see
"Where Shane's skills add the most" below.

This is a recommendation to bring to leadership, not a decision. It changes if discovery turns up something
different (for example, the church already pays for a vendor app nobody has set up).

## Why: what the numbers say

- 79% of US adults 65+ own a smartphone, against 91% of all adults
  ([Pew, 2026](https://www.pewresearch.org/internet/fact-sheet/mobile/)). Owning one is not the same as
  installing a church app.
- Church app use is low. Flocknote, which sells email and text tools, estimates under 5% of a congregation
  actively use a church app ([source](https://flocknote.com/?p=20968)). There is no independent study.
- How churchgoers give (Lifeway, 2022, 1,002 Protestant churchgoers,
  [source](https://news.lifeway.com/2023/04/25/churchgoers-are-still-tithing-more-comfortable-doing-so-outside-of-church/)):
  cash at church 53%, check 30%, church website 23%, through their bank 14%, automated 8%, **church app 7%**,
  **text 2%**. Givers 65+ were the most likely to give by check (47%). Keep the plate.
- Push notifications only reach people who installed the app and allowed notifications, which skews toward the
  members who are already the most connected
  ([ChurchTrac](https://www.churchtrac.com/support/people/push-notifications)).
- Recurring givers give roughly twice as much per year (vendor data, a correlation, not proof:
  [Vanco](https://www.vancopayments.com/egiving/blog/recurring-church-giving),
  [Nucleus](https://www.nucleus.church/blog/church-giving-statistics)).

## Shane's ideas, one at a time

| Idea | Best fit for Lakeland | Build or buy | Cost |
|---|---|---|---|
| **Updates, announcements, events** | Website events page, weekly email, texts for urgent items (snow, cancellations). An app push only reaches app users. | Website: build. Email: free tier. Text: buy (Clearstream about $29/mo, Text In Church about $31 to $37/mo). | $0 to $40/mo |
| **Giving, and automating it** (update 2026-12-01: the church's giving page already has one-time and recurring giving, so this is done; only the vendor and cost are unknown) | A vendor's giving page linked from the website, with recurring ACH turned on and "cover the fee" offered. "Automation" means a monthly ACH gift the family sets once. The real lever is a person at a table after service helping 10 to 15 core families set it up. | **Buy.** Never build. | $0/mo plus fees (below) |
| **Past messages, easier to find** | YouTube channel with playlists, embedded on the website. **Facebook deletes live videos after 30 days** (since Feb 2025, [Meta](https://about.fb.com/news/2025/02/updating-our-facebook-live-video-storage-policy/)). If services go up as Facebook Live, Facebook is not an archive and old sermons may already be gone. | Free | $0 |
| **Audio podcast for running and biking** | Pull the audio from the service video, trim to the sermon, upload to a podcast host, submit the feed once to Apple Podcasts and Spotify. Spotify for Creators hosts free. | Free host; the pipeline can be automated (a good small project) | $0 to $18/mo |

### Giving fees for a $100 gift

| Vendor | Card | ACH (bank) | Monthly |
|---|---|---|---|
| Planning Center Giving ([pricing](https://www.planningcenter.com/pricing)) | 2.15% + $0.30 = **$2.45** | $0.30 flat = **$0.30** | Free to 10 donations a month, then tiers by count (about $14 to $29/mo reported) |
| Tithely ([pricing](https://get.tithe.ly/pricing)) | 2.9% + $0.30 = $3.20 | 1% + $0.30 = $1.30 | $0 for giving |
| Givelify ([cost](https://support.givelify.com/hc/en-us/articles/360061642154-The-cost-for-your-organization-to-use-Givelify)) | 2.9% + $0.30 = $3.20 | | $0 |
| Breeze | about 2.9% + $0.30 | | About $72/mo with church management; free giving-only tier |
| Zeffy ([recurring](https://www.zeffy.com/feature/recurring-donations)) | 0% to the church (donors are asked for an optional tip) | 0% | $0; no church features |

Why giving is always bought: a vendor handles recurring schedules, failed and expired cards, refunds and
disputed charges, merging cash and check gifts into the same donor record, year-end statements, and the IRS rule
that a donor needs a written acknowledgment for any single gift of $250 or more
([IRS Pub. 1771](https://www.irs.gov/pub/irs-pdf/p1771.pdf)). Card-security (PCI) duties also shift to us if we
host our own payment page. None of that is a volunteer's job.

## The vendors

| Vendor | What it covers | Rough cost at our size | Notes |
|---|---|---|---|
| **Planning Center** | Free People database and Calendar; free Church Center app (giving, events, groups, directory); sermons need Publishing (about $29/mo) | $0 to about $60/mo | Lowest published giving fees found. Modular: pay only for what you use. The likely first choice if the church has nothing today. |
| **Tithely** | Free giving; app (about $89/mo), church management (about $72/mo), bundle about $119/mo | $0 to $119/mo | Simple. Owns the former "Church Apps". |
| **Subsplash** | Branded app, media, podcast, website, giving | Quote only; estimates $149 to $300+/mo | Strong on sermon media; expensive for 100 people |
| **Pushpay / CCB** | Giving, app, church management | Median about $3,000/yr reported | Built for large churches. Not a fit. |
| **Givelify** | Giving only, one shared app | $0/mo | Familiar to many donors |
| **Faithlife** | | | Shut parts of its church products in 2023. Skip. |

A vendor's "branded" app (under the church's own name) still needs the church's own Apple and Google developer
accounts, because Apple rejects template apps not submitted by the content owner (guideline 4.2.6).

## If we did build an app

What it would take:

- Apple Developer Program, $99/yr; nonprofits can apply for a fee waiver, which needs an EIN and a free D-U-N-S
  number (up to about 30 business days) ([Apple](https://developer.apple.com/support/fee-waiver)). Confirm a
  church qualifies.
- Google Play, $25 once. New personal accounts must run a 12-tester, 14-day closed test first
  ([Google](https://support.google.com/googleplay/android-developer/answer/14151465)).
- Apple's donation rules ([App Review Guidelines](https://developer.apple.com/app-store/review/guidelines/)):
  in-app giving is allowed only for approved nonprofits offering Apple Pay (3.2.1(vi)); otherwise the app must
  send people out to Safari to give (3.2.2(iv)). A Give button that opens the vendor's page is the safe route.
- Apple can reject an app that is just a website in a wrapper (4.2). A simple announcements-and-links app is at
  real risk.
- Ongoing: yearly OS updates, required SDK bumps, push certificates, privacy forms, re-review, and support for
  "the app won't open on my phone". **The biggest risk is that the app depends on one volunteer.**

Stack, if built: Expo (React Native), the same as the WHM Field and Driver apps, talking to the shared backend
described in `docs/PLAN.md`, Phase 3.

A progressive web app (the website saved to the home screen) avoids the app stores. Caution for this
congregation: on iPhone, web push only works after the person adds the site to the home screen from the Share
menu, which many won't do ([guide](https://pushpad.xyz/blog/ios-special-requirements-for-web-push-notifications)).

## Where Shane's skills add the most

These are things vendors do poorly or charge for, are low-risk, and show what a builder can do:

1. **The website itself**, designed for older eyes: large text that follows the phone's own text size, high
   contrast, few levels, nothing hidden behind a login, a phone number to call.
2. **A sermon pipeline.** Each Sunday's video is pulled automatically, the audio is extracted and trimmed,
   published to the podcast feed, added to the YouTube playlist and posted to the website's sermon page. Saves a
   volunteer time every week and works whether or not there's ever an app.
3. **One events source.** Events entered once show up on the website, in the email, and (later) in an app.
4. **The clickable demo** (`docs/PLAN.md`, Phase 2): an app-shaped picture of all of the above, so leadership
   can react to something real before anyone pays for anything.
5. **Leadership numbers.** If the church uses Planning Center, attendance and giving totals can be read from its
   API into a simple dashboard, which is where this repo could end up.

## Connection features (added 2026-12-01)

The church is about community, connection and engagement (Shane). Ideas ranked by that test:

| Feature | Why it connects people | Where it lives |
|---|---|---|
| Event sign-ups | Turns "maybe" into "I'm coming" and lets organizers plan | Event page on the website |
| Share an event | Members invite friends with the phone's own share button | Event page on the website |
| Add to calendar | People who sign up actually show up | Event page on the website |
| Meal train | Members bring meals after a birth, surgery or loss | A sign-up with date slots |
| Serve sign-ups | Greeters, nursery, setup; spreads the load past the same few people | A sign-up with role slots |
| Visitor connect card | A first-time guest gets a follow-up from a real person | A short form on the website |

Every row works on the mobile website. Details in `docs/PLAN.md`, Phase 2.

## Features vendors offer that we haven't discussed

Worth asking leadership about, since some may matter more than the ideas above:

- First-time visitor card and follow-up
- Prayer requests
- Small groups sign-up and messaging
- Member directory (with privacy controls)
- Kids' check-in with name labels (security for children's ministry)
- Volunteer scheduling (greeters, nursery, sound booth)

## Open questions to confirm

- Does the church have a 501(c)(3) letter, or an EIN only? (Apple fee waiver, Stripe nonprofit pricing.)
- How are services posted to Facebook today: Live, or uploaded video? How far back do the videos go?
- What giving tool, if any, is in place, and what share of giving is online already?
