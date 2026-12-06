# Release checklist

**Status:** a stub. Nothing has been released and nothing will be until Gate A (an outside
review) has passed. The full checklist is written before the first release; SQLite keeps
about 200 items, curl a fixed procedure. Followed by hand every time.

Items already known (ENGINEERING-STANDARDS 3.5, PLAN 6.9):

- [ ] `scripts/check.sh` passes on the exact commit being released, in CI and locally.
- [ ] Mutation testing results reviewed for money, scheduler, permissions, reconcile, vault.
- [ ] The key-safety test against Stripe's test mode passes.
- [ ] An upgrade from the previous release has been tested with real-shaped data.
- [ ] Last night's backup checked with `python -m giving restore-check --file FILE`
      (`result: ok`).
- [ ] The live-key refusal (ADR 0041) is lifted only by a new ADR after Gate A, never in
      the same release as anything else.
- [ ] `CHANGELOG.md` has a plain-words entry, including anything being phased out.
- [ ] Churches running their own copy were warned ahead of a security release.
- [ ] The release is built from the public code by an automatic process and signed.
      **No signing exists yet**: the maintainer must choose a signing key and method
      (signed git tags, or signed checksum files) and write it here before the first release.
- [ ] The version number follows the scheme below.

**Versioning (proposed, for the maintainer to confirm):** `YEAR.MONTH.PATCH` (for example
`2027.3.0`); a database migration or a changed setting is named in the release notes as such.
- [ ] A quiet period with only fixes went before the release.
