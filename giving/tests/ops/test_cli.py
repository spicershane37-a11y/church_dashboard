# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's command line (``ops.cli``, ``ops.commands``): each command does its work,
writes ``operator.access`` to the church's own log, prints plain ids and counts (never a
name, an address or a secret), and ends with the documented exit code."""

from __future__ import annotations

import io
import json
import os
import secrets
import stat
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from giving.audit.verify import Problem, Verification
from giving.contracts.stuck import StuckKind
from giving.core.clock import Clock
from giving.db import service_tx, tenant_tx
from giving.db.bootstrap import drop_database
from giving.db.migrate import MIGRATIONS_DIR
from giving.db.stuck import stuck_items
from giving.integrity.users import seal_contact
from giving.ops import cli, commands
from giving.ops.cli import EXIT_OK, EXIT_PROBLEMS, EXIT_REFUSED, EXIT_USAGE, main
from giving.ops.compose import Services
from giving.ops.health import Health
from giving.ops.jobs import JobRunner
from giving.ops.settings import Settings
from giving.vault import LocalKeyVault
from tests.conftest import admin_connect
from tests.fixtures.factories import (
    church_name,
    fake_sealed,
    next_church_number,
    resigned_state,
    user_email,
    user_name,
)
from tests.fixtures.real_stack import ReadyChurch, ready_church
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db


def run(ops: Ops, *argv: str, **env: str) -> tuple[int, str]:
    out = io.StringIO()

    def connector(settings: Settings, clock: Clock, stack: ExitStack) -> Services:
        return ops.services

    code = main(list(argv), env=ops.env(**env), out=out, clock=ops.clock, connector=connector)
    return code, out.getvalue()


def _church(ops: Ops) -> ReadyChurch:
    return ready_church(ops.services)  # type: ignore[arg-type]


def _entries(ops: Ops, tid: object) -> list[tuple[str, str, dict[str, Any]]]:
    with tenant_tx(ops.services.pool, tid) as conn:  # type: ignore[arg-type]
        rows = conn.execute("select action, actor_kind, data from audit_log order by seq")
        return [(a, k, json.loads(d)) for a, k, d in rows.fetchall()]


def test_help_and_bad_commands(ops: Ops) -> None:
    assert run(ops, "--help")[0] == EXIT_OK
    assert run(ops, "no-such-command")[0] == EXIT_USAGE
    assert run(ops, "switch", "global", "mail", "off")[0] == EXIT_USAGE  # no reason


def test_bad_settings_stop_every_command_before_it_starts(ops: Ops) -> None:
    code, text = run(ops, "status", GIVING_MASTER_KEYS="")
    assert code == EXIT_USAGE
    assert text == "error: GIVING_MASTER_KEYS is required\n"


def test_migrate_needs_the_owner_login_and_applies_nothing_twice(ops: Ops) -> None:
    assert run(ops, "migrate") == (EXIT_OK, "applied: none\n")
    env = {k: v for k, v in ops.env().items() if k != "GIVING_OWNER_DATABASE_URL"}
    out = io.StringIO()
    assert main(["migrate"], env=env, out=out, clock=ops.clock) == EXIT_USAGE
    assert "GIVING_OWNER_DATABASE_URL is required" in out.getvalue()


def test_a_church_is_created_and_its_first_officer_invited(ops: Ops) -> None:
    n = next_church_number()
    slug = f"test-church-{n:03d}"
    contact = ("--contact-email", "board-fake@example.test")
    code, text = run(
        ops, "create-church", slug, "--name", church_name(n),
        "--time-zone", "America/Chicago", *contact,
        GIVING_OPERATOR_EMAIL="operator-fake@example.test",
    )  # fmt: skip
    assert code == EXIT_OK
    tid = commands.church_by_slug(ops.services, slug).id
    assert text.startswith(f"church: {tid}\nslug: {slug}\nstatus: pending\ncontact address: set")
    code, text = run(
        ops, "invite-officer", slug, "--name", user_name(n),
        "--email", user_email(n),
    )  # fmt: skip
    assert code == EXIT_OK
    assert user_email(n) not in text
    assert user_name(n) not in text
    actions = [(a, k, d.get("command")) for a, k, d in _entries(ops, tid)]
    assert actions == [
        ("operator.access", "operator", "create_church"),
        ("role.granted", "operator", None),
        ("operator.access", "operator", "invite_officer"),
    ]
    assert run(ops, "create-church", slug, "--name", church_name(n),
               "--time-zone", "America/Chicago", *contact,
               GIVING_OPERATOR_EMAIL="operator-fake@example.test")[0] == EXIT_REFUSED  # fmt: skip
    # Without the operator's own address the command refuses to run (CONFIRM N6).
    assert run(ops, "create-church", "other-church", "--name", church_name(n),
               "--time-zone", "America/Chicago", *contact)[0] == EXIT_USAGE  # fmt: skip


def test_an_unknown_church_is_refused(ops: Ops) -> None:
    assert run(ops, "rotate-key", "no-such-church") == (
        EXIT_REFUSED, "refused: no church has that address\n",
    )  # fmt: skip


def test_a_seal_key_rotation_reseals_everything_and_can_be_resumed(ops: Ops) -> None:
    church = _church(ops)
    code, text = run(ops, "rotate-key", church.slug)
    assert code == EXIT_OK
    assert text.endswith("seal key version: 2\nvalues left under older keys: 0\n")
    assert run(ops, "rotate-key", church.slug, "--resume")[1].endswith(
        "seal key version: 2\nvalues left under older keys: 0\n"
    )
    commands_run = [d["command"] for a, _, d in _entries(ops, church.tenant_id)
                    if a == "operator.access"]  # fmt: skip
    # A resume opens no new key, but reads and re-seals every value: recorded (CONFIRM N10).
    assert commands_run == ["rotate_seal_key", "rotate_seal_key_resume"]


def test_values_no_resealer_covers_are_listed(ops: Ops) -> None:
    church = _church(ops)
    services = ops.services.__class__(**{**vars(ops.services), "resealers": ()})

    def connector(settings: Settings, clock: Clock, stack: ExitStack) -> Services:
        return services

    out = io.StringIO()
    code = main(["rotate-key", church.slug], env=ops.env(), out=out, clock=ops.clock,
                connector=connector)  # fmt: skip
    assert code == EXIT_OK
    assert "left under an older key: users.identity_sealed:" in out.getvalue()
    assert "values left under older keys: 0" not in out.getvalue()


def test_the_index_key_and_master_key_commands(ops: Ops) -> None:
    church = _church(ops)
    assert run(ops, "rotate-index-key", church.slug) == (EXIT_OK, "index key version: 2\n")
    assert run(ops, "rewrap-keys", church.slug) == (EXIT_OK, "keys re-wrapped: 0\n")
    commands_run = [d["command"] for a, _, d in _entries(ops, church.tenant_id)
                    if a == "operator.access"]  # fmt: skip
    assert commands_run == ["rotate_index_key", "rewrap_keys"]


def test_the_audit_chain_of_one_church_or_all(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    one, other = _church(ops), _church(ops)
    code, text = run(ops, "verify-audit")
    assert code == EXIT_OK
    assert f"{one.slug}: ok," in text
    assert f"{other.slug}: ok," in text
    assert "keyed MACs right through entry 0" not in text  # the program MACs what it writes
    code, text = run(ops, "verify-audit", one.slug)
    assert code == EXIT_OK
    assert other.slug not in text
    broken = Verification(checked=2, head=None, problem=Problem.LINK, bad_seq=3, sealed_through=1)
    monkeypatch.setattr(commands, "verify_chain", lambda conn, **kw: broken)
    code, text = run(ops, "verify-audit", one.slug)
    assert code == EXIT_PROBLEMS
    assert text.startswith(
        f"{one.slug}: BROKEN at 3 (link), 2 entries checked, keyed MACs right through entry 1\n"
    )


def test_the_operator_resets_a_churchs_only_officer(ops: Ops) -> None:
    """Fix B item 7 (R4 finding 12): only with the identity check confirmed; the output
    says who was told, truthfully. Removal proof (fix-B.md): without the flag check the
    first call resets."""
    church = _church(ops)
    code, text = run(ops, "reset-authenticator", church.slug, str(church.officer))
    assert code == EXIT_REFUSED
    assert "confirm who is asking first" in text
    code, text = run(
        ops, "reset-authenticator", church.slug, str(church.officer), "--identity-confirmed"
    )
    assert code == EXIT_OK
    assert "reset: done" in text
    assert "told: the church's contact address" in text  # ready_church has one
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        status = conn.execute("select status from users where id = %s", (church.officer,))
        assert status.fetchone() == ("invited",)
    JobRunner(ops.services).run("outbox", only=church.tenant_id)
    sent = ops.sent.getvalue()
    assert "authenticator" in sent.lower()
    assert sent.count("To: ") >= 2  # the alert and the operator notice


def test_a_reset_with_no_contact_address_says_nobody_else_was_told(ops: Ops) -> None:
    church = _church(ops)
    # A church made with no contact address (fix A: once set, the program cannot empty it,
    # so the test takes it away as the owner, as a church that never had one).
    with psycopg.Connection.connect(ops.db.owner_url) as owner:
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(church.tenant_id),))
        owner.execute("update tenant_settings set profile = profile || '{\"contact_email\": null}'")
        # With the church's key, as the program would have signed a church that never had
        # one: its contact row's MAC and its manifest (fix-integrity-2).
        at = ops.clock.now()
        seal_contact(owner, church.tenant_id, None, set_by_change=None, vault=ops.services.vault,
                     at=at)  # fmt: skip
        resigned_state(owner, church.tenant_id, vault=ops.services.vault, at=at)
    code, text = run(
        ops, "reset-authenticator", church.slug, str(church.officer), "--identity-confirmed"
    )
    assert code == EXIT_OK, text
    assert "NOT told: the church has no contact address" in text
    assert "told: the church's contact address" not in text


def test_list_users_shows_ids_statuses_and_roles_never_names(ops: Ops) -> None:
    church = _church(ops)
    code, text = run(ops, "list-users", church.slug)
    assert code == EXIT_OK
    assert text.startswith(f"user {church.officer}: active, roles: officer, since ")
    number = int(church.slug.rsplit("-", 1)[1])
    assert user_name(number) not in text
    assert user_email(number) not in text
    commands_run = [d["command"] for a, _, d in _entries(ops, church.tenant_id)
                    if a == "operator.access"]  # fmt: skip
    assert commands_run == ["list_users"]


def test_jobs_run_one_at_a_time_or_all_that_are_due(ops: Ops) -> None:
    church = _church(ops)
    code, text = run(ops, "run-scheduler", church.slug)
    assert (code, text) == (EXIT_OK, "daily_run: ok, 1 churches, 0 failed, 0 skipped\n")
    assert run(ops, "run-job", "resolver")[0] == EXIT_OK
    code, text = run(ops, "run-due")
    assert code == EXIT_OK
    assert text.count(": ok,") == len(cli.JOBS) - 2  # daily_run and resolver ran just now
    assert run(ops, "run-due") == (EXIT_OK, "nothing due\n")
    code, text = run(ops, "jobs")
    assert code == EXIT_OK
    assert "OVERDUE" not in text
    assert text.count("\n") == len(cli.JOBS)


def test_a_failed_or_locked_job_exits_with_problems(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = _church(ops)
    report = cli.JobReport(job="outbox", failed=[(church.tenant_id, "conflict")],
                           service_failed="conflict")  # fmt: skip
    monkeypatch.setattr(cli.JobRunner, "run", lambda self, name, only=None: report)
    code, text = run(ops, "run-job", "outbox")
    assert code == EXIT_PROBLEMS
    assert f"failed: church {church.tenant_id}: conflict" in text
    assert "failed: service step: conflict" in text
    locked = cli.JobReport(job="outbox", locked=True)
    monkeypatch.setattr(cli.JobRunner, "run", lambda self, name, only=None: locked)
    assert run(ops, "run-job", "outbox") == (
        EXIT_PROBLEMS, "outbox: another runner has this job; nothing done\n",
    )  # fmt: skip


def test_checks_report_what_waits_for_a_person(ops: Ops) -> None:
    church = _church(ops)
    run(ops, "run-due")
    assert run(ops, "checks") == (EXIT_OK, f"{church.slug}: 0 findings [], 0 items set aside\n")
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        for _ in range(5):
            stuck_items.record_failure(conn, kind=StuckKind.PAYOUT, subject_id="po_FAKE1",
                                       error_code="x", at=ops.clock.now())  # fmt: skip
    ops.clock.advance(cli.JOBS[0].every * 3)
    code, text = run(ops, "checks")
    assert code == EXIT_PROBLEMS
    assert f"{church.slug}: 1 findings ['item_set_aside'], 1 items set aside" in text
    assert "job overdue: sign_in_queue" in text
    assert f"oldest item waiting: since {ops.clock.now() - cli.JOBS[0].every * 3}" in text


def test_status_health_and_the_switches(ops: Ops) -> None:
    church = _church(ops)
    assert run(ops, "status") == (
        EXIT_OK,
        "service: giving on, recurring on, mail on\n"
        f"{church.slug} (active): giving on, recurring on, mail on\n",
    )
    code, text = run(ops, "switch", "global", "giving", "off", "--reason", "incident")
    assert (code, text) == (EXIT_OK, "all_giving: OFF; recorded in 1 churches' logs\n")
    code, text = run(ops, "switch", "church", church.slug, "mail", "off")
    assert (code, text) == (EXIT_OK, f"{church.slug}: mail OFF; officers told\n")
    run(ops, "switch", "church", church.slug, "recurring", "off")
    run(ops, "switch", "church", church.slug, "giving", "off")
    assert run(ops, "status")[1] == (
        "service: giving OFF, recurring on, mail on\n"
        f"{church.slug} (active): giving OFF, recurring OFF, mail OFF\n"
    )
    code, text = run(ops, "switch", "global", "giving", "on", "--reason", "resolved")
    assert code == EXIT_OK
    run(ops, "switch", "global", "recurring", "off", "--reason", "test")
    run(ops, "switch", "global", "mail", "off", "--reason", "test")
    assert run(ops, "status")[1].startswith("service: giving on, recurring OFF, mail OFF\n")
    code, text = run(ops, "health")
    assert code == EXIT_PROBLEMS  # no job has run yet: every one is overdue (fix B item 5)
    assert text.startswith("ready: NO\ndatabase: ok\nmigrations: current\nfailing jobs: none\n")
    assert "oldest item waiting: none" in text
    assert run(ops, "run-due")[0] == EXIT_OK
    code, text = run(ops, "health")
    assert code == EXIT_OK
    assert text.startswith("ready: yes\ndatabase: ok\nmigrations: current\n")
    assert "overdue jobs: none\n" in text


def test_a_global_switch_not_recorded_everywhere_exits_with_problems(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    church = _church(ops)
    mail = cli.switches.GLOBAL_SWITCH[cli.switches.SwitchName.MAIL]
    change = cli.switches.GlobalChange(switch=mail, off=True, failed=[church.tenant_id])
    monkeypatch.setattr(cli.switches, "set_global", lambda *a, **k: change)
    code, text = run(ops, "switch", "global", "mail", "off", "--reason", "test")
    assert code == EXIT_PROBLEMS
    assert f"NOT recorded: church {church.tenant_id}" in text


def test_an_unready_program_says_so(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    down = Health(database=False, migrations_current=False)
    monkeypatch.setattr(cli, "check_health", lambda s: down)
    code, text = run(ops, "health")
    assert code == EXIT_PROBLEMS
    assert text.startswith("ready: NO\ndatabase: DOWN\nmigrations: NOT CURRENT\n")


def test_the_program_connects_by_itself_and_mail_never_reaches_the_terminal(
    ops: Ops, tmp_path: Path
) -> None:
    """The default connector: the real pool from the settings, emails to the mail file (or
    nowhere), never to the operator's terminal."""
    church = _church(ops)
    switches_off = io.StringIO()
    mail = tmp_path / "mail.txt"
    env = ops.env(GIVING_MAIL_FILE=str(mail))
    code = main(
        ["switch", "church", church.slug, "giving", "off"], env=env, out=switches_off,
        clock=ops.clock,
    )  # fmt: skip
    assert code == EXIT_OK
    out = io.StringIO()
    code = main(["run-job", "outbox", church.slug], env=ops.env(GIVING_MAIL_FILE=str(mail)),
                out=out, clock=ops.clock)  # fmt: skip
    assert code == EXIT_OK
    assert "outbox email" in mail.read_text(encoding="utf-8")
    assert "outbox email" not in out.getvalue()
    assert stat.S_IMODE(mail.stat().st_mode) == 0o600  # R4 finding 11
    assert main(["status"], env=ops.env(), out=io.StringIO(), clock=ops.clock) == EXIT_OK
    with service_tx(ops.services.pool) as conn:
        assert conn.execute("select count(*) from tenants").fetchone() == (1,)


