# Breeze Integration

Written 2026-12-01. Shane, the same day: "everything runs through breeze so we need to easily integrate with
that."

Breeze ChMS (now being rebranded "Tithely Church Management") is the church's system of record: people,
giving, events, and probably attendance and forms. Anything we build reads from Breeze or writes to Breeze. It
never keeps a second copy of church data. (`docs/adr/0002-breeze-is-the-system-of-record.md`)

Source: the official API reference, https://app.breezechms.com/api, read in full on 2026-12-01. The support
site (support.breezechms.com) refused automated reads, so embed and member-portal details are still unconfirmed.

## What the Breeze API can do

Base URL: `https://lakelandfamilychurch.breezechms.com/api/...` (the subdomain is from the church's giving link).

| Area | Read | Write | Useful for |
|---|---|---|---|
| Events and calendars | `/api/events` (date range, category), `/api/events/list_event`, `/api/events/calendars/list` (includes an iCal feed per calendar) | `/api/events/add`, `/api/events/delete` | Events entered once in Breeze, shown on the website and the tap page |
| Attendance | `/api/events/attendance/list` (people or anonymous counts) | `/api/events/attendance/add`, `/delete` | Attendance trends for leadership; recording a sign-up as attendance |
| Volunteers | `/api/volunteers/list`, `/list_roles` | `/add`, `/remove`, `/update`, `/add_role` | Serve sign-ups with role slots (greeters, nursery, setup) |
| Forms | `/api/forms/list_forms`, `/list_form_fields`, `/list_form_entries` | Remove an entry only. **Forms can't be submitted or created through the API.** | Finding form links; reading sign-up lists |
| People | `/api/people` (filters, limit/offset), `/api/people/[id]`, `/api/profile` | `/add`, `/update`, `/delete` | Visitor connect card creating a person |
| Tags | `/api/tags/list_tags`, `/list_folders` | `/assign`, `/unassign`, `/add_tag` | Tagging "First Time Guest" for follow-up |
| Families | | `/create`, `/add`, `/remove` | Not needed |
| Giving | **No documented read endpoint.** A write example (`/api/giving/add`) exists for payment processors. | | Giving totals can't be pulled by API. See "Leadership numbers" below. |
| Account | `/api/account/summary`, `/api/account/list_log` (changes by action and date) | | Spotting new contributions or form entries by polling |

Limits to plan around:

- **No webhooks.** To notice changes, poll `/api/account/list_log` or re-read on a schedule.
- **Events and calendars are cached up to 15 minutes.** A new event shows on the website within 15 minutes, not
  at once.
- **The key's power isn't documented.** The API can delete people and write giving records, so treat the key as
  admin-level. **It never goes in a browser, a Webflow embed, git, or a chat.** It lives only on our server, as
  a secret.
- No recurrence rule when creating events. Paging is limit/offset only. Date formats are mixed (YYYY-MM-DD for
  reading, Unix timestamps for adding events).
- How the key is sent (header or parameter) isn't in the reference. The PHP wrapper linked from the docs
  (github.com/BreezeChMS/breeze-api-wrapper-php) shows it. Check before writing code.

## The plan, in layers

Each layer stands on its own. Stop at whichever one covers what the church needs.

### Layer 0: no code (do first)

- **Giving:** the Give button on the website and the tap page links to the Breeze giving page. Done already.
- **Sign-ups:** for each event that needs one, build the sign-up form inside Breeze and link to it from the
  Webflow event page. The entries land in Breeze, tied to people's records, where the church already works.
- **Calendar:** Breeze gives each calendar an iCal feed. People can subscribe on their phones, and it can feed
  an "Add To Calendar" link.
- **Ask Breeze support** (Shane or the Breeze admin, since it's tied to the account): embed codes for forms and
  calendar, what members can do in the member portal, and whether event registration supports capacity limits.

### Layer 1: a small read-only bridge (when the website or tap page needs live Breeze data)

A small server in the WHM style (Python FastAPI on Render, `.python-version`, tests, the Verify workflow) that
holds the Breeze key and answers a few public, non-personal questions:

- `GET /events/upcoming`: next 60 days of public events (name, date, time, place, description, sign-up link).
  Never people.
- The **tap page** (`/tap`, from the chair tags) reads this for its This Week and Sign Up sections.
- **Events entered once:** the bridge copies Breeze events into the Webflow CMS (through Webflow's own API) on a
  schedule. Staff enter an event in Breeze, and the website's events page, share preview, and calendar link follow
  on their own. This removes the double entry the church likely does today (Webflow by hand and Breeze).
  Confirm that before building.

Read-only means a mistake can't change church data. The bridge stores no personal data; it caches public event
details only.

### Layer 2: careful writes (only for a confirmed need)

- **I'm New card:** a short form on the tap page or website. The bridge creates the person in Breeze
  (`/api/people/add`) and tags them First Time Guest (`/api/tags/assign`), so the follow-up happens in Breeze
  where staff already look. Fits "community and connection" directly.
- **Serve sign-ups:** volunteer slots from Breeze's volunteer roles, written back with `/api/volunteers/add`.

Every write gets tests against a fake Breeze, never the live account (the WHM rule: no session presses a real
button on a live system to test). First live write is done with the Breeze admin watching.

### Layer 3: leadership numbers (replaces this repo's desktop dashboard)

- **Attendance:** read from Breeze attendance per Sunday event, if the church records it there (headcount or
  check-in). Ask.
- **Giving totals:** no API read. Two honest options: use Breeze's own reports (likely enough), or a monthly
  export from Breeze that the dashboard imports. Don't scrape.
- `ch_analytics.py` (year-over-year, budget against actual, YTD difference) can be reused as the math. The
  data source changes from CSV to Breeze.

## What we need from the church

1. Who is the Breeze admin, and can we get an API key for a dedicated user (not someone's personal login)?
2. Which Breeze features are in use: events, forms, check-in or attendance, volunteers, tags, the member portal?
3. Are events entered in both Breeze and Webflow today?
4. Is Sunday attendance recorded in Breeze?
5. Who manages the Webflow site, and is the plan one that allows the CMS API (needed for Layer 1 events sync)?
