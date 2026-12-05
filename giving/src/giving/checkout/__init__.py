# SPDX-License-Identifier: AGPL-3.0-or-later
"""One-time and set-up checkout flows and cover-the-fee (P05).

``CheckoutService`` implements ``contracts.checkout.CheckoutApi``; ``PgCheckoutReads`` holds
its SQL reads; ``render_authorization`` is the one source of the wording a giver accepts;
``plan_gift`` is the server-side check of a gift request. Wiring: see
``docs/build-notes/checkout.md`` section 7 (the fix phase adds ``pool=``).
"""

from giving.checkout.repository import CheckoutReads, PgCheckoutReads
from giving.checkout.rules import CHECKOUT_LIFETIME, plan_gift
from giving.checkout.service import (
    CheckoutService,
    HttpsReturnUrls,
    ReturnUrls,
    TenantTransactions,
)
from giving.checkout.wording import WORDING_VERSIONS, AuthorizationTerms, render_authorization

__all__ = [
    "CHECKOUT_LIFETIME",
    "WORDING_VERSIONS",
    "AuthorizationTerms",
    "CheckoutReads",
    "CheckoutService",
    "HttpsReturnUrls",
    "PgCheckoutReads",
    "ReturnUrls",
    "TenantTransactions",
    "plan_gift",
    "render_authorization",
]
