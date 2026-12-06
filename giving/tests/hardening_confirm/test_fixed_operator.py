# SPDX-License-Identifier: AGPL-3.0-or-later
"""CONFIRM N6 (MEDIUM), fixed (fix-confirm item 7). Was ``defect_operator.py``.

``invite-officer`` was refused only while the church had an **active** officer, so before a
new church's first officer signed in the operator could add officers of their own, and nobody
was told. Now:

* ``invite-officer`` is allowed only while the church has no officer account at all (none
  active, none invited and waiting to sign in), by the command and by the database;
* ``create-church`` requires the church's contact address, and refuses the operator's own
  (``GIVING_OPERATOR_EMAIL``, required);
* the command says truthfully who was told;
* N10: every operator command that touches a church leaves ``operator.access``."""

from __future__ import annotations

import io
from datetime import timedelta

import psycopg
import pytest

from giving.core.errors import ConfigError, PermissionDenied
from giving.db import tenant_tx
from giving.ops import cli, commands
from tests.fixtures.factories import every_user_left, user_email, user_name
from tests.ops.conftest import Ops

pytestmark = pytest.mark.db

OPERATOR = "operator-fake@example.test"


def _church(ops: Ops, slug: str = "new-church") -> object:
    return commands.create_church(
        ops.services, slug=slug, display_name="New Church", time_zone="America/New_York",
        contact_email="board-fake@example.test", operator_email=OPERATOR,
    )  # fmt: skip


def test_a_second_operator_officer_before_the_first_signs_in_is_refused(ops: Ops) -> None:
    s = ops.services
    church = _church(ops)
    first = commands.invite_officer(s, church, name=user_name(80), email=user_email(80))  # type: ignore[arg-type]
    assert first.told == ()  # a new church's first officer: nobody else to tell
    assert first.effective_at <= ops.clock.now()
    with pytest.raises(PermissionDenied):
        commands.invite_officer(s, church, name=user_name(81), email=user_email(81))  # type: ignore[arg-type]
    with tenant_tx(s.pool, church) as conn:  # type: ignore[arg-type]
        assert conn.execute("select count(*) from users").fetchall() == [(1,)]
        # The database refuses it too, past the command's own check.
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            ((user,),) = conn.execute("select id from users").fetchall()
            conn.execute(
                "select role_grant(%s, 'officer', null, 'operator', 'ops-cli', %s, %s)",
                (user, ops.clock.now() + timedelta(hours=73), ops.clock.now()),
            )


def test_a_church_needs_a_contact_address_that_is_not_the_operators(ops: Ops) -> None:
    s = ops.services
    with pytest.raises(PermissionDenied):
        commands.create_church(
            s, slug="mine", display_name="Mine", time_zone="America/New_York",
            contact_email="Operator-FAKE@Example.test", operator_email=OPERATOR,
        )  # fmt: skip
    with pytest.raises(ConfigError):
        commands.create_church(
            s, slug="mine", display_name="Mine", time_zone="America/New_York",
            contact_email="board-fake@example.test", operator_email=None,
        )  # fmt: skip
    church = _church(ops, "theirs")
    with tenant_tx(s.pool, church) as conn:  # type: ignore[arg-type]
        assert s.tenancy.get_profile(conn).contact_email == "board-fake@example.test"
    # The first officer's address cannot be the contact address either.
    with pytest.raises(PermissionDenied):
        commands.invite_officer(s, church, name=user_name(82),  # type: ignore[arg-type]
                                email="board-fake@example.test")  # fmt: skip


