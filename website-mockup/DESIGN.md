# LFC Website Mock-up — Design Spec

Layout and styling are modeled on the **One-Church** Framer template
(preview: https://onechurch.framer.website/, listing:
https://www.framer.com/marketplace/templates/one-church/ — free to remix in Framer).
This mock-up is hand-built HTML/CSS/JS that reproduces the template's layout
system; content is Lakeland Family Church's current website copy, photos are
from LFC's public channels.

## Type
| Role | Font | Size / weight / tracking / leading |
|---|---|---|
| Hero H1 | General Sans (Fontshare) | 80px / 600 / -0.04em / 0.9 |
| Section H2 | General Sans | 48px / 600 / -0.04em / 1.09 |
| Sub-heading H3 | General Sans | 30–36px / 500 |
| Body | General Sans | 19px / 400 / -0.02em / 1.6 (hero), 16–17px elsewhere |
| Nav links | Geist (Google) | 18px / 500 |
| Buttons | Geist | 18px / 600 |
| Script accent | Caveat (Google) | 28px — used once, on the quote over the photo |

## Color
| Token | Value | Use |
|---|---|---|
| `--accent` | `#A71E30` (template crimson) — **swap to LFC brand color later** | buttons, accent headings, tags |
| `--ink` | `#000` / `#111` | headings, dark sections |
| `--text` | `#525252` | body copy on white |
| `--off-white` | `#F8F8F8` | soft sections (sermons, gallery) |
| `--tag-dark` | `#2E2E2E` | pill tags on light bg |
| `--line` | `#C4C4C4` | hairlines |

## Components
- **Buttons**: crimson fill, white text, 8px radius, ~14×18 padding. Hover: text
  slides up and is replaced by a duplicate (the template renders each label twice).
- **Section tag pill**: dark (or white/red) pill, 360px radius, small dot + 12–13px label.
- **Nav**: fixed, transparent over the hero with white text; turns solid white with
  black text + hairline bottom border after scrolling. Logo left, links centered,
  CTA right. Mobile: logo + hamburger → full-screen menu.
- **Cards**: 8px radius images; event cards have a small white "View Details ›" chip
  bottom-left over the image, date (small) + title below.
- **Ministry tiles**: 3-col grid of tall photos with gradient-bottom title; description
  reveals on hover (always visible on mobile).

## Page patterns (template → LFC usage)
**Home**
1. Hero — full-viewport, **black & white crossfading slideshow** (4 photos, ~5s each,
   slow zoom), 50% black overlay, centered H1 + paragraph + CTA.
2. Intro — left: 3-line stacked statement + button; right: crimson H2 + paragraph.
   Below: full-width rounded photo with Caveat script quote overlaid at top.
3. Sermons — off-white; center pill + "Watch Our Sermons on ▶ YouTube" H2; two-column:
   red kicker, H3, paragraph, button | video embed.
4. Events — black section; tag, H2, paragraph, "See All Events" right; 2-col card grid.
5. Ministries — white; tag + two-tone H2 (black / crimson) left, paragraph + button right;
   3×2 photo tile grid.
6. Give band — full-bleed **grayscale** photo w/ dark overlay, centered tag/H2/text/button.
7. Gallery — off-white; giant **blurred crimson heading** stays sticky while portrait
   photos scroll past in alternating 2-1-2-1 rows with slight rotation/parallax.
8. Plan Your Visit — blurred dark worship photo, frosted grey card centered with
   service-time rows (label left, value right, hairlines) + CTA.
9. Footer — black; logo + tagline + social icons left; "Main Pages" + "Contact Info" right;
   centered copyright.

**About**: red tag + giant name + paragraph & button → wide photo → big quote-mark
mission statement → black "What We Believe" section with accordion FAQ → "Meet Our Leaders"
3-col portrait cards → Visit card + footer.

**Events list**: Back pill, huge two-line crimson H1 + paragraph right, 3-col card grid.
**Event detail**: Back pill, huge crimson title, image + body left | "Event Details"
definition list (crimson labels) right, separated by a vertical rule; "See More Upcoming Events".
**Give**: tag, huge black H1, paragraph + button, then an **auto-scrolling horizontal
photo marquee** ("Our Impact on the Community") with edge fades.
**Visit**: photo left | crimson H1 + form right; full-width map below.

## Motion
- Sections fade/slide up 24px on enter (IntersectionObserver).
- Hero slideshow crossfade + Ken Burns.
- Give marquee: continuous CSS translate loop, pause on hover.
- Gallery: sticky blurred title, photos at varied rotation (-3°…3°).
- Respect `prefers-reduced-motion`.
