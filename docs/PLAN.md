# Plan: Church Dashboard and Lakeland Family Church Technology

Last updated: 2026-11-30.

## The short version

1. **Don't rebuild the dashboard yet.** It's 10 months old, works, and is reasonably well built. Nobody at the
   church has asked for it yet. Rebuilding before we know who uses it would be building for its own sake.
2. **Listen first (Phase 0).** Discovery meetings with leadership. The most important question is what tools
   the church already uses for giving and people, because that decides what gets built versus switched on.
3. **Bring the repo up to the WHM standard in small, cheap steps (Phase 1).** Docs, tests around the money
   math, CI, cleanup. No rewrite.
4. **Show, don't describe (Phase 2).** Do the website refresh they asked for, and alongside it build a
   clickable demo of a church app in a phone frame on a web page. That's how the church learns what's possible.
5. **Decide the platform only when there's a real reason (Phase 3).** If the church wants an app or a shared
   dashboard, follow the path the WHM CRM already took: CSV to Postgres, FastAPI, React, Expo. One backend serves
   the website, the app, and the dashboard.

The mobile app thinking (features, vendors, build vs buy) is in `docs/MOBILE-APP.md`.

## Standards: what we take from the WHM CRM

The CRM (`whmclaw/whm`) started in the same place this repo is now: a PySimpleGUI desktop app over CSV files
(its root `gf_*.py` modules and `backend/app/legacy_runtime/` are what's left of that). In 2026 it moved to
FastAPI + Postgres + React, with `backend/docs/postgres_migration_plan.md` and `react_frontend_plan.md` as the
road maps. That move is the template for this repo, if and when it moves.

The CRM has a full-time business behind it. The church has a volunteer. So we take the practices that protect
the work and make it hand-off-able, and leave the ones that exist for scale.

| WHM practice | Church version | When |
|---|---|---|
| `CLAUDE.md` with dated hard rules, each with Shane's words and the reason | Same. Three rules to start: build only what helps, nothing public without a yes, congregation data stays private. | Done |
| Planning docs in the repo, updated as context arrives | `docs/CONTEXT.md` (church facts, needs, decisions, meetings), `docs/PLAN.md`, `docs/CURRENT-STATE.md` | Done |
| ADRs in `docs/adr/`, numbered, about 15 lines: Context, Decision, Consequences | Same, same template | Done |
| Definition of Done: Conventional Commit titles, `Closes #N`, CI green, ledgers updated | Conventional Commit titles and CI green. Issues on GitHub for each piece of work once there's more than one person or more than a few open threads. | Phase 1 |
| `verify.yml` on every PR and push to main; pinned action SHAs; only run jobs the change touches | One small workflow: install, `python -m compileall`, `pytest`. Pin action SHAs. | Phase 1 |
| `.python-version`, pinned dependencies | Same | Phase 1 |
| Tests for anything that touches money or rules (`backend/tests/`, 950 files there) | Start with the pure functions: money parsing, YTD difference, Sunday auto-fill, legacy header migration. Maybe 20 tests. | Phase 1 |
| Runbooks per feature (`docs/*_RUNBOOK.md`) | One per feature, written for a church volunteer, not a developer. This is how the work survives Shane being busy. | Every feature |
| Copywriting rules (plain nouns, Title Case labels, no em dashes, no hype words) | Same, plus: large type, plain words, written for an older congregation | Every screen |
| Refusals say how to fix it ("Clover Pounds: Type a number.") | Same. Matters even more for older users. | Every screen |
| Numbered SQL migrations, never edit a merged one | Same, once a database exists | Phase 3 |
| `render.yaml`, migrations in `preDeployCommand`, `/health` check | Same, once a backend exists | Phase 3 |
| Pre-commit hook that runs the checks | Skip until there's a second contributor | Later |
| Auth-exempt route manifest, multi-job CI, Postgres CI job, i18n | Skip. Not needed at this size. | Not planned |

## Phase 0: Listen (now, December 2026)

Goal: know what problems the church actually has, in their words.

- [ ] Meet with leadership. Questions are in `docs/CONTEXT.md`. Record answers there the same day.
- [ ] Find out the current giving and church management tools, and what they cost.
- [ ] Find out whether the dashboard was ever used, and where attendance and offering numbers live today.
- [ ] Get the current website's owner, host, domain registrar, and logins written down (in a password manager,
      not in this repo).
