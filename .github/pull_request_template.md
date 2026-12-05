<!--
For changes to the giving platform (giving/). Other parts of this repository may ignore the
checklist and just describe the change.
-->

## What and why

<!-- One idea. Say why, in plain words. Name the AI tool that wrote it, if one did. -->

## Tests

<!-- The names of the new or changed tests, as sentences about behaviour. -->

## Definition of done (giving/CONTRIBUTING.md; ENGINEERING-STANDARDS 3.3)

- [ ] One idea, small enough to read in one sitting (about 300 lines of program code at most).
- [ ] Tidying is separate from behaviour changes.
- [ ] Passes all tests (`giving/scripts/check.sh`) and could go live on its own.
- [ ] A bug fix comes with a test that failed before the fix.
- [ ] New code has tests, including tests that the wrong thing is refused.
- [ ] Money, permission and church-separation code stays at 100% coverage; coverage elsewhere did not drop.
- [ ] No existing test was weakened or removed without a written reason.
- [ ] Every automated scan is clean, with no new "ignore this" marks without a stated reason.
- [ ] The notes are updated in this change.
- [ ] `giving/CHANGELOG.md` has an entry in plain words.
- [ ] A database change is safe while the previous version runs, can be run twice, and has its own test.
- [ ] The commit messages say why and name the AI tool; a named human signs off.
- [ ] Reviewed by a different AI model in a fresh session, told to find faults; each finding answered.
- [ ] If it touches money, sign-in, church separation, keys, statements or permissions: queued for outside expert review.
- [ ] Any new library is justified, real, locked, and has a decision note.
- [ ] Any design decision is recorded in `giving/docs/adr/`.
- [ ] No real names, emails, keys or church data anywhere.
