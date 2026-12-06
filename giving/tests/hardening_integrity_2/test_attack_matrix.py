# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item 4 of the integrity leftovers (``fix-integrity-2.md``): every integrity-protected
table, attacked the same ways by the program's database login (``giving_app``) and by the
database's owner, both WITHOUT the master keys:

* **update** each bound field of a row (``FIELDS``);
* **copy** a MAC (so a complete row) from another row of the same table, from another
  church, from another table;
* **insert** a new row, copying a complete row (MAC and all) under a new key.

Each attempt is either refused by the database (no grant, or a guard: the login cannot do
it at all) or, when the database lets it through, the program finds the row failing its
check: the daily check (``integrity.sweep``, run as the ``integrity`` job runs it) records it
in ``integrity_events`` and alerts every officer and the contact address. The record's
anchor is checked by the record's own verifier (``verify-audit``, the daily self-check).
Where the program uses the row (a session, a link, a role, an approval, a send, a gift), it
refuses it there too: those are the named tests of ``fix-integrity.md`` and ``test_policy_rows``.

Replaying a complete older row is item 5 (``test_state_anchor.py``); deletions are written
down in ``fix-integrity-2.md`` section 4 (several tested below)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from giving.audit.verify import Problem, verify_chain
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.integrity import events as integrity_events
from giving.integrity import rows
from giving.ops.upgrade import Upgraded
from giving.ops.upgrade import _lists as upgrade_lists
from tests.conftest import TestDatabase
from tests.fixtures.factories import insert_giver, user_email
from tests.fixtures.real_stack import ReadyChurch, ready_church
from tests.hardening_confirm.conftest import propose_new_account
from tests.hardening_integrity_2.conftest import second_officer, site, sweep_finds
from tests.web.support import Site

__all__ = ["site"]

pytestmark = pytest.mark.db

RAISE = {"threshold": "5", "signoffs": "1", "reviewer": ""}
LOWER = {"threshold": "3", "signoffs": "1", "reviewer": ""}


@dataclass(frozen=True)
class Table:
    """One protected table: its MAC column, the purpose its MAC is made for, how to pick the
    row attacked (``target``) and another of the same church (``other``), and its key."""

    name: str
    mac: str
    purpose: str
    target: str
    other: str
    key: str


T = {
    t.purpose: t
    for t in [
        Table("sessions", "row_mac", "session",
              "user_id = '{officer}' and revoked_at is null and stepped_up_at is not null",
              "user_id <> '{officer}' and revoked_at is null", "id"),
        Table("login_tokens", "row_mac", "login_token", "used_at is null",
              "used_at is not null", "id"),
        Table("stop_tokens", "row_mac", "stop_token", "recipient = 'contact'",
              "recipient <> 'contact'", "id"),
        Table("users", "row_mac", "user", "id = '{officer}'", "id <> '{officer}'", "id"),
        Table("user_roles", "row_mac", "user_role", "user_id = '{officer}'",
              "user_id <> '{officer}'", "user_id"),
        Table("tenant_settings", "contact_mac", "contact", "true", "false", "tenant_id"),
        Table("tenant_settings", "policy_mac", "policy", "true", "false", "tenant_id"),
        Table("church_changes", "proposal_mac", "change.proposed", "status = 'pending'",
              "status <> 'pending'", "id"),
        Table("church_changes", "applied_mac", "change.applied", "status = 'applied'", "false",
              "id"),
        Table("outbox_emails", "row_mac", "outbox", "status = 'queued'",
              "status <> 'queued'", "id"),
        Table("outbox_deliveries", "row_mac", "delivery",
              "outbox_id = (select min(outbox_id::text)::uuid from outbox_deliveries)",
              "outbox_id <> (select min(outbox_id::text)::uuid from outbox_deliveries)",
              "outbox_id"),
        Table("account_activations", "row_mac", "activation", "true", "false", "id"),
        Table("integrity_events", "row_mac", "set_aside", "true", "false", "id"),
        Table("policy_proposals", "proposal_mac", "policy.proposed", "status = 'pending'",
              "status <> 'pending'", "seq"),
        Table("policy_proposals", "decision_mac", "policy.decided", "status = 'withdrawn'",
              "false", "seq"),
        Table("accounts_before_0012", "row_mac", "listed.account", "true", "false",
              "account_id"),
        Table("sealed_before_0013", "row_mac", "listed.sealed", "true", "false", "row_ref"),
        Table("audit_rules_from", "row_mac", "record.rules", "true", "false", "tenant_id"),
    ]
}  # fmt: skip

