# SPDX-License-Identifier: AGPL-3.0-or-later
"""A lost authenticator (decision 23; contract-gaps 44; review auth L4): another officer
resets the user, audited, every officer told; a church's only officer is reset only by the
operator, with notice to the church."""

from __future__ import annotations

from datetime import timedelta

import pytest

from giving.audit import AuditWriter
from giving.auth import AuthService
from giving.auth.tokens import token_mac
from giving.contracts.authz import Principal, PrincipalKind, Role
from giving.contracts.states import SubjectKind
from giving.core.errors import ConfigError, Conflict, NotFound, PermissionDenied
from giving.core.ids import UserId
from giving.db.stuck import stuck_items
from giving.db.tx import tenant_tx
from tests.auth.conftest import Kit, SignedInUser
from tests.fixtures.factories import Church


def _officer(church: Church, user: SignedInUser, *, stepped_up: bool = True) -> Principal:
    return Principal(
        kind=PrincipalKind.USER,
        tenant_id=church.tenant_id,
        user_id=user.user_id,
        roles=frozenset({Role.OFFICER}),
        stepped_up=stepped_up,
    )


def _operator(church: Church) -> Principal:
    return Principal(kind=PrincipalKind.OPERATOR, tenant_id=church.tenant_id, label="operator")


def _reset(kit: Kit, church: Church, user_id: UserId, by: Principal) -> None:
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.reset_authenticator(conn, user_id, by=by, at=kit.now())


def test_another_officer_resets_a_lost_authenticator(kit: Kit) -> None:
    church = kit.church()
    officer = kit.signed_in_user(church)
    user = kit.signed_in_user(church, roles=("bookkeeper",))
    kit.request_user_link(church, user.email)
    unused = kit.last_token()
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute(
            "update users set totp_failures = 3, totp_locked_until = %s where id = %s",
            (kit.now(), user.user_id),
        )
        before = conn.execute(
            "select totp_last_step from users where id = %s", (user.user_id,)
        ).fetchone()

    _reset(kit, church, user.user_id, _officer(church, officer))

    with tenant_tx(kit.pool, church.tenant_id) as conn:
        row = conn.execute(
            "select status, totp_secret_sealed, totp_last_step, totp_failures,"
            " totp_locked_until from users where id = %s",
            (user.user_id,),
        ).fetchone()
        live = conn.execute(
            "select count(*) from sessions where user_id = %s and revoked_at is null",
            (user.user_id,),
        ).fetchone()
    assert row == ("invited", None, before[0] if before else None, 0, None)
    assert live == (0,)
    assert kit.principal(church, user.session.token) is None
    with pytest.raises(NotFound):
        kit.redeem(church, unused, expect=SubjectKind.USER)
    entry = kit.audit_actions(church)[-1]
    assert entry == ("user.authenticator_reset", str(user.user_id), {"by_operator": False})
    day = kit.now().date().isoformat()
    assert kit.alerts(church) == [
        f"officer_alert:authenticator_reset:{user.user_id}:{day}:{officer.user_id}"
    ]
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        actor = conn.execute(
            "select actor_kind, actor_id from audit_log order by seq desc limit 1"
        ).fetchone()
    assert actor == ("user", str(officer.user_id))

    # The person enrols a new authenticator and signs in again.
    pending = kit.user_link_session(church, user.email)
    secret = kit.enrol(church, pending.token)
    assert secret != user.secret
    kit.clock.advance(timedelta(seconds=30))  # the old last step is kept: a later one
    confirmed = kit.confirm(church, pending.token, kit.code(secret))
    assert confirmed is not None
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        assert conn.execute(
            "select token_hash from sessions where id = %s", (confirmed.session_id,)
        ).fetchone() == (token_mac(kit.vault, confirmed.token),)


@pytest.mark.parametrize(
    "who", ["self", "not_an_officer", "not_stepped_up", "giver", "system", "other_church"]
)
def test_only_another_officer_with_a_fresh_code_may_reset(kit: Kit, who: str) -> None:
    church = kit.church()
    officer = kit.signed_in_user(church)
    target = kit.signed_in_user(church)
    bookkeeper = kit.signed_in_user(church, roles=("bookkeeper",))
    _, giver_email = kit.add_giver(church)
    giver = kit.principal(church, kit.giver_session(church, giver_email).token)
    by = {
        "self": _officer(church, target),
        "not_an_officer": _officer(church, bookkeeper),
        "not_stepped_up": _officer(church, officer, stepped_up=False),
        "giver": giver,
        "system": Principal(kind=PrincipalKind.SYSTEM, tenant_id=church.tenant_id, label="x"),
        "other_church": Principal(
            kind=PrincipalKind.OPERATOR, tenant_id=kit.church().tenant_id, label="operator"
        ),
    }[who]
    assert by is not None
    with pytest.raises(PermissionDenied):
        _reset(kit, church, target.user_id, by)
    assert kit.principal(church, target.session.token) is not None


def test_another_churchs_principal_never_resets_anyone_here(kit: Kit) -> None:
    """Even the one case an operator may act in (a church's only officer) is refused to a
    principal of another church."""
    church = kit.church()
    only = kit.signed_in_user(church)
    with pytest.raises(PermissionDenied):
        _reset(kit, church, only.user_id, _operator(kit.church()))
    assert kit.principal(church, only.session.token) is not None


