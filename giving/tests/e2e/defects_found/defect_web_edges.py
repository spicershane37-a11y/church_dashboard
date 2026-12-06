# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECTS (web edges, LOW). Not collected (``defect_*.py``). Run:
``.venv/bin/pytest -q tests/e2e/defects_found/defect_web_edges.py``. Each test FAILS.

* **I2-D5 (LOW)**: any answer under ``/static/`` is marked cacheable for an hour by shared
  caches (``Cache-Control: public, max-age=3600``), error pages included: a 404 for
  ``/static/other.css``, a 405 for ``PUT /static/site.css``. ``web/middleware.py`` promises
  ``no-store`` "on every page but the stylesheet". Harmless today (the pages hold nothing
  personal), but a proxy then keeps an error for an hour. Owner: ``web`` (``_headers``: the
  cache line by the route answering, or by status 200 only).
* **I2-D6 (LOW)**: the step-up page's ``next`` keeps ``..`` segments. ``web/routes/
  signin._safe_next`` accepts ``/c/<slug>/church/../../<other-slug>/church/settings`` because
  it starts with the church's home and has no ``//`` or ``\\``; after the code the browser is
  sent there, which a browser resolves to **another church's** page (same site, so not an
  open redirect off the site, and that page is "not found" without a session there). Its
  docstring says "only a page of this church's own screens". Owner: ``web`` (normalise the
  path, or refuse any ``.`` segment and any percent-escape).
"""

from __future__ import annotations

from datetime import timedelta
from posixpath import normpath

import pytest

from tests.fixtures.real_stack import RealStack
from tests.separation.support import other_site
from tests.web.support import make_site

pytestmark = pytest.mark.db


def test_i2_d5_an_error_page_under_static_is_never_cached(real_stack: RealStack) -> None:
    site = make_site(real_stack)
    for answer in (
        site.client.get("/static/other.css"),
        site.client.put("/static/site.css"),
    ):
        assert answer.status_code in {404, 405}
        # Fails: 'public, max-age=3600'
        assert answer.headers["cache-control"] == "no-store"


def test_i2_d6_the_step_up_never_sends_the_officer_to_another_churchs_page(
    real_stack: RealStack,
) -> None:
    site = make_site(real_stack)
    other = other_site(site, ("198.51.100.90", 1))
    site.sign_in_officer()
    target = f"{site.base}/church/../../{other.church.slug}/church/settings"
    site.later(timedelta(seconds=31))
    answer = site.post(f"{site.base}/church/step-up", {"code": site.officer_code(),
                                                       "next": target})  # fmt: skip
    assert answer.status_code == 303
    resolved = normpath(answer.headers["location"])
    # Fails: resolved == '/c/<other-slug>/church/settings'
    assert resolved.startswith(site.base + "/"), resolved
