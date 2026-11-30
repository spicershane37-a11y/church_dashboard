# Current State of the Church Dashboard

Audit date: 2026-11-30. Last code change: 2026-01-29 (4 commits total).

## What it does

A desktop app with four tabs:

| Tab | Stores | Shows |
|---|---|---|
| Dashboard | `app.ini` (start date setting) | Settings, open data folder. The summary view says "summary later": never built. |
| Attendance | `attendance.csv`: Date, 1st Service, 2nd Service, Total, Status | Weekly rows auto-filled for Sundays; charts and a yearly totals table |
| Offering | `offering.csv`: Month, Offering, Budgeted Offering, Difference, YTD Difference; `offering_budgets.csv`: Year, Annual Budget | Monthly giving against budget, year to date difference, charts |
| Baptisms | `baptisms.csv`: Date, Name | Count and charts |

Data folder: `%APPDATA%\Church Dashboard Data` on Windows, `~/Church Dashboard Data` elsewhere. One computer,
one person at a time. No login. No backup beyond whatever that computer has.

## Stack

| Piece | What | Note |
|---|---|---|
| Language | Python 3.11 (CI), no `.python-version` | WHM is on 3.14 |
| UI | PySimpleGUI 4.60.5, vendored in `vendor_psg/` (1.8 MB) | PySimpleGUI 5 moved to a paid license; 4.x gets no updates. Vendoring was the right call to keep it working. |
| Grid | tksheet >= 7.2 | Unpinned |
| Charts | matplotlib, rendered to PNG in a background worker | Unpinned |
| Storage | CSV files, tolerant reader/writer in `ch_store.py` | Handles legacy headers ("Month" vs "Date") |
| Packaging | PyInstaller + Inno Setup (Windows), GitHub Action for a manual Mac build | Two copies of `church.iss` that differ (root and `installer/`) |

## What is good

- Clear layering, written down at the top of each module: `ch_analytics.py` is compute only (no UI, no
  rendering), `ch_store.py` owns all file access, tabs do not import each other.
- Storage rules are explicit: ISO dates on disk, pretty dates on screen, save on commit events only.
- Tolerant of messy input (money strings, "No Count", blanks, pasted spreadsheets).
- Congregation data was kept out of git from day one (`installer/seed/` is gitignored).

These are the same instincts the WHM CRM grew into. The analytics and storage code can be lifted almost as-is
into a backend later.

## What needs work

| Issue | Size | Why it matters |
|---|---|---|
| No tests | 0 test files, 7,925 lines | Nothing proves the offering math or date logic is right. Money math without tests is the biggest risk. |
| 407 `except Exception` blocks, most `pass` | Spread across every file | Errors disappear silently. A failed save would look like a successful one. |
| No README, no docs | | Nobody but Shane can install, run, or hand it off. |
| Repo is public | | Fine for code, but the church's name and plans will now live here. Make it private before discovery notes land. |
| Junk files | `New Text Document.txt` (a copy of `.gitignore`), two `church.iss`, `Church Dashboard.spec` committed while `.gitignore` excludes `*.spec` | Confusing for the next person |
| Unpinned dependencies | `requirements.txt` has no versions for PySimpleGUI or matplotlib, and lists PySimpleGUI even though it is vendored | A fresh install could break |
| Single machine, single user | Local CSV | Only works if one person enters data on one PC. Lost PC means lost history. |
| No CI on changes | Only a manual Mac build | |

## Questions only the church can answer

These decide whether the dashboard has a future, and are tracked in `docs/CONTEXT.md`:

1. Is anyone at Lakeland Family Church using this today? Was it ever installed there?
2. Where do attendance and giving numbers live now (paper, spreadsheet, a church management system)?
3. Who would enter the numbers each week, and who wants to see them?
