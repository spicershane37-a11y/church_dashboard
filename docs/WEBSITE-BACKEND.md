# Website and Backend: How They Talk

Written 2026-12-05. Shane, the same day: the website forms "will go to Breeze, but we might want to save
those in the backend as well", and the site should be set up so more tools can run from inside it later, the
way the WHM website and the WHM CRM work together.

This is the contract the website already follows. The backend is not built yet. When it is, it only has to
answer this contract and the forms start working. Nothing on the website has to change except one setting.

Read `docs/BREEZE-INTEGRATION.md` (branch `claude/beautiful-mayer-2sdg15`) for what the Breeze API can and
can't do.

## The pattern, taken from WHM

How the WHM site (`spicershane37-a11y/WHM-Site`) and the WHM CRM (`whmclaw/whm`) work together, read on
2026-12-05:

| WHM does this | Why | LFC version |
|---|---|---|
| The website is only the front door. It owns no data. Every form posts to one small public endpoint on the CRM (`/api/v1/public/whm/quote`). | One place holds the records and the rules. | Same. Forms post to `/api/v1/public/lfc/forms/{form}` on the LFC backend. |
| The backend decides what a submission means: it matches the person against existing customers before creating anything. | The website never needs to know the rules. | The backend finds or creates the person in Breeze. The website sends plain fields only. |
| No secret on the website. The public endpoint needs no key. Protection is a honeypot field, a rate limit by IP, and spam sorting on the server. | A key in a browser is not a secret. | Same. The Breeze key lives only in the backend's secrets. |
| Success means a real `{"ok": true}`. A 200 with anything else is a failure. Requests time out after 10 seconds. | A broken host can answer 200 with a web page. | Same, in `assets/js/site.js`. |
| A failed form never loses the person: the visitor is told to email instead, and the backend falls back to a simpler record if a later step fails. | "An ask is never dropped." | Same. The visitor sees the church email. The backend saves the submission first, then sends it to Breeze. |
| Bots that trip the honeypot get a normal "thanks". | They don't retry. | Same. |
| Reads go the other way through small public, cached, non-personal endpoints (catalog, reviews). They fail closed to "nothing to show". | The site still loads when the backend is down. | Later: `GET /api/v1/public/lfc/events/upcoming` from Breeze events. Never people. |
| Public paths are listed one by one in an allowlist, with a test that the neighbours stay closed. | Opening one door must not open others. | Same rule for the LFC backend. |

One difference. The WHM site has its own server, so the browser posts to the site and the site's server calls
the CRM. The LFC site is static files with no server, so the browser calls the backend directly. That means the
LFC backend must allow the website's address in CORS (only that address), and the rate limit matters more.

## The contract

**Request**

```
POST {apiBase}/api/v1/public/lfc/forms/{form}
Content-Type: application/json

{
  "form": "visit",            // "visit" or "prayer" today; one name per form on the site
  "first_name": "…",
  "last_name": "…",
  "phone": "…",
  "email": "…",
  "message": "…",
  "page": "/visit.html"       // where the form was filled in
}
```

**Response**

```
200  {"ok": true, "message": "Thanks. We will be in touch."}   // message is optional; shown to the visitor
4xx/5xx or anything else → the visitor sees "please email admin@lakelandfamilychurch.com"
```

**Where it is set up on the website**

- `website-mockup/assets/js/config.js`: `apiBase`. Empty today, so the forms are in mock-up mode and send
  nothing. Set it to the backend's address to turn the forms on.
- `website-mockup/assets/js/site.js`, section "Forms": the one handler for every form.
- A form joins the contract by having `data-form="name"`, fields named `first_name`, `last_name`, `phone`,
  `email`, `message`, the hidden honeypot field `website`, and a `.form__status` line. See `visit.html` and
  `ministries.html` in `src/pages/`.

Adding a form later (I'm New card, serve sign-up, text sign-up) is a new `data-form` name on the website and
a new handler on the backend. The website code does not change.

## What the backend does with a form (to build later)

Same shape as WHM's quote endpoint, in the stack `docs/BREEZE-INTEGRATION.md` already names (Python FastAPI on
Render, tests, the Verify workflow).

1. Check the rate limit and the fields. Name plus email or phone, as the website already requires.
2. **Save the submission** in the backend's own database, marked `received`.
3. Send it to Breeze: find the person by email or phone, or create them (`/api/people/add`); tag them
   (`/api/tags/assign`), for example "Website Visit" or "Prayer Request"; mark the saved row `sent`.
4. Tell the right staff member (email or push), the way WHM emails the owners on a new quote.
5. Answer `{"ok": true}` after step 2, not after step 3. If Breeze is down, a retry job sends it later. The
   visitor is never told to try again because of Breeze.

Things to know before building it:

- **Breeze forms can't be submitted through the API.** So a website form can't be dropped into an existing
  Breeze form. It becomes a person plus a tag, and the message has to live somewhere: a note on the person in
  Breeze if the API allows writing one (not confirmed), or the backend's saved row.
- Every write is tested against a fake Breeze, never the live account. The first live write is done with the
  Breeze admin watching.

## Open decision: saving submissions in the backend

ADR 0002 says Breeze is the system of record and we never keep a second copy of church data. Shane on
2026-12-05 said we may want to save form submissions in the backend as well. Those two need to be squared
before the backend is built. The proposal:

- The backend keeps an **intake log**: each submission as it arrived, whether it reached Breeze, and when. It
  is the safety net and the retry queue. It is not a second people database.
- People, giving, events and attendance still live only in Breeze.
- **Prayer requests are the sensitive part.** They are private by the church's own promise on the form ("We
  will not share your information publicly"). Decide who can read them, and how long the backend keeps the
  words after staff have seen them (for example, 90 days, then delete the message and keep only the date).

If Shane agrees, this becomes an ADR that amends 0002.

## What we need from the church

On top of the list in `docs/BREEZE-INTEGRATION.md`:

1. Where do the two forms go today (the live site is Webflow), and who reads them?
2. Who should get a visit message, and who should get a prayer request?
3. Which Breeze tags should a website visitor and a prayer request get?
