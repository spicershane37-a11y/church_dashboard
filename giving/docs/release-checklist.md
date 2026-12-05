# Release checklist

**Status:** a stub. Nothing has been released and nothing will be until Gate A (an outside
review) has passed. The full checklist is written before the first release; SQLite keeps
about 200 items, curl a fixed procedure. Followed by hand every time.

Items already known (ENGINEERING-STANDARDS 3.5, PLAN 6.9):

- [ ] `scripts/check.sh` passes on the exact commit being released, in CI and locally.
- [ ] Mutation testing results reviewed for money, scheduler, permissions, reconcile, vault.
- [ ] The key-safety test against Stripe's test mode passes.
- [ ] An upgrade from the previous release has been tested with real-shaped data.
- [ ] Last night's backup restored and the totals match.
- [ ] `CHANGELOG.md` has a plain-words entry, including anything being phased out.
- [ ] Churches running their own copy were warned ahead of a security release.
- [ ] The release is built from the public code by an automatic process and signed.
- [ ] A quiet period with only fixes went before the release.