def test_a_mail_file_others_can_read_is_refused_and_a_new_one_is_owner_only(
    ops: Ops, tmp_path: Path
) -> None:
    """R4 finding 11: the mail file holds sign-in links and receipts. Removal proof
    (fix-B.md): with ``open(path, "a")`` again, the new file is ``0644`` under umask 022."""
    old_umask = os.umask(0o022)
    try:
        fresh = tmp_path / "new-mail.txt"
        with cli.open_mail_file(str(fresh)) as stream:
            stream.write("x")
        assert stat.S_IMODE(fresh.stat().st_mode) == 0o600
        shared = tmp_path / "shared-mail.txt"
        shared.write_text("")
        shared.chmod(0o644)
        with pytest.raises(cli.ConfigError, match="can be read by other accounts"):
            cli.open_mail_file(str(shared))
        out = io.StringIO()
        code = main(["status"], env=ops.env(GIVING_MAIL_FILE=str(shared)), out=out,
                    clock=ops.clock)  # fmt: skip
        assert code == EXIT_USAGE
        assert out.getvalue().startswith("error: GIVING_MAIL_FILE can be read by other")
    finally:
        os.umask(old_umask)


def test_a_wrong_master_key_is_refused_before_any_command_changes_anything(ops: Ops) -> None:
    """R4 finding 6 and fix B item 4: ``rotate-key`` with a mistyped master key used to make
    a new seal key wrapped by it. Now the start of every command refuses it, and nothing
    changes. Removal proof (fix-B.md): without ``check_master_keys`` in ``open_services``
    this ``rotate-key`` exits 0 and the church can no longer seal."""
    church = _church(ops)

    def keys() -> list[tuple[Any, ...]]:
        with tenant_tx(ops.services.pool, church.tenant_id) as conn:
            return conn.execute(
                "select kind, version, kek_id, wrapped_key from tenant_keys order by 1, 2"
            ).fetchall()

    before = keys()
    wrong = LocalKeyVault.generate_spec()
    out = io.StringIO()
    code = main(["rotate-key", church.slug], env=ops.env(GIVING_MASTER_KEYS=wrong), out=out,
                clock=ops.clock)  # fmt: skip
    assert code == EXIT_USAGE
    assert out.getvalue() == (
        "error: master key version 1 does not open this database's keys; nothing was done"
        " (check GIVING_MASTER_KEYS)\n"
    )
    assert keys() == before
    assert main(["status"], env=ops.env(), out=io.StringIO(), clock=ops.clock) == EXIT_OK
    out = io.StringIO()
    code = main(["rotate-key", church.slug], env=ops.env(GIVING_MASTER_KEYS=wrong), out=out,
                clock=ops.clock)  # fmt: skip
    assert code == EXIT_USAGE
    assert "version 1 is not the key this database was set up with" in out.getvalue()
    assert keys() == before


