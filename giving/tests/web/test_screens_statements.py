# SPDX-License-Identifier: AGPL-3.0-or-later
"""Resending a statement on the real stack (build-notes/screens.md item 3): a giver for
themselves from Manage My Giving, and the steward for a named giver from the logged
look-up; both through notify's own ``resend_statement``, written in the record, and
limited."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from giving.contracts.auth import SIGN_IN_CODE_STEP_UP
from giving.contracts.authz import Role
from giving.contracts.ratelimit import RATE_LIMITS, LimitPurpose
from giving.core.clock import UTC
from giving.web import wording
from tests.web.support import Site

pytestmark = pytest.mark.db


def _statements(site: Site) -> dict[int, str]:
    """Givers 1 and 2 each give once in 2026; the 2026 statements are made in January."""
    site.confirmed_gift(1)
    site.later(timedelta(minutes=5))
    site.confirmed_gift(2)
    site.stack.clock.set(datetime(2027, 1, 5, 12, tzinfo=UTC))
    with site.tx() as conn:
        site.stack.statements.issue_year(conn, 2026, vault=site.stack.vault, at=site.now())
    rows = site.rows(
        "select s.id::text, g.n from statements s join ("
        " select giver_id, row_number() over (order by min(created_at)) as n from gifts"
        " group by giver_id) g on g.giver_id = s.giver_id"
    )
    return {int(n): sid for sid, n in rows}


def _resends(site: Site) -> int:
    ((count,),) = site.rows("select count(*) from outbox_emails where kind = 'statement_resend'")
    return int(count)


def _giver_of(site: Site, statement_id: str) -> str:
    ((giver,),) = site.rows("select giver_id::text from statements where id = %s", statement_id)
    return str(giver)


def test_a_giver_has_a_copy_of_their_own_statement_emailed(site: Site) -> None:
    ids = _statements(site)
    site.sign_in_giver(1)
    page = site.client.get(f"{site.base}/manage")
    assert f"/manage/statements/{ids[1]}/resend" in page.text
    answer = site.post(f"{site.base}/manage/statements/{ids[1]}/resend")
    assert answer.status_code == 303
    assert answer.headers["location"] == f"{site.base}/manage?resent=1"
    assert wording.STATEMENT_RESENT in site.client.get(answer.headers["location"]).text
    assert _resends(site) == 1
    entries = site.rows(
        "select actor_id, subject_id, data::jsonb ->> 'year' from audit_log"
        " where action = 'resend_statement'"
    )
    assert entries == [(_giver_of(site, ids[1]), ids[1], "2026")]
    sent = site.run_mail()
    assert sent.count("(statement_resend") == 1
    assert site.rows("select status from outbox_emails where kind = 'statement_resend'") == [
        ("sent",)
    ]


def test_another_givers_statement_is_not_found_and_sends_nothing(site: Site) -> None:
    ids = _statements(site)
    site.sign_in_giver(1)
    assert site.post(f"{site.base}/manage/statements/{ids[2]}/resend").status_code == 404
    assert site.post(f"{site.base}/manage/statements/nonsense/resend").status_code == 404
    assert _resends(site) == 0
    assert site.rows("select 1 from audit_log where action = 'resend_statement'") == []


def test_signed_out_or_a_church_user_is_not_found(site: Site) -> None:
    ids = _statements(site)
    assert site.post(f"{site.base}/manage/statements/{ids[1]}/resend").status_code == 404
    site.sign_in_officer()
    assert site.post(f"{site.base}/manage/statements/{ids[1]}/resend").status_code == 404
    assert _resends(site) == 0


def test_a_giver_is_limited_to_three_copies_a_day(site: Site) -> None:
    """Fix-round-2 C3: a daily cap, as first intended (it was three an hour)."""
    ids = _statements(site)
    site.sign_in_giver(1)
    limit = RATE_LIMITS[LimitPurpose.STATEMENT_RESEND_PER_GIVER]
    assert (limit.max_hits, limit.window) == (3, timedelta(days=1))
    for _ in range(limit.max_hits):
        assert site.post(f"{site.base}/manage/statements/{ids[1]}/resend").status_code == 303
    assert site.post(f"{site.base}/manage/statements/{ids[1]}/resend").status_code == 429
    site.later(timedelta(hours=2))  # an hour window would have turned: a day's has not
    site.sign_in_giver(1)
    assert site.post(f"{site.base}/manage/statements/{ids[1]}/resend").status_code == 429
    assert _resends(site) == limit.max_hits


# --- The steward ---------------------------------------------------------------------------


def _look_up(steward: Site, giver_id: str) -> str:
    page = steward.post(
        f"{steward.base}/church/look-up", {"giver": giver_id, "reason": "giver_asked"}
    )
    assert page.status_code == 200, page.text
    return page.text


def test_the_steward_resends_from_the_logged_look_up(site: Site) -> None:
    ids = _statements(site)
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    steward.fresh_code()
    giver = _giver_of(site, ids[1])
    shown = _look_up(steward, giver)
    action = f"/church/look-up/{giver}/statements/{ids[1]}/resend"
    assert action in shown
    answer = steward.post(f"{site.base}{action}", {"reason": "resend_statement"})
    assert answer.status_code == 200
    assert wording.STATEMENT_RESENT in answer.text
    assert _resends(site) == 1
    assert site.audited("resend_statement") == [("done", "statement", ids[1], "resend_statement")]
    # The look-up itself came first and was logged.
    assert [row[0] for row in site.audited("look_up_giver")] == ["done"]


def test_the_steward_needs_a_reason_and_a_fresh_code(site: Site) -> None:
    ids = _statements(site)
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    giver = _giver_of(site, ids[1])
    action = f"{site.base}/church/look-up/{giver}/statements/{ids[1]}/resend"
    answer = steward.post(action, {"reason": "resend_statement"})
    assert answer.status_code == 303
    assert "/church/step-up" in answer.headers["location"]
    steward.fresh_code()
    assert steward.post(action, {"reason": "nonsense"}).status_code == 400
    assert _resends(site) == 0


def test_only_the_steward_may_resend_for_someone_else(site: Site) -> None:
    ids = _statements(site)
    site.sign_in_officer()
    site.step_up()
    giver = _giver_of(site, ids[1])
    action = f"{site.base}/church/look-up/{giver}/statements/{ids[1]}/resend"
    assert site.post(action, {"reason": "resend_statement"}).status_code == 403
    assert site.audited("resend_statement") == [
        ("denied:not_permitted", "statement", ids[1], "resend_statement")
    ]
    assert _resends(site) == 0


def test_a_statement_of_another_giver_or_a_bad_id_is_not_found(site: Site) -> None:
    ids = _statements(site)
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    steward.fresh_code()
    other = _giver_of(site, ids[2])
    base = f"{site.base}/church/look-up"
    form = {"reason": "resend_statement"}
    assert steward.post(f"{base}/{other}/statements/{ids[1]}/resend", form).status_code == 404
    assert steward.post(f"{base}/nonsense/statements/{ids[1]}/resend", form).status_code == 404
    assert _resends(site) == 0


def test_a_giver_with_no_statement_shows_none(site: Site) -> None:
    site.confirmed_gift(1)
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    steward.fresh_code()
    ((giver,),) = site.rows("select giver_id::text from gifts")
    assert "This giver has no statements yet." in _look_up(steward, str(giver))


def test_the_steward_is_limited_per_giver_too(site: Site) -> None:
    ids = _statements(site)
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    steward.fresh_code()
    giver = _giver_of(site, ids[1])
    action = f"{site.base}/church/look-up/{giver}/statements/{ids[1]}/resend"
    limit = RATE_LIMITS[LimitPurpose.STATEMENT_RESEND_PER_GIVER].max_hits
    for _ in range(limit):
        assert steward.post(action, {"reason": "resend_statement"}).status_code == 200
    assert steward.post(action, {"reason": "resend_statement"}).status_code == 429
    assert _resends(site) == limit


def test_the_steward_is_limited_per_steward(site: Site) -> None:
    site.confirmed_gift(1)
    for n in range(2, 9):
        site.confirmed_gift(n)
    site.stack.clock.set(datetime(2027, 1, 5, 12, tzinfo=UTC))
    with site.tx() as conn:
        site.stack.statements.issue_year(conn, 2026, vault=site.stack.vault, at=site.now())
    steward = site.person(60, Role.STEWARD)
    steward.later(SIGN_IN_CODE_STEP_UP)  # past the minute the sign-in code counts (fix A)
    steward.fresh_code()
    pairs = site.rows("select giver_id::text, id::text from statements")
    limit = RATE_LIMITS[LimitPurpose.STATEMENT_RESEND_PER_USER].max_hits
    codes = []
    for i in range(limit + 1):
        giver, statement = pairs[i % len(pairs)]
        action = f"{site.base}/church/look-up/{giver}/statements/{statement}/resend"
        codes.append(steward.post(action, {"reason": "resend_statement"}).status_code)
    assert codes[:limit] == [200] * limit
    assert codes[limit] == 429
