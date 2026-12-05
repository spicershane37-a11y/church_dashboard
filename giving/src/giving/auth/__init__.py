# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in links, sessions, authenticator codes and step-up (P09; decision D16;
ENGINEERING-STANDARDS S11 to S13).

``AuthService`` implements ``contracts.auth.AuthApi``; ``DbRateLimiter`` implements
``contracts.ratelimit.RateLimiter``. See ``docs/build-notes/auth.md`` for how to wire them.
"""

from giving.auth.ratelimit import DbRateLimiter
from giving.auth.service import AuthService

__all__ = ["AuthService", "DbRateLimiter"]