- [ ] Get access, or find out who has it: the Webflow site, the Breeze account (which features and plan), the
      YouTube channel, the domain. (`docs/WEBSITE-TODAY.md`)
- [ ] Ask whether attendance and offerings are already recorded in Breeze. If so, the desktop dashboard is a
      duplicate, and any future dashboard reads from Breeze.
- [ ] Read the NFC chair tags (see "NFC chair tags" below).
- [x] ~~Facebook archive risk~~: sermons already stream to YouTube, so the 30-day Facebook Live deletion doesn't
      threaten the archive (found 2026-12-01).
- [ ] Pick one or two volunteers who'd own day-to-day updates (announcements, events). Any app or site is only
      as good as whoever keeps it current.

Exit: `docs/CONTEXT.md` has confirmed needs with names and dates, and the hypotheses list has been sorted into
confirmed, rejected, and "not now".

## Phase 1: Repo hygiene (small, any time, no rewrite)

Goal: the repo meets the WHM standard for docs, tests, and CI without changing what the app does. Each item is
one small PR with a Conventional Commit title.

1. `chore(repo)`: make the GitHub repo private (a settings change Shane makes), since church context now lives here.
2. `chore(repo)`: delete `New Text Document.txt`; keep one `church.iss` (the `installer/` one, which the
   relative paths expect); untrack `Church Dashboard.spec` or stop ignoring `*.spec`, pick one.
3. `chore(deps)`: add `.python-version`; pin `tksheet` and `matplotlib`; drop `PySimpleGUI` from
   `requirements.txt` since it's vendored; add `requirements-dev.txt` with `pytest`.
4. `docs(readme)`: README with what it is, how to install, where the data lives, how to back it up.
5. `chore(tests)`: pytest for `ch_store.py` and `ch_analytics.py` pure functions, especially money and dates.
6. `chore(ci)`: `.github/workflows/verify.yml` running compile and pytest on PR and push to main, pinned SHAs.
7. `fix(store)`: make save failures visible. Of the 407 `except Exception` blocks, the ones around CSV writes
   are the ones that can lose data silently. Fix those, leave the UI-cosmetic ones.

Not in Phase 1: new features, a new UI, a database.

## Phase 2: Show (with the website refresh, early 2027)

Goal: the church sees what's possible, using their own content, without anyone committing to anything.

- **The website refresh they asked for.** Do it well. It's the trust builder. Mobile-friendly first: for this
  congregation the website on a phone may beat an app (see `docs/MOBILE-APP.md`). Every word is approved by
  Shane and leadership before it goes live.
- **Events built for connection (Shane, 2026-12-01).** The church is about community, connection and engagement,
  so the events page is where the new site does more than the old one. Each event gets its own page with:
  - **Sign Up**: a short form (name, how many coming, optional "what I'm bringing" or a volunteer slot). The
    organizer sees the list. Covers potlucks, meal trains, rides, workdays, serve teams.
  - **Share**: the phone's own share button (the square with the up arrow on iPhone), so a member can text the
    event to a friend in two taps. On a computer it falls back to Copy Link.
  - **A link that previews well**: when the link lands in a text or on Facebook it shows the event flyer image,
    title and date, not a bare URL.
  - **Add To Calendar**: one tap puts it on the person's phone calendar with the time and address.

  All four work on the mobile website. None needs an app. The phone's share sheet is available to a web page
  through the browser's share feature, so "mobile" here means the website on a phone. The church already uses
  Breeze, which has event registration: use it, linked or embedded on the Webflow event page, before building
  any form of our own. Needs before building: which events need sign-ups, and who reads the list.