def test_a_config_error_after_connecting_is_a_usage_error(ops: Ops) -> None:
    def connector(settings: Settings, clock: Clock, stack: ExitStack) -> Services:
        raise cli.ConfigError("the pool cannot be sized so")

    out = io.StringIO()
    assert main(["status"], env=ops.env(), out=out, clock=ops.clock,
                connector=connector) == EXIT_USAGE  # fmt: skip
    assert out.getvalue() == "error: the pool cannot be sized so\n"


def _setup_env(ops: Ops, admin_url: str, passwords: tuple[str, str], name: str) -> dict[str, str]:
    parts = conninfo_to_dict(admin_url)
    host = f"{parts['host']}:{parts['port']}"
    admin = f"postgresql://{parts['user']}@{host}/{parts['dbname']}"
    if parts.get("password"):
        admin = (
            f"postgresql://{parts['user']}:{quote(str(parts['password']))}@{host}/{parts['dbname']}"
        )
    return ops.env(
        GIVING_DATABASE_URL=f"postgresql://giving_app:{passwords[1]}@{host}/{name}",
        GIVING_OWNER_DATABASE_URL=f"postgresql://giving_owner:{passwords[0]}@{host}/{name}",
        GIVING_ADMIN_DATABASE_URL=admin,
    )


def test_setup_database_makes_a_ready_database_once(
    ops: Ops, admin_url: str, role_passwords: tuple[str, str]
) -> None:
    name = f"giving_test_{secrets.token_hex(6)}"
    env = _setup_env(ops, admin_url, role_passwords, name)
    try:
        out = io.StringIO()
        assert main(["setup-database"], env=env, out=out, clock=ops.clock) == EXIT_OK
        files = sorted(path.name[:4] for path in MIGRATIONS_DIR.glob("*.sql"))
        assert files[:6] == ["0001", "0002", "0003", "0004", "0005", "0006"]
        assert out.getvalue() == (
            f"applied: {', '.join(files)}\n"
            "backup login: not made (GIVING_BACKUP_DATABASE_URL not set)\n"
        )
        out = io.StringIO()
        assert main(["setup-database"], env=env, out=out, clock=ops.clock) == EXIT_OK
        assert out.getvalue().startswith("applied: none\n")
        out = io.StringIO()
        assert main(["health"], env=env, out=out, clock=ops.clock) == EXIT_PROBLEMS
        assert out.getvalue().startswith("ready: NO\ndatabase: ok\nmigrations: current\n")
    finally:
        with admin_connect(admin_url) as admin:
            drop_database(admin, name)