FIELDS: list[tuple[str, str, str]] = [
    # (purpose, column, the new value as SQL). Every column the purpose's MAC binds.
    ("session", "token_hash", "sha256(token_hash)"),
    ("session", "subject_kind", "'giver', giver_id = (select id from givers limit 1),"
                                " user_id = null, code_confirmed_at = null, stepped_up_at = null"),
    ("session", "user_id", "(select id from users where id <> user_id limit 1)"),
    ("session", "created_at", "created_at - interval '1 minute'"),
    ("session", "expires_at", "expires_at + interval '30 days'"),
    ("session", "code_confirmed_at", "code_confirmed_at + interval '1 second'"),
    ("session", "stepped_up_at", "created_at + interval '1 second'"),
    ("login_token", "token_hash", "sha256(token_hash)"),
    ("login_token", "purpose", "'giver_sign_in', giver_id = (select id from givers limit 1),"
                               " user_id = null"),
    ("login_token", "user_id", "(select id from users where id <> user_id limit 1)"),
    ("login_token", "created_at", "created_at - interval '1 minute'"),
    ("login_token", "expires_at", "expires_at + interval '30 days'"),
    ("stop_token", "token_mac", "sha256(token_mac)"),
    ("stop_token", "change_id", "(select id from church_changes where id <> change_id"
                                " order by seq limit 1)"),
    ("stop_token", "recipient", "'{officer}'"),
    ("stop_token", "created_at", "created_at - interval '1 minute'"),
    ("user", "status", "'disabled'"),
    ("user_role", "role", "'steward'"),
    ("user_role", "granted_at", "granted_at - interval '1 minute'"),
    ("user_role", "granted_by", "user_id"),
    ("user_role", "effective_at", "effective_at - interval '1 minute'"),
    ("user_role", "user_id", "(select id from users where id <> user_id limit 1)"),
    ("contact", "profile", "jsonb_set(profile, '{{contact_email}}', '\"x@example.test\"')"),
    ("contact", "contact_change", "gen_random_uuid()"),
    ("policy", "policy", "jsonb_set(policy, '{{small_group_threshold}}', '4')"),
    ("policy", "policy_set_by", "'created'"),
    ("change.proposed", "mode", "'wait'"),
    ("change.proposed", "proposed_by", "(select id from users where id <> proposed_by limit 1)"),
    ("change.proposed", "proposed_session", "gen_random_uuid()"),
    ("change.proposed", "proposed_at", "proposed_at - interval '1 minute'"),
    ("change.proposed", "account_ref", "'acct_FAKEother'"),
    ("change.proposed", "from_account_id", "null"),
    ("change.proposed", "recipients", "'{{\"contact\":null,\"officers\":[]}}'"),
    ("change.applied", "applied_at", "applied_at - interval '1 minute'"),
    ("outbox", "kind", "'receipt'"),
    ("outbox", "template_version", "template_version || 'x'"),
    ("outbox", "dedupe_key", "dedupe_key || 'x'"),
    ("outbox", "recipient_sealed", "(select recipient_sealed from outbox_emails o2"
                                   " where o2.id <> outbox_emails.id order by id limit 1)"),
    ("outbox", "params_sealed", "(select params_sealed from outbox_emails o2"
                                " where o2.id <> outbox_emails.id order by id limit 1)"),
    ("delivery", "sent_at", "sent_at - interval '1 minute'"),
    ("activation", "account_ref", "'acct_FAKEother'"),
    ("activation", "activated_at", "activated_at - interval '1 minute'"),
    ("activation", "change_id", "(select id from church_changes where id <> change_id"
                                " order by seq limit 1)"),
    ("set_aside", "ref", "'users.' || md5(ref)"),
    ("set_aside", "purpose", "'session'"),
    ("set_aside", "seen_at", "seen_at - interval '1 minute'"),
    ("policy.proposed", "policy", "jsonb_set(policy, '{{small_group_threshold}}', '4')"),
    ("policy.proposed", "base_hash", "repeat('0', 64)"),
    ("policy.proposed", "expires_at", "expires_at + interval '1 day'"),
    ("policy.proposed", "proposed_at", "proposed_at - interval '1 minute'"),
    ("policy.proposed", "proposed_session", "gen_random_uuid()"),
    ("policy.proposed", "proposed_by", "(select id from users where id <> proposed_by limit 1)"),
    ("policy.decided", "decided_at", "decided_at - interval '1 minute'"),
    ("policy.decided", "decided_session", "gen_random_uuid()"),
    ("policy.decided", "decided_by", "(select id from users where id <> decided_by limit 1)"),
    ("listed.account", "account_ref", "'acct_FAKEother'"),
    ("listed.sealed", "digest", "sha256(digest)"),
    ("record.rules", "from_seq", "from_seq + 1"),
]  # fmt: skip


