# Lakeland Family Church: goals and current-state audit

December 12, 2026. Working brief for Shane. This audit makes no changes to the church’s current website, donors, recurring schedules, or payment accounts.

## What we are preparing

A website design review and a separate giving-tool proposal. The church commissioned a redesign and supplied the One-Church reference: https://onechurch.framer.website/ (confirmed by Shane). Existing church/Facebook material provides the initial skeleton. Replacement copy and assets are expected after church feedback.

The first meeting should establish whether the design direction fits and whether the church wants to explore the giving tool. Approval of the website does not approve a payment-system launch.

## Confirmed refresh scope

Shane clarified that the first demo should retain the church’s existing copy closely: this is a visual refresh, not a copywriting project. Preserve their mission, values, ministry descriptions, and voice. Limit wording changes to obvious typos, removal of visible editing residue, functional labels, and accurate historical dates. Keep review explanations in internal documents; no public preview/demo notices. Flag uncertain church facts for review instead of silently rewriting them.

Brand direction: a versatile navy palette with white, light cool neutrals, and supporting blue tones; remove red and yellow from site branding. Present the existing logo in one tone, without redesigning its shape. Existing church photos and event artwork remain source material; request approved replacement artwork where old branding is baked in.

## Acceptance goals and audit

| Goal | Done means | What exists today | Status / next action |
|---|---|---|---|
| Follow the church’s chosen visual direction | Leadership recognizes the reference’s layout and agrees it feels like LFC | 25 church pages based on One-Church, with navy branding and existing church copy | Partial: side-by-side visual review, then church feedback |
| Authentic church voice and imagery | No visible AI/editorial leftovers, invented church claims, generic filler or generated-looking flyers; imagery has an approved source | Existing copy/photos largely carried over; source manifest exists | Cleanup applied: Day 12 editorial residue removed; explicitly AI-labeled staff portrait withheld and replaced by initials. Asset provenance/approval gaps remain recorded. |
| Clean presentation | All presentation routes have coherent content, usable layouts and clear next actions | Homepage inspected in browser; visit form exercised; 1,684 local references across 26 pages resolved | Core flows checked at desktop and 400 CSS pixels; see review/WEBSITE-QA.md for actual scope and media limits. |
| Provisional content is clearly managed | Church receives a concise request for replacement copy, photos, contacts, schedules and campaign details | Internal content checklist; public review banner and explanation removed | Partial: stale event/campaign examples and uncertain contacts need deliberate keep/archive/replace decisions |
| A link suitable for the church | Audience-approved preview URL; church’s current site stays untouched | Separate public demo is live with noindex tags | Published: https://lfc-website-preview.onrender.com; no sign-in required, original church site untouched |
| Demonstrate the giving concept honestly | Rehearsed donor and church-admin walkthrough with fictional data and no real money | Substantial giving app and documented practice mode | Practice app/database installed; 70 targeted checks pass. Visual rehearsal awaits private-preview sign-in; no real processor validation. |
| Protect recurring gifts | Existing schedules continue unchanged; familiar management route remains available; no forced migration | Existing website links still point to Breeze; code does not migrate old donors | Coexistence proposal documented: confirm incumbent product and management URL with church; existing schedules stay indefinitely. |
| Offer new giving safely | New platform passes real-provider test verification, email, operations and external review before accepting new donations | Stripe adapter and custom recurring scheduler exist; tests historically reported against fake provider | Not ready: live keys intentionally refused; no real email delivery; 28 provider assumptions remain unverified |
| Two systems remain manageable | Treasurer can reconcile both, prevent duplicate reporting and explain annual statements; support and fallback have owners | New tool has its own reconciliation features | Gap: no evidenced incumbent integration or combined statement workflow |
| Ownership and handover | Church approves account custody, roles, support, maintenance and costs | Extensive technical planning exists | Decisions required; old planning documents contain superseded options |

“No AI traces” applies to the visible experience and creative quality. It does not mean falsifying technical provenance for reviewers or promising that subjective style can prove how something was authored. No generated imagery is needed for this project.

## Ordered next work

### 1. Make the existing website fit for a design meeting

- Remove the visible sentence-case editing instruction in Breakthrough Day 12, then audit every expanded devotional and all public copy. Completed in the cleanup build.
- Review copied scripture references and dated campaign claims with the church; do not invent corrections to theological content.
- Compare the homepage and representative inner pages with One-Church, keeping LFC’s identity and real imagery.
- Check every flyer/photo’s source and visual quality. Replace questionable assets with church-approved originals or simple, professionally typeset layouts.
- Test homepage, navigation, visit form, prayer form, events, messages and giving links on desktop and mobile. Record the devices/viewports and actual results.
- Decide whether old events/campaigns remain as clearly labeled examples, are archived, or are omitted from the presentation.
- Normal shareable Render URL published. No purchased domain or church DNS changes needed.
- Review the proposed Plan a Visit improvements in review/PLAN-A-VISIT-COMPARISON.md; clarify parking, entrance, service duration and kids details before adding claims.

### 2. Prepare a separate giving demonstration

- Set up a dedicated practice environment with fictional donors and funds; do not expose officer access or real data publicly.
- Rehearse a one-time gift, recurring setup, managing a gift, receipt preview, and treasurer totals/deposit review.
- Explain current limitations: receipts/sign-in emails are file previews, processor behavior is simulated, and no money moves.
- Capture a backup walkthrough after rehearsal. Do not promise automatic fee savings, complete privacy, or automatic migration.

### 3. Prepare the coexistence proposal

- Confirm the incumbent giving product, owner, existing donor-management URL and the connection to Breeze. Repository plans say Tithely while the website uses Breeze-branded links.
- Keep current recurring gifts, payment details and schedules where they are. They can stay there indefinitely; closing that account is not a success criterion.
- Before a pilot, agree two donor routes, donor support, monthly reconciliation, statement handling and website fallback.
- Only after readiness approval, direct new real gifts to the new tool. Existing donors may continue using the current platform; any voluntary move needs a deliberate cancellation/start-date process to prevent double gifts.

### 4. Only then scope production work

- Validate Stripe test-mode behavior and payment failure/recovery scenarios.
- Complete real email delivery, operating procedures, monitoring, restore tests, key custody and independent payment/security review.
- Confirm actual processor pricing and operating costs using the church’s statements and account quotes; historical fee tables are not a current promise.
- Obtain church approval for accounts, permissions, giving consent/privacy wording and financial procedures before a controlled pilot.

## Evidence and limits

The website link/asset checks and desktop visit-form result were performed in this thread. Narrow viewport QA at 400 CSS pixels covered key routes, mobile navigation, and sample forms; it was not a physical-device test. The giving audit syntax-checked 183 runtime Python files; it did not rerun functional tests because dependencies/PostgreSQL are absent. Historical test counts are not a fresh release certification. The site’s public hosting files are separate from internal source notes.

Supporting reviews: `website-review-plan.md`, `giving-review-audit.md`, and `giving-coexistence-plan.md`.

## Public presentation correction

Shane explicitly requires a normal finished-looking website with no preview/demo banners, explanation pages, or review language. These have been removed from the public build. Keep review notes in internal documents only. Forms retain their normal design; until connected, submitting shows an honest delivery failure with the church email instead of simulated success. The giving application’s fake-money labels remain separate and unchanged.
