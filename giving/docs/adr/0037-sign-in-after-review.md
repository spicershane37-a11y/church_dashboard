# 0037. Sign-in after the review

Status: Accepted, 2026-12-06 (D43; `build-notes/DECISIONS-AFTER-REVIEW.md`).

## Context

The sign-in code doubled as step-up and the token survived it (review auth M2, M6); response time revealed known emails (H2); no lockout (M1); no way to recover a lost authenticator (L4); no reindexer for users (H1).

## Decision

Decisions 20-25: the session token is replaced when the code is confirmed, and `sessions.code_confirmed_at` is its own column; five wrong codes lock a user for 15 minutes, audited and alerted; a link request writes `sign_in_requests` and a worker does the rest, the same work for every email; another officer resets a lost authenticator, the operator alone for a church's only officer; P09 supplies its reindexer and resealers; the cookie path is `/c/<slug>`.

## Consequences

Amends note 0013.