@dataclass
class World:
    site: Site
    other: ReadyChurch
    db: TestDatabase

    @property
    def officer(self) -> str:
        return str(self.site.church.officer)


def _world(site: Site, test_db: TestDatabase) -> World:
    """One church with a row in every protected table (and another of most), and another
    church."""
    second = second_officer(site)  # a second user, role and session
    del second
    site.sign_in_officer()
    site.step_up()
    assert site.post(f"{site.base}/church/settings/policy", RAISE).status_code == 303
    for _ in range(2):  # a withdrawn proposal and a pending one
        assert site.post(f"{site.base}/church/settings/policy", LOWER).status_code == 200
        ((seq,),) = site.rows("select max(seq) from policy_proposals where status = 'pending'")
        if not site.rows("select 1 from policy_proposals where status = 'withdrawn'"):
            with site.tx() as conn:
                site.stack.church_admin.withdraw_policy(
                    conn, site.church.officer_principal(), int(seq), at=site.now()
                )
    propose_new_account(site)  # a pending change, its stop links and alerts
    site.run_mail()  # deliveries
    # A sign-in link not used (the officer's own sign-in used one).
    n = int(site.church.slug.rsplit("-", 1)[1])
    site.post(f"{site.base}/church/sign-in", {"email": user_email(n)})
    site.run_mail()
    with site.tx() as conn:  # one more alert, still queued
        site.stack.outbox(
            conn, kind=TemplateKind.OFFICER_ALERT,
            recipient=Recipient(RecipientKind.OFFICERS_AND_CONTACT),
            params={"alert": "policy_changed", "subject_id": str(site.church.tenant_id),
                    "day": site.now().date().isoformat()},
            vault=site.stack.vault, at=site.now(),
        )  # fmt: skip
    with site.tx() as conn:  # a giver, and an integrity event the program recorded
        insert_giver(conn, site.church.tenant_id, site.stack.clock)
        bound = rows.user(uuid.uuid4(), status="nothing")
        integrity_events.hostile(conn, site.church.tenant_id, bound, vault=site.stack.vault,
                                 at=site.now(), alert=lambda c, s: None)  # fmt: skip
    with psycopg.Connection.connect(test_db.owner_url, autocommit=True) as owner:
        owner.execute("select set_config('app.tenant_id', %s, false)",
                      (str(site.church.tenant_id),))  # fmt: skip
        owner.execute(
            "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
            " select tenant_id, id, account_ref from provider_accounts where id = %s",
            (site.church.account_id,),
        )
        owner.execute(
            "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)"
            " values (%s, 'users', 'identity_sealed', %s, sha256('x'::bytea))",
            (site.church.tenant_id, str(site.church.officer)),
        )
        owner.execute("insert into audit_rules_from (tenant_id, from_seq) values (%s, 1)",
                      (site.church.tenant_id,))  # fmt: skip
    with site.tx() as conn:
        upgrade_lists(conn, site.church.tenant_id, site.stack.vault, site.now(), Upgraded())
    site.later(timedelta(seconds=1))
    assert sweep_finds(site) == []
    return World(site=site, other=ready_church(site.stack), db=test_db)


@pytest.fixture
def world(site: Site, test_db: TestDatabase) -> World:
    return _world(site, test_db)


