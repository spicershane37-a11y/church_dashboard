# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item 6 of the integrity leftovers (``fix-integrity-2.md``): the year-end statement's
"waiting for you" line, out of season, by the real statements job (CONFIRM-2 N5); and wrong,
used and expired stop tokens doing the same work (CONFIRM-2 X4), measured by what they do
(database statements, MAC operations), not by time."""

from __future__ import annotations

import io
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg import Connection

from giving.contracts.provider import MethodKind
from giving.db import tenant_tx
from giving.ops.cli import main
from giving.ops.jobs import issue_statements
from giving.tenancy import admin as admin_module
from tests.hardening_confirm.conftest import open_change, propose_new_account, stop_links
from tests.hardening_integrity_2.conftest import site
from tests.ops.conftest import Ops, ops
from tests.web.support import Site, services_of

__all__ = ["ops", "site"]

pytestmark = pytest.mark.db


def _paid(site: Site, n: int, **changes: str) -> str:
    answer = site.give(n, **changes)
    ref = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
    assert ref is not None, answer.text
    site.fake().complete_checkout(ref.group(1), method_kind=MethodKind.CARD)
    ((gift_id,),) = site.rows("select id::text from gifts where checkout_ref = %s", ref.group(1))
    site.client.get(f"{site.base}/give/return/{gift_id}")
    return str(gift_id)


def test_the_statements_job_in_january_says_which_gifts_wait(site: Site) -> None:
    """N5: the real job (``ops.jobs.issue_statements``), run with the clock in January, makes
    the statement whose email says which gifts wait for their giver's answer."""
    site.confirmed_gift(5)
    _paid(site, 5, amount="12.00")  # given signed out, never confirmed
    year = site.now().year
    site.stack.clock.set(datetime(year + 1, 1, 10, 15, 0, tzinfo=UTC))
    issue_statements(services_of(site.stack), site.church.tenant_id, site.now())
    mail = site.run_mail()
    assert "Waiting for you: 1 gift given using your email address" in mail


_POOL_HOUSEKEEPING = frozenset({"RESET ALL", "select pg_advisory_unlock_all()"})