def test_setup_database_makes_the_read_only_backup_login(
    ops: Ops, admin_url: str, role_passwords: tuple[str, str]
) -> None:
    """Fix B item 1: ``giving_backup`` can log in, bypasses row security, reads every table
    (later migrations' too: default privileges) and writes nothing."""
    name = f"giving_test_{secrets.token_hex(6)}"
    env = _setup_env(ops, admin_url, role_passwords, name)
    host = env["GIVING_DATABASE_URL"].split("@", 1)[1]
    backup_url = f"postgresql://giving_backup:{secrets.token_hex(8)}@{host}"
    env["GIVING_BACKUP_DATABASE_URL"] = backup_url
    try:
        out = io.StringIO()
        assert main(["setup-database"], env=env, out=out, clock=ops.clock) == EXIT_OK
        assert out.getvalue().endswith("backup login: giving_backup (read only)\n")
        with psycopg.Connection.connect(backup_url) as conn:
            row = conn.execute(
                "select rolsuper, rolbypassrls, rolcreaterole, rolcreatedb from pg_roles"
                " where rolname = current_user"
            ).fetchone()
            assert row == (False, True, False, False)
            assert conn.execute("select count(*) from schema_migrations").fetchone() != (0,)
            # Read only by default (CONFIRM N7), and no right to write either way.
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("delete from schema_migrations")
            conn.rollback()
            conn.execute("set transaction read write")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("delete from schema_migrations")
            conn.rollback()
            conn.execute("select count(*) from master_key_checks")  # 0010's table: readable
    finally:
        with admin_connect(admin_url) as admin:
            drop_database(admin, name)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"GIVING_BACKUP_DATABASE_URL": "postgresql://giving_backup:x@127.0.0.1/other"},
         "the backup login must name the same database"),
        ({"GIVING_BACKUP_DATABASE_URL": "postgresql://giving_backup@127.0.0.1/giving_x"},
         "the backup login needs its password"),
        ({"GIVING_BACKUP_DATABASE_URL": "postgresql://giving_app:x@127.0.0.1/giving_x"},
         "must log in as giving_backup"),
        ({"GIVING_BACKUP_DATABASE_URL": "mysql://giving_backup:x@127.0.0.1/giving_x"},
         "must be a postgresql:// URL"),
        ({"GIVING_PG_BIN": "usr/bin"}, "GIVING_PG_BIN must be an absolute path"),
        ({"GIVING_ADMIN_DATABASE_URL": ""}, "GIVING_ADMIN_DATABASE_URL is required"),
        ({"GIVING_OWNER_DATABASE_URL": None}, "GIVING_OWNER_DATABASE_URL is required"),
        ({"GIVING_OWNER_DATABASE_URL": "postgresql://giving_owner:x@127.0.0.1/other"},
         "the same database"),
        ({"GIVING_DATABASE_URL": "postgresql://someone:x@127.0.0.1/giving_x"}, "must be"),
        ({"GIVING_DATABASE_URL": "postgresql://giving_app@127.0.0.1/giving_x"}, "passwords"),
    ],
)  # fmt: skip
def test_setup_database_refuses_logins_it_cannot_use(
    ops: Ops, admin_url: str, change: dict[str, str | None], message: str
) -> None:
    env = _setup_env(ops, admin_url, ("p1", "p2"), "giving_x")
    for key, value in change.items():
        if value is None:
            del env[key]
        else:
            env[key] = value
    out = io.StringIO()
    assert main(["setup-database"], env=env, out=out, clock=ops.clock) == EXIT_USAGE
    assert message in out.getvalue()


