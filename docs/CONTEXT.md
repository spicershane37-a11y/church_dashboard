# Lakeland Family Church: Context

The living record of what we know about the church, what we are guessing, and what we have decided. Every
session that learns something new adds it here the same day, with the date and who said it.

## The church (as of 2026-11-30, from Shane)

- About 100 people on an average week. Highly engaged.
- Median age skews older. Nearly everyone has a smartphone; not everyone uses many apps.
- Every service is videoed and posted to Facebook.
- The attendance tab assumes two Sunday services (1st Service, 2nd Service). Confirm this is still true.
- **Online giving already exists.** The church's giving page offers one-time and recurring giving (Shane,
  2026-12-01). It runs on **Breeze ChMS** (found 2026-12-01 from the website). Not yet known: the Breeze plan
  and cost, which other Breeze features the church uses, and how many people give online. Giving is not
  something to build.
- Website is on **Webflow**. Sermons stream to **YouTube** Sundays at 10 AM. Church of the Nazarene.
  Meets downtown at 101 West Main Street, Suite 150. Full survey: `docs/WEBSITE-TODAY.md`.
- **NFC tags on the back of the chairs** (Shane, 2026-12-01). He thinks they don't go to the website. Where
  they point, who set them up, and whether they can be rewritten is unknown. See `docs/PLAN.md`, "NFC chair tags".

## What the church is about

Shane, 2026-12-01: "our church is about community and connection and engagement." That is the test for every
idea: does it help people connect with each other and take part? Ideas that only push information out rank
below ideas that bring people in.

## Shane's role

Volunteer technology lead, started late 2026. First ask from the church: refresh the website.

The two-way gap, in Shane's words: the church doesn't have enough context to know how he can solve problems,
and he doesn't have enough context to know what problems they want solved. The plan is to close it from both
sides: Shane asks (discovery meetings) and shows (a clickable demo, see `docs/PLAN.md`, Phase 2).

## Guiding principle

Build only what helps build the church, and that will keep working. Not things for their own sake.
(`CLAUDE.md`, first hard rule.)

## Needs: confirmed

None yet. Nothing moves here without a name and a date from someone at the church.

| Need | Who said it | Date | Notes |
|---|---|---|---|
| Website refresh | Church leadership | 2026-11 | First ask. Scope not yet defined. |
| Integrate with Breeze; everything runs through it | Shane | 2026-12-01 | "everything runs through breeze so we need to easily integrate with that." `docs/BREEZE-INTEGRATION.md` |

## Needs: hypotheses (Shane's ideas, not yet confirmed by the church)

| Idea | Problem it would solve | How to test it |
|---|---|---|
| Announcements, updates, events in one place | People miss what's happening | Ask how people hear about events today and what gets missed |
| ~~Online and recurring giving~~ | Already exists (see above). Not a build. | Ask which vendor and what it costs |
| Event sign-ups on the events page | People say "I'll be there" but nobody knows the count; potlucks, meals, rides and volunteer slots get organized by word of mouth | Ask how sign-ups happen today (paper sheet in the lobby? Facebook?) and which events need them |
| Shareable events (Shane, 2026-12-01) | Inviting a friend means describing the event from memory. A share button lets a member send the event straight to a friend by text. | Ask whether members invite friends to events, and which events are meant for outsiders |
| Sermon archive that's easy to find | Facebook videos are hard to search and require a Facebook account | Ask who watches online and whether anyone has asked for past sermons |
| Audio podcast of sermons | People want to listen while driving, walking, running | Ask if anyone has asked. Cheap to test: publish a feed and count listens. |
| Attendance and giving trends for leadership | Leadership decisions without numbers | Ask whether leadership looks at these numbers today and how |

Research on these ideas (vendors, fees, what older congregations actually use) is in `docs/MOBILE-APP.md`.
Headline: a mobile-friendly website, a bought giving tool with recurring bank giving, YouTube plus a podcast
feed, and email/text will likely reach more people than a custom app. Church app use runs low (estimates under
5% active); only 7% of churchgoers give through an app (Lifeway 2022).

## Discovery questions for church leadership

Bring these to the first meetings. Record the answers above.

**Today's tools**
1. What church management or giving tools do we use or pay for now? (Planning Center, Tithe.ly, Pushpay,
   Subsplash, Breeze, Givelify, a spreadsheet, paper?) This is the most important question: it decides
   what we build versus switch on.
2. Who owns the website today, where is it hosted, and who can edit it?
3. Where do attendance counts and offering totals get written down each week? Who does it?
4. How do announcements reach people now (bulletin, slides, Facebook, email, text, word of mouth)?

**Pain**
5. What takes volunteer or staff time every week that feels like it shouldn't?
6. What do people miss or complain they didn't hear about?
7. Who isn't here on Sunday that we wish we could reach (shut-ins, travelers, newcomers, young families)?
8. What happens when a first-time visitor walks in? How do we follow up?

**Direction**
9. What is the church trying to grow or change in the next year?
10. What has been tried before and didn't stick?
11. Who decides on spending, and is there a budget for software (even $20 to $100 a month)?
12. Who else would help: a staff member or volunteer who could own day-to-day updates?

## Decisions

| Date | Decision | Who | Record |
|---|---|---|---|
| 2026-11-30 | Do not rebuild the dashboard yet. Plan, discover, add basic hygiene. | Shane | `docs/adr/0001-plan-before-rebuild.md` |
| 2026-12-01 | Breeze is the system of record. We read and write Breeze; no second copy of church data. | Shane | `docs/adr/0002-breeze-is-the-system-of-record.md` |

## Meeting log

Add one entry per meeting: date, who was there, what was learned, what was decided, what's next.

_No meetings yet._
