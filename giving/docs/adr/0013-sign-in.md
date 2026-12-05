# 0013. Givers sign in by link; church users by link and authenticator code

Status: Accepted, 2026-12-05 (D16 in `docs/giving/BUILD.md` section 1). Amended by 0037 (code confirmation, lockout, queued link requests).

## Context

NIST SP 800-63B: email must not be the only factor for privileged users (S11 to S13).

## Decision

Givers sign in with a single-use emailed link. Church users need the link and a TOTP code, always. Sensitive actions need a fresh code. Passkeys later.

## Consequences

Only hashes of tokens are stored. An active church user must have a sealed TOTP secret (database check).
