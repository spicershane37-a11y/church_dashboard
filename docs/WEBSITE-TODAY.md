# The Church's Website Today

Surveyed 2026-12-01 from the public site, https://www.lakelandfamilychurch.com (read only; no forms submitted,
no giving flow started). Pages read: Home, Visit, Give, Events, Messages (/sermons), About, Ministries.
Not yet read: /live, /breakthrough, event detail pages, ministry subpages.

## What it runs on

| Piece | What | How sure |
|---|---|---|
| Website | **Webflow** (assets on Webflow's CDN, Webflow's default form messages, CMS-style event pages) | High, inferred |
| Giving | **Breeze ChMS**: https://lakelandfamilychurch.breezechms.com/give/online | Certain (the link) |
| Text to give | (863) 204-2123. The vendor behind it is not named. | Number certain |
| Video | **YouTube** channel, streamed Sundays at 10 AM Eastern. The Messages page links to the channel. | Certain |
| Social | Facebook, Instagram, YouTube | Certain |
| Forms | "Tell us you're coming" on Visit, prayer request on Ministries. They look like Webflow forms. | Medium |

An older address, `lakelandfamilychurch.flywheelsites.com`, shows up in search results. It didn't resolve from
here. It's probably an earlier WordPress site. Ask if it can be shut down.

## Navigation

Home, About, Ministries, Events, Messages, Give, Plan A Visit. A banner links to "Join us live online" (/live).
Footer: About (Staff, Values, Beliefs), Ministries (Volunteer Groups, Worship Arts, Youth, Mission & Outreach,
Kid's Ministry), Get Involved (Breakthrough, Prayer, Events, Sermons, Give, Visit).

## Events

A static list in the Webflow CMS, with no calendar feed. On 2026-12-01 it listed Baptism (the only one marked
"Register Now"), FORGE Faith Check-In, LFC Youth Mid-Week (Wednesdays), Prayer Nights (first Monday, 6 PM),
Membership, Prayer Walk (third Saturday), Silent Night Restorative Yoga (Dec 4), LFC YTH Late Night Game Night
(Dec 11), and Christmas Eve at LFC (Dec 24, 6 PM). No sign-up tool shows on the list page. It wasn't checked
where Baptism's Register Now leads.

## What this changes in the plan

- **The site isn't old.** It's on Webflow, which is a modern platform the church can edit without code. The
  "refresh" may be content, structure and a few features rather than a rebuild. Ask what they don't like
  about it before deciding.
- **Breeze is the church management system, not only a giving page.** Breeze also holds people records,
  attendance, contributions, events with registration, kids' check-in, forms, and has an API. If the church
  uses those parts:
  - Event sign-ups should come from Breeze's event registration, linked or embedded on the Webflow event page.
    This follows the buy-or-reuse-first rule.
  - Attendance and offering numbers may already be in Breeze, which would make this repo's desktop dashboard a
    duplicate. A future leadership dashboard would read from Breeze's API instead of asking anyone to retype
    numbers into a CSV.
  - Confirm which Breeze features they use and their plan cost. (Breeze is owned by Tithely. Its fees and
    features should be checked on Breeze's own pages, not taken from memory.)
- **Sermons are already on YouTube**, so Facebook deleting live videos after 30 days isn't a risk to the
  archive. The gaps are a Messages page that only links out, and no audio podcast.

## Small things to raise (good first wins)

- Youth night time conflicts: Visit says 7 PM, the Youth Mid-Week event says 6:30 to 8 PM.
- The worship leader's photo file is named after a different person ("caitlin-miller-worship-arts-pastor").
- Ohana Groups are mentioned on the home page with no page or link.
- Youth Ministry says "currently developing".
- Both forms carry Webflow's default "Oops! Something went wrong" text in the page. That's probably normal
  hidden text, but test each form once with leadership's okay.
- Check that shared links show a preview image and title (Open Graph tags). Couldn't be read here.

## Public staff (from /about)

Rick Beavers, Lead Pastor. Michael Pozar, Worship Leader. Taino Santana, Youth Pastor. Tiffany and Jason Sage,
Children's Leaders. Church of the Nazarene affiliation. Meets at 101 West Main Street, Suite 150, Lakeland.
