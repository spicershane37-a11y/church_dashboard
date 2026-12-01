# Church Dashboard / Lakeland Family Church

Read this first in every session. Then read `docs/CONTEXT.md` (who the church is, what we know, what we
don't) and `docs/PLAN.md` (where the work stands and what comes next).

## What this repo is today

A Windows desktop app (Python, PySimpleGUI 4 vendored in `vendor_psg/`, tksheet, matplotlib) that tracks
weekly attendance, monthly offering against budget, and baptisms. Data lives in local CSV files under
`%APPDATA%\Church Dashboard Data`. Built January 2026, before Shane had a role at Lakeland Family Church.
Packaged with PyInstaller and Inno Setup (`installer/church.iss`). There are no tests yet.

`docs/CURRENT-STATE.md` has the full audit.

## Shane's role

Shane is the volunteer technology lead at Lakeland Family Church (started late 2026). The first ask from the
church was a website refresh. Shane also builds the WHM CRM (`whmclaw/whm`), which is the standard this
project's engineering practices are measured against (`docs/PLAN.md`, section "Standards").

## HARD RULE: build only what helps the church (2026-11-30)

Shane, November 30: "I don't want to do anything just to do it. I want to focus on stuff that will help build
the church and eventually the kingdom of God, but locally the church, and that will work."

- Every feature names the problem it solves and who at the church asked for it, or is marked a hypothesis
  in `docs/CONTEXT.md` until someone confirms it.
- A feature that the church already gets from a tool it pays for, or from a free tool that works, is not
  rebuilt. Buy or reuse before building.
- "That will work" means it still works when Shane is not around. Every feature ships with a short runbook a
  church volunteer can follow (see `docs/PLAN.md`, "Standards").

## HARD RULE: nothing public goes live without Shane's yes (2026-11-30, carried from WHM)

Website copy, app store listings, announcements, texts and emails to the congregation: build it locally, show
Shane the exact words and screens, then stop and wait. Church leadership signs off on anything that speaks
for the church. A plan is not a yes on words nobody has read.

## HARD RULE: congregation data stays private

Names, giving amounts, attendance by person, baptisms, prayer requests and contact details never go in git,
in a screenshot, in a demo, or in a prompt to an outside service. `installer/seed/` is gitignored for this
reason. Demo data is invented. This repo is public on GitHub today (see `docs/PLAN.md`, Phase 1, item 1).

## HARD RULE: Breeze is the system of record (2026-12-01)

Shane, December 1: "everything runs through breeze so we need to easily integrate with that." People, giving,
events and attendance live in Breeze ChMS. Build on Breeze (its forms, links and API) before building anything of
our own, and never keep a second copy of church data. The Breeze API key is admin-level: it lives only in a
server's secrets, never in a browser, a Webflow embed, git, a log or a chat. Never test a write against the live
Breeze account. `docs/BREEZE-INTEGRATION.md`, ADR 0002.

## Writing for the congregation

The congregation skews older. Words people read are plain, short, and large on screen. Labels are one to three
words in Title Case. No em dashes. No jargon ("seamless", "leverage", "solutions"). Buttons are two words at most.

## Saving context

Shane asked that planning context is saved to the docs, not left in chat. When a session learns something
about the church (a meeting, a decision, a need, a "no"), it goes in `docs/CONTEXT.md` the same day, with the
date and who said it. A decision worth more than a paragraph gets an ADR in `docs/adr/`.
