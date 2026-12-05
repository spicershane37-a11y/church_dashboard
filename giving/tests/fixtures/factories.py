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
from dataclasses import dataclass
from datetime import date, timedelta

from giving.contracts.authz import ChurchPolicy
from giving.contracts.ledger import idempotency_key_for
from giving.contracts.provider import Capabilities, KeyKind
from giving.contracts.settings import ChurchProfile, Features, FeeRates, Limits
from giving.contracts.vault import IndexPurpose, Sealed, index_message
from giving.core.clock import FakeClock
from giving.core.ids import (
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ScheduleId,
    TenantId,
    UserId,
)
from giving.db.pool import Conn, Pool
from giving.db.tx import service_tx, tenant_tx

_church_numbers = itertools.count(1)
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


def make_church(pool: Pool, clock: FakeClock, *, time_zone: str = "America/New_York") -> Church:
    """A pending church with its settings and rate-check rows, made as the operator does."""
    n = next(_church_numbers)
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


def insert_payment_method(
    conn: Conn, tenant_id: TenantId, giver_id: GiverId, clock: FakeClock, *, kind: str = "card"
) -> PaymentMethodId:
    now = clock.now()
    row = conn.execute(
        "insert into payment_methods (tenant_id, giver_id, processor_ref, kind, brand, last4,"
        " funding, mandate_ref, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, '4242', %s, %s, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            fake_ref("pm"),
            kind,
            "visa" if kind == "card" else "TEST BANK",
            "debit" if kind == "card" else "unknown",
            None if kind == "card" else fake_ref("mandate"),
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return PaymentMethodId(row[0])


AUTHORIZATION_TEXT = "DRAFT. Permission for a repeating card gift (test wording)."


def insert_authorization(
    conn: Conn, tenant_id: TenantId, giver_id: GiverId, pm_id: PaymentMethodId, clock: FakeClock
) -> object:
    row = conn.execute(
        "insert into authorizations (tenant_id, giver_id, payment_method_id, kind,"
        " wording_version, text_shown, text_sha256, accepted_at)"
        " values (%s, %s, %s, 'recurring_card', 'draft-1', %s, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            pm_id,
            AUTHORIZATION_TEXT,
            hashlib.sha256(AUTHORIZATION_TEXT.encode()).digest(),
            clock.now(),
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def insert_schedule(
    conn: Conn,
    tenant_id: TenantId,
    giver_id: GiverId,
    fund_id: FundId,
    pm_id: PaymentMethodId,
    authorization_id: object,
    clock: FakeClock,
    *,
    amount_cents: int = 5000,
) -> ScheduleId:
    now = clock.now()
    start = date(2027, 1, 1)
    row = conn.execute(
        "insert into schedules (tenant_id, giver_id, fund_id, payment_method_id,"
        " authorization_id, amount_cents, cadence, anchor_day_1, start_date, next_due_date,"
        " created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, 'monthly', 1, %s, %s, %s, %s) returning id",
        (
            tenant_id,
            giver_id,
            fund_id,
            pm_id,
            authorization_id,
            amount_cents,
            start,
            start,
            now,
            now,
        ),
    ).fetchone()
    assert row is not None
    return ScheduleId(row[0])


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
    now = clock.now()
    row = conn.execute(
        "insert into gifts (tenant_id, giver_id, fund_id, schedule_id, due_date, amount_cents,"
        " status, created_at, updated_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
        (tenant_id, giver_id, fund_id, schedule_id, due_date, amount_cents, status, now, now),
    ).fetchone()
    assert row is not None
    return GiftId(row[0])


def succeed_gift(conn: Conn, gift_id: GiftId, clock: FakeClock) -> None:
    """Move a ``created`` gift to ``succeeded`` (with its event), as the ledger would."""
    now = clock.now()
    conn.execute(
        "update gifts set status = 'succeeded', succeeded_at = %s, effective_date = %s,"
        " payment_ref = %s, updated_at = %s where id = %s",
        (now, now.date(), fake_ref("pi"), now, gift_id),
    )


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
        "insert into payouts (tenant_id, processor_payout_ref, amount_cents, arrival_date,"
        " processor_status, reconcile_status, mismatch_cents, reconciled_at, created_at,"
        " updated_at) values (%s, %s, %s, %s, 'paid', %s, %s, %s, %s, %s) returning id",
        (
            tenant_id,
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
        account = conn.execute(
            "insert into provider_accounts (tenant_id, processor, mode, key_sealed,"
            " webhook_secret_sealed, capabilities, capabilities_probed_at, status, created_at,"
            " updated_at) values (%s, 'fake', 'test', %s, %s, %s, %s, 'active', %s, %s)"
            " returning id",
            (
                tid,
                fake_sealed(),
                fake_sealed(),
                json.dumps(SAFE_CAPABILITIES.to_json()),
                now,
                now,
                now,
            ),
        ).fetchone()
        assert account is not None
        fund_id = insert_fund(conn, tid, clock)
        giver_id = insert_giver(conn, tid, clock)
        pm_id = insert_payment_method(conn, tid, giver_id, clock)
        auth_id = insert_authorization(conn, tid, giver_id, pm_id, clock)
        schedule_id = insert_schedule(conn, tid, giver_id, fund_id, pm_id, auth_id, clock)
        gift_id = insert_gift(
            conn, tid, giver_id, fund_id, clock, schedule_id=schedule_id, due_date=date(2027, 1, 1)
        )
        attempt = conn.execute(
            "insert into gift_attempts (tenant_id, gift_id, attempt_no, idempotency_key,"
            " started_at) values (%s, %s, 1, %s, %s) returning id",
            (tid, gift_id, idempotency_key_for(gift_id, 1), now),
        ).fetchone()
        assert attempt is not None
        conn.execute(
            "insert into gift_events (tenant_id, gift_id, from_status, to_status, occurred_at,"
            " reason, attempt_id) values (%s, %s, null, 'created', %s, 'test: created', %s)",
            (tid, gift_id, now, attempt[0]),
        )
        succeed_gift(conn, gift_id, clock)
        adjustment = conn.execute(
            "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
            " occurred_at, recorded_at, effective_date)"
            " values (%s, %s, 'refund', -100, %s, %s, %s, %s) returning id",
            (tid, gift_id, fake_ref("re"), now, now, now.date()),
        ).fetchone()
        assert adjustment is not None
        conn.execute(
            "insert into provider_events (tenant_id, provider_account_id, event_id, type,"
            " object_kind, object_ref, livemode, received_at)"
            " values (%s, %s, %s, 'payment_intent.succeeded', 'payment', %s, false, %s)",
            (tid, account[0], fake_ref("evt"), fake_ref("pi"), now),
        )
        payout_id = insert_payout(conn, tid, clock, arrival=date(2026, 11, 3))
        conn.execute(
            "insert into payout_lines (tenant_id, payout_id, processor_ref, category,"
            " gross_cents, fee_cents, net_cents, gift_id, created_at)"
            " values (%s, %s, %s, 'charge', 5000, 175, 4825, %s, %s)",
            (tid, payout_id, fake_ref("txn"), gift_id, now),
        )
        user_id = insert_user(conn, tid, clock)
        conn.execute(
            "insert into user_roles (tenant_id, user_id, role, granted_at)"
            " values (%s, %s, 'officer', %s)",
            (tid, user_id, now),
        )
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
        conn.execute(
            "insert into audit_log (tenant_id, occurred_at, actor_kind, actor_id, action,"
            " subject_kind, subject_id, reason, data)"
            " values (%s, %s, 'system', 'tests', 'test.populate', 'church', %s, null, '{}')",
            (tid, now, str(tid)),
        )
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
    return PopulatedChurch(
        church=church, giver_id=giver_id, fund_id=fund_id, gift_id=gift_id, user_id=user_id
    )
