# Contributing

Thank you for helping. This code takes gifts for churches, so the bar is high and the rules
below are not optional. They come from `docs/giving/ENGINEERING-STANDARDS.md`, which says
where each one comes from.

Read first: `README.md`, `docs/architecture.md`, `docs/dev/setup.md`.

## How this code was written

Be clear about what you are joining. Every commit so far was written by AI builders (Claude
models), reviewed by other AI sessions told to find faults, and directed by one person, the
project's founder. The commits name the model that wrote them (`Co-Authored-By:` lines); none
carries a `Signed-off-by:` line, and no outside human has reviewed the code (Gate A in
`docs/giving/ENGINEERING-STANDARDS.md` section 9 is still ahead). That history will not be
rewritten.

## What we ask of you

From now on, every human contributor signs off each commit under the Developer Certificate of
Origin (<https://developercertificate.org/>): add `Signed-off-by: Your Name <you@...>` with
`git commit -s`. By signing off you state that you have the right to submit the change under
the project's licence. No contributor licence agreement is needed.

A change written with an AI tool is welcome under the rules below; the person who submits it
signs it off and answers for it.

## Definition of done

No change is accepted unless every line is true (ENGINEERING-STANDARDS 3.3). This is also
the checklist in the pull request template.

1. It is one idea, small enough to read in one sitting (about 300 lines of program code at most).
2. Tidying is separate from behaviour changes.
3. It passes all tests and could go live on its own.
4. A bug fix comes with a test that failed before the fix.
5. New code has tests, including tests that the wrong thing is refused.
6. Money, permission and church-separation code stays at 100% test coverage. Coverage elsewhere never drops.
7. No existing test was weakened or removed without a written reason.
8. Every automated scan is clean, with no new "ignore this" marks without a stated reason.
9. The notes are updated in the same change. A follow-up "docs later" is not accepted.
10. The change log has an entry in plain words.
11. A database change is safe to apply while the previous version of the program is still running, can be run twice without harm, and has its own test.
12. The message on the change says why, and names the AI tool that wrote it, if any. A human contributor signs it off (above).
13. It was reviewed by a different AI model in a fresh session, told to find faults, not to approve. Each finding is answered one by one.
14. If it touches money, sign-in, church separation, keys, statements or permissions, it is also queued for the next outside expert review.
15. Any new library is justified, real, and locked.
16. Any design decision is recorded as a short numbered note in `docs/adr/` that is never deleted, only marked "replaced".

The checks for point 3, 6 and 8 are one command: `scripts/check.sh`.

## Rules for AI-written code

Most of this code is written by AI models. That is allowed, under these rules:

- **Say so.** The commit message names the tool and model family that wrote the change
  (for example a `Co-Authored-By:` line). Decision D23.
- **A named human is accountable** for every line merged from now on, and signs off (the
  earlier, AI-written history is described above as it is).
- **"The AI did it" is never the answer** to "why is this right?". If you cannot explain a
  change, it is not ready.
- **No change is approved by the session that wrote it.** A different model, in a fresh
  session, reviews it and is told to find faults. Every finding is answered in writing.
- **Tests are written to fail first** for money code, and every bug fix starts with a test
  that fails.
- **Never weaken a test to make it pass.** Removing or loosening a test needs a written reason
  in the change.
- **No invented libraries.** AI tools invent package names about one time in five and
  attackers register them. Only the libraries in decision D6 may be used; anything else
  needs a decision note and the maintainers' yes.
- **No real data, ever.** Test people are `Test Giver 001`, `giver001@example.test`. Test
  keys are `rk_test_FAKE...`. A test fails the build if anything looks real.
- **No back doors.** Never add a switch, environment variable or test hook that skips a
  security check (signature checks, church separation, sign-in, permissions).
- **No direct system time.** Use the injected `Clock`.

## Practical rules

- Conventional Commit titles: `feat(giving): ...`, `fix(giving): ...`, `test(giving): ...`,
  `docs(giving): ...`, `chore(giving): ...`, `ci(giving): ...`.
- Every Python, SQL and script file starts with `# SPDX-License-Identifier: AGPL-3.0-or-later`
  (`-- ` for SQL); templates and the stylesheet are covered by `NOTICE`.
- Money is `int` cents (`giving.core.money.Cents`). No floats anywhere near money.
- Package code reaches the database only through `giving.db.tenant_tx` and
  `giving.db.service_tx`.
- Who may see what is decided only by `authz.decide()`.
- Words givers see live in one place and are marked DRAFT until the church approves them.
- Database changes: see `docs/dev/database-changes.md`.

## Reporting security problems

Not in an issue. See `SECURITY.md`.
