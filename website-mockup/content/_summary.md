# Lakeland Family Church website — content capture summary

Source site: https://www.lakelandfamilychurch.com (captured 2026-12-02 with Playwright/Chromium at 1440px wide; every page loaded to network-idle and scrolled to the bottom; text extracted in DOM order, cross-checked against the raw HTML)

## Files in this folder

| File | Page |
|---|---|
| _global.md | Header/nav, home-only Sunday banner, footer, shared "Ways We Connect" + "Ready to get involved?" blocks, contact info, global assets |
| home.md | / |
| about.md | /about |
| visit.md | /visit ("Plan A Visit") |
| sermons.md | /sermons ("Messages") |
| live.md | /live |
| give.md | /give |
| events.md | /events |
| events-baptism.md | /events/baptism |
| events-forge-faith-check-in.md | /events/forge-faith-check-in |
| events-lfc-youth-mid-week.md | /events/lfc-youth-mid-week |
| events-prayer-nights---monthly.md | /events/prayer-nights---monthly |
| events-membership.md | /events/membership |
| events-prayer-walk---monthly.md | /events/prayer-walk---monthly |
| events-silent-night---restorative-yoga.md | /events/silent-night---restorative-yoga |
| events-lfc-yth---late-night-game-night.md | /events/lfc-yth---late-night-game-night |
| events-christmas-eve-at-lakeland-family-church-2.md | /events/christmas-eve-at-lakeland-family-church-2 |
| ministries.md | /ministries |
| ministries-kids-ministry.md | /ministries/kids-ministry |
| ministries-mission-outreach.md | /ministries/mission-outreach |
| ministries-volunteer-groups.md | /ministries/volunteer-groups |
| ministries-worship-arts.md | /ministries/worship-arts |
| ministries-youth-ministry.md | /ministries/youth-ministry |
| breakthrough.md | /breakthrough (incl. all 21 hidden daily devotionals) |
| youth.md | /youth (hidden page, youth-filtered events list) |
| privacy-policy.md | /privacy-policy (unlinked; in sitemap only) |
| events-archive.md | 45 orphaned past-event pages from sitemap.xml (not linked anywhere) |

## Sitemap (as linked on the live site)

```
/                         Home
├── /about                About (anchors: #section-core-values, #section-team, #section-beliefs)
├── /ministries           Ministries (anchor: #section-prayer-form)
│   ├── /ministries/kids-ministry
│   ├── /ministries/mission-outreach
│   ├── /ministries/youth-ministry
│   ├── /ministries/worship-arts
│   └── /ministries/volunteer-groups
├── /events               Events (9 current cards)
│   ├── /events/baptism
│   ├── /events/forge-faith-check-in
│   ├── /events/lfc-youth-mid-week  ──> links to /youth
│   ├── /events/prayer-nights---monthly
│   ├── /events/membership
│   ├── /events/prayer-walk---monthly
│   ├── /events/silent-night---restorative-yoga        (Dec 4, 2026)
│   ├── /events/lfc-yth---late-night-game-night        (Dec 11, 2026)
│   └── /events/christmas-eve-at-lakeland-family-church-2 (Dec 24, 2026)
├── /sermons              nav label "Messages"
├── /give
├── /visit                nav label "Plan A Visit"
├── /breakthrough         (home page + footer only)
├── /live                 (home-page Sunday banner only)
├── /youth                (only from the Youth Mid-Week event page)
└── /privacy-policy       (not linked; sitemap only)
```

Main nav (no dropdowns): Home · About · Ministries · Events · Messages · Give · Plan A Visit
Footer columns: About (Our Staff, Our Values, Our Beliefs) · Ministries (5 ministry pages) · Get Involved (Breakthrough, Prayer, Events, Sermons, Give, Visit)

## Key facts

