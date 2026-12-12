# Website cleanup verification — December 12, 2026

## Completed checks

- Built all 26 pages; 1,370 local href/src references resolve in the final deployment directory.
- JavaScript syntax checks and `git diff --check` pass.
- Desktop homepage and visit form inspected in the published preview.
- At a 400 CSS-pixel browser viewport: homepage, ministries, visit, events, event detail, messages and giving checked; no horizontal overflow on the measured routes.
- Mobile menu opens, traps keyboard focus, and closes with Escape. Navigation to visit works.
- Visit required-field validation and valid sample submission exercised. Prayer form sample submission exercised. Both clear sample inputs and explicitly report that nothing was sent or saved.
- Event detail flyer displays its full 16:9 image without cropping.
- Existing giving link warns before leaving the demo; warning dismissed, no donation made.
- YouTube live embed failed to load in the cloud browser. Final build replaces the embed control with a direct church YouTube channel link. Live broadcasting itself is not verified.
- Map embed has a direct Google Maps directions alternative.
- Public build excludes source notes and the explicitly AI-labeled staff portrait. No generated replacement artwork was made.

## Content decisions for the church

- Supply a real, approved Taino Santana portrait; initials currently stand in for the removed image.
- Confirm staff, contact details, Sunday service and youth schedules.
- Replace dated event flyers and confirm whether the historical 2025 Breakthrough material belongs in the final site.
- Confirm the intended Scripture reference for Day 12. The invalid Mark 13:48 citation was removed; no replacement was invented.
- Approve photos and copy. Asset inspection documents provenance gaps and does not certify authorship of every supplied image.

## Limits

This is a website design review demo, not the final launch. Forms intentionally send no messages. Browser checks used a narrow desktop viewport, not physical iOS/Android devices. External stream availability, church factual approval, actual form delivery, and production privacy wording remain launch work. The separate giving application is not hosted by this static website.

## Reproducible static deployment

Build: `node website-mockup/src/package.js`

Publish: `website-mockup/dist`

Set `SKIP_INSTALL_DEPS=true` on Render: this static build requires only Node and no Python dashboard dependencies. Keep automatic deployment disabled for a stable meeting preview. The older Claude Render service remains separate.

## Render publication

Published https://lfc-website-preview.onrender.com from commit `769ce07` on December 12, 2026. Render reports the deployment live. All 26 page URLs return HTTP 200; the published stylesheet contains the navy palette. Source notes and withheld portrait URLs return 404. Automatic deployment is disabled. The navy palette passes primary text/button contrast checks; this final color change has not received another full visual browser sweep.