@contextmanager
def _as(world: World, login: str) -> Iterator[Any]:
    """A connection of ``login`` in the church: ``giving_app`` (its grants and every guard
    hold) or the owner (who may switch its own tables' triggers off, and does)."""
    url = world.db.app_url if login == "giving_app" else world.db.owner_url
    with psycopg.Connection.connect(url, autocommit=True) as conn:
        conn.execute("select set_config('app.tenant_id', %s, false),"
                     " set_config('app.scope', 'tenant', false)",
                     (str(world.site.church.tenant_id),))  # fmt: skip
        yield conn


def _attempt(world: World, login: str, table: Table, sql: str, args: tuple[Any, ...] = ()) -> bool:
    """Run one write as ``login``. ``False``: the database refused it (no grant, a guard, a
    constraint). The owner switches the table's own triggers off first, as it may."""
    with _as(world, login) as conn:
        try:
            with conn.transaction():
                if login == "owner":
                    conn.execute(f"alter table {table.name} disable trigger user")
                done = conn.execute(sql, args).rowcount
                if login == "owner":
                    conn.execute(f"alter table {table.name} enable trigger user")
        except psycopg.Error:
            return False
    assert done >= 1, sql  # a write that matched no row proves nothing
    return True


def _found(world: World, table: Table) -> None:
    """The program finds the row failing its check: recorded and alerted."""
    site = world.site
    assert table.purpose in sweep_finds(site)
    assert table.purpose in {str(p) for (p,) in site.rows("select purpose from integrity_events")}
    ((alerts,),) = site.rows(
        "select count(*) from outbox_emails"
        " where dedupe_key like 'officer_alert:integrity_failed:%%'"
    )
    assert alerts > 0


def _where(table: Table, world: World, which: str) -> str:
    return getattr(table, which).format(officer=world.officer)


LOGINS = ["giving_app", "owner"]


@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize(
    ("purpose", "column", "value"), FIELDS, ids=[f"{p}-{c}" for p, c, _ in FIELDS]
)
def test_a_bound_field_changed_is_refused_or_found(
    world: World, login: str, purpose: str, column: str, value: str
) -> None:
    table = T[purpose]
    sql = (
        f"update {table.name} set {column} = {value.format(officer=world.officer)}"  # noqa: S608
        f" where {_where(table, world, 'target')}"
    )
    if _attempt(world, login, table, sql):
        _found(world, table)


@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize("source", ["another row", "another church", "another table"])
@pytest.mark.parametrize("purpose", sorted(T))
def test_a_mac_copied_from_elsewhere_is_refused_or_found(
    world: World, login: str, source: str, purpose: str
) -> None:
    table = T[purpose]
    if source == "another row":
        if table.other == "false":
            pytest.skip("one row of this table per church: see another church")
        mac = world.site.rows(
            f"select {table.mac} from {table.name} where {_where(table, world, 'other')}"  # noqa: S608
            f" and {table.mac} is not null limit 1"
        )[0][0]
    elif source == "another church":
        with world.site.tx(world.other.tenant_id) as conn:
            found = conn.execute(
                f"select {table.mac} from {table.name} where {table.mac} is not null limit 1"  # noqa: S608
            ).fetchone()
        if found is None:
            pytest.skip("the other church has no such row: see another row")
        mac = found[0]
    else:
        source_table = "users" if table.name != "users" else "sessions"
        mac = world.site.rows(
            f"select row_mac from {source_table} where row_mac is not null limit 1"  # noqa: S608
        )[0][0]
    sql = (
        f"update {table.name} set {table.mac} = %s"  # noqa: S608
        f" where {_where(table, world, 'target')}"
    )
    if _attempt(world, login, table, sql, (mac,)):
        _found(world, table)


INSERTABLE = {
    # purpose: (columns copied, key column, a new key as SQL)
    "session": ("tenant_id, token_hash, subject_kind, giver_id, user_id, created_at,"
                " expires_at, last_seen_at, stepped_up_at, code_confirmed_at, row_mac", "id",
                "gen_random_uuid()"),
    "login_token": ("tenant_id, token_hash, purpose, giver_id, user_id, created_at, expires_at,"
                    " row_mac", "id", "gen_random_uuid()"),
    "stop_token": ("tenant_id, token_mac, change_id, recipient, created_at, row_mac", "id",
                   "gen_random_uuid()"),
    "outbox": ("tenant_id, kind, template_version, recipient_sealed, params_sealed, status,"
               " send_after, tries, created_at, row_mac", "dedupe_key", "dedupe_key || ':copy'"),
    "activation": ("tenant_id, account_id, change_id, account_ref, activated_at, created_at,"
                   " row_mac", "id", "gen_random_uuid()"),
    "set_aside": ("tenant_id, purpose, seen_at, row_mac", "ref", "'users.' || md5(ref)"),
}  # fmt: skip


