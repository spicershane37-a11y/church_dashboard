# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the second confirming review (``docs/build-notes/hardening/CONFIRM-2.md``).

The same fixtures as the first confirming review (``tests/hardening_confirm/conftest.py``).
Files named ``defect_*.py`` show a real defect and are **not collected** (run one by hand:
``pytest tests/hardening_confirm2/defect_x.py``); they fail while the defect stands.
``test_*.py`` hold attacks that were tried and held."""

from __future__ import annotations

import re

from tests.hardening_confirm.conftest import officer, ops, site, superuser
from tests.web.support import Site

__all__ = ["officer", "ops", "site", "superuser"]


def queued_for(site: Site, prefix: str) -> list[str]:
    """The recipients (last part of the key) of every outbox row whose key starts ``prefix``."""
    return [
        str(key).rsplit(":", 1)[1]
        for (key,) in site.rows(
            "select dedupe_key from outbox_emails where left(dedupe_key, length(%s)) = %s",
            prefix,
            prefix,
        )
    ]


_SENT = re.compile(r"----- outbox email (\S+) \(([a-z_]+)[^)]*\) -----\nTo: (\S+)")


def sent_to(site: Site) -> list[tuple[str, str, str]]:
    """(outbox id, kind, masked address) of every email the sender wrote so far."""
    return _SENT.findall(site.stack.sent.getvalue())
