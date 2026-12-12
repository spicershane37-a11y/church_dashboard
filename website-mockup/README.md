# Lakeland Family Church — website mock-up

New layout modeled on the **One-Church** Framer template
(https://onechurch.framer.website/), filled with LFC's **current website copy, word for word**
and photos from LFC's public Facebook page and website.

## View it
Open `index.html` in a browser (double-click works — all links are relative).
Fonts load from Fontshare/Google Fonts, so you need an internet connection for the exact typefaces.

## Pages (25)
| Page | File |
|---|---|
| Home | `index.html` |
| About | `about.html` |
| Ministries + 5 ministry pages | `ministries.html`, `ministries-*.html` |
| Events + 9 event pages | `events.html`, `events-*.html` |
| Messages | `sermons.html` |
| Live | `live.html` |
| Give | `give.html` |
| Plan A Visit | `visit.html` |
| Breakthrough | `breakthrough.html` |
| Youth (hidden, as on the live site) | `youth.html` |
| Privacy Policy | `privacy-policy.html` |

## Edit it
- Page content: `src/pages/<page>.html` — then rebuild: `node src/build.js` (from this folder or the repo root).
- Shared nav, footer, "Ways We Connect", "Ready to get involved?" and the Plan A Visit card: `src/build.js`.
- Colors/fonts/components: `assets/css/site.css` — change `--accent` at the top to restyle the whole site
  (LFC navy `--navy` and yellow `--yellow` are already defined).
- Page-group styles: `assets/css/pages-{events,ministries,general}.css`.
- Don't hand-edit the built `*.html` files in this folder — they're overwritten on rebuild.

## Reference material
- `content/` — verbatim capture of every page of lakelandfamilychurch.com (`_summary.md` lists typos,
  stale content and inconsistencies on the live site that were deliberately kept for now).
- `images/manifest.json` + `images/_contact_sheet.jpg` — photo library with sources and descriptions.
- `DESIGN.md` — breakdown of the template's design system and page patterns.

## Mock-up behaviour
- Forms don't submit anywhere yet (they show a "mock-up — not sent" message). They are already wired to the
  backend contract in `../docs/WEBSITE-BACKEND.md`: set `apiBase` in `assets/js/config.js` to turn them on.
- Giving / registration buttons link to LFC's real Breeze ChMS pages.
- Videos are click-to-load YouTube embeds.

## Review demo (December 2026)

The demo adds preview labeling, sample-only visit/prayer forms, keyboard-accessible mobile navigation, and confirmation before opening live Breeze services. See `demo.html` for what works and what needs church approval. No form backend is configured; do not add real visitor information to the demo.

Run `node src/build.js` to rebuild all 26 pages. The original desktop app and giving backend are unchanged.
