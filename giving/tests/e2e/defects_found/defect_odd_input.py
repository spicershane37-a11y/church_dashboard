# SPDX-License-Identifier: AGPL-3.0-or-later
"""DEFECTS (odd input breaks a page, LOW). Not collected (``defect_*.py``). Run:
``.venv/bin/pytest -q tests/e2e/defects_found/defect_odd_input.py``. Each test FAILS.

* **I2-D7 (LOW)**: an officer adding a fund whose name holds a NUL character
  (``POST /c/<slug>/church/funds``, ``name=\\x00``) gets the 500 "broken" page: PostgreSQL
  refuses NUL in text (``DataError``), which nothing turns into "refused". No data changes
  and the log names only the error's type, but an unhandled error on a form is a defect.
  Owner: ``ledger`` (``create_fund``'s name check) or ``web`` (``forms.checked_form`` could
  refuse NUL in any field, which would cover every form at once).
* **I2-D8 (LOW)**: signing off month ``9999-12`` (``POST /c/<slug>/church/sign-off``,
  ``month=9999-12``) gets the 500 page: the month after it is in year 10000, which
  ``date`` cannot hold (``ValueError`` in ``reconcile``'s month arithmetic). Owner:
  ``reconcile`` (``_require_month``: refuse a month whose next month is out of range) or
  ``web`` (refuse months far from today).
"""

from __future__ import annotations

import pytest

from giving.web.app import plain_page
from tests.fixtures.real_stack import RealStack
from tests.web.support import make_site

pytestmark = pytest.mark.db

BROKEN = plain_page(500).decode()


@pytest.mark.parametrize(
    ("path", "form"),
    [
        ("/church/funds", {"name": "Fund\x00Name"}),  # I2-D7
        ("/church/sign-off", {"month": "9999-12"}),  # I2-D8
    ],
)
def test_i2_d7_d8_odd_form_values_are_refused_not_broken(
    real_stack: RealStack, path: str, form: dict[str, str]
) -> None:
    site = make_site(real_stack)
    site.sign_in_officer()
    site.step_up()
    answer = site.post(site.base + path, form)
    # Fails: 500 and the "broken" page.
    assert answer.status_code < 500, answer.status_code
    assert answer.text != BROKEN
