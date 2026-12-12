# Lakeland Family Church: website review plan

Prepared December 12, 2026. This is a presentation and readiness plan, not approval to replace the church's live website.

## What we are asking the church to approve

Approve the visual direction, page structure, and visitor experience so the church can supply replacement copy and photographs. The current website is a working design skeleton using material from the existing website and public Facebook content. Exact wording, dates, staff information, and photographs remain provisional.

The user has confirmed [One-Church](https://onechurch.framer.website/) is the exact reference supplied by the church. It is also recorded in `website-mockup/README.md` and `DESIGN.md`. Use it as the agreed visual direction while discussing which details should feel distinctly LFC.

Review demo: https://lakeland-family-church-demo.spicer-shane37.chatgpt.site/

## Suggested introduction

> “This is the proposed design and navigation for the new website, using existing church content to make it feel real. Today I would like your feedback on the look, the pages, and how a visitor finds their next step. Once the direction feels right, we can replace the sample copy and photos with the material you want to use. The giving proposal is a separate decision: existing recurring gifts will stay where they are.”

## A focused 20-minute review

| Time | Show | Decision to request |
|---|---|---|
| 3 minutes | The supplied reference beside the homepage | Does this reflect the style and welcome you want? What should feel more distinctly LFC? |
| 4 minutes | Homepage and Plan A Visit | Can a first-time visitor quickly find Sunday time, location, children's information, and what to expect? |
| 4 minutes | Ministries, leadership, events, messages | Are these the right pages and priorities? Which should be removed or combined? |
| 3 minutes | Sample visit/prayer form and demo notice | Who should receive each type of request and follow up? Demonstrate with fictional details only. |
| 3 minutes | Giving page and proposed coexistence plan | Confirm that existing recurring donors remain on the current system. Do not submit a real gift during this walkthrough. |
| 3 minutes | Content request list and next steps | Name one church approver and agree who supplies replacement material. |

Capture feedback as **keep / change / church to supply / later**. Agree on design direction before revising all page copy.

## Content and assets to request

| Material | Church decision or deliverable |
|---|---|
| Preferred design | The One-Church reference is confirmed. Ask which features matter most: typography, photography, layout, colors, motion, or navigation. |
| Home and newcomer copy | Approved welcome statement, mission/vision, service expectations, arrival/parking details, children's check-in, and accessibility information. |
| Brand and photographs | Original logo files, brand preferences, selected high-resolution photos, approved crops, and confirmation that selected people/children may appear in the public site. Public Facebook availability alone is not the church's final image selection. |
| Leadership | Current names, roles, biographies, portraits, preferred spellings, and contact addresses. |
| Ministries | Current descriptions, ages, meeting times/locations, leaders, contact routes, and sign-up destinations. |
| Events | A short list of current events, approved dates/times/locations, registration links, and a person responsible for keeping them current. |
| Messages/live | The primary streaming destination and official channel; whether they want a past-message library or only a livestream link. |
| Campaigns | Whether Breakthrough is current, should be archived, replaced, or removed; approved goals, dates, and devotional text. |
| Contact and forms | Recipients and response expectations for visits and prayer requests; who may read prayer content and how long it should be retained. |
| Ongoing ownership | One design/content approver; who edits events after launch; church-controlled domain, hosting, and account access; support contact. |

## What is established, and what is not

**Observed source behavior:** the site consists of static HTML, CSS, and JavaScript with a build script; 26 generated pages now include an “About this demo” page. `assets/js/config.js` has an empty `apiBase`. Form behavior explicitly confirms a demo submission without sending or saving it. Breeze links remain real and have a confirmation prompt before navigation. The demo includes `noindex` metadata and `robots.txt` disallow rules; these discourage indexing but are not access control.

**Prior checks reported in this task:** all 26 pages' local link targets, image paths, and anchors resolved; JavaScript syntax and whitespace checks passed; the published desktop homepage rendered, and a fictional Plan A Visit form showed the demo confirmation. These checks do not establish successful third-party video playback, all form error cases, payment behavior, or mobile usability.

**Not yet verified:** mobile widths and real touch interaction; keyboard/screen-reader behavior across all pages; contrast throughout the site; loading speed on a phone connection; successful embedded video/map behavior; final factual content; live form delivery. Source code provides responsive layouts and keyboard-menu logic, but that is not evidence that mobile QA passed.

## Highest-priority gaps

1. **Content approval.** The One-Church design reference is confirmed. Existing church/Facebook content is intentionally a starting point. Do not present the entire page copy as final; ask for replacement text and selected images after design review.
2. **Historical material can distract from the design.** The homepage includes December 4 and December 11 events, now past. Breakthrough still contains a 2025 fundraising goal, “Dates for 2025 to be announced soon,” and 2024 sermons. Its Day 15 citation reads “Mark 13:48.” The capture summary also flags a stray editing note; review the actual devotional content before publication. Label/archive or replace these with church approval rather than invent new facts.
3. **Conflicting or questionable contact details.** The old site has conflicting youth meeting times. The demo now links to youth details rather than repeating the 7 PM claim, but the church must confirm the correct schedule. The kids page still directs inquiries to `brittany@lakelandfamilychurch.com`; the source summary flags that address as inconsistent with listed leaders. There is also stale portrait alt text and copied youth/outreach wording to review.
4. **Form delivery remains an integration project.** `docs/WEBSITE-BACKEND.md` describes a proposed intake contract and explicitly says the backend was not built at that time. It is not proof of a deployed service. Confirm current implementation with the separate backend audit. Turning on `apiBase` alone is not a launch checklist.
5. **Publishing and maintenance ownership are undecided.** The demo is publicly accessible for review, with indexing discouraged. Production needs domain/account ownership, redirects for old URLs, a content update workflow, backups/version recovery, approved privacy text, and a support owner.
6. **Giving rollout is independent.** A website refresh does not require payment migration. Existing Breeze giving links can stay in place while the separate giving tool is reviewed. Do not cancel services or move recurring gifts as part of design acceptance. Older website-backend documentation discusses replacing Breeze and says not to rebuild giving; those are historical planning positions, not the user's current approved scope.

## Acceptance checklist

### Ready for the church's design review

- [x] Confirm the pastor's reference: the user confirmed One-Church during this planning session.
- [ ] Present the homepage, visit path, ministries, messages, and one event as representative examples.
- [ ] Check the homepage, navigation, visit form, and giving entry point at mobile and desktop widths; verify no clipped content or blocked controls.
- [x] Confirm desktop visit form uses fictional details and displays a demo-only result (prior task check).
- [x] Confirm local page/image/anchor references resolve (prior task check).
- [ ] Verify prayer form demo behavior, required-field errors, keyboard menu opening/closing and focus, and reduced-motion behavior.
- [ ] Clearly identify provisional dates, staff contacts, old campaigns, and replacement-photo needs.
- [ ] Demonstrate live giving/registration boundaries without submitting transactions.
- [ ] Record one church approver and the review decisions.

### Ready for a later production launch

- [ ] Church approves replacement copy, imagery, schedules, ministry contacts, and campaign content.
- [ ] All agreed visitor journeys pass mobile, desktop, accessibility, and external-link checks.
- [ ] Visit/prayer delivery, spam protection, staff notification, failure handling, and retries are tested against safe test services; staff confirm receipt in an authorized launch test.
- [ ] Decide prayer access and retention, approve privacy wording, and keep secrets out of browser code.
- [ ] Give-page routing protects existing recurring donors; any new giving service separately meets its launch criteria.
- [ ] Church-controlled domain and operational accounts are documented; old URLs redirect; indexing rules are changed deliberately only on the production site.
- [ ] Staff know how to update content and who handles outages; rollback to the current site is documented before changing DNS.

## Evidence to keep with the review

- `website-mockup/README.md`, `DESIGN.md`: origin, page inventory, reference, build workflow.
- `website-mockup/src/pages/demo.html`: current review explanation.
- `website-mockup/assets/js/config.js`, `assets/js/site.js`: empty API setting, demo forms, Breeze boundary, navigation logic.
- `website-mockup/content/_summary.md`: captured source facts, conflicts, and known stale content.
- `website-mockup/src/pages/breakthrough.html`, `ministries-kids-ministry.html`, `visit.html`: concrete content needing church decisions.
- `docs/WEBSITE-BACKEND.md`: proposed form contract, unresolved integration and ownership questions; historical planning document, not a readiness certificate.

## Editorial and visual authenticity audit

Added December 12, 2026, in response to the requirement that church-facing material have no stray AI/editorial text or generic generated appearance. This audit changed no application files. Evidence is from the local source and generated HTML, the image manifest, the 60-image contact sheet, and direct viewing of the Silent Night, Christmas Eve, and Youth Mid-Week flyers. It is not a fresh visual review of every rendered page or every image.

### Severity-ranked findings

| Priority | Finding and exact evidence | Visibility and recommended action |
|---|---|---|
| **P0 — remove before presenting** | Day 12 includes **“Here's the text converted to sentence case with numbered reflection questions:”** at `website-mockup/src/pages/breakthrough.html:252`, generated `website-mockup/breakthrough.html:301`. The captured source has the same text at `website-mockup/content/breakthrough.md:347`; its editorial note at line 174 calls this leftover AI-assisted editing. | This is a real paragraph in an expandable devotional, not an HTML comment. It is church-facing once opened. Remove the editorial paragraph from the page source and rebuild; preserve the historical capture internally. No claim about the rest of the devotional's authorship is justified from this artifact alone. |
| **P0 — resolve the share-link requirement** | The published review URL is `https://lakeland-family-church-demo.spicer-shane37.chatgpt.site/`. | `chatgpt.site` is visible in the address bar and shared link regardless of page copy. The current address cannot satisfy an absolute “no visible ChatGPT branding” requirement. A neutral church/user-approved domain or different approved hosting address is needed before sending the final presentation link. Do not claim that changing the page title removes this issue. |
| **P1 — correct or label as historical** | Breakthrough still says “2025 Vision” at source line 21 / built line 70, “Dates for 2025 to be announced soon” at source line 51 / built line 100, and “Mark 13:48” at source line 275 / built line 324. | Visible stale content and an invalid reference undermine confidence even without AI language. Ask the church to approve archiving/replacement and the intended Scripture reference. Do not silently invent a citation or campaign date. |
| **P1 — remove copied-content errors** | Youth copy includes the general missions sentence at `src/pages/ministries-youth-ministry.html:16`, and says the ministry is “currently developing” at line 15. The children's leaders image has `alt="caitlin-miller-worship-arts-pastor"` at `src/pages/about.html:108`, despite the adjacent names Tiffany and Jason Sage. | The copy is rendered and the incorrect alt text is exposed to assistive technology or failed-image display. These are unfinished-content signals, not proof of AI authorship. Replace with church-confirmed youth details and an accurate portrait description. |
| **P1 — review expired examples** | Homepage source lines 100 and 106 / built `index.html:147` and `index.html:153` show December 4 and December 11, 2026 events. The event list repeats these at source lines 52 and 58 / built `events.html:100` and `events.html:106`. | These are past as of December 12. Keeping them as clearly marked examples is acceptable for design review, but not under an implied current-event promise. Decide whether to archive, label, or replace them with approved current content. |
| **P2 — reduce generic presentation copy** | `src/pages/demo.html:2` / built `demo.html:50` uses **“A fresh welcome. A familiar church family.”** and lists “Page navigation, mobile menus, expandable sections, video players, maps, and form validation.” The form confirmation at `assets/js/site.js:146` says the form “passed validation.” | These are newly added review-page explanations, not copied church mission statements. The slogan is generic; the implementation list and “validation” wording sound technical. Prefer a straightforward title such as “Lakeland Family Church website preview” and a plain confirmation such as “This was a test. Your message was not sent.” Preserve the truthful test boundary. |
| **P2 — simplify motion only if it improves the approved design** | `assets/css/site.css:255` blurs the gallery heading; lines 261–263 rotate/parallax the photos. `DESIGN.md:43` onward identifies these as part of the One-Church-inspired patterns. | These effects can look template-like if overused, but One-Church is the church's confirmed reference. Their presence is not evidence of AI generation. Review the actual mobile and desktop result before removing them; prefer real LFC photos, clear reading order, and restrained use of motion. This audit did not visually compare the current reference and full site side by side. |

### Asset evidence and limitations

- `website-mockup/images/manifest.json` contains **60 photographs: 48 marked Facebook and 12 marked website**. Example source record: lines 3–10 identify `worship-01.jpg`, its Facebook URL, dimensions, and subject. `README.md:3–5` describes the source copy and images. This is documented provenance, not an independent authenticity certificate.
- I viewed `images/_contact_sheet.jpg`. It shows church worship, staff, children, outreach, fellowship, and event photographs, with source/file labels. No visible AI badge, assistant text, or obviously malformed promotional lettering was identified in that contact sheet. It does not cover the entire asset tree or provide reliable forensic detection of generated images.
- I directly viewed `images/events/silent-night---restorative-yoga.jpg`, `christmas-eve-at-lakeland-family-church-2.jpg`, and `lfc-youth-mid-week.jpg`. They show readable event information and church-specific branding/photos, with no visible AI/editorial watermark in those three files. Their captured source URLs appear at `content/events-silent-night---restorative-yoga.md:18`, `content/events-christmas-eve-at-lakeland-family-church-2.md:16`, and `content/events-lfc-youth-mid-week.md:16`, respectively, on the church's Webflow asset CDN.
- The Silent Night flyer uses a beige collage with yoga/cocoa/candle imagery. This is a documented church-source flyer, not a new generated asset introduced by this work. Its style alone does not prove AI origin. If it feels inconsistent with the new site, request the church's preferred flyer or editable original rather than falsely labeling it generated.
- Brand marks, event flyers, staff portraits, message thumbnails, and other nested assets are **not included in the 60-photo manifest**. Some are documented separately in content captures, as above. A complete approved asset list still needs to link every used asset to its source and church approval. No claim that “every image is verified non-AI” should be made.
- Scanning rendered text in the 26 local built HTML pages found no literal **ChatGPT**, **OpenAI**, or **Claude** branding, and no **Cooking / Writing / Business** placeholder triplet from the old site's capture. The Day 12 editorial sentence remains a confirmed exception to clean presentation. General phrases such as “embark on this spiritual journey” exist in the captured church devotional; generic phrasing is not enough to infer authorship, and substantive devotional rewrites need church review.

### Public copy versus internal records

- The preview banner (`src/build.js:212`), sample-only form note (`src/pages/visit.html:13`), and live-service warning (`assets/js/site.js:179`) are accurate review safeguards. They are not AI attribution. They can be made less intrusive and written in plain church-review language, but should not be removed in a way that makes a non-sending form look operational or a live payment service look simulated.
- Privacy text at `src/pages/privacy-policy.html:2` truthfully names Google Maps, YouTube, fonts, and Breeze. Service names are not AI branding. Simplify the prose if needed while preserving accurate disclosures.
- `src/pages/about.html:107` is an HTML comment explaining stale alt text; the comment itself is not visible in normal rendering, but the next line's wrong alt text is user-facing. The build copies source comments into generated HTML, so comments remain readable through page source. A production build may omit editorial comments while internal source retains history.
- Source/build/CSS comments naming the template or “mock-up” and internal documentation are not ordinary on-page copy. The hosted checkout keeps source and content captures outside its public `dist` directory. Do not delete accurate internal records, image provenance, test evidence, or payment-tool attribution to create a false development history. The objective is clean, specific church-facing work, not misrepresentation.

### Editorial acceptance gate before sharing

- [ ] Remove the confirmed Day 12 editorial sentence and search all rendered text again after rebuilding.
- [ ] Use a neutral approved share URL if the absolute no-ChatGPT-visible requirement stands.
- [ ] Check every visible flyer at its actual rendered size for spelling, dates, legibility, and inconsistent artwork.
- [ ] Replace vague review slogans/technical jargon with concise factual language; retain honest form/payment notices.
- [ ] Verify all image alt text, names, contact details, event dates, and devotional references that will be presented.
- [ ] Compare the homepage and key mobile pages with the confirmed One-Church reference; judge design quality visually rather than from technology or authorship labels.
- [ ] Keep a church-approved asset/content list and record replacements without discarding internal provenance.