def test_checks_reports_a_church_whose_check_fails_and_checks_the_rest(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix B item 5 (R4 finding 9): one church's error no longer stops ``checks`` with exit 2
    and nothing listed. Removal proof (fix-B.md): without the ``try`` this exits 2."""
    first, second = _church(ops), _church(ops)
    real = ops.services.reconciler.run_self_check

    def check(tenant_id: Any) -> Any:
        if tenant_id == first.tenant_id:
            raise cli.ConfigError("fake processor accounts are for tests only")
        return real(tenant_id)

    monkeypatch.setattr(ops.services.reconciler, "run_self_check", check)
    code, text = run(ops, "checks")
    assert code == EXIT_PROBLEMS
    assert f"{first.slug}: ERROR config_error (the check could not run)" in text
    assert f"{second.slug}: 0 findings [], 0 items set aside" in text


def test_health_and_run_due_say_when_a_job_failed(ops: Ops) -> None:
    """R4 findings 7 and 10: ``health`` says not ready, names the failing job, exits 1."""
    church = _church(ops)
    now = ops.clock.now()
    with tenant_tx(ops.services.pool, church.tenant_id) as conn:
        conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, status, created_at, updated_at)"
            " values (%s, 'stripe', 'test', %s, %s, 'disabled', %s, %s)",
            (church.tenant_id, fake_sealed(), fake_sealed(), now, now),
        )
    code, text = run(ops, "run-job", "events_catch_up")
    assert code == EXIT_PROBLEMS
    assert text.startswith("events_catch_up: FAILED, 1 churches, 1 failed")
    assert f"failed: church {church.tenant_id}: items_failed_1" in text
    code, text = run(ops, "health")
    assert code == EXIT_PROBLEMS
    assert text.startswith("ready: NO\ndatabase: ok\nmigrations: current\n")
    assert "failing jobs: events_catch_up\n" in text
    code, text = run(ops, "checks")
    assert code == EXIT_PROBLEMS
    assert "job failing: events_catch_up (run-job events_catch_up names each church)" in text
    code, text = run(ops, "jobs")
    assert "daily_run: every 1:00:00, active churches;" in text
    assert "payouts: every 1 day, 0:00:00, ever active churches;" in text
