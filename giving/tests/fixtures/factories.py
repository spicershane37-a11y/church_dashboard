# SPDX-License-Identifier: AGPL-3.0-or-later
"""Factories for test data that is obviously fake (BUILD.md 2.1 rule 4, PLAN 6.1).

Every person is ``Test Giver 001`` / ``giver001@example.test``; every church is
``Test Church 001`` with slug ``test-church-001``; every key is ``rk_test_FAKE...``;
every webhook secret is ``whsec_FAKE...`` (too short to look real). Numbers come from
counters, so a run is the same every time apart from the random database ids.

``tests/security/test_fixtures_look_fake.py`` checks what these produce, and scans the tree
for anything that looks real.

The database helpers write through ``giving_app`` with ``tenant_tx`` and ``service_tx``,
exactly as package code will, so they also prove the grants are enough.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import psycopg

from giving.audit.macs import sealing_database_entries
from giving.contracts.authz import ChurchPolicy
from giving.contracts.ledger import idempotency_key_for
from giving.contracts.provider import ALL_MONEY_ROUTES, Capabilities, KeyKind
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.vault import IndexPurpose, KeyVault, Sealed, index_message
from giving.core.clock import FakeClock
from giving.core.ids import (
    AttemptId,
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
    TenantId,
    UserId,
)
from giving.db.pool import Conn, Pool
from giving.db.tx import service_tx, tenant_tx
from giving.integrity import rows as integrity_rows

# Church numbers start far above every person number a test uses (``user_email(n)``, up to
# a few thousand): a church's first officer is ``user_email(<church number>)``, and a test's
# own person of the same number would otherwise collide with them once the session had made
# that many churches (the order-dependent steward test the hardening reviews saw).
_church_numbers = itertools.count(100_001)
_person_numbers = itertools.count(1)
_ref_numbers = itertools.count(1)

# A fixed key, used only to make fake blind indexes look the right shape.
FAKE_INDEX_KEY = b"FAKE-test-index-key-not-a-secret"


# --- Pure fake values ---------------------------------------------------------------------


def giver_name(n: int) -> str:
    return f"Test Giver {n:03d}"


def giver_email(n: int) -> str:
    return f"giver{n:03d}@example.test"


def user_name(n: int) -> str:
    return f"Test Officer {n:03d}"


def user_email(n: int) -> str:
    return f"officer{n:03d}@example.test"


def church_name(n: int) -> str:
    return f"Test Church {n:03d}"


def restricted_key(n: int, *, live: bool = False) -> str:
    """A fake restricted key. ``live=True`` gives ``rk_live_FAKE`` plus a short number, which
    the tree scan still treats as fake (too short to be real)."""
    return f"rk_live_FAKE{n:03d}" if live else f"rk_test_FAKE{n:03d}"


def webhook_secret(n: int) -> str:
    return f"whsec_FAKE{n:03d}"


def fake_ref(prefix: str) -> str:
    """A fake processor id such as ``pi_FAKE000001``."""
    return f"{prefix}_FAKE{next(_ref_numbers):06d}"


def fake_sealed() -> bytes:
    """Bytes in the sealed-value format, holding nothing (P02 will make real ones)."""
    return Sealed(key_version=1, nonce=bytes(12), ciphertext=b"\x00" * 32).encode()


def fake_bidx(purpose: IndexPurpose, value: str) -> bytes:
    return hmac.new(FAKE_INDEX_KEY, index_message(purpose, value), hashlib.sha256).digest()


SAFE_CAPABILITIES = Capabilities(
    can_refund=False,
    can_payout=False,
    can_transfer=False,
    can_edit_bank=False,
    can_create_payments=True,
    key_kind=KeyKind.RESTRICTED,
    livemode=False,
    refused_routes=ALL_MONEY_ROUTES,
)


# --- Database rows ------------------------------------------------------------------------


@dataclass(frozen=True)
class Church:
    tenant_id: TenantId
    number: int
    slug: str


def church_profile(n: int) -> ChurchProfile:
    """A complete, obviously fake church profile."""
    return ChurchProfile(
        legal_name=church_name(n),
        address_lines=(f"{n} Test Street", "Testville, TS 00000"),
        phone="555-0100",
        contact_email=f"office{n:03d}@example.test",
    )


CREATE_TENANT = "select create_tenant(%s, %s, %s, %s, %s, %s, %s, %s, %s)"


def create_tenant_args(
    n: int, slug: str, time_zone: str, now: object, *, profile: ChurchProfile | None = None
) -> tuple[object, ...]:
    """Arguments for ``create_tenant()``: default settings, limits $5 to $10,000, daily
    ceiling $50,000."""
    return (
        slug,
        church_name(n),
        time_zone,
        json.dumps((profile or church_profile(n)).to_json()),
        json.dumps(ChurchPolicy().to_json()),
        json.dumps(Features().to_json()),
        json.dumps(FeeRates().to_json()),
        json.dumps(Limits().to_json()),
        now,
    )


def next_church_number() -> int:
    """The next church number for the whole test session.

    Every test that makes a church slug ``test-church-NNN`` must draw from this one counter
    (directly or through ``make_church``); a second counter in the same namespace collides
    once the suite has made enough churches (the Phase 1 "ten tenancy failures").
    """
    return next(_church_numbers)


def make_church(pool: Pool, clock: FakeClock, *, time_zone: str = "America/New_York") -> Church:
    """A pending church with its settings and rate-check rows, made as the operator does."""
    n = next_church_number()
    slug = f"test-church-{n:03d}"
    with service_tx(pool) as conn:
        row = conn.execute(CREATE_TENANT, create_tenant_args(n, slug, time_zone, clock.now()))
        created = row.fetchone()
    assert created is not None
    return Church(tenant_id=TenantId(created[0]), number=n, slug=slug)


def insert_fund(
    conn: Conn, tenant_id: TenantId, clock: FakeClock, name: str | None = None
) -> FundId:
    now = clock.now()
    row = conn.execute(
        "insert into funds (tenant_id, name, created_at, updated_at)"
        " values (%s, %s, %s, %s) returning id",
        (tenant_id, name or f"Test Fund {next(_ref_numbers):06d}", now, now),
    ).fetchone()
    assert row is not None
    return FundId(row[0])


def insert_giver(conn: Conn, tenant_id: TenantId, clock: FakeClock) -> GiverId:
    n = next(_person_numbers)
    now = clock.now()
    row = conn.execute(
        "insert into givers (tenant_id, processor_customer_ref, email_bidx,"
        " email_bidx_key_version, identity_sealed, created_at, updated_at)"
        " values (%s, %s, %s, 1, %s, %s, %s) returning id",
        (
            tenant_id,
            fake_ref("cus"),
            fake_bidx(IndexPurpose.GIVER_EMAIL, giver_email(n)),
            fake_sealed(),
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return GiverId(row[0])


def account_for(conn: Conn, tenant_id: TenantId, clock: FakeClock) -> ProviderAccountId:
    """The church's processor account: its first one, or a new active fake test account."""
    row = conn.execute("select id from provider_accounts order by created_at, id limit 1")
    found = row.fetchone()
    if found is not None:
        return ProviderAccountId(found[0])
    now = clock.now()
    made = conn.execute(
        "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
        " webhook_secret_sealed, capabilities, capabilities_probed_at, status, created_at,"
        " updated_at) values (%s, 'fake', 'test', %s, %s, %s, %s, 'pending', %s, %s)"
        " returning id",
        (
            tenant_id,
            fake_sealed(),
            fake_sealed(),
            json.dumps(SAFE_CAPABILITIES.to_json()),
            now,
            now,
            now,
        ),
    ).fetchone()
    assert made is not None
    activate_first_account(conn, ProviderAccountId(made[0]), now)
    return ProviderAccountId(made[0])