- **A clickable app demo.** Reuse the CRM's Dillman demo pattern (`whmclaw/whm`:
  `docs/DILLMAN_BUYER_DEMO_PATTERN_REFERENCE.md`, `frontend/src/features/marketing/DillmanAppPage.tsx`): a real
  interactive app inside a phone frame on a web page, with a guided step rail beside it (machine key, headline,
  caption). Steps for the church version, roughly: See This Week, Find An Event, Watch Sunday, Listen On The Go,
  Give. Built with real church content (this week's announcements, last Sunday's sermon) and invented data
  everywhere else. No app store, no backend, a link leadership can open on their own phones.
- **One cheap real test, if leadership is open to it:** the sermon audio podcast. It costs little, needs no app,
  and listen counts tell us whether people want on-demand content before anything bigger is built.

Exit: leadership has reacted to something concrete, and we know which of the ideas they want.

### NFC chair tags (Shane, 2026-12-01)

The chairs have NFC tags on the back. Shane thinks they don't point to the website. This could be the best
"in the room" link the church has: someone sits down, taps their phone on the chair, and something opens.

**Step 1: find out what they do (no changes).** Read one tag with a free NFC reader app (for example NFC Tools on
iPhone or Android). It shows the stored link and whether the tag is locked, without opening the link. Then ask who
set them up and why.

- If the link goes to a vendor's redirect (a short link from a tap or giving company), the vendor's dashboard
  can usually change where it points. Find who holds that login.
- If the tag is unlocked, it can be rewritten in a few seconds with the same app.
- If it's locked and points somewhere dead, the tags get replaced. They cost under a dollar each.

**Step 2: point every tag at a link the church owns.** Something like `lakelandfamilychurch.com/tap`, set up as
a page or redirect in Webflow. After that, nobody touches a chair again: changing the destination is a website
edit. Add `?from=chair` to the link so the site's analytics count taps. That tells us whether people use them,
which answers the "will they use it" question with numbers.

**Step 3: make the tap page the Sunday page.** One screen, large type, built for the person in the seat:
This Week (announcements), Sign Up (this week's events), Give (Breeze), Prayer Request, I'm New (connect card),
Notes (sermon outline or scripture). It's what a church app's home screen would be, with no download.

Notes:
- iPhones from about 2018 on read NFC tags without opening an app. Android needs NFC switched on. Put a small
  QR code next to each tag for phones that don't tap, and a line in the bulletin or on the screen: "Tap your
  phone on the back of the chair."
- Never put anything personal on a tag. A tag only holds a link.

## Phase 3: Decide the platform (only when Phase 0 and 2 give a reason)

The decision is per feature, not "app yes or no". `docs/MOBILE-APP.md` has the analysis. Rules of thumb:

- **Giving: buy.** Card processing, PCI compliance, year-end giving statements, and Apple's rules on donations
  inside apps are a vendor's job, not a volunteer's. If the church already has a giving tool, use it and link to
  it. Build only the pieces around it.
- **Content (announcements, events, sermons): reuse first.** A vendor app, the website, YouTube, and a podcast
  host may cover it. Build only if the church wants something the vendors don't do, or the vendor cost is a
  real burden.
- **The dashboard:** rebuild only on one of these triggers:
  - more than one person needs to enter or see the numbers, or someone needs them on a phone;
  - a new app or site needs the same data (events, attendance, giving totals);
  - the church relies on it and its history lives on one PC.

If a trigger fires, follow the CRM's path in this order, each step proven before the next:

1. Mirror today's CSV shapes into Postgres exactly (`attendance`, `offering`, `offering_budgets`, `baptisms`).
   Numbered migrations from the first table.
2. FastAPI backend, lifting `ch_analytics.py` and the tolerant parsing in `ch_store.py` across mostly as-is.
   Login for the few people who need it.
3. React (Vite, TypeScript) web screens that look familiar to the desktop tabs.
4. If an app is still wanted, Expo (React Native) like the WHM Field and Driver apps, talking to the same backend.
5. Render for hosting, as WHM does.

One backend then feeds the website (events), the app (announcements, sermons), and the leadership dashboard
(attendance, giving totals). Built once.

## What we will not do

- Rebuild the dashboard before someone at the church needs it.
- Build our own payment processing.
- Ship an app that nobody is assigned to keep current.
- Put congregation data in git, demos, screenshots, or outside AI tools.
- Publish anything that speaks for the church without leadership's yes on the exact words.
