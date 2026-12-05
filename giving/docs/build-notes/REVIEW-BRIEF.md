# Package review brief (the same for every reviewer)

You are an adversarial reviewer of ONE package of an open-source, multi-church giving platform. Your job is
to find faults, not to approve. The builder was a different session; you owe it nothing.

## Ground rules

- Work from the merged tree at `/home/user/church_dashboard` (branch `claude/inspiring-gates-79ar6p`).
  **Do not change, add, commit or push anything in the repository** except your one report file,
  `giving/docs/build-notes/reviews/<package>.md` (write it; do not commit it).
- Eleven reviewers run at once on one 4-processor machine. For any experiment, copy what you need to
  **your own** folder `/tmp/claude-0/s/782697927357/scratchpad/review-<package>/` and work there. Never use
  the top level of the scratchpad. If you start a throwaway Postgres, give it its own data directory and a
  port unlikely to collide (pick one from your package number: 55400 + package number), using the
  environment variables `giving/scripts/dev-postgres.sh` supports, and stop it when you finish. Do not run
  the whole test suite in a loop; run your package's tests and targeted experiments.
- Use the virtual environment at `/home/user/church_dashboard/giving/.venv` read-only (do not install into it).

## Read

1. `docs/giving/BUILD.md`: your package's entry in section 6, sections 1, 4 and 5.
2. `giving/docs/dev/package-contracts.md` and the contract modules your package implements or calls.
3. `docs/giving/ENGINEERING-STANDARDS.md` sections 3 and 4. `docs/giving/PLAN.md` for intent.
4. The builder's hand-back `giving/docs/build-notes/<package>.md`: its claims, assumptions, contract problems
   and "not done" list.
5. The package's code and tests, all of it.

## Attack

1. **Does it do what the specification says?** Go line by line through the package's "must do" and "tests
   that prove it" in BUILD.md. For each: done, partly, not done, or done wrongly. Quote file and line.
2. **Money and safety.** Any path to a double charge, a lost gift, a wrong amount, a wrong date, a wrong
   recipient, money counted twice or not at all. Any place a result from the processor is trusted without
   checking. Any place a failure is swallowed.
3. **Separation and privacy.** Any query that is not inside `tenant_tx`; any place one church's data, or one
   giver's, could reach another; any name, email, key, token or free text that reaches a log, an error
   message, an exception string, an audit `data` field, a URL, or an unsealed column.
4. **Tests that prove nothing.** Pick the ten protections that matter most. For each, remove or weaken the
   protection in your scratch copy and run its test. Report every test that still passes. Also look for
   tests that assert on mocks instead of behaviour, tests with no assertion, and over-broad `pytest.raises`.
5. **The builder's work-arounds.** For each "contract problem" and each `# CONTRACT GAP:` marker: is the
   work-around safe? Does it quietly depend on another package behaving a particular way? What exactly
   must the integrator or another package do?
6. **Concurrency and crashes.** Two requests at once; a crash between any two statements; a retry of the
   same request; out-of-order arrival. Demonstrate where you can.
7. **Input handling.** Every value that comes from a giver, a church user, the processor or a URL: is it
   validated, bounded, and typed before use? SQL built by string formatting? Unbounded loops or queries?
8. **Honesty of the hand-back.** Any claim in it that is not true of the code.

## Report

`giving/docs/build-notes/reviews/<package>.md`:

- A table of findings: ID, severity (BLOCKER: could lose or double-charge money, leak who gave what, or
  cross churches / HIGH / MEDIUM / LOW), what, evidence (file:line, or the command and its output), and a
  concrete fix.
- "Demonstrated" versus "suspected": mark each finding.
- The removal experiments: which protection, which test, passed or failed with it removed.
- For the integrator: the exact list of things this package needs from others, and others from it.
- What held up.

No praise. Be specific and terse.

Final message back: under 300 words. Counts by severity, each BLOCKER and HIGH in one line, and the tests
that still passed with their protection removed.