def _stop_work(site: Site, token: str, monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """What ``stop_by_link`` does for one token: each database statement (by its text) and
    each MAC made or checked."""
    work: Counter[str] = Counter()
    execute = Connection.execute

    def counted_execute(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        text = " ".join(str(query).split())
        if text not in _POOL_HOUSEKEEPING:  # the pool's own, when a connection goes back
            work["sql:" + text[:60]] += 1
        return execute(self, query, *args, **kwargs)

    token_mac, checks = admin_module.token_mac, admin_module.integrity_rows.checks

    def counted_token_mac(*a: Any, **k: Any) -> Any:
        work["token_mac"] += 1
        return token_mac(*a, **k)

    def counted_checks(*a: Any, **k: Any) -> Any:
        work["row_mac_check"] += 1
        return checks(*a, **k)

    monkeypatch.setattr(admin_module, "token_mac", counted_token_mac)
    monkeypatch.setattr(admin_module.integrity_rows, "checks", counted_checks)
    monkeypatch.setattr(Connection, "execute", counted_execute)
    try:
        with site.tx() as conn:
            assert site.stack.church_admin.stop_by_link(conn, token, at=site.now()) is False
    finally:
        monkeypatch.undo()
    return work


def test_wrong_used_and_expired_stop_tokens_do_the_same_work(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.sign_in_officer()
    site.step_up()
    propose_new_account(site)
    open_change(site)
    site.run_mail()
    links = stop_links(site)
    used, expired = links["contact"][0], links[str(site.church.officer)][0]
    token_of = lambda link: link.rsplit("/", 1)[1]  # noqa: E731
    with site.tx() as conn:  # one used now
        assert site.stack.church_admin.stop_by_link(conn, token_of(used), at=site.now())
    site.later(timedelta(days=91))  # the other's 90 days are over

    wrong = _stop_work(site, "A" * 43, monkeypatch)
    assert _stop_work(site, token_of(used), monkeypatch) == wrong
    assert _stop_work(site, token_of(expired), monkeypatch) == wrong
    assert wrong["token_mac"] == 1
    assert wrong["row_mac_check"] == 2  # the stop row's (or a stand-in's) and the manifest's


# --- X8: retiring a master key ---------------------------------------------------------------


def test_retiring_the_lowest_master_key_says_what_ends_and_refuses_while_changes_are_open(
    ops: Ops,
) -> None:
    from giving.ops.compose import build_services
    from giving.vault import LocalKeyVault
    from tests.fixtures.real_stack import BASE_URL, ready_church

    both = ops.spec + "," + LocalKeyVault.generate_spec(2)
    s = build_services(
        pool=ops.services.pool, clock=ops.clock, vault=LocalKeyVault.from_spec(both),
        public_base_url=BASE_URL, mail_stream=ops.sent, fakes=ops.fakes,
    )  # fmt: skip
    church = ready_church(s)  # type: ignore[arg-type]
    quiet = ready_church(s)  # type: ignore[arg-type]  (no change open: not told)
    env = {**ops.env(), "GIVING_MASTER_KEYS": both}

    def run(*argv: str) -> tuple[int, str]:
        out = io.StringIO()
        return main(list(argv), env=env, out=out, clock=ops.clock), out.getvalue()

    assert run("retire-master-key", "2")[0] == 3  # the newest: refused
    assert run("retire-master-key", "3")[0] == 3  # not held: refused
    with tenant_tx(s.pool, church.tenant_id) as conn:
        s.church_admin.propose_contact(
            conn, church.officer_principal(), "board-new@example.test", at=ops.clock.now()
        )
    code, said = run("retire-master-key", "1")
    assert (code, "have a change open, whose stop links would end" in said) == (3, True), said
    code, said = run("retire-master-key", "1", "--force")
    assert code == 0, said
    assert f"{church.slug}: ends " in said
    assert "stop links; open changes: 1" in said
    assert f"{church.slug}: officers and contact address told" in said
    assert f"{quiet.slug}: officers and contact address told" not in said
    with tenant_tx(s.pool, church.tenant_id) as conn:
        ((told,),) = conn.execute(
            "select count(*) from outbox_emails where dedupe_key like"
            " 'officer_alert:stop_links_ended:%%'"
        ).fetchall()
    assert told == 2  # the officer and the contact address


def test_retiring_a_master_key_that_is_not_the_lowest_ends_no_link(ops: Ops) -> None:
    from giving.ops.compose import build_services
    from giving.vault import LocalKeyVault
    from tests.fixtures.real_stack import BASE_URL, ready_church

    three = ",".join([ops.spec, LocalKeyVault.generate_spec(2), LocalKeyVault.generate_spec(3)])
    s = build_services(
        pool=ops.services.pool, clock=ops.clock, vault=LocalKeyVault.from_spec(three),
        public_base_url=BASE_URL, mail_stream=ops.sent, fakes=ops.fakes,
    )  # fmt: skip
    ready_church(s)  # type: ignore[arg-type]  (its keys under version 3)
    out = io.StringIO()
    env = {**ops.env(), "GIVING_MASTER_KEYS": three}
    assert main(["retire-master-key", "2"], env=env, out=out, clock=ops.clock) == 0
    assert out.getvalue() == (
        "not the lowest version: no link or sign-in ends; remove it when ready\n"
    )


def test_a_master_key_still_wrapping_data_keys_is_not_retired(ops: Ops) -> None:
    from giving.vault import LocalKeyVault
    from tests.fixtures.real_stack import ready_church

    ready_church(ops.services)  # type: ignore[arg-type]  (its keys under version 1)
    env = {**ops.env(), "GIVING_MASTER_KEYS": ops.spec + "," + LocalKeyVault.generate_spec(2)}
    out = io.StringIO()
    assert main(["retire-master-key", "1"], env=env, out=out, clock=ops.clock) == 3
    assert "rewrap-keys" in out.getvalue()
    out = io.StringIO()
    assert main(["retire-master-key", "1"], env={**ops.env(), "GIVING_MASTER_KEYS": ops.spec},
                out=out, clock=ops.clock) == 3  # fmt: skip