def test_the_command_says_who_was_told(ops: Ops) -> None:
    out = io.StringIO()
    env = ops.env(GIVING_OPERATOR_EMAIL=OPERATOR)
    code = cli.main(
        ["create-church", "cli-church", "--name", "Cli Church", "--time-zone",
         "America/New_York", "--contact-email", "board-fake@example.test"],
        env=env, out=out, clock=ops.clock, connector=lambda *a: ops.services,
    )  # fmt: skip
    assert code == 0, out.getvalue()
    out = io.StringIO()
    code = cli.main(
        ["invite-officer", "cli-church", "--name", user_name(83), "--email", user_email(83)],
        env=env, out=out, clock=ops.clock, connector=lambda *a: ops.services,
    )  # fmt: skip
    assert code == 0, out.getvalue()
    said = out.getvalue()
    assert "takes effect: now" in said
    assert "told: nobody" in said
    assert "/c/cli-church/church/sign-in" in said
    out = io.StringIO()
    code = cli.main(
        ["invite-officer", "cli-church", "--name", user_name(84), "--email", user_email(84)],
        env=env, out=out, clock=ops.clock, connector=lambda *a: ops.services,
    )  # fmt: skip
    assert code == 3
    assert "officer account" in out.getvalue()
    # Recovery: the church's only officer account is disabled. The operator's officer then
    # waits 72 hours and the contact address is told, and the command says so.
    church = commands.church_by_slug(ops.services, "cli-church").id
    with psycopg.connect(ops.db.owner_url) as owner, owner.transaction():  # past 0012's guard
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(church),))
        every_user_left(owner, church, vault=ops.services.vault, at=ops.clock.now())
    out = io.StringIO()
    code = cli.main(
        ["invite-officer", "cli-church", "--name", user_name(85), "--email", user_email(85)],
        env=env, out=out, clock=ops.clock, connector=lambda *a: ops.services,
    )  # fmt: skip
    assert code == 0, out.getvalue()
    said = out.getvalue()
    assert "(72 hours)" in said
    assert "told (an email with a link that cancels it): the church's contact address" in said


def _accesses(ops: Ops, church: object) -> list[str]:
    with tenant_tx(ops.services.pool, church) as conn:  # type: ignore[arg-type]
        return [
            str(r[0])
            for r in conn.execute(
                "select data::jsonb ->> 'command' from audit_log"
                " where action = 'operator.access' order by seq"
            )
        ]


def test_every_operator_command_that_touches_a_church_is_recorded(ops: Ops) -> None:
    """CONFIRM N10: a job run for one church, and a resumed key rotation, leave
    ``operator.access`` in the church's record (backup and restore-check: tests/ops)."""
    church = _church(ops, "touched")
    env = ops.env(GIVING_OPERATOR_EMAIL=OPERATOR)
    for argv in (["run-job", "outbox", "touched"], ["run-scheduler", "touched"],
                 ["rotate-key", "touched", "--resume"]):  # fmt: skip
        out = io.StringIO()
        cli.main(argv, env=env, out=out, clock=ops.clock, connector=lambda *a: ops.services)
    said = _accesses(ops, church)
    for command in ("run_job_outbox", "run_job_daily_run", "rotate_seal_key_resume"):
        assert command in said, (command, said)


def test_a_new_master_key_version_is_confirmed_by_hand(ops: Ops) -> None:
    """CONFIRM N13: a new version that wraps nothing yet is refused at start until the
    operator confirms it with ``confirm-master-key``."""
    _church(ops, "keys")
    from giving.vault import LocalKeyVault

    out = io.StringIO()  # the database records version 1 the first time it starts
    assert cli.main(["list-users", "keys"], env=ops.env(), out=out, clock=ops.clock) == 0
    both = f"{LocalKeyVault.generate_spec(2)},{ops.spec}"
    env = ops.env(GIVING_MASTER_KEYS=both)
    out = io.StringIO()
    assert cli.main(["list-users", "keys"], env=env, out=out, clock=ops.clock) == 2
    assert "confirm-master-key 2" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["confirm-master-key", "3"], env=env, out=out, clock=ops.clock) == 2
    out = io.StringIO()
    assert cli.main(["confirm-master-key", "2"], env=env, out=out, clock=ops.clock) == 0
    assert "recorded: 2" in out.getvalue()
    out = io.StringIO()
    assert cli.main(["list-users", "keys"], env=env, out=out, clock=ops.clock) == 0
