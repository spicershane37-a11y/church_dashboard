# 0042. Amendments after the fix rounds and the hardening

Status: Accepted, 2026-12-06 (hardening fix B item 8; R4 finding 29).

## Context

Several decisions changed in the second and third fix rounds and the hardening without their
notes being marked (R4 finding 29). A newcomer reading 0035, 0036, 0017 or 0002 would learn a
rule the program no longer follows.

## Decision

These notes are marked amended, each with a pointer here, and the rules now in force are:

- **Totals (amends 0035).** A totals snapshot counts only money already paid out in pulled
  deposits, by the deposit's date (a deposit is never split across months), and is published
  once a month by default; a church may choose after each deposit, which a second officer must
  approve. Each update adds whole deposits. The small-group hiding of 0035 still applies to
  every snapshot. (CHANGELOG, second and third fix rounds.)
- **Deposits by fund (amends 0036).** A deposit is shown by fund only once the totals of its
  gifts are published and only if each fund passes the church's threshold; otherwise only its
  bank total is shown. The choice is stored and never changes. There is no "other funds"
  merge. (CHANGELOG, follow-ups after the join.)
- **The email sender (amends 0017).** The console sender writes each email to
  `GIVING_MAIL_FILE` (created readable by its own account only, refused if others can read it),
  or records it as sent and discards its text; never to the console or the program's log. In
  practice mode every email's subject and first line say it is practice.
- **Licence lines (amends 0002).** Every Python, SQL and script file carries the SPDX line (a
  test checks it). The HTML templates, the stylesheet and the documents carry none; `NOTICE`
  covers them.
- **Hardening fix B** (`build-notes/hardening/fix-B.md`): backups use a read-only login that
  bypasses row security; a master key is never used directly (wrapping, the service MAC and the
  key check are derived under their own labels) and a wrong one is refused before anything is
  done; practice mode runs on the built-in pretend processor; no live keys before Gate A (0041).

## Consequences

The amended notes stay as written, with a pointer here at the top, as 0000 requires.
