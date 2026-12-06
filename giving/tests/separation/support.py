# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two churches on one app for the separation tests (I2 items 4 and 5).

``two_churches(stack)`` makes church A with real records of every kind a route can name (a
giver's repeating gift and its gift, a statement, a payout and its lines, a fund, the
processor account, the officer, a sign-in token not yet used), and church B with a signed-in
officer, steward and giver of its own. ``snapshot(site)`` is a fingerprint of every
church-owned table as church A's own transaction sees it, to prove a request changed nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from giving.contracts.authz import Role
from giving.contracts.email import ClaimLink, claim_mac, invite_cancel_mac
from giving.contracts.provider import MethodKind
from giving.db import service_tx
from giving.ops.jobs import JobRunner
from tests.e2e.support import own_address
from tests.fixtures.real_stack import RealStack, ready_church
from tests.web.support import Site, browser, make_site, services_of

CHURCH_TABLES_SQL = (
    "select c.table_name from information_schema.columns c"
    " join information_schema.tables t on t.table_name = c.table_name"
    " and t.table_schema = c.table_schema"
    " where c.table_schema = 'public' and c.column_name = 'tenant_id'"
    " and t.table_type = 'BASE TABLE' order by 1"
)


def other_site(site: Site, address: tuple[str, int]) -> Site:
    """Another ready church on the same app and stack, with a browser of its own."""
    church = ready_church(site.stack)
    with site.tx(church.tenant_id) as conn:
        fund = site.stack.ledger.create_fund(conn, name="General Fund", description=None,
                                             at=site.now())  # fmt: skip
    return Site(stack=site.stack, church=church, fund_id=fund, app=site.app,
                client=browser(site.app, address))  # fmt: skip


def same_browser(site: Site, address: tuple[str, int]) -> Site:
    """The same church in a new browser (no cookies)."""
    return Site(stack=site.stack, church=site.church, fund_id=site.fund_id, app=site.app,
                client=browser(site.app, address))  # fmt: skip


def monthly_gift(site: Site, n: int, kind: MethodKind = MethodKind.CARD) -> tuple[str, str]:
    answer = site.give(n, frequency="monthly", method=kind.value)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None
    site.fake().complete_checkout(ref.group(1), method_kind=kind)
    ((gift_id, schedule_id),) = site.rows(
        "select id::text, schedule_id::text from gifts where checkout_ref = %s", ref.group(1)
    )
    assert "Thank you" in site.client.get(f"{site.base}/give/return/{gift_id}").text
    return gift_id, schedule_id


@dataclass
class ChurchA:
    site: Site
    ids: dict[str, str]


@dataclass
class ChurchB:
    officer: Site
    steward: Site
    giver: Site


def snapshot(site: Site, *, skip: frozenset[str] = frozenset()) -> dict[str, str]:
    """Every church-owned table of ``site``'s church as a fingerprint (row security shows only
    that church's rows in its own transaction)."""
    with service_tx(site.stack.pool) as conn:
        tables = [r[0] for r in conn.execute(CHURCH_TABLES_SQL).fetchall()]
    found = {}
    with site.tx() as conn:
        for table in tables:
            if table in skip:
                continue
            ((digest,),) = conn.execute(
                f"select md5(coalesce(string_agg(t::text, '|' order by t::text), ''))"  # noqa: S608 - names from the catalogue
                f" from {table} t"
            ).fetchall()
            found[table] = str(digest)
    return found


def two_churches(stack: RealStack) -> tuple[ChurchA, ChurchB]:
    stack.clock.set(datetime(2026, 12, 10, 17, tzinfo=UTC))
    a = make_site(stack)
    a.client = browser(a.app, own_address())
    gift_id, schedule_id = monthly_gift(a, 1)
    # R3 F6: giver 1 says the monthly gift is theirs (in a browser of their own), so it is on
    # their statement; giver 2's gift below stays unconfirmed, and its claim is A's to probe.
    replace(a, client=browser(a.app, ("203.0.113.250", 1))).confirm_gifts(1)
    a.paid_gift(2)
    a.paid_gift(3)
    # A new year: last year's statements are made by the real job.
    stack.clock.set(datetime(2027, 1, 6, 17, tzinfo=UTC))
    runner = JobRunner(services_of(stack))
    assert runner.run("statements_year", only=a.church.tenant_id).ok
    payout = a.payout()
    ((statement,),) = a.rows("select id::text from statements where giver_id ="
                             " (select giver_id from gifts where id = %s)", gift_id)  # fmt: skip
    ((line,),) = a.rows("select id::text from payout_lines where payout_id = %s limit 1", payout)
    ((giver,),) = a.rows("select giver_id::text from gifts where id = %s", gift_id)
    ((method,),) = a.rows("select payment_method_id::text from schedules where id = %s",
                          schedule_id)  # fmt: skip
    # A pending policy change of A (one officer proposed turning the reviewer on).
    with a.tx() as conn:
        policy = stack.tenancy.get_policy(conn)
        proposal = stack.church_admin.propose_policy(
            conn, a.church.officer_principal(), replace(policy, reviewer_enabled=True),
            at=a.now(),
        )  # fmt: skip
        # Hardening fix A: a pending change of A's contact address, and the proof a link
        # to cancel an officer the operator added would carry for A's officer.
        change = stack.church_admin.propose_contact(
            conn, a.church.officer_principal(), "office-moved@example.test", at=a.now()
        )
    proof = invite_cancel_mac(stack.vault, a.church.tenant_id, str(a.church.officer))
    # R3 F6: A's monthly gift is attached to its address as unconfirmed; its receipt's link.
    ((claim,),) = a.rows("select id::text from gift_claims where status = 'unconfirmed' limit 1")
    mac = claim_mac(stack.vault, a.church.tenant_id, str(claim), ClaimLink.CONFIRM)
    ((attempt,),) = a.rows("select id::text from gift_attempts where gift_id = %s limit 1", gift_id)
    # A sign-in link of A's giver, not used.
    a.post(f"{a.base}/sign-in", {"email": "giver001@example.test"})
    token = a.last_link().rsplit("/", 1)[1]
    ids = {
        "slug": a.church.slug,
        "tenant_id": str(a.church.tenant_id),
        "account_id": str(a.church.account_id),
        "account": str(a.church.account_id),
        "reference": gift_id,
        "schedule": schedule_id,
        "statement": statement,
        "token": token,
        "fund": str(a.fund_id),
        "payout": payout,
        "item": line,
        "line": line,
        "person": str(a.church.officer),
        "giver": giver,
        "method": method,
        "seq": str(proposal.seq),
        "attempt": attempt,
        "change": str(change.id),
        "proof": proof,
        "claim": str(claim),
        "mac": mac,
    }
    # Church B: an officer (fresh code), a steward (fresh code) and a giver, all signed in.
    officer = other_site(a, ("198.51.100.61", 1))
    officer.paid_gift(1)
    steward = officer.person(62, Role.STEWARD)  # granted, and 24 hours pass (decision 16)
    steward.fresh_code()
    officer.sign_in_officer()
    officer.step_up()
    giver = same_browser(officer, ("198.51.100.63", 1))
    giver.sign_in_giver(1)
    return ChurchA(site=a, ids=ids), ChurchB(officer=officer, steward=steward, giver=giver)


def comparable(answer: Any) -> tuple[int, str, dict[str, str]]:
    """A response as the separation tests compare it: status, body and headers, without the
    request id (random per request)."""
    headers = {k: v for k, v in answer.headers.items() if k.lower() != "x-request-id"}
    return answer.status_code, answer.text, headers


def later(site: Site, delta: timedelta) -> None:
    site.later(delta)
