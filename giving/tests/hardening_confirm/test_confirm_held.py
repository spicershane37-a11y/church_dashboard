# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM: attacks on the fixes that were tried by another route and HELD (collected).

* the receipt's claim links: used at another church, used twice, the other answer's MAC, a
  made-up MAC; the page names no amount;
* the program's own login cannot write roles, changes, the contact address, the policy, the
  practice/real mark, the master-key checks or the MACs, nor make an account active."""

from __future__ import annotations

import re

import psycopg
import pytest

from giving.contracts.email import ClaimLink, claim_mac
from giving.contracts.provider import MethodKind
from tests.fixtures.real_stack import ready_church
from tests.web.support import Site, browser, csrf_of

pytestmark = pytest.mark.db


def _outsider_gift(site: Site) -> tuple[str, str]:
    answer = site.give(5, name="Someone Else FAKE", amount="12.34")
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref.group(1))
    site.client.get(f"{site.base}/give/return/{gift}")
    ((claim,),) = site.rows("select id::text from gift_claims where gift_id = %s", gift)
    return str(gift), str(claim)


def test_claim_links_answer_only_their_own_claim_once_at_their_own_church(site: Site) -> None:
    _, claim = _outsider_gift(site)
    other = ready_church(site.stack)
    tenant = site.church.tenant_id
    good = claim_mac(site.stack.vault, tenant, claim, ClaimLink.NOT_MINE)
    wrong_answer = claim_mac(site.stack.vault, tenant, claim, ClaimLink.CONFIRM)
    other_church = claim_mac(site.stack.vault, other.tenant_id, claim, ClaimLink.NOT_MINE)
    reader = browser(site.app, ("203.0.113.240", 1))
    for path in (
        f"/c/{other.slug}/claim/{claim}/not-mine/{good}",  # another church's address
        f"/c/{other.slug}/claim/{claim}/not-mine/{other_church}",
        f"{site.base}/claim/{claim}/not-mine/{wrong_answer}",  # the other answer's MAC
        f"{site.base}/claim/{claim}/not-mine/{'0' * len(good)}",
    ):
        assert reader.get(path).status_code == 404, path
    link = f"{site.base}/claim/{claim}/not-mine/{good}"
    page = reader.get(link)
    assert page.status_code == 200
    assert "12.34" not in page.text
    assert "$" not in page.text
    assert reader.post(link, data={"csrf": csrf_of(page)}).status_code == 200
    confirm = f"{site.base}/claim/{claim}/confirm/{wrong_answer}"
    again = reader.get(confirm)
    assert 'method="post"' not in again.text  # answered: nothing to press
    assert site.rows("select status from gift_claims where id = %s", claim) == [("not_mine",)]


@pytest.mark.parametrize(
    "statement",
    [
        "update user_roles set effective_at = effective_at - interval '30 days'",
        "insert into church_changes (tenant_id, seq, kind, mode, proposed_at, expires_at,"
        " payload) values (app_tenant_id(), 1, 'contact_email', 'wait', now(),"
        " now() + interval '1 day', '{\"contact_email\": \"x@example.test\"}')",
        "update tenant_settings set profile = jsonb_set(profile, '{contact_email}',"
        " '\"attacker@example.test\"')",
        "update tenant_settings set profile = profile - 'contact_email'",
        "update tenant_settings set policy = policy",
        "insert into provider_accounts (tenant_id, processor, mode, status)"
        " values (app_tenant_id(), 'fake', 'test', 'active')",
        "update provider_accounts set activated_at = now()",
        "delete from audit_macs",
        "update gift_claims set status = 'unconfirmed'",
    ],
)
def test_the_programs_login_cannot_write_round_the_rules(site: Site, statement: str) -> None:
    _outsider_gift(site)
    with site.tx() as conn:
        assert conn.execute("select profile ->> 'contact_email' from tenant_settings").fetchall()[
            0
        ][0]
        conn.execute(
            "update gift_claims set status = 'not_mine', decided_at = now(), decided_by = 'link'"
        )
    with site.tx() as conn, pytest.raises(psycopg.Error), conn.transaction():
        conn.execute(statement)


def test_the_programs_login_cannot_touch_the_practice_mark_or_key_checks(site: Site) -> None:
    from giving.db import service_tx

    for statement in (
        "update installation set mode = 'trial'",
        "delete from installation",
        "delete from master_key_checks",
    ):
        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            service_tx(site.stack.pool) as conn,
        ):
            conn.execute(statement)
