# SPDX-License-Identifier: AGPL-3.0-or-later
"""Queueing email: de-duplicated, sealed, only to the right person, inside the church."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from giving.contracts.authz import Decision, DenyReason, Effect, Field
from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.givers import GiverIdentity
from giving.contracts.vault import SealPurpose, place
from giving.core.errors import InvalidInput, NotFound, PermissionDenied
from giving.core.ids import UserId
from giving.db.tx import service_tx
from giving.integrity.users import seal_contact
from giving.notify import Outbox
from giving.notify import repository as repo
from giving.notify.templates import TEMPLATE_VERSIONS
from tests.fixtures import factories as f
from tests.fixtures.strict import allowed_decision
from tests.integration.notify.conftest import Env, build_env
from tests.integration.notify.fakes import VAULT, params_of

pytestmark = pytest.mark.db

T = TemplateKind


def giver_to(giver_id: object) -> Recipient:
    return Recipient(RecipientKind.GIVER, giver_id=giver_id)  # type: ignore[arg-type]


def test_a_receipt_is_queued_sealed_with_its_kind_version_and_key(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        made = env.outbox(
            conn,
            kind=T.GIFT_RECEIPT,
            recipient=giver_to(giver),
            params={"gift_id": str(gift)},
            vault=VAULT,
            at=env.clock.now(),
        )
        (row,) = env.outbox_rows(conn)
    assert made == row["id"]
    assert row["kind"] == "gift_receipt"
    assert row["template_version"] == TEMPLATE_VERSIONS[T.GIFT_RECEIPT] == "draft-2"
    assert row["dedupe_key"] == f"gift_receipt:{gift}"
    assert row["status"] == "queued"
    assert row["tries"] == 0
    assert row["send_after"] == env.clock.now()
    assert env.address_of(row) == "giver001@example.test"
    assert params_of(env.sealer, env.tid, bytes(row["params_sealed"]), row["id"]) == {
        "gift_id": str(gift)
    }
    # Nothing readable is stored: no address, no id in the clear.
    for column in ("recipient_sealed", "params_sealed"):
        raw = bytes(row[column])
        assert b"example.test" not in raw
        assert str(gift).encode() not in raw


def test_the_same_email_is_never_queued_twice(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        args = {"kind": T.GIFT_RECEIPT, "recipient": giver_to(giver),
                "params": {"gift_id": str(gift)}, "vault": VAULT}  # fmt: skip
        first = env.outbox(conn, at=env.clock.now(), **args)  # type: ignore[arg-type]
        again = env.outbox(conn, at=env.clock.now() + timedelta(hours=1), **args)  # type: ignore[arg-type]
        rows = env.outbox_rows(conn)
    assert first is not None
    assert again is None
    assert len(rows) == 1
    assert env.givers.reads == [giver]  # the repeat did not even open the address


def test_two_transactions_queueing_the_same_email_make_one_row(env: Env) -> None:
    """The check before sealing cannot see an uncommitted row; the insert's
    ``on conflict do nothing`` then waits for it and makes the second a harmless repeat."""
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
    args = {"kind": T.GIFT_RECEIPT, "recipient": giver_to(giver),
            "params": {"gift_id": str(gift)}, "vault": VAULT, "at": env.clock.now()}  # fmt: skip
    first_inserted, release = threading.Event(), threading.Event()
    results: list[object] = []

    def first() -> None:
        with env.tx() as conn:
            results.append(env.outbox(conn, **args))  # type: ignore[arg-type]
            first_inserted.set()
            release.wait(10)

    thread = threading.Thread(target=first)
    thread.start()
    assert first_inserted.wait(10)
    second: list[object] = []

    def later() -> None:
        with env.tx() as conn:
            second.append(env.outbox(conn, **args))  # type: ignore[arg-type]

    waiter = threading.Thread(target=later)
    waiter.start()
    waiter.join(0.5)  # it is now waiting on the first transaction's row
    release.set()
    thread.join(10)
    waiter.join(10)
    assert results[0] is not None
    assert second == [None]
    with env.tx() as conn:
        assert len(env.outbox_rows(conn)) == 1


def test_a_giver_is_never_sent_another_givers_record(env: Env) -> None:
    with env.tx() as conn:
        owner, other = env.giver(conn), env.giver(conn)
        fund = env.fund(conn)
        gift = env.gift(conn, owner, fund)
        with pytest.raises(PermissionDenied):
            env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(other),
                       params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now())  # fmt: skip
        attempt = env.attempt(conn, gift)
        with pytest.raises(PermissionDenied):
            env.outbox(
                conn,
                kind=T.GIFT_FAILED,
                recipient=giver_to(other),
                params={"gift_id": str(gift), "attempt_id": str(attempt),
                        "failure_code": "expired_card"},
                vault=VAULT,
                at=env.clock.now(),
            )  # fmt: skip
        method = f.insert_payment_method(conn, env.tid, owner, env.clock)
        with pytest.raises(PermissionDenied):
            env.outbox(conn, kind=T.PAYMENT_METHOD_BLOCKED, recipient=giver_to(other),
                       params={"payment_method_id": str(method), "failure_code": "expired_card"},
                       vault=VAULT, at=env.clock.now())  # fmt: skip
        schedule = f.insert_active_schedule(conn, env.tid, owner, fund, env.clock)
        with pytest.raises(PermissionDenied):
            env.outbox(conn, kind=T.SCHEDULE_CANCELLED, recipient=giver_to(other),
                       params={"schedule_id": str(schedule.schedule_id)}, vault=VAULT,
                       at=env.clock.now())  # fmt: skip
        token = env.login_token(conn, giver_id=owner)
        with pytest.raises(PermissionDenied):
            env.outbox(conn, kind=T.GIVER_SIGN_IN_LINK, recipient=giver_to(other),
                       params={"login_token_id": token, "token": "A" * 43}, vault=VAULT,
                       at=env.clock.now())  # fmt: skip
        assert env.outbox_rows(conn) == []
    assert other not in env.givers.reads


def test_the_new_kinds_go_only_to_the_giver_whose_record_it_is(env: Env) -> None:
    with env.tx() as conn:
        owner, other = env.giver(conn), env.giver(conn)
        fund = env.fund(conn)
        gift = env.gift(conn, owner, fund)
        attempt = env.attempt(conn, gift)
        schedule = f.insert_active_schedule(conn, env.tid, owner, fund, env.clock)
        cases = [
            (T.GIFT_NOT_CONFIRMED, {"gift_id": str(gift), "attempt_id": str(attempt)}),
            (T.GIFT_SKIPPED, {"schedule_id": str(schedule.schedule_id), "day": "2026-12-01"}),
        ]
        for kind, params in cases:
            with pytest.raises(PermissionDenied):
                env.outbox(conn, kind=kind, recipient=giver_to(other), params=params,
                           vault=VAULT, at=env.clock.now())  # fmt: skip
            assert env.outbox(conn, kind=kind, recipient=giver_to(owner), params=params,
                              vault=VAULT, at=env.clock.now())  # fmt: skip
        assert {r["dedupe_key"] for r in env.outbox_rows(conn)} == {
            f"gift_not_confirmed:{attempt}",
            f"gift_skipped:{schedule.schedule_id}:2026-12-01",
        }


def test_an_id_in_upper_case_is_the_same_email(env: Env) -> None:
    """Review N8: one gift, written two ways, is one receipt; the sealed copy is canonical."""
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        for spelling in (str(gift).upper(), str(gift)):
            env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                       params={"gift_id": spelling}, vault=VAULT, at=env.clock.now())  # fmt: skip
        (row,) = env.outbox_rows(conn)
        mine = f.insert_active_schedule(conn, env.tid, giver, env.fund(conn), env.clock)
        assert env.outbox(
            conn,
            kind=T.SCHEDULE_CONFIRMATION,
            recipient=giver_to(giver),
            params={"schedule_id": str(mine.schedule_id).upper(),
                    "authorization_id": str(mine.auth_id).upper()},
            vault=VAULT,
            at=env.clock.now(),
        )  # fmt: skip
    assert row["dedupe_key"] == f"gift_receipt:{gift}"
    assert params_of(env.sealer, env.tid, bytes(row["params_sealed"]), row["id"]) == {
        "gift_id": str(gift)
    }


def test_a_giver_email_is_queued_again_only_with_a_tag_and_only_for_a_giver(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        args = {"kind": T.GIFT_RECEIPT, "recipient": giver_to(giver),
                "params": {"gift_id": str(gift)}, "vault": VAULT,
                "at": env.clock.now()}  # fmt: skip
        assert env.outbox.queue_again(conn, tag="t2", **args)  # type: ignore[arg-type]
        assert env.outbox.queue_again(conn, tag="t2", **args) is None  # type: ignore[arg-type]
        for tag in ("x", "T2", "t2:x", "t12345"):
            with pytest.raises(InvalidInput):
                env.outbox.queue_again(conn, tag=tag, **args)  # type: ignore[arg-type]
        with pytest.raises(InvalidInput):
            env.outbox.queue_again(
                conn, kind=T.OPERATOR_ACCESS_NOTICE, recipient=Recipient(RecipientKind.OFFICERS),
                params={"audit_seq": 1}, tag="t2", vault=VAULT, at=env.clock.now(),
            )  # fmt: skip
        assert [r["dedupe_key"] for r in env.outbox_rows(conn)] == [f"gift_receipt:{gift}:t2"]


def test_a_confirmation_copies_only_the_schedules_own_authorization(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        fund = env.fund(conn)
        mine = f.insert_active_schedule(conn, env.tid, giver, fund, env.clock)
        theirs = f.insert_active_schedule(conn, env.tid, giver, fund, env.clock)
        with pytest.raises(PermissionDenied):
            env.outbox(
                conn,
                kind=T.SCHEDULE_CONFIRMATION,
                recipient=giver_to(giver),
                params={"schedule_id": str(mine.schedule_id),
                        "authorization_id": str(theirs.auth_id)},
                vault=VAULT,
                at=env.clock.now(),
            )  # fmt: skip
        assert env.outbox(
            conn,
            kind=T.SCHEDULE_CONFIRMATION,
            recipient=giver_to(giver),
            params={"schedule_id": str(mine.schedule_id), "authorization_id": str(mine.auth_id)},
            vault=VAULT,
            at=env.clock.now(),
        )


@pytest.mark.parametrize(
    ("kind", "recipient"),
    [
        (T.GIFT_RECEIPT, Recipient(RecipientKind.OFFICERS)),
        (T.OFFICER_ALERT, Recipient(RecipientKind.GIVER, giver_id=uuid4())),  # type: ignore[arg-type]
        (T.USER_SIGN_IN_LINK, Recipient(RecipientKind.GIVER, giver_id=uuid4())),  # type: ignore[arg-type]
        (T.GIVER_SIGN_IN_LINK, Recipient(RecipientKind.USER, user_id=uuid4())),  # type: ignore[arg-type]
    ],
)
def test_each_kind_goes_only_to_its_kind_of_recipient(
    env: Env, kind: TemplateKind, recipient: Recipient
) -> None:
    params = {
        T.GIFT_RECEIPT: {"gift_id": str(uuid4())},
        T.OFFICER_ALERT: {"alert": "deposit_mismatch", "subject_id": "po_FAKE1",
                          "day": "2026-12-01"},
        T.USER_SIGN_IN_LINK: {"login_token_id": str(uuid4()), "token": "A" * 43},
        T.GIVER_SIGN_IN_LINK: {"login_token_id": str(uuid4()), "token": "A" * 43},
    }[kind]  # fmt: skip
    with env.tx() as conn, pytest.raises(InvalidInput):
        env.outbox(conn, kind=kind, recipient=recipient, params=params, vault=VAULT,
                   at=env.clock.now())  # fmt: skip


def test_bad_parameters_are_refused_before_anything_is_read(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        for params in ({"gift_id": "giver001@example.test"}, {"gift_id": str(uuid4()), "x": 1}, {}):
            with pytest.raises(InvalidInput):
                env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver), params=params,
                           vault=VAULT, at=env.clock.now())  # fmt: skip
    assert env.givers.reads == []


def test_officers_each_get_one_email_and_only_active_officers(env: Env) -> None:
    with env.tx() as conn:
        first = env.user(conn, 1)
        second = env.user(conn, 2)
        env.user(conn, 3, officer=False)
        env.user(conn, 4, status="disabled")
        params = {"alert": "deposit_mismatch", "subject_id": "po_FAKE000001", "day": "2026-12-01"}
        args = {"kind": T.OFFICER_ALERT, "recipient": Recipient(RecipientKind.OFFICERS),
                "params": params, "vault": VAULT, "at": env.clock.now()}  # fmt: skip
        assert env.outbox(conn, **args) is not None  # type: ignore[arg-type]
        rows = env.outbox_rows(conn)
        assert sorted(r["dedupe_key"] for r in rows) == sorted(
            f"officer_alert:deposit_mismatch:po_FAKE000001:2026-12-01:{u}" for u in (first, second)
        )
        assert sorted(env.address_of(r) for r in rows) == [f.user_email(1), f.user_email(2)]
        assert env.outbox(conn, **args) is None  # type: ignore[arg-type]
        third = env.user(conn, 5)
        assert env.outbox(conn, **args) is not None  # type: ignore[arg-type]
        new = [r for r in env.outbox_rows(conn) if r["dedupe_key"].endswith(str(third))]
        assert len(new) == 1
        assert len(env.outbox_rows(conn)) == 3


def test_with_no_active_officer_the_contact_address_gets_it_and_it_is_recorded(env: Env) -> None:
    """Decision 27, contract-gaps 75: an officer email is never dropped."""
    with env.tx() as conn:
        env.user(conn, 1, status="disabled")  # an officer, but not an active one
        args = {"kind": T.OPERATOR_ACCESS_NOTICE, "recipient": Recipient(RecipientKind.OFFICERS),
                "params": {"audit_seq": 1}, "vault": VAULT, "at": env.clock.now()}  # fmt: skip
        made = env.outbox(conn, **args)  # type: ignore[arg-type]
        assert made is not None
        (row,) = env.outbox_rows(conn)
        assert row["dedupe_key"] == "operator_access_notice:1:contact"
        assert env.address_of(row) == env.tenancy.profile.contact_email
        assert env.outbox(conn, **args) is None  # type: ignore[arg-type]
        assert len(env.outbox_rows(conn)) == 1


def test_with_no_officer_and_no_contact_address_the_failure_is_recorded(env: Env) -> None:
    env.tenancy.profile = replace(env.tenancy.profile, contact_email=None)
    # The integrity round: the address the program trusts is the church's row, with its MAC;
    # here the church has none, as the program would have written it (a church made before
    # it had one; the owner, past the guard, stands in for that).
    with f.owner_tx(env.tid) as owner:
        owner.execute(
            "update tenant_settings set profile = jsonb_set(profile, '{contact_email}', 'null')"
        )
    with env.tx() as conn:
        seal_contact(conn, env.tid, None, set_by_change=None, vault=VAULT, at=env.clock.now())
        made = env.outbox(conn, kind=T.OPERATOR_ACCESS_NOTICE,
                          recipient=Recipient(RecipientKind.OFFICERS), params={"audit_seq": 1},
                          vault=VAULT, at=env.clock.now())  # fmt: skip
        assert made is None
        assert env.outbox_rows(conn) == []
        found = conn.execute("select kind, subject_id, last_error_code from stuck_items").fetchall()
    assert found == [("outbox_email", "operator_access_notice:1", "no_recipient")]


def test_a_users_sign_in_link_goes_only_to_that_user_while_not_disabled(env: Env) -> None:
    with env.tx() as conn:
        invited = env.user(conn, 1, officer=False, status="invited")
        other = env.user(conn, 2, officer=False)
        disabled = env.user(conn, 3, officer=False, status="disabled")

        def link(user: object, token_user: object) -> object:
            return env.outbox(
                conn,
                kind=T.USER_SIGN_IN_LINK,
                recipient=Recipient(RecipientKind.USER, user_id=user),  # type: ignore[arg-type]
                params={"login_token_id": env.login_token(conn, user_id=token_user),  # type: ignore[arg-type]
                        "token": "B" * 43},
                vault=VAULT,
                at=env.clock.now(),
            )  # fmt: skip

        assert link(invited, invited) is not None
        with pytest.raises(PermissionDenied):
            link(other, invited)
        assert link(disabled, disabled) is None
        (row,) = env.outbox_rows(conn)
    assert env.address_of(row) == f.user_email(1)


@pytest.mark.parametrize("identity", [b'{"name": "Test Officer 001"}', b"[]", b"not json"])
def test_an_officer_whose_identity_will_not_open_is_recorded_and_passed_over(
    env: Env, identity: bytes
) -> None:
    """One damaged officer row never stops an alert to the others, nor the caller's change
    (R2); with no readable officer at all, the contact address gets it (decision 27)."""
    summary = {"kind": T.AUDIT_MONTHLY_SUMMARY, "recipient": Recipient(RecipientKind.OFFICERS),
               "vault": VAULT, "at": env.clock.now()}  # fmt: skip
    with env.tx() as conn:
        damaged = env.user(conn, 1)
        sealed = env.sealer.seal(identity, tenant_id=env.tid, purpose=SealPurpose.USER_IDENTITY,
                                 vault=VAULT, conn=conn,
                                 bind=place(SealPurpose.USER_IDENTITY, damaged))  # fmt: skip
        conn.execute(
            "update users set identity_sealed = %s where id = %s", (sealed.encode(), damaged)
        )
        params = {"month": "2026-11", "head_seq": 0, "head_hash": "0" * 64}
        assert env.outbox(conn, params=params, **summary)  # type: ignore[arg-type]
        assert [r["dedupe_key"] for r in env.outbox_rows(conn)] == [
            "audit_monthly_summary:2026-11:contact"
        ]
        healthy = env.user(conn, 2)
        later = {**params, "month": "2026-12"}
        assert env.outbox(conn, params=later, **summary)  # type: ignore[arg-type]
        assert sorted(r["dedupe_key"] for r in env.outbox_rows(conn))[-1] == (
            f"audit_monthly_summary:2026-12:{healthy}"
        )
        found = conn.execute("select subject_id, last_error_code, tries from stuck_items")
        assert sorted(found.fetchall()) == [
            (f"audit_monthly_summary:2026-11:{damaged}", "address_unreadable", 1),
            (f"audit_monthly_summary:2026-12:{damaged}", "address_unreadable", 1),
        ]


def test_an_erased_giver_is_sent_nothing(env: Env) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        conn.execute("update givers set status = 'erased' where id = %s", (giver,))
        made = env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                          params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now())  # fmt: skip
        assert made is None
        assert env.outbox_rows(conn) == []
    assert env.givers.reads == []


@pytest.mark.parametrize(
    "decision",
    [
        Decision(Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED),
        allowed_decision(redact=frozenset({Field.GIVER_EMAIL})),
        allowed_decision(redact=frozenset({Field.INDIVIDUAL_AMOUNT})),
    ],
)
def test_an_address_is_opened_only_with_a_plain_allow(env: Env, decision: Decision) -> None:
    outbox = Outbox(replace(env.deps, decide=lambda *_: decision))
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        with pytest.raises(PermissionDenied):
            outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                   params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now())  # fmt: skip
        env.user(conn, 1)
        with pytest.raises(PermissionDenied):
            outbox(conn, kind=T.OPERATOR_ACCESS_NOTICE,
                   recipient=Recipient(RecipientKind.OFFICERS), params={"audit_seq": 1},
                   vault=VAULT, at=env.clock.now())  # fmt: skip
    assert env.givers.reads == []
    assert SealPurpose.USER_IDENTITY not in env.sealer.opened


def test_send_after_holds_an_email_back(env: Env) -> None:
    later = env.clock.now() + timedelta(days=30)
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                   params={"gift_id": str(gift)}, vault=VAULT, at=env.clock.now(),
                   send_after=later)  # fmt: skip
        (row,) = env.outbox_rows(conn)
    assert row["send_after"] == later


def test_one_church_cannot_queue_or_see_another_churchs_email(env: Env) -> None:
    other = build_env(env.pool, env.clock)
    with env.tx() as conn:
        giver = env.giver(conn)
        gift = env.gift(conn, giver, env.fund(conn))
        env.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                   params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now())  # fmt: skip
    other.givers.identities[giver] = GiverIdentity("Test Giver 001", "giver001@example.test")
    with other.tx() as conn:
        assert other.outbox_rows(conn) == []
        with pytest.raises(NotFound):
            other.outbox(conn, kind=T.GIFT_RECEIPT, recipient=giver_to(giver),
                         params={"gift_id": str(gift)}, vault=VAULT,
                          at=env.clock.now())  # fmt: skip
        assert other.outbox_rows(conn) == []


@pytest.mark.parametrize(
    ("kind", "params"),
    [
        (T.SCHEDULE_CANCELLED, {"schedule_id": str(uuid4())}),
        (T.GIVER_SIGN_IN_LINK, {"login_token_id": str(uuid4()), "token": "A" * 43}),
        (T.YEAR_END_STATEMENT, {"statement_id": str(uuid4())}),
    ],
)
def test_an_email_about_a_record_that_is_not_there_is_refused(
    env: Env, kind: TemplateKind, params: dict[str, object]
) -> None:
    with env.tx() as conn:
        giver = env.giver(conn)
        with pytest.raises(NotFound):
            env.outbox(conn, kind=kind, recipient=giver_to(giver), params=params, vault=VAULT,  # type: ignore[arg-type]
                       at=env.clock.now())  # fmt: skip
        assert env.outbox_rows(conn) == []


def test_a_user_who_is_not_there_is_not_found(env: Env) -> None:
    with env.tx() as conn, pytest.raises(NotFound):
        repo.get_user(conn, UserId(uuid4()))


def test_notify_works_only_inside_one_churchs_transaction(env: Env) -> None:
    build_env(env.pool, env.clock)  # at least two churches exist
    with env.pool.connection() as conn, pytest.raises(NotFound):
        repo.current_church(conn)
    with service_tx(env.pool) as conn, pytest.raises(NotFound):
        repo.current_church(conn)
    with env.tx() as conn:
        assert repo.current_church(conn) == env.tid
