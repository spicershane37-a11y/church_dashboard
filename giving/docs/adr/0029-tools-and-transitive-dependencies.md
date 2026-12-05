# 0029. Unlocked developer tools; transitive dependencies of FastAPI

Status: Accepted, 2026-12-05 (D35). Phase 0 questions Q7, Q9; review L12. Extends notes 0006
and 0020 item 20.

## Decision

pip-tools and pre-commit stay developer tools outside the locks, at exactly the versions in
`docs/dev/setup.md` (7.7.0 and 4.7.0). CI, which installs only the two lock files, is the
reference environment.

`opentelemetry-api` and `annotated-doc` stay: FastAPI 0.165.2 lists both as unconditional
requirements. Avoiding them would mean holding FastAPI at an older release, trading a
no-op API package for missing fixes. `opentelemetry-api` does nothing unless an SDK is
installed and configured, and none is.