@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize("purpose", sorted(INSERTABLE))
def test_a_complete_row_copied_under_a_new_key_is_refused_or_found(
    world: World, login: str, purpose: str
) -> None:
    """A complete row, MAC and all, inserted again under a new key (the tables whose rows the
    program's login may insert; for the others the database refuses the login, and the owner's
    copy is a changed key, ``test_a_bound_field_changed``)."""
    table = T[purpose]
    columns, key, new_key = INSERTABLE[purpose]
    extra = f", {key}" if key != "id" else ", id"
    sql = (
        f"insert into {table.name} ({columns}{extra})"  # noqa: S608
        f" select {columns}, {new_key} from {table.name}"
        f" where {_where(table, world, 'target')} limit 1"
    )
    if _attempt(world, login, table, sql):
        _found(world, table)


# --- The record's anchor: checked by the record's verifier ----------------------------------


@pytest.mark.parametrize("login", LOGINS)
@pytest.mark.parametrize(
    "change",
    ["seq = seq - 1", "entry_hash = sha256(entry_hash)", "mac_count = mac_count + 1",
     "row_mac = (select row_mac from users limit 1)"],
)  # fmt: skip
def test_the_anchor_changed_or_given_another_mac_fails_the_record(
    world: World, login: str, change: str
) -> None:
    table = Table("audit_anchors", "row_mac", "anchor", "true", "false", "tenant_id")
    if _attempt(world, login, table, f"update audit_anchors set {change}"):  # noqa: S608
        with world.site.tx() as conn:
            found = verify_chain(conn, tenant_id=world.site.church.tenant_id,
                                 vault=world.site.stack.vault)  # fmt: skip
        assert found.problem in {Problem.ANCHOR_BAD, Problem.ANCHOR_CUT, Problem.MACS_FEWER}


# --- Deletions the program detects -----------------------------------------------------------


def test_an_email_with_a_delivery_cannot_be_deleted(world: World) -> None:
    """The delivery names its email by a foreign key, which the owner's switching off its
    own triggers leaves in place: the database refuses."""
    assert not _attempt(world, "owner", T["outbox"], "delete from outbox_emails where id ="
                        " (select outbox_id from outbox_deliveries limit 1)")  # fmt: skip


def test_a_deleted_anchor_fails_the_record(world: World) -> None:
    table = Table("audit_anchors", "row_mac", "anchor", "true", "false", "tenant_id")
    assert _attempt(world, "owner", table, "delete from audit_anchors")
    with world.site.tx() as conn:
        found = verify_chain(conn, tenant_id=world.site.church.tenant_id,
                             vault=world.site.stack.vault)  # fmt: skip
    assert found.problem is Problem.ANCHOR_LOST


def test_a_deleted_integrity_event_is_recorded_and_alerted_again(world: World) -> None:
    site = world.site
    assert _attempt(world, "owner", T["user"], "update users set status = 'disabled'"  # noqa: S608
                    f" where id = '{world.officer}'")  # fmt: skip
    _found(world, T["user"])
    ((before,),) = site.rows("select count(*) from outbox_emails where dedupe_key like"
                             " 'officer_alert:integrity_failed:%%'")  # fmt: skip
    assert _attempt(world, "owner", T["set_aside"], "delete from integrity_events")
    assert "user" in sweep_finds(site)
    ((after,),) = site.rows("select count(*) from outbox_emails where dedupe_key like"
                            " 'officer_alert:integrity_failed:%%'")  # fmt: skip
    assert after > before


def test_a_deleted_starting_point_exempts_nothing(world: World) -> None:
    """Without its row, a church's record needs a MAC on every entry from the first: an
    older church's record then fails (found), a newer one's is unchanged."""
    assert _attempt(world, "owner", T["record.rules"], "delete from audit_rules_from")
    with world.site.tx() as conn:
        assert verify_chain(conn, tenant_id=world.site.church.tenant_id,
                            vault=world.site.stack.vault).ok  # fmt: skip
