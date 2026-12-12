# Plan a Visit: comparison and proposed direction

Reviewed December 12, 2026. Planning only; no public website changes in this comparison.

## Observed reference

Cape Christian: https://www.capechristian.com/start-here and https://www.capechristian.com/vip-experience . Its Register Now link opens https://calendly.com/vip-capechristian/vip .

The Start Here page puts service times, location, contact information and a Plan Your Visit route together. The VIP page explains arrival/parking, meeting a host, a campus tour, children's check-in and age groups, reserved seating, and post-service next steps. FAQs cover location, service times, children, clothing and whether guests will be singled out. The registration calendar asks visitors to choose a date and service time before details.

The calendar displayed no available times in December 2026; the January view inspected also showed disabled dates. No reservation or form submission was made, and subsequent fields, confirmations, reminders and cancellation controls were not verified. No dedicated sharing/calendar controls were observed on the marketing pages; recommendations below are for LFC, not claimed Cape features.

## LFC current state

`website-mockup/src/pages/visit.html` opens with a general contact form: first/last name, phone, email and message. Sunday 10 AM, the address, Google Maps directions and church contact details follow below. There is no visit-date selector, visit summary, calendar action or dedicated sharing action. Kids' ministry content and computer-based check-in information already exist on the separate kids page but are not explained on Visit. Form delivery is not connected.

## Proposed visitor journey

1. Keep the church's existing welcome and voice. Put Sunday 10 AM and the meeting address beside it, ahead of the form.
2. Give immediate actions: Get directions, Share this visit, and Add to calendar. None should require contact details.
3. Show a concise What to expect section using existing church material. Add approved parking/entrance instructions, recommended arrival time, service duration, accessibility and kids' check-in details when supplied.
4. Let visitors select a Sunday. Share a clean URL containing only the date; never include names, contact information or children's details in the URL. Display the same date/time in the calendar event and page summary using America/New_York, including daylight-saving changes.
5. Offer optional Tell us you're coming below the practical information. Name and one contact method, date, optional party size/kids age ranges, and optional questions. Do not imply registration is required to attend without church confirmation.
6. Once wired, show an actual submission confirmation with the visit details and share/calendar actions. Notify the assigned church recipient. Offer a way to correct the date. SMS reminders require a real delivery service and explicit opt-in.

## First build scope

Reorder the existing page; add the date-based visit card, native share with copy-link fallback, calendar download and prominent directions; bring existing kids content into the page. Retain the normal website presentation: no public preview/demo labels. Preserve their copy; write only short functional labels. Keep unverified factual additions out of the public page.

Calendar exports must not invent an end time: obtain service duration or use a start-only event. The page should remain useful when sharing is unavailable or the visitor declines to fill in a form. Link metadata should identify LFC, Sunday time and location with an approved church photo.

## Church decisions needed

- Where should guests park, which entrance should they use, and are there accessible routes?
- How early should they arrive, how long does worship run, and are Sundays subject to exceptions?
- What ages attend children's ministry, where is check-in, and what should parents know?
- Does LFC want advance notice, who receives it, and what can the welcome team actually promise?

Do not adopt Cape's VIP promises (reserved parking/seats, drinks, tours, gifts or dedicated hosts) unless LFC chooses and staffs them. A shareable visit guide can work without those operational commitments.

## Acceptance checks

A first-time guest can find time/location and directions without scrolling past a form; a member can text the visit link; the recipient sees the selected Sunday without personal information; calendar time stays correct across time zones/DST; the page works at narrow widths and with keyboard input; existing copy is preserved; form success is shown only after actual acceptance by its delivery service.

## Approved implementation

Shane agreed to a simple, relaxed visitor experience and will let the pastor supply deeper copy. Implemented Sunday time/address before the optional form, a Sunday selector, share/copy-link action and start-only calendar download using America/New_York daylight-saving rules. Existing Sunday/kids copy supplies the brief introduction. No parking, duration, host or VIP promises were added. Mobile details appear before the photo. Share URLs contain only the selected date, never form entries. Invalid dates are rejected; valid past shared dates are labeled as passed. The optional contact form remains unwired and does not claim successful delivery.

Validation: date/privacy/calendar checks passed, including spring/fall daylight-saving Sundays. Live browser sharing copied a link; calendar action produced the download status. Actual calendar import in Apple/Google/Outlook remains unverified.

## Combined visit form

Shane requested that date selection and “Tell us you’re coming” form one flow. The date selector now belongs to the contact form, followed by party size (minimum one, including the person filling it out), name, email, optional phone and optional questions. Directions/share/calendar remain secondary actions in the same card. Visit date and group size are included in the existing message payload for later delivery integration; no backend was activated. Shared URLs still carry only the date.
