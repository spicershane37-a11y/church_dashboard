# SPDX-License-Identifier: AGPL-3.0-or-later
"""Receive, verify, de-duplicate and apply processor events (P07).

``WebhookService`` implements ``contracts.webhooks.WebhookApi``: ``receive`` for the
per-church address ``/hooks/<tenant uuid>/<provider_account uuid>`` and ``catch_up`` for
the job that fills in events that never arrived. ``apply`` turns one fetched object into
calls on the packages that own the rows; ``repository`` holds this package's SQL.
"""

from giving.webhooks.apply import NOT_READY_GRACE, EventApplier, RetryLater
from giving.webhooks.service import WebhookService

__all__ = ["NOT_READY_GRACE", "EventApplier", "RetryLater", "WebhookService"]
