# SPDX-License-Identifier: AGPL-3.0-or-later
"""``Givers`` (``GiversApi``): find or create by email through the blind index, identity
only behind an allowing ``Decision``, saved payment methods (BUILD.md P02)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest
from psycopg import errors

from giving.authz import decide
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    DenyReason,
    Effect,
    Field,
    Principal,
    PrincipalKind,
    ResourceKind,
    Role,
)
from giving.contracts.givers import GiversApi
from giving.contracts.ledger import GiverStatus, PaymentMethodStatus
from giving.contracts.provider import CardBrand, Funding, MethodKind
from giving.contracts.reasons import AccessReason
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.errors import Conflict, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import GiverId, PaymentMethodId, TenantId, UserId
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.givers import Givers
from giving.givers.api import METHOD_TRANSITIONS, church_of
from giving.vault import open_sealed
from tests.fixtures.factories import fake_ref, giver_email, giver_name, make_church
from tests.fixtures.strict import allowed_decision
from tests.integration.vault.support import (
    bank_state,
    card_state,
    giver_record,
    new_vault,
    send_to,
    steward_looks_up,
)

VAULT = new_vault()
API = Givers()
_people = iter(range(500, 10_000))


def _api_is_the_contract() -> GiversApi:
    return API  # mypy checks that Givers satisfies GiversApi


def _person() -> tuple[str, str]:
    n = next(_people)
    return giver_name(n), giver_email(n)


def _church(pool: Pool, clock: FakeClock) -> TenantId:
    return make_church(pool, clock).tenant_id


def _giver(pool: Pool, tenant: TenantId, clock: FakeClock) -> tuple[GiverId, str, str]:
    name, email = _person()
    with tenant_tx(pool, tenant) as conn:
        giver = API.find_or_create_by_email(
            conn, email=email, name=name, vault=VAULT, at=clock.now()
        )
    return giver.id, name, email


# --- Find or create ---------------------------------------------------------------------


def test_a_giver_is_created_once_and_found_by_any_spelling_of_the_email(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    name, email = _person()
    with tenant_tx(app_pool, tenant) as conn:
        made = API.find_or_create_by_email(
            conn, email=email, name=name, vault=VAULT, at=clock.now()
        )
    clock.advance(timedelta(hours=1))
    with tenant_tx(app_pool, tenant) as conn:
        again = API.find_or_create_by_email(
            conn, email=f"  {email.upper()} ", name="Test Giver 999", vault=VAULT, at=clock.now()
        )
        found = API.find_by_email(conn, email=email.upper(), vault=VAULT)
        identity = API.read_identity(conn, made.id, decision=send_to(tenant, made.id), vault=VAULT)
        row = conn.execute(
            "select email_bidx_key_version, updated_at from givers where id = %s", (made.id,)
        ).fetchone()
    assert again == made == found
    assert made.status is GiverStatus.ACTIVE
    assert made.processor_customer_ref is None
    assert made.created_at == clock.now() - timedelta(hours=1)
    # An existing giver's name is not changed by a later gift.
    assert (identity.name, identity.email) == (name, email)
    assert row == (1, made.created_at)


def test_no_name_or_email_is_stored_in_plain_text(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, name, email = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        row = conn.execute("select * from givers where id = %s", (giver_id,)).fetchone()
    assert row is not None
    stored = b"".join(v if isinstance(v, bytes) else str(v).encode() for v in row)
    for secret in (name, email, email.split("@")[0]):
        assert secret.encode() not in stored
        assert secret.encode().hex().encode() not in stored


def test_the_same_email_is_two_givers_in_two_churches(app_pool: Pool, clock: FakeClock) -> None:
    a, b = _church(app_pool, clock), _church(app_pool, clock)
    name, email = _person()
    made = []
    for tenant in (a, b):
        with tenant_tx(app_pool, tenant) as conn:
            made.append(
                API.find_or_create_by_email(
                    conn, email=email, name=name, vault=VAULT, at=clock.now()
                )
            )
    assert made[0].id != made[1].id
    with tenant_tx(app_pool, a) as conn:
        bidx_a = conn.execute("select email_bidx from givers where id = %s", (made[0].id,))
        first = bidx_a.fetchone()
        # Church A cannot see church B's giver at all.
        with pytest.raises(NotFound):
            API.get_giver(conn, made[1].id)
        with pytest.raises(NotFound):
            API.read_identity(conn, made[1].id, decision=send_to(a, made[1].id), vault=VAULT)
    with tenant_tx(app_pool, b) as conn:
        second = conn.execute(
            "select email_bidx from givers where id = %s", (made[1].id,)
        ).fetchone()
    assert first != second  # the index key is per church


def test_find_by_email_answers_none_for_unknown_and_unusable_addresses(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        # Before the church has any key.
        assert API.find_by_email(conn, email="giver001@example.test", vault=VAULT) is None
    _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        assert API.find_by_email(conn, email="nobody@example.test", vault=VAULT) is None
        assert API.find_by_email(conn, email="not an address", vault=VAULT) is None


def test_bad_names_and_emails_are_refused(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        for email, name in (("not-an-email", "Test Giver 001"), ("a@b.test", "\x00")):
            with pytest.raises(InvalidInput):
                API.find_or_create_by_email(
                    conn, email=email, name=name, vault=VAULT, at=clock.now()
                )
        assert conn.execute("select count(*) from givers").fetchone() == (0,)


def test_two_first_gifts_from_one_address_at_once_make_one_giver(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:  # keys first, so only the giver races
        API.find_or_create_by_email(
            conn, email="setup@example.test", name="Test Giver 000", vault=VAULT, at=clock.now()
        )
    name, email = _person()
    results: list[object] = []
    started = threading.Event()

    def second() -> None:
        try:
            with tenant_tx(app_pool, tenant) as conn:
                started.set()
                results.append(
                    API.find_or_create_by_email(
                        conn, email=email, name=name, vault=VAULT, at=clock.now()
                    )
                )
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            results.append(exc)

    with tenant_tx(app_pool, tenant) as conn:
        first = API.find_or_create_by_email(
            conn, email=email, name=name, vault=VAULT, at=clock.now()
        )
        thread = threading.Thread(target=second)
        thread.start()
        started.wait(5)
        thread.join(0.5)
    thread.join(10)
    assert results == [first]


def test_a_method_cannot_be_pointed_at_a_service_transaction(app_pool: Pool) -> None:
    with service_tx(app_pool) as conn, pytest.raises(InvalidInput):
        church_of(conn)


# --- Identity behind a decision -----------------------------------------------------------


MakeDecision = Callable[[TenantId, GiverId, GiverId], Decision]
"""``(church, the giver opened, another giver of the church) -> decision``."""


def _by(role: Role, action: Action, owner: Callable[[GiverId, GiverId], GiverId]) -> MakeDecision:
    """A real ``authz.decide`` answer for a church user holding ``role``."""

    def make(tenant: TenantId, giver: GiverId, other: GiverId) -> Decision:
        user = Principal(
            kind=PrincipalKind.USER, tenant_id=tenant, user_id=UserId(uuid.uuid4()),
            roles=frozenset({role}), stepped_up=True, reason_code=AccessReason.GIVER_ASKED,
        )  # fmt: skip
        return decide(user, action, giver_record(tenant, owner(giver, other)), ChurchPolicy())

    return make


def _own_record(tenant: TenantId, giver: GiverId, other: GiverId) -> Decision:
    """The giver themselves, viewing their own giving: allowed, nothing withheld, but not an
    action that opens a name."""
    del other
    me = Principal(kind=PrincipalKind.GIVER, tenant_id=tenant, giver_id=giver,
                   roles=frozenset({Role.GIVER}))  # fmt: skip
    return decide(me, Action.VIEW_OWN_GIVING, giver_record(tenant, giver), ChurchPolicy())


OPENS: dict[str, MakeDecision] = {
    "system-sends-to-this-giver": lambda t, g, o: send_to(t, g),
    "steward-looks-up-this-giver": lambda t, g, o: steward_looks_up(t, g),
    "amounts-withheld": lambda t, g, o: allowed_decision(
        tenant_id=t, owner_giver_id=g, redact=frozenset({Field.INDIVIDUAL_AMOUNT})
    ),
}

STAYS_SHUT: dict[str, MakeDecision] = {
    "deny": lambda t, g, o: Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED),
    "decided-for-another-giver": lambda t, g, o: send_to(t, o),
    "steward-looked-up-another-giver": lambda t, g, o: steward_looks_up(t, o),
    "decided-in-another-church": lambda t, g, o: send_to(TenantId(uuid.uuid4()), g),
    "view-totals-unredacted": lambda t, g, o: allowed_decision(
        Action.VIEW_TOTALS, tenant_id=t, owner_giver_id=g
    ),
    "view-totals-by-a-leader": _by(Role.LEADER, Action.VIEW_TOTALS, lambda g, o: g),
    "steward-denied-a-look-up-as-treasurer": _by(
        Role.BOOKKEEPER, Action.LOOK_UP_GIVER, lambda g, o: g
    ),
    "the-giver-own-record": _own_record,
    "not-a-giver-record": lambda t, g, o: allowed_decision(
        tenant_id=t, owner_giver_id=g, kind=ResourceKind.GIFT
    ),
    "name-withheld": lambda t, g, o: allowed_decision(
        tenant_id=t, owner_giver_id=g, redact=frozenset({Field.GIVER_NAME})
    ),
    "email-withheld": lambda t, g, o: allowed_decision(
        tenant_id=t, owner_giver_id=g, redact=frozenset({Field.GIVER_EMAIL})
    ),
}


@pytest.mark.parametrize("make", OPENS.values(), ids=OPENS.keys())
def test_identity_opens_with_a_decision_made_for_this_giver(
    app_pool: Pool, clock: FakeClock, make: MakeDecision
) -> None:
    tenant = _church(app_pool, clock)
    giver_id, name, email = _giver(app_pool, tenant, clock)
    other_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        identity = API.read_identity(
            conn, giver_id, decision=make(tenant, giver_id, other_id), vault=VAULT
        )
    assert (identity.name, identity.email) == (name, email)


@pytest.mark.parametrize("make", STAYS_SHUT.values(), ids=STAYS_SHUT.keys())
def test_identity_stays_shut_without_a_decision_made_for_this_giver(
    app_pool: Pool, clock: FakeClock, make: MakeDecision
) -> None:
    """Decision 14, review F1: a decision for giver X never opens giver Y; one made in
    another church, for another action or kind, or withholding the name or email, opens
    nothing."""
    tenant = _church(app_pool, clock)
    giver_id, name, email = _giver(app_pool, tenant, clock)
    other_id, _, _ = _giver(app_pool, tenant, clock)
    decision = make(tenant, giver_id, other_id)
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(PermissionDenied) as info:
        API.read_identity(conn, giver_id, decision=decision, vault=VAULT)
    assert name not in str(info.value)
    assert email not in str(info.value)


def test_a_hand_made_or_re_pointed_decision_cannot_exist(app_pool: Pool, clock: FakeClock) -> None:
    """The review's demonstration (a hand-made ``Decision(ALLOW)``) is refused when it is
    built, and so is a real decision copied and pointed at another giver."""
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    other_id, _, _ = _giver(app_pool, tenant, clock)
    with pytest.raises(InvalidInput):
        Decision(effect=Effect.ALLOW)
    with pytest.raises(InvalidInput):
        replace(send_to(tenant, other_id), resource=giver_record(tenant, giver_id))


def test_identity_of_an_unknown_giver_is_not_found(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    unknown = GiverId(uuid.uuid4())
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(NotFound):
        API.read_identity(conn, unknown, decision=send_to(tenant, unknown), vault=VAULT)


def test_the_identity_is_sealed_as_the_contract_says(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, name, email = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        row = conn.execute("select identity_sealed from givers where id = %s", (giver_id,))
        stored = row.fetchone()
        assert stored is not None
        plaintext = open_sealed(
            Sealed.decode(bytes(stored[0])),
            tenant_id=tenant,
            purpose=SealPurpose.GIVER_IDENTITY,
            vault=VAULT,
            conn=conn,
            bind=place(SealPurpose.GIVER_IDENTITY, giver_id),
        )
    assert plaintext == f'{{"email":"{email}","name":"{name}"}}'.encode()


# --- Customer reference -----------------------------------------------------------------


def test_the_processor_customer_is_set_once(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    other_id, _, _ = _giver(app_pool, tenant, clock)
    ref, other_ref = fake_ref("cus"), fake_ref("cus")
    with tenant_tx(app_pool, tenant) as conn:
        API.set_customer_ref(conn, giver_id, ref)
        API.set_customer_ref(conn, giver_id, ref)  # the same again is fine
        with pytest.raises(Conflict):
            API.set_customer_ref(conn, giver_id, other_ref)
        # Another giver cannot take the same customer; the transaction carries on.
        with pytest.raises(Conflict):
            API.set_customer_ref(conn, other_id, ref)
        API.set_customer_ref(conn, other_id, other_ref)
        assert API.get_giver(conn, giver_id).processor_customer_ref == ref
        assert API.get_giver(conn, other_id).processor_customer_ref == other_ref
        with pytest.raises(NotFound):
            API.set_customer_ref(conn, GiverId(uuid.uuid4()), fake_ref("cus"))
        with pytest.raises(InvalidInput):
            API.set_customer_ref(conn, giver_id, "cus FAKE")


# --- Erasure ------------------------------------------------------------------------------


def test_an_erased_giver_cannot_be_found_or_read_and_a_new_gift_makes_a_new_giver(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    giver_id, name, email = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        method = API.save_payment_method(conn, giver_id, bank_state(), vault=VAULT, at=clock.now())
        API.erase(conn, giver_id, vault=VAULT, at=clock.now())
        API.erase(conn, giver_id, vault=VAULT, at=clock.now())  # twice is fine
        assert API.get_giver(conn, giver_id).status is GiverStatus.ERASED
        assert API.find_by_email(conn, email=email, vault=VAULT) is None
        with pytest.raises(NotFound):
            API.read_identity(conn, giver_id, decision=send_to(tenant, giver_id), vault=VAULT)
        bank = conn.execute(
            "select bank_name_sealed from payment_methods where id = %s", (method.id,)
        ).fetchone()
        assert bank == (None,)
        with pytest.raises(Conflict):
            API.save_payment_method(conn, giver_id, card_state(), vault=VAULT, at=clock.now())
        fresh = API.find_or_create_by_email(
            conn, email=email, name=name, vault=VAULT, at=clock.now()
        )
    assert fresh.id != giver_id
    with pytest.raises(NotFound), tenant_tx(app_pool, tenant) as conn:
        API.erase(conn, GiverId(uuid.uuid4()), vault=VAULT, at=clock.now())


# --- Saved payment methods ----------------------------------------------------------------


def test_a_card_is_saved_once_and_read_back(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    state = card_state()
    with tenant_tx(app_pool, tenant) as conn:
        saved = API.save_payment_method(conn, giver_id, state, vault=VAULT, at=clock.now())
        again = API.save_payment_method(conn, giver_id, state, vault=VAULT, at=clock.now())
        assert API.get_payment_method(conn, saved.id) == saved == again
        assert API.list_payment_methods(conn, giver_id) == [saved]
    assert saved.kind is MethodKind.CARD
    assert saved.card_brand is CardBrand.VISA
    assert saved.funding is Funding.CREDIT
    assert saved.last4 == "4242"
    assert saved.status is PaymentMethodStatus.ACTIVE


def test_a_bank_name_is_stored_only_sealed(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        saved = API.save_payment_method(
            conn, giver_id, bank_state(bank="FAKE Test Bank 777"), vault=VAULT, at=clock.now()
        )
        row = conn.execute(
            "select bank_name_sealed, card_brand, funding from payment_methods where id = %s",
            (saved.id,),
        ).fetchone()
        assert row is not None
        assert b"Test Bank" not in bytes(row[0])
        opened = open_sealed(
            Sealed.decode(bytes(row[0])),
            tenant_id=tenant,
            purpose=SealPurpose.BANK_NAME,
            vault=VAULT,
            conn=conn,
            bind=place(SealPurpose.BANK_NAME, saved.id),
        )
    assert opened == b"FAKE Test Bank 777"
    assert row[1:] == (None, "unknown")
    assert saved.card_brand is None
    assert "Test Bank" not in repr(saved)


def test_a_bank_account_awaiting_verification_becomes_active_when_verified(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    pending = bank_state(verified=False, mandate=False)
    with tenant_tx(app_pool, tenant) as conn:
        first = API.save_payment_method(conn, giver_id, pending, vault=VAULT, at=clock.now())
        assert first.status is PaymentMethodStatus.PENDING_VERIFICATION
        assert first.mandate_ref is None
        # Seen again, still unverified: unchanged.
        assert (
            API.save_payment_method(conn, giver_id, pending, vault=VAULT, at=clock.now()) == first
        )
        # Cannot be made active by hand without its mandate.
        with pytest.raises(Conflict):
            API.set_payment_method_status(
                conn, first.id, PaymentMethodStatus.ACTIVE, at=clock.now()
            )
        verified = replace(pending, verified=True, mandate_ref=fake_ref("mandate"))
        active = API.save_payment_method(conn, giver_id, verified, vault=VAULT, at=clock.now())
    assert active.id == first.id
    assert active.status is PaymentMethodStatus.ACTIVE
    assert active.mandate_ref == verified.mandate_ref


def test_a_method_cannot_be_moved_to_another_giver(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    one, _, _ = _giver(app_pool, tenant, clock)
    two, _, _ = _giver(app_pool, tenant, clock)
    state = card_state()
    with tenant_tx(app_pool, tenant) as conn:
        API.save_payment_method(conn, one, state, vault=VAULT, at=clock.now())
        with pytest.raises(Conflict):
            API.save_payment_method(conn, two, state, vault=VAULT, at=clock.now())
        with pytest.raises(Conflict):
            API.save_payment_method(
                conn, one, replace(bank_state(), payment_method_ref=state.payment_method_ref),
                vault=VAULT, at=clock.now(),
            )  # fmt: skip
        assert API.list_payment_methods(conn, two) == []


def test_another_customers_card_is_refused(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    mine = fake_ref("cus")
    with tenant_tx(app_pool, tenant) as conn:
        API.set_customer_ref(conn, giver_id, mine)
        with pytest.raises(Conflict):
            API.save_payment_method(
                conn, giver_id, card_state(customer_ref=fake_ref("cus")), vault=VAULT,
                at=clock.now(),
            )  # fmt: skip
        ok = API.save_payment_method(
            conn, giver_id, card_state(customer_ref=mine), vault=VAULT, at=clock.now()
        )
    assert ok.status is PaymentMethodStatus.ACTIVE


@pytest.mark.parametrize(
    "change",
    [
        {"usable": False},
        {"bank_name": "FAKE Test Bank"},
        {"last4": "42"},
        {"payment_method_ref": "pm FAKE"},
        {"customer_ref": "cus FAKE"},
        {"mandate_ref": ""},
    ],
    ids=lambda c: next(iter(c)),
)
def test_a_bad_card_is_refused(app_pool: Pool, clock: FakeClock, change: dict[str, object]) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(InvalidInput):
        API.save_payment_method(
            conn, giver_id, replace(card_state(), **change), vault=VAULT, at=clock.now()
        )


@pytest.mark.parametrize(
    "change",
    [
        {"card_brand": CardBrand.VISA},
        {"funding": Funding.DEBIT},
        {"mandate_ref": None},
        {"bank_name": ""},
        {"bank_name": "x" * 201},
    ],
    ids=["brand", "funding", "no-mandate", "empty-name", "long-name"],
)
def test_a_bad_bank_account_is_refused(
    app_pool: Pool, clock: FakeClock, change: dict[str, object]
) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(InvalidInput):
        API.save_payment_method(
            conn, giver_id, replace(bank_state(), **change), vault=VAULT, at=clock.now()
        )


def test_methods_of_unknown_givers_and_unknown_methods_are_not_found(
    app_pool: Pool, clock: FakeClock
) -> None:
    tenant = _church(app_pool, clock)
    with tenant_tx(app_pool, tenant) as conn:
        with pytest.raises(NotFound):
            API.save_payment_method(
                conn, GiverId(uuid.uuid4()), card_state(), vault=VAULT, at=clock.now()
            )
        with pytest.raises(NotFound):
            API.get_payment_method(conn, PaymentMethodId(uuid.uuid4()))
        with pytest.raises(NotFound):
            API.set_payment_method_status(
                conn, PaymentMethodId(uuid.uuid4()), PaymentMethodStatus.BLOCKED, at=clock.now()
            )
        assert API.list_payment_methods(conn, GiverId(uuid.uuid4())) == []


def test_another_churchs_method_is_not_found(app_pool: Pool, clock: FakeClock) -> None:
    a, b = _church(app_pool, clock), _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, a, clock)
    with tenant_tx(app_pool, a) as conn:
        method = API.save_payment_method(conn, giver_id, card_state(), vault=VAULT, at=clock.now())
    with tenant_tx(app_pool, b) as conn:
        with pytest.raises(NotFound):
            API.get_payment_method(conn, method.id)
        with pytest.raises(NotFound):
            API.set_payment_method_status(
                conn, method.id, PaymentMethodStatus.REMOVED, at=clock.now()
            )
        assert API.list_payment_methods(conn, giver_id) == []


def test_methods_are_listed_oldest_first(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    saved = []
    for _ in range(3):
        clock.advance(timedelta(minutes=1))
        with tenant_tx(app_pool, tenant) as conn:
            saved.append(
                API.save_payment_method(conn, giver_id, card_state(), vault=VAULT, at=clock.now())
            )
    with tenant_tx(app_pool, tenant) as conn:
        assert API.list_payment_methods(conn, giver_id) == saved


@pytest.mark.parametrize("start", list(PaymentMethodStatus))
@pytest.mark.parametrize("target", list(PaymentMethodStatus))
def test_a_method_moves_only_as_the_table_allows(
    app_pool: Pool, clock: FakeClock, start: PaymentMethodStatus, target: PaymentMethodStatus
) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        verified = start is not PaymentMethodStatus.PENDING_VERIFICATION
        method = API.save_payment_method(
            conn, giver_id, bank_state(verified=verified), vault=VAULT, at=clock.now()
        )
        if start in (PaymentMethodStatus.BLOCKED, PaymentMethodStatus.REMOVED):
            method = API.set_payment_method_status(conn, method.id, start, at=clock.now())
        assert method.status is start
        clock.advance(timedelta(seconds=1))
        if target is start or target in METHOD_TRANSITIONS[start]:
            moved = API.set_payment_method_status(conn, method.id, target, at=clock.now())
            assert moved.status is target
            assert API.get_payment_method(conn, method.id) == moved
        else:
            with pytest.raises(Conflict):
                API.set_payment_method_status(conn, method.id, target, at=clock.now())


def test_a_blocked_or_removed_method_never_becomes_usable_again(
    app_pool: Pool, clock: FakeClock
) -> None:
    """Written out, not read from ``METHOD_TRANSITIONS``: a method blocked after a failure
    the processor says is permanent is never charged again; the giver adds a new one."""
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    usable = (PaymentMethodStatus.ACTIVE, PaymentMethodStatus.PENDING_VERIFICATION)
    with tenant_tx(app_pool, tenant) as conn:
        method = API.save_payment_method(conn, giver_id, card_state(), vault=VAULT, at=clock.now())
        API.set_payment_method_status(conn, method.id, PaymentMethodStatus.BLOCKED, at=clock.now())
        for status in usable:
            with pytest.raises(Conflict):
                API.set_payment_method_status(conn, method.id, status, at=clock.now())
        API.set_payment_method_status(conn, method.id, PaymentMethodStatus.REMOVED, at=clock.now())
        for status in (*usable, PaymentMethodStatus.BLOCKED):
            with pytest.raises(Conflict):
                API.set_payment_method_status(conn, method.id, status, at=clock.now())
        assert API.get_payment_method(conn, method.id).status is PaymentMethodStatus.REMOVED


def test_removed_is_final_even_for_a_direct_write(app_pool: Pool, clock: FakeClock) -> None:
    """The database agrees with ``METHOD_TRANSITIONS`` on the one rule it enforces itself."""
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    with tenant_tx(app_pool, tenant) as conn:
        method = API.save_payment_method(conn, giver_id, card_state(), vault=VAULT, at=clock.now())
        API.set_payment_method_status(conn, method.id, PaymentMethodStatus.REMOVED, at=clock.now())
    with tenant_tx(app_pool, tenant) as conn, pytest.raises(errors.RaiseException):
        conn.execute("update payment_methods set status = 'active' where id = %s", (method.id,))


def test_a_method_without_last_four_or_brand_is_saved(app_pool: Pool, clock: FakeClock) -> None:
    tenant = _church(app_pool, clock)
    giver_id, _, _ = _giver(app_pool, tenant, clock)
    state = replace(card_state(), last4=None, card_brand=None, funding=Funding.UNKNOWN)
    with tenant_tx(app_pool, tenant) as conn:
        saved = API.save_payment_method(conn, giver_id, state, vault=VAULT, at=clock.now())
    assert (saved.last4, saved.card_brand, saved.funding) == (None, None, Funding.UNKNOWN)