def test_the_operator_resets_only_a_churchs_only_officer(kit: Kit) -> None:
    church = kit.church()
    only = kit.signed_in_user(church)
    clerk = kit.signed_in_user(church, roles=("bookkeeper",))
    with pytest.raises(PermissionDenied):  # the bookkeeper has an officer to reset them
        _reset(kit, church, clerk.user_id, _operator(church))
    _reset(kit, church, only.user_id, _operator(church))
    assert kit.principal(church, only.session.token) is None
    entry = kit.audit_actions(church)[-1]
    assert entry == ("user.authenticator_reset", str(only.user_id), {"by_operator": True})

    second = kit.church()
    first_officer = kit.signed_in_user(second)
    kit.signed_in_user(second)
    with pytest.raises(PermissionDenied):  # another officer can do it
        _reset(kit, second, first_officer.user_id, _operator(second))


def test_the_operators_reset_is_noticed_at_the_churchs_contact_address(kit: Kit) -> None:
    """Decision 23 and 27: with its only officer reset the church has no active officer, so
    the operator-access notice (and the reset alert) go to the profile's contact address."""
    church = kit.church()
    only = kit.signed_in_user(church)
    _reset(kit, church, only.user_id, _operator(church))
    alerts = kit.alerts(church)
    assert any(key.startswith("operator_access_notice:") for key in alerts)
    assert any(key.startswith("officer_alert:authenticator_reset:") for key in alerts)


def test_unknown_and_disabled_users_are_not_reset(kit: Kit) -> None:
    church = kit.church()
    officer = kit.signed_in_user(church)
    other_church = kit.church()
    stranger, _ = kit.invite(other_church)
    with pytest.raises(NotFound):
        _reset(kit, church, stranger, _officer(church, officer))
    user = kit.signed_in_user(church, roles=("bookkeeper",))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.disable_user(conn, user.user_id, at=kit.now())
    with pytest.raises(Conflict):
        _reset(kit, church, user.user_id, _officer(church, officer))


def test_the_service_is_never_built_without_the_key_vault(kit: Kit) -> None:
    """Integration-seams 7: a reset seals its audit entry and emails, and its contract
    signature carries no vault, so the service holds one and refuses to start without it
    (there is no per-call keyword that could hide a missing one)."""
    church = kit.church()
    officer = kit.signed_in_user(church)
    user = kit.signed_in_user(church, roles=("bookkeeper",))
    stack = kit.stack
    with pytest.raises(ConfigError, match="key vault"):
        AuthService(
            givers=stack.givers, enqueue_email=stack.outbox, seal=kit.auth._seal,
            open_sealed=kit.auth._open, blind_index=kit.auth._blind_index,
            rate_limiter=stack.limiter, audit=stack.audit, stuck=stuck_items,
            vault=None,  # type: ignore[arg-type]
        )  # fmt: skip
    built = AuthService(
        givers=stack.givers, enqueue_email=stack.outbox, seal=kit.auth._seal,
        open_sealed=kit.auth._open, blind_index=kit.auth._blind_index,
        rate_limiter=stack.limiter, audit=stack.audit, stuck=stuck_items, vault=kit.vault,
    )  # fmt: skip
    assert built._vault is kit.vault
    with pytest.raises(TypeError):
        kit.auth.reset_authenticator(  # type: ignore[call-arg]
            None, user.user_id, by=_officer(church, officer), at=kit.now(), vault=kit.vault
        )
    # The stack wires the service with the vault (``docs/dev/package-contracts.md``).
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        kit.auth.reset_authenticator(conn, user.user_id, by=_officer(church, officer), at=kit.now())
    assert kit.principal(church, user.session.token) is None


def test_an_officer_role_not_yet_in_effect_does_not_count(kit: Kit) -> None:
    """Decision 16: a role counts from its ``effective_at``."""
    church = kit.church()
    first = kit.signed_in_user(church)
    target = kit.signed_in_user(church, roles=("bookkeeper",))
    later = kit.signed_in_user(church, roles=("bookkeeper",))
    with tenant_tx(kit.pool, church.tenant_id) as conn:
        conn.execute(  # granted by the first officer, a day's wait (fix A)
            "select role_grant(%s, 'officer', %s, 'system', 'tests', %s, %s)",
            (later.user_id, first.user_id, kit.now() + timedelta(days=1), kit.now()),
        )
    with pytest.raises(PermissionDenied):
        _reset(kit, church, target.user_id, _officer(church, later))


def test_a_service_built_without_an_audit_writer_uses_the_vaults_seal(kit: Kit) -> None:
    """The wiring passes the shared writer (``audit=``); built without one, the service makes
    its own over the same chain (P09's default), never none."""
    stack = kit.stack
    bare = AuthService(
        givers=stack.givers, enqueue_email=stack.outbox, seal=kit.auth._seal,
        open_sealed=kit.auth._open, blind_index=kit.auth._blind_index,
        rate_limiter=stack.limiter, vault=kit.vault,
    )  # fmt: skip
    assert isinstance(bare._audit, AuditWriter)
