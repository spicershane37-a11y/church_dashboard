# Global elements (header, footer, shared blocks)

Source: every page of https://www.lakelandfamilychurch.com (captured 2026-12-02)

These elements repeat on every page and are NOT repeated in the individual page files.

---

## 1. Sunday live banner (home page only)

[thin announcement bar across the very top of the HOME page only, navy background (#06446b), white centered text, close "X" button on the right]

Join us [live online](/live) every Sunday at 10 am!

[link: "live online" -> /live]
[close button: "X" icon, href "#", dismisses the bar]

[Note: the page's custom code tries to show this bar only on Sundays (`if (currentDate.getDay() === 0)`), but the script runs in the `<head>` before the element exists, and the element has an inline `style="display:block"`, so in practice the bar shows every day. It appears only on the home page (`#sunday-live-banner`). This is the only place on the site that links to /live.]

---

## 2. Header / navbar

[sticky-looking top navbar on a light textured background; logo left, links right; no dropdown menus; on tablet/mobile (Webflow breakpoint "medium") it collapses to a 3-line hamburger menu button]

[logo: https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f1a6b9c74c8b6607b8d51b_LFC_Logo_3c_Primary.png | alt="Lakeland Family Church logo" | links to "/" | horizontal lockup: blue/red/yellow "F" mark + "LAKELAND FAMILY CHURCH" wordmark]

Nav links (in order, all top-level, no dropdowns):

1. [nav link: "Home" -> /]
2. [nav link: "About" -> /about]
3. [nav link: "Ministries" -> /ministries]
4. [nav link: "Events" -> /events]
5. [nav link: "Messages" -> /sermons]
6. [nav link: "Give" -> /give]
7. [nav link: "Plan A Visit" -> /visit]

[current page link is marked with a yellow underline bar (Webflow `w--current`). "Plan A Visit" is styled the same as the other links (not a button).]

Pages NOT in the nav: /live (linked only from the home-page Sunday banner), /breakthrough (linked from home page + footer), /youth (linked only from inside the "LFC Youth Mid-Week" event page), /privacy-policy (only in sitemap.xml; not linked anywhere).

---

## 3. Shared "Ways We Connect" block (appears near the bottom of most pages)

[full-width navy (#06446b) rounded/inset panel, white text. Small circular rotating "find and follow" yellow badge icon top-left of heading. Three rows; each row = red highlighted label tag (H3) on the left + paragraph and optional underlined arrow text-button on the right]

Appears on: /, /about, /visit, /sermons, /live, /events, every /events/* detail page, every /ministries/* detail page, /youth. NOT on /give, /ministries, /breakthrough, /privacy-policy.

[image: https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61fc1e86e99a00171d85290e_yellow.svg | alt="find and follow icon" | role: decorative circular text badge ("find and follow" in yellow)]

## Ways We Connect

### Sunday Services

Our Sunday worship service is a great place to get started at LFC. You can expect a time of worship and a challenging sermon from God's Word. We also have ministry specifically for your kids! Join us at 10 AM this Sunday.

[button (text link w/ arrow icon, yellow underline): "Visit us" -> /visit]

### Ohana Groups

Life is just better in community and that's what Ohana Groups are all about. Find people and grow closer to Jesus in an Ohana Group.

[no button]

### Ministries

There is a place for you at LFC!  From Youth, Kids, Tech, Worship and more, there is somewhere you can get plugged in.

[button (text link w/ arrow icon, yellow underline): "See all ministries" -> /ministries]

[note: the Ministries paragraph has two spaces after "LFC!" in the source.]

---

## 4. Shared "Ready to get involved?" block (on /give and /ministries)

[navy panel, two columns: text + button left, photo right]

## Ready to get involved?

If you would like more information, or would like to be involved in one of our ministries, please email our Administrative Coordinator at [admin@lakelandfamilychurch.com](#). Someone will promptly get with you on the next steps!

[note: the inline email link in the paragraph points to "#" (broken), not mailto]

[button (text link w/ arrow, yellow underline): "Get more info" -> mailto:admin@lakelandfamilychurch.com?subject=Website%20Get%20Involved%20Inquiry]

[image: https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/66df0b245446f7b98beedcc0_IMG_6896.JPG | alt="" | role: photo of four smiling women in yellow LFC t-shirts outdoors]

---

## 5. Footer

[white background; left column: logo, email, social icons; right: 3 link columns; bottom row: copyright]

[logo: https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f1a6b9c74c8b6607b8d51b_LFC_Logo_3c_Primary.png | alt="Lakeland Family Church logo" | links to "/"]

[email link: "admin@lakelandfamilychurch.com" -> mailto:admin@lakelandfamilychurch.com?subject=New%20Website%20Inquiry]

[social icon links (inline SVG icons, open in new tab):]
- [Facebook icon -> https://www.facebook.com/lakelandfamilychurch/]
- [Instagram icon -> https://www.instagram.com/lakelandfamilychurch/]
- [YouTube icon -> https://www.youtube.com/channel/UCOFTfEtwJRl6gp4eUZ4ARwA] (svg title "YouTube icon")

[link column 1]
**About**
- [link: "Our Staff" -> /about#section-team]
- [link: "Our Values" -> /about#section-core-values]
- [link: "Our Beliefs" -> /about#section-beliefs]

[link column 2 — dynamic list of Ministries CMS items, in this order]
**Ministries**
- [link: "Volunteer Groups" -> /ministries/volunteer-groups]
- [link: "Worship Arts" -> /ministries/worship-arts]
- [link: "Youth Ministry" -> /ministries/youth-ministry]
- [link: "Mission & Outreach" -> /ministries/mission-outreach]
- [link: "Kid’s Ministry" -> /ministries/kids-ministry]

[link column 3]
**Get Involved**
- [link: "Breakthrough" -> /breakthrough]
- [link: "Prayer" -> /ministries#section-prayer-form]
- [link: "Events" -> /events]
- [link: "Sermons" -> /sermons]
- [link: "Give" -> /give]
- [link: "Visit" -> /visit]

[bottom row, small text:]
© 2026 Lakeland Family Church. All right reserved.

[note: "All right reserved." (singular "right") is verbatim.]

[No street address, phone number or service times appear in the footer.]

---

## 6. Contact info found across the site

- Sunday worship: "Every Sunday at 10 AM" (Visit page); "Services are streamed every Sunday morning at 10am Eastern" (Sermons page); live-stream poster graphic says "STREAM STARTS AT 9:55 AM".
- Youth: "Wednesday at 7 PM" (Visit page) — but the LFC Youth Mid-Week event says "Wednesday Nights (6:30 PM – 8:00 PM)" (inconsistency on the live site).
- Meeting location: 101 West Main Street, Suite 150, Lakeland, FL 33815 (Visit page); event pages write it as "101 W Main Street" / "101 W Main St, Lakeland, FL 33815". Map pin lat/lng 28.0445153, -81.9577947.
- Mailing address: PO Box 7460, Lakeland, FL 33807
- Phone: tel:+18636063896 ((863) 606-3896) — present only as an EMPTY link (no visible text) on the Visit page under "Talk With Our Team".
- Text-to-give number: (863) 204-2123
- Emails: admin@lakelandfamilychurch.com (general), rick@lakelandfamilychurch.com, michael@lakelandfamilychurch.com, taino@lakelandfamilychurch.com, kids@lakelandfamilychurch.com, worship@lakelandfamilychurch.com (Worship Arts button), brittany@lakelandfamilychurch.com (Kid's Ministry button — likely a former staff member)

---

## 7. Global images / meta assets

- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f1a6b9c74c8b6607b8d51b_LFC_Logo_3c_Primary.png | alt="Lakeland Family Church logo" | role: logo (header + footer), 1440x557 natural
- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f16b0bdf94b04cb1466c24_Favicon.png | role: favicon
- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f16b12d50b759dfdcce278_Webclip.png | role: apple-touch-icon / webclip
- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/6206c5f7a341ab400cf03a81_Open%20Graph.jpg | role: Open Graph / social share image (all pages)
- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61f1a2e800879146e863738b_Overlay%20Texture.svg | role: subtle paper/noise texture overlay (CSS background on div.texture-overlay, every page, behind header/hero area)
- https://cdn.prod.website-files.com/618ae299e87e5f768b58d365/61fc1e86e99a00171d85290e_yellow.svg | alt="find and follow icon" | role: decorative circular "find and follow" badge in the Ways We Connect block
- Social icons (Facebook, Instagram, YouTube) are inline SVGs, not image files.