def signed_state(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> None:
    """The church's first signed manifest (fix-integrity-2 item 5), of its state at the end
    of this transaction, as ``create-church`` makes it: for a church a test made with
    ``make_church`` (no program) and then sets up through the real packages. Without one,
    every change the program makes is refused (the manifest is missing)."""
    from giving.integrity import manifest

    manifest.create(conn, tenant_id, vault=vault, at=at)


def resigned_state(conn: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> None:
    """Sign the church's rows as they stand (``manifest.accept``, what ``recover-integrity``
    does): after a test changed a row by hand, standing in for a step of the program or of
    two officers, so that the program's next change is not refused for it."""
    from giving.integrity import manifest

    manifest.accept(conn, tenant_id, vault=vault, at=at)


def every_user_left(owner: Conn, tenant_id: TenantId, *, vault: KeyVault, at: datetime) -> None:
    """Disable every user of the church as the owner (a set-up: the last officer left), with
    each status's MAC and the signed manifest the program would have written
    (fix-integrity-2); without them the program refuses its next change to the church."""
    from giving.integrity.users import seal_user_status

    owner.execute("update users set status = 'disabled'")
    for (user_id,) in owner.execute("select id from users").fetchall():
        seal_user_status(owner, tenant_id, user_id, "disabled", vault=vault, at=at)
    resigned_state(owner, tenant_id, vault=vault, at=at)


def agreed_policy(
    tenant_id: TenantId,
    policy: ChurchPolicy,
    *,
    vault: KeyVault | None = None,
    at: datetime | None = None,
) -> None:
    """Set a church's privacy policy as if two eligible officers had agreed it (a test
    set-up). Since migration 0009 the program's login writes the policy only through
    ``policy_set`` (changes one officer may make) and ``policy_decide`` (an eligible second
    officer's approval), so this stands in for that approval as the database's owner."""
    with owner_tx(tenant_id) as owner:
        owner.execute("update tenant_settings set policy = %s", (json.dumps(policy.to_json()),))
        if vault is not None and at is not None:
            # With the church's key: the policy's MAC and the signed manifest follow, as the
            # program writes them on an approval (fix-integrity-2 item 2); without them the
            # program reads the policy as damaged and falls back to the locked policy.
            from giving.integrity.policy import CREATED, seal_policy

            seal_policy(owner, tenant_id, set_by=CREATED, vault=vault, at=at)
            resigned_state(owner, tenant_id, vault=vault, at=at)


@contextmanager
def owner_tx(tenant_id: TenantId) -> Iterator[Conn]:
    """A transaction of the session database's owner in one church (row security still
    applies to the owner: FORCE). For tests of a rule the program's login can no longer reach
    at all (migration 0009's activation guard), and for set-ups that stand in for an
    agreement of two officers."""
    from tests.conftest import SESSION_DB

    with psycopg.Connection.connect(SESSION_DB["owner_url"]) as owner, owner.transaction():
        owner.execute("select set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield owner


def activate_first_account(conn: Conn, account_id: ProviderAccountId, at: datetime) -> None:
    """Make a pending, probed-safe account active the only way the program's login may
    (migration 0009): a change of mode ``first`` (the church has never had an active
    account), proposed and applied by the program itself."""
    conn.execute(
        "select church_change_apply(church_change_propose('processor_account', 'first', null,"
        " 'system', 'tests', %s, null, %s), %s)",
        (account_id, at, at),
    )


def insert_payment_method(
    conn: Conn, tenant_id: TenantId, giver_id: GiverId, clock: FakeClock, *, kind: str = "card"
) -> PaymentMethodId:
    now = clock.now()
    card = kind == "card"
    row = conn.execute(
        "insert into payment_methods (tenant_id, giver_id, processor_ref, kind, card_brand,"
        " bank_name_sealed, last4, funding, mandate_ref, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, '4242', %s, %s, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            fake_ref("pm"),
            kind,
            "visa" if card else None,
            None if card else fake_sealed(),
            "debit" if card else "unknown",
            None if card else fake_ref("mandate"),
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return PaymentMethodId(row[0])


AUTHORIZATION_TEXT = "DRAFT. Permission for a repeating card gift (test wording)."


def insert_authorization(
    conn: Conn,
    tenant_id: TenantId,
    giver_id: GiverId,
    pm_id: PaymentMethodId | None,
    clock: FakeClock,
    *,
    schedule_id: ScheduleId | None,
    kind: str = "recurring_card",
) -> AuthorizationId:
    row = conn.execute(
        "insert into authorizations (tenant_id, giver_id, payment_method_id, schedule_id, kind,"
        " wording_version, text_sealed, text_key_version, text_sha256, accepted_at)"
        " values (%s, %s, %s, %s, %s, 'draft-1', %s, 1, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            pm_id,
            schedule_id,
            kind,
            fake_sealed(),
            hashlib.sha256(AUTHORIZATION_TEXT.encode()).digest(),
            clock.now(),
        ),
    ).fetchone()
    assert row is not None
    return AuthorizationId(row[0])


START_DATE = date(2027, 1, 1)


def insert_schedule(
    conn: Conn,
    tenant_id: TenantId,
    giver_id: GiverId,
    fund_id: FundId,
    clock: FakeClock,
    *,
    amount_cents: int = 5000,
    start: date = START_DATE,
) -> ScheduleId:
    """A monthly schedule on the 1st, ``pending_setup`` (no method or authorization yet)."""
    now = clock.now()
    row = conn.execute(
        "insert into schedules (tenant_id, giver_id, fund_id, amount_cents, cadence,"
        " anchor_day_1, start_date, created_at, updated_at)"
        " values (%s, %s, %s, %s, 'monthly', %s, %s, %s, %s) returning id",
        (tenant_id, giver_id, fund_id, amount_cents, start.day, start, now, now),
    ).fetchone()
    assert row is not None
    return ScheduleId(row[0])


def activate_schedule(
    conn: Conn,
    schedule_id: ScheduleId,
    pm_id: PaymentMethodId,
    auth_id: AuthorizationId,
    *,
    next_due: date | None = None,
) -> None:
    conn.execute(
        "update schedules set status = 'active', payment_method_id = %s, authorization_id = %s,"
        " next_due_date = coalesce(%s, start_date) where id = %s",
        (pm_id, auth_id, next_due, schedule_id),
    )


@dataclass(frozen=True)
class ActiveSchedule:
    schedule_id: ScheduleId
    pm_id: PaymentMethodId
    auth_id: AuthorizationId


def insert_active_schedule(
    conn: Conn,
    tenant_id: TenantId,
    giver_id: GiverId,
    fund_id: FundId,
    clock: FakeClock,
    *,
    amount_cents: int = 5000,
) -> ActiveSchedule:
    """The recurring set-up order (decision D28): schedule, method, authorization, active."""
    schedule_id = insert_schedule(
        conn, tenant_id, giver_id, fund_id, clock, amount_cents=amount_cents
    )
    pm_id = insert_payment_method(conn, tenant_id, giver_id, clock)
    auth_id = insert_authorization(conn, tenant_id, giver_id, pm_id, clock, schedule_id=schedule_id)
    activate_schedule(conn, schedule_id, pm_id, auth_id)
    return ActiveSchedule(schedule_id, pm_id, auth_id)


def insert_gift(
    conn: Conn,
    tenant_id: TenantId,
    giver_id: GiverId,
    fund_id: FundId,
    clock: FakeClock,
    *,
    amount_cents: int = 5000,
    schedule_id: ScheduleId | None = None,
    due_date: date | None = None,
    status: str = "created",
) -> GiftId:
    """A gift and its first event, as the ledger writes them."""
    now = clock.now()
    account = account_for(conn, tenant_id, clock)
    row = conn.execute(
        "insert into gifts (tenant_id, giver_id, fund_id, schedule_id, due_date,"
        " provider_account_id, amount_cents, status, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            fund_id,
            schedule_id,
            due_date,
            account,
            amount_cents,
            status,
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    gift_id = GiftId(row[0])
    insert_event(conn, tenant_id, gift_id, None, "created", clock, reason="gift_created")
    return gift_id


def insert_event(
    conn: Conn,
    tenant_id: TenantId,
    gift_id: GiftId,
    from_status: str | None,
    to_status: str,
    clock: FakeClock,
    *,
    reason: str,
    attempt_id: AttemptId | None = None,
) -> None:
    conn.execute(
        "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
        " reason_code, attempt_id) values (%s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, gift_id, from_status, to_status, clock.now(), reason, attempt_id),
    )


def move_gift(
    conn: Conn,
    gift_id: GiftId,
    to_status: str,
    clock: FakeClock,
    *,
    reason: str = "payment_succeeded",
    attempt_id: AttemptId | None = None,
) -> None:
    """Move a gift to ``to_status`` with its event, as the ledger would (one function)."""
    row = conn.execute("select tenant_id, status from gifts where id = %s", (gift_id,)).fetchone()
    assert row is not None
    tenant_id, current = TenantId(row[0]), str(row[1])
    insert_event(conn, tenant_id, gift_id, current, to_status, clock, reason=reason,
                 attempt_id=attempt_id)  # fmt: skip
    now = clock.now()
    if to_status == "succeeded":
        conn.execute(
            "update gifts set status = 'succeeded', succeeded_at = %s, effective_date = %s,"
            " payment_ref = %s, method_kind = coalesce(method_kind, 'card'), updated_at = %s"
            " where id = %s",
            (now, now.date(), fake_ref("pi"), now, gift_id),
        )
    else:
        conn.execute(
            "update gifts set status = %s, updated_at = %s where id = %s",
            (to_status, now, gift_id),
        )


def succeed_gift(conn: Conn, gift_id: GiftId, clock: FakeClock) -> None:
    """Move a gift to ``succeeded`` (with its event), as the ledger would."""
    move_gift(conn, gift_id, "succeeded", clock)


def insert_attempt(
    conn: Conn,
    tenant_id: TenantId,
    gift_id: GiftId,
    clock: FakeClock,
    *,
    kind: str = "saved_charge",
) -> AttemptId:
    """The next attempt of a gift, for its total, on its account."""
    row = conn.execute(
        "select coalesce(max(a.attempt_no), 0) + 1, g.total_cents, g.provider_account_id"
        " from gifts g left join gift_attempts a on a.gift_id = g.id where g.id = %s"
        " group by g.total_cents, g.provider_account_id",
        (gift_id,),
    ).fetchone()
    assert row is not None
    number, total, account = row
    made = conn.execute(
        "insert into gift_attempts (tenant_id, gift_id, attempt_no, kind, provider_account_id,"
        " amount_cents, idempotency_key, started_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (
            tenant_id,
            gift_id,
            number,
            kind,
            account,
            total,
            idempotency_key_for(gift_id, number),
            clock.now(),
        ),
    ).fetchone()
    assert made is not None
    return AttemptId(made[0])


def insert_user(conn: Conn, tenant_id: TenantId, clock: FakeClock) -> UserId:
    n = next(_person_numbers)
    now = clock.now()
    row = conn.execute(
        "insert into users (tenant_id, email_bidx, email_bidx_key_version, identity_sealed,"
        " totp_secret_sealed, status, created_at, updated_at)"
        " values (%s, %s, 1, %s, %s, 'active', %s, %s) returning id",
        (
            tenant_id,
            fake_bidx(IndexPurpose.USER_EMAIL, user_email(n)),
            fake_sealed(),
            fake_sealed(),
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return UserId(row[0])


def insert_payout(
    conn: Conn,
    tenant_id: TenantId,
    clock: FakeClock,
    *,
    arrival: date,
    reconcile_status: str = "matched",
    amount_cents: int = 10_000,
) -> object:
    now = clock.now()
    row = conn.execute(
        "insert into payouts (tenant_id, provider_account_id, processor_payout_ref,"
        " amount_cents, arrival_date, processor_status, reconcile_status, mismatch_cents,"
        " reconciled_at, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, 'paid', %s, %s, %s, %s, %s) returning id",
        (
            tenant_id,
            account_for(conn, tenant_id, clock),
            fake_ref("po"),
            amount_cents,
            arrival,
            reconcile_status,
            1 if reconcile_status == "mismatch" else 0,
            None if reconcile_status == "pending" else now,
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def grant_role_row(
    conn: Conn,
    user_id: UserId,
    role: str,
    clock: FakeClock,
    *,
    by: UserId | None = None,
    effective_now: bool = True,
    vault: KeyVault | None = None,
) -> None:
    """A ``user_roles`` row as the program now writes one: through ``role_grant`` (migration
    0002, decision 16), which writes the audit entry too. A steward waits a day unless
    ``effective_now`` back-dates the grant by a day so it is effective now (tests only).

    An officer after the church's first (migration 0009) is granted by an active officer
    (``by``, or the church's first active one) and takes effect a day later: the caller
    moves the clock (``OFFICER_GRANT_DELAY``) before it counts.

    With ``vault`` (a church with real keys), the row gets its MAC and the audit entry the
    function wrote gets the program's MAC, as ``authz.roles`` does (fix-integrity item 2):
    without it the row is no role to the program."""
    now = clock.now()
    granted = now - timedelta(days=1) if role == "steward" and effective_now else now
    effective = granted + timedelta(days=1) if role == "steward" else granted
    if role == "officer" and conn.execute("select church_had_officer()").fetchone() == (True,):
        effective = now + timedelta(days=1)
        if by is None:
            found = conn.execute(
                "select r.user_id from user_roles r join users u on u.id = r.user_id"
                " where r.role = 'officer' and r.effective_at <= %s and u.status = 'active'"
                " order by r.effective_at limit 1",
                (now,),
            ).fetchone()
            by = None if found is None else UserId(found[0])
    if vault is None:
        conn.execute(
            "select role_grant(%s, %s, %s, 'system', 'tests', %s, %s)",
            (user_id, role, by, effective, granted),
        )
        return
    ((tenant_id,),) = conn.execute("select app_tenant_id()").fetchall()
    with sealing_database_entries(conn, TenantId(tenant_id), vault=vault, at=now):
        conn.execute(
            "select role_grant(%s, %s, %s, 'system', 'tests', %s, %s)",
            (user_id, role, by, effective, granted),
        )
        ((granted_at, granted_by, effective_at),) = conn.execute(
            "select granted_at, granted_by, effective_at from user_roles"
            " where user_id = %s and role = %s",
            (user_id, role),
        ).fetchall()
        bound = integrity_rows.role(user_id, role, granted_at=granted_at, granted_by=granted_by,
                                    effective_at=effective_at)  # fmt: skip
        conn.execute(
            "select user_role_seal(%s, %s, %s)",
            (user_id, role, integrity_rows.mac(conn, TenantId(tenant_id), bound, vault=vault,
                                               at=now)),
        )  # fmt: skip


def append_audit_row(
    conn: Conn,
    tenant_id: TenantId,
    clock: FakeClock,
    *,
    action: str = "test.entry",
    subject_id: str = "c",
) -> tuple[int, bytes]:
    """One audit entry through ``append_audit`` (migration 0002, decision 17); returns its seq
    and hash."""
    row = conn.execute(
        "select seq, hash from append_audit(%s, %s, 'system', 'tests', %s, 'church', %s,"
        " null, null, '{}')",
        (tenant_id, clock.now(), action, subject_id),
    ).fetchone()
    assert row is not None
    return int(row[0]), bytes(row[1])


def prepare_for_activation(
    conn: Conn, tenant_id: TenantId, clock: FakeClock, *, keys: bool = True, officer: bool = True
) -> UserId | None:
    """What migration 0002 needs before a church may become active, besides its account and
    profile: both data keys (fake wrapped bytes, unless the church already has keys or
    ``keys=False`` because the test made real ones) and an active officer (unless
    ``officer=False``: the church has one). Returns the officer made."""
    now = clock.now()
    has_keys = conn.execute("select 1 from tenant_keys limit 1").fetchone()
    if keys and has_keys is None:
        conn.execute(
            "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version,"
            " wrapped_key, created_at) values (%s, 'seal', 1, 'local-test', 1, %s, %s),"
            " (%s, 'index', 1, 'local-test', 1, %s, %s)",
            (tenant_id, b"FAKE-wrapped", now, tenant_id, b"FAKE-wrapped", now),
        )
    if not officer:
        return None
    user_id = insert_user(conn, tenant_id, clock)
    grant_role_row(conn, user_id, "officer", clock)
    return user_id


@dataclass(frozen=True)
class PopulatedChurch:
    church: Church
    giver_id: GiverId
    fund_id: FundId
    gift_id: GiftId
    user_id: UserId


def populate_church(pool: Pool, clock: FakeClock) -> PopulatedChurch:
    """A church with at least one row in every church table (for the separation tests)."""
    church = make_church(pool, clock)
    tid = church.tenant_id
    now = clock.now()
    with tenant_tx(pool, tid) as conn:
        conn.execute(
            "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version,"
            " wrapped_key, created_at) values (%s, 'seal', 1, 'local-test', 1, %s, %s),"
            " (%s, 'index', 1, 'local-test', 1, %s, %s)",
            (tid, b"FAKE-wrapped", now, tid, b"FAKE-wrapped", now),
        )
        account = account_for(conn, tid, clock)
        fund_id = insert_fund(conn, tid, clock)
        giver_id = insert_giver(conn, tid, clock)
        schedule = insert_active_schedule(conn, tid, giver_id, fund_id, clock)
        gift_id = insert_gift(
            conn, tid, giver_id, fund_id, clock, schedule_id=schedule.schedule_id,
            due_date=START_DATE,
        )  # fmt: skip
        attempt = insert_attempt(conn, tid, gift_id, clock)
        conn.execute(
            "update gift_attempts set status = 'succeeded', finished_at = %s, payment_ref = %s"
            " where id = %s",
            (now, fake_ref("pi"), attempt),
        )
        move_gift(conn, gift_id, "succeeded", clock, attempt_id=attempt)
        conn.execute(  # migration 0011 (R3 F6): the schedule was given under the address
            "insert into gift_claims (tenant_id, giver_id, schedule_id, status, created_at)"
            " values (%s, %s, %s, 'unconfirmed', %s)",
            (tid, giver_id, schedule.schedule_id, now),
        )
        adjustment = conn.execute(
            "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
            " occurred_at, recorded_at, effective_date)"
            " values (%s, %s, 'refund', -100, %s, %s, %s, %s) returning id",
            (tid, gift_id, fake_ref("re"), now, now, now.date()),
        ).fetchone()
        assert adjustment is not None
        conn.execute(
            "insert into provider_events (tenant_id, provider_account_id, event_id, type,"
            " object_kind, object_ref, livemode, created_at, received_at)"
            " values (%s, %s, %s, 'payment_intent.succeeded', 'payment', %s, false, %s, %s)",
            (tid, account, fake_ref("evt"), fake_ref("pi"), now, now),
        )
        payout_id = insert_payout(conn, tid, clock, arrival=date(2026, 11, 3))
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, gift_id, created_at)"
            " values (%s, %s, %s, 'charge', 5000, 175, 4825, %s, %s)",
            (tid, payout_id, fake_ref("txn"), gift_id, now),
        )
        user_id = insert_user(conn, tid, clock)
        grant_role_row(conn, user_id, "officer", clock)
        conn.execute(
            "insert into month_signoffs (tenant_id, month, signed_by, signed_at, totals)"
            " values (%s, '2026-11-01', %s, %s, '{}')",
            (tid, user_id, now),
        )
        conn.execute(
            "insert into login_tokens (tenant_id, token_hash, purpose, giver_id, created_at,"
            " expires_at) values (%s, %s, 'giver_sign_in', %s, %s, %s)",
            (
                tid,
                hashlib.sha256(fake_ref("tok").encode()).digest(),
                giver_id,
                now,
                now + timedelta(minutes=15),
            ),
        )
        conn.execute(
            "insert into sessions (tenant_id, token_hash, subject_kind, user_id, created_at,"
            " expires_at, last_seen_at) values (%s, %s, 'user', %s, %s, %s, %s)",
            (
                tid,
                hashlib.sha256(fake_ref("ses").encode()).digest(),
                user_id,
                now,
                now + timedelta(hours=8),
                now,
            ),
        )
        append_audit_row(conn, tid, clock, action="test.populate", subject_id=str(tid))
        conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, created_at, send_after)"
            " values (%s, 'gift_receipt', 'draft-1', %s, %s, %s, %s, %s)",
            (tid, fake_sealed(), fake_sealed(), f"receipt:{gift_id}", now, now),
        )
        conn.execute(
            "insert into statements (tenant_id, giver_id, year, version, total_cents,"
            " content_sha256, content_sealed, created_at)"
            " values (%s, %s, 2026, 1, 4900, %s, %s, %s)",
            (tid, giver_id, hashlib.sha256(b"FAKE statement").digest(), fake_sealed(), now),
        )
        conn.execute(
            "insert into rate_buckets (tenant_id, bucket_key, window_start, hits)"
            " values (%s, %s, %s, 1)",
            (tid, hashlib.sha256(b"FAKE bucket").digest(), now),
        )
        conn.execute(
            "insert into scheduler_runs (tenant_id, run_date, started_at) values (%s, %s, %s)",
            (tid, now.date(), now),
        )
        conn.execute(
            "insert into unmatched_payments (tenant_id, provider_account_id, payment_ref,"
            " amount_cents, claimed_gift_id, reason_code, seen_at)"
            " values (%s, %s, %s, 5000, %s, 'duplicate_payment', %s)",
            (tid, account, fake_ref("pi"), gift_id, now),
        )
        # Tables added by migration 0002.
        conn.execute(
            "insert into sign_in_requests (tenant_id, kind, email_bidx, email_bidx_key_version,"
            " requested_at) values (%s, 'giver', %s, 1, %s)",
            (tid, fake_bidx(IndexPurpose.GIVER_EMAIL, giver_email(1)), now),
        )
        conn.execute(
            "insert into payout_status_changes (tenant_id, payout_id, from_status, to_status,"
            " seen_at) values (%s, %s, 'paid', 'failed', %s)",
            (tid, payout_id, now),
        )
        conn.execute(
            "insert into rate_check_payments (tenant_id, payment_ref, counted_at)"
            " values (%s, %s, %s)",
            (tid, fake_ref("pi"), now),
        )
        conn.execute(
            "insert into stuck_items (tenant_id, kind, subject_id, tries, last_error_code,"
            " first_failed_at, last_failed_at) values (%s, 'outbox_email', %s, 1, 'test', %s, %s)",
            (tid, fake_ref("ob"), now, now),
        )
        snapshot = conn.execute(
            "insert into totals_snapshots (tenant_id, year, seq, watermark_at, published_at)"
            " values (%s, 2026, 1, %s, %s) returning id",
            (tid, now, now),
        ).fetchone()
        assert snapshot is not None
        conn.execute(
            "insert into totals_snapshot_cells (tenant_id, snapshot_id, fund_id, hidden,"
            " net_cents) values (%s, %s, %s, false, 4900)",
            (tid, snapshot[0], fund_id),
        )
        conn.execute(  # migration 0003
            "insert into payout_pulls (tenant_id, provider_account_id, pulled_from,"
            " finished_at) values (%s, %s, %s, %s)",
            (tid, account, now.date(), now),
        )
        conn.execute(  # migration 0006
            "insert into deposit_splits (tenant_id, payout_id, split, threshold, decided_at)"
            " values (%s, %s, 'hidden', 3, %s)",
            (tid, payout_id, now),
        )
        conn.execute(  # migration 0007
            "insert into totals_payouts (tenant_id, snapshot_id, payout_id, year)"
            " values (%s, %s, %s, 2026)",
            (tid, snapshot[0], payout_id),
        )
        conn.execute(  # migration 0007: only through its function (0009: with its mode)
            "select policy_propose(%s, 'user', %s, '{}'::jsonb, %s, %s, '{}', %s, 'two_officer')",
            (user_id, str(user_id), "0" * 64, now + timedelta(hours=72), now),
        )
        conn.execute(  # migration 0009: only through its function
            "select church_change_propose('contact_email', 'two_officer', %s, 'user', %s,"
            " null, 'office-new@example.test', %s)",
            (user_id, str(user_id), now),
        )
        conn.execute(  # migration 0009
            "insert into audit_macs (tenant_id, seq, key_version, mac) values (%s, 1, 1, %s)",
            (tid, b"\x01" * 32),
        )
        # Migration 0012: a delivery record, a stop token, an activation MAC, the anchor.
        ((sent,),) = conn.execute(
            "insert into outbox_emails (tenant_id, kind, template_version, recipient_sealed,"
            " params_sealed, dedupe_key, status, created_at, send_after, sent_at)"
            " values (%s, 'officer_alert', 'draft-2', %s, %s, %s, 'sent', %s, %s, %s)"
            " returning id",
            (tid, fake_sealed(), fake_sealed(), f"officer_alert:x:{tid}:2026-11-01:contact",
             now, now, now),
        ).fetchall()  # fmt: skip
        conn.execute(
            "insert into outbox_deliveries (tenant_id, outbox_id, sent_at, key_version, mac)"
            " values (%s, %s, db_now(), 1, %s)",
            (tid, sent, b"\x02" * 32),
        )
        ((change,),) = conn.execute(
            "select id from church_changes where kind = 'contact_email'"
        ).fetchall()
        conn.execute(
            "insert into stop_tokens (tenant_id, token_mac, change_id, recipient, created_at)"
            " values (%s, %s, %s, 'contact', %s)",
            (tid, b"\x03" * 32, change, now),
        )
        conn.execute(
            "insert into account_activations (tenant_id, account_id, change_id, account_ref,"
            " activated_at, key_version, mac, created_at) values (%s, %s, %s, null, %s, 1, %s,"
            " %s)",
            (tid, account, change, now, b"\x04" * 32, now),
        )
        conn.execute(
            "insert into audit_anchors (tenant_id, seq, entry_hash, mac_count, key_version, mac,"
            " updated_at) values (%s, 1, %s, 1, 1, %s, %s)",
            (tid, b"\x05" * 32, b"\x06" * 32, now),
        )
        conn.execute(  # migration 0013: a row set aside
            "insert into integrity_events (tenant_id, id, ref, purpose, seen_at)"
            " values (%s, gen_random_uuid(), 'users.x', 'user', %s)",
            (tid, now),
        )
        conn.execute(  # migration 0016: a manifest (its content is not checked here)
            "insert into church_manifests (tenant_id, version, content, updated_at, row_mac)"
            " values (%s, 1, '{}', %s, %s)",
            (tid, now, b"\x02" + b"\x07" * 36),
        )
        conn.execute(  # migration 0016: an open recovery request
            "insert into integrity_recoveries (tenant_id, requested_at, row_mac)"
            " values (%s, %s, %s)",
            (tid, now, b"\x02" + b"\x08" * 36),
        )
    with owner_tx(tid) as owner:  # migration 0012: written by the migration only
        owner.execute(
            "insert into accounts_before_0012 (tenant_id, account_id, account_ref)"
            " values (%s, %s, null)",
            (tid, account),
        )
        owner.execute("insert into audit_rules_from (tenant_id, from_seq) values (%s, 1)", (tid,))
        # migration 0013: written by the migration only
        owner.execute(
            "insert into sealed_before_0013 (tenant_id, tbl, col, row_ref, digest)"
            " values (%s, 'users', 'identity_sealed', 'x', sha256('x'))",
            (tid,),
        )
        owner.execute(
            "insert into audit_all_macs_from (tenant_id, from_seq) values (%s, 1)", (tid,)
        )
    return PopulatedChurch(
        church=church, giver_id=giver_id, fund_id=fund_id, gift_id=gift_id, user_id=user_id
    )