- **Service time:** Sunday 10 AM ("Every Sunday at 10 AM"; livestream "every Sunday morning at 10am Eastern"; stream graphic says it starts 9:55 AM)
- **Youth:** Wednesdays — Visit page says "Wednesday at 7 PM"; the LFC Youth Mid-Week event says "Wednesday Nights (6:30 PM – 8:00 PM)" (conflict on live site)
- **Prayer Night:** first Monday of each month, 6:00 PM. **Prayer Walk:** third Saturday of each month, 8:00 AM.
- **Meeting address:** 101 West Main Street, Suite 150, Lakeland, FL 33815
- **Mailing address:** PO Box 7460, Lakeland, FL 33807
- **Phone:** (863) 606-3896 — only present as an empty tel: link on /visit (not visible)
- **Text-to-give:** (863) 204-2123
- **Email:** admin@lakelandfamilychurch.com (main)
- **Staff:** Rick Beavers — Lead Pastor (rick@); Michael Pozar — Worship Leader (michael@); Taino Santana — Youth Pastor (taino@) [spelled "Taíno" with wife Rebecca Santana on the youth event page]; Tiffany and Jason Sage — Children's Leaders (kids@)
- **Social:** Facebook https://www.facebook.com/lakelandfamilychurch/ · Instagram https://www.instagram.com/lakelandfamilychurch/ · YouTube https://www.youtube.com/channel/UCOFTfEtwJRl6gp4eUZ4ARwA
- **Denomination:** Church of the Nazarene (links to https://nazarene.org/who-we-are/articles-faith)
- **Vision line:** "Making moments that create movement to a deeper connection"; mission statement on /about.

## Brand (observed)

- **Colors** (CSS custom properties on :root):
  - Navy `--navy: #06446b` — primary text color, headings, navy panels (Ways We Connect, mission box, give cards, footer text, Sunday banner)
  - Yellow `--yellow: #ffc60b` — highlight blocks behind key words in H1s/H2s (`.bg-accent`), Ways We Give band, primary buttons, marquee bands, link underlines, active-nav underline
  - Red `--red: #e64151` — number tags (01–05), event dates, "Ways We Connect" label tags, eyebrow labels
  - Light grey `--light-grey: #e9f0f1` — card backgrounds (core values, beliefs, events), section backgrounds
  - White
  - Subtle textured/noise overlay (Overlay Texture.svg) on light page backgrounds
- **Typography:** Manrope (Google Fonts, weights 300/400/500/600/700) for everything. Body 16px/400 navy; H1 64px/700; H2 64px/700 (many H2s use smaller utility classes); H3 28px/700; nav links 16px/600; event times uppercase via CSS.
- **Logo:** https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f1a6b9c74c8b6607b8d51b_LFC_Logo_3c_Primary.png — 3-color (navy/red/yellow) "F" mark with "LAKELAND FAMILY CHURCH" wordmark (small "LAKELAND" above bold "FAMILY CHURCH"). Favicon: …/61f16b0bdf94b04cb1466c24_Favicon.png; webclip: …/61f16b12d50b759dfdcce278_Webclip.png; OG image: …/6206c5f7a341ab400cf03a81_Open%20Graph.jpg
- **Visual motifs:** yellow highlighter blocks behind single words in headlines; rotating circular "find and follow" text badges (red and yellow SVGs); red tag labels; text-buttons with a diagonal arrow icon and yellow underline; photo-left/heading-right page heroes; scrolling yellow marquee bands (Breakthrough page).

## Platform / integrations

- **CMS / hosting:** Webflow (site id 618ae299e87e5f768b58d365; CMS collections for Events, Ministries, Breakthrough messages and 21-day devotionals; CMS assets under 61eed2806f36f5b2f6d6fbbf). Built with Finsweet Client-First class conventions and Relume components (banner10, banner11, layout16, event2, footer3, header49). Uses jQuery, Swiper (mobile hero slider), Finsweet Attributes cmsfilter/cmsload (Breakthrough page).
- **Giving:** Breeze ChMS online giving — https://lakelandfamilychurch.breezechms.com/give/online ; also text-to-give (863) 204-2123, cash/check in service, mail to PO Box.
- **Registrations / forms:** Breeze ChMS forms (lakelandfamilychurch.breezechms.com/form/...) for event registration (Baptism 6d286f, Membership 672b8839, Faith Check-In 672b88395981269699, Silent Night 00f8893399336014), Breakthrough RSVP (00f88933), commitment card (00f889335), prayer/breakthrough sharing (00f889). On-site Webflow forms (with Cloudflare Turnstile): "Tell us you're coming!" contact form (/visit) and "Let us pray for you" prayer form (/ministries).
- **Sermons:** YouTube only (channel UCOFTfEtwJRl6gp4eUZ4ARwA). /sermons embeds the YouTube channel live_stream; no on-site sermon archive. Breakthrough page embeds 5 YouTube videos via Embedly.
- **Livestream:** /live uses a Wowza Video hosted player (player.video.wowza.com/hosted/qqhn0jvw, HLS from cdn3.wowza.com); /sermons uses the YouTube live embed. Two different live sources.
- **Map:** Webflow Google Maps widget on /visit — currently broken ("This page can't load Google Maps correctly").
- **Analytics:** Privacy policy says Fathom Analytics; no Fathom (or Google Analytics) script was found on the captured pages.

## Notable issues / quirks on the current site (kept verbatim in the content files)

- Home hero mobile slider contains template placeholder words "Cooking", "Writing", "Business".
- Sunday-only live banner script is broken, so the banner shows every day (home page only).
- Phone link on /visit has no visible text; inline admin email link in "Ready to get involved?" points to "#".
- Kid's Ministry "Get more info" emails brittany@lakelandfamilychurch.com (not a listed staff member); staff headshot alt text "caitlin-miller-worship-arts-pastor" is stale.
- Youth Ministry page repeats the Mission & Outreach missions sentence; youth times conflict (7 PM vs 6:30–8 PM).
- Typos: "intentional,proactive", "believers wh intentionally", "Initative", "Prayer Reqest", "All right reserved.", "Lakeland, Fl"; Breakthrough Day 12 contains a stray AI-editing note; Day 15 cites "Mark 13:48".
- Breakthrough page content is dated (2024 sermons, "Dates for 2025 to be announced soon", $40,000 goal for 2025).
- Several event pages have no visible date ("Start" heading with nothing under it) because they're recurring/ongoing.
- 45 stale past-event pages remain live and listed in sitemap.xml (captured in events-archive.md).
