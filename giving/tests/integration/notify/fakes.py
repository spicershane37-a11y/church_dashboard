# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small in-test stand-ins for the packages notify calls (the Phase 1 brief: code against
the Protocols, never another package's implementation).

* ``FakeSealer`` really seals (AES-256-GCM, the church, purpose and version in the
  associated data, as ``contracts.vault`` describes), with a key derived per church from a
  fixed test key. A value sealed for one church or purpose will not open as another.
* ``fake_decide`` is the real, pure ``authz.decide`` (R6).
* ``FakeGivers`` and ``FakeLedger`` read the real tables (written by the shared factories
  the way P02 and P03 must write them). They enforce the neighbours' real rules (R6):
  ``read_identity`` checks the decision's binding with ``require_decision_for`` exactly as
  P02 must; ``unsettled_gifts_in_year`` is P03's contract as written.
* ``FakeLedger.statement_lines`` is P03's contract as written: succeeded gifts with an
  ``effective_date`` in the year, the gift's total after every adjustment, a gift wholly
  refunded or returned left off. The PLAN 6.7 statement set also runs against the real
  ledger (``test_notify_real_stack.py``).
* ``RecordingSender`` can fail with any exception, not only ``GivingError`` (review N7).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.authz import decide as real_decide
from giving.contracts.authz import (
    Action,
    ChurchPolicy,
    Decision,
    Field,
    Principal,
    Resource,
    ResourceKind,
    require_decision_for,
)
from giving.contracts.email import OutgoingEmail
from giving.contracts.givers import GiverIdentity, GiverRecord, PaymentMethodRecord
from giving.contracts.ledger import (
    FundRecord,
    FundStatus,
    GiftRecord,
    GiftStatus,
    GiverStatus,
    PaymentMethodStatus,
    StatementLine,
)
from giving.contracts.provider import CardBrand, Funding, MethodKind
from giving.contracts.settings import ChurchProfile
from giving.contracts.states import SubjectKind, TenantStatus
from giving.contracts.tenancy import TenantRecord
from giving.contracts.vault import (
    KeyVault,
    RowBinding,
    Sealed,
    SealPurpose,
    aad_for,
    aad_for_row,
    place,
)
from giving.core.errors import GivingError, InvalidInput, NotFound, PermissionDenied
from giving.core.ids import (
    AuthorizationId,
    FundId,
    GiftId,
    GiverId,
    PaymentMethodId,
    ProviderAccountId,
    ScheduleId,
    TenantId,
)
from giving.core.money import Cents
from giving.db.pool import Conn
from giving.vault import LocalKeyVault

TEST_MASTER = b"FAKE-notify-test-master-key-0001"


class FakeSealer:
    """``SealFunction`` and ``OpenFunction`` for tests."""

    def __init__(self) -> None:
        self.opened: list[SealPurpose] = []

    @staticmethod
    def _key(tenant_id: TenantId) -> bytes:
        return hmac.new(TEST_MASTER, str(tenant_id).encode(), hashlib.sha256).digest()

    def seal(
        self,
        plaintext: bytes,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
        bind: RowBinding,
    ) -> Sealed:
        nonce = os.urandom(12)
        body = AESGCM(self._key(tenant_id)).encrypt(
            nonce, plaintext, aad_for_row(tenant_id, purpose, bind, 1)
        )
        return Sealed(key_version=1, nonce=nonce, ciphertext=body, bound=True)

    def open(
        self,
        sealed: Sealed,
        *,
        tenant_id: TenantId,
        purpose: SealPurpose,
        vault: KeyVault,
        conn: Conn,
        bind: RowBinding,
    ) -> bytes:
        self.opened.append(purpose)
        aad = (
            aad_for_row(tenant_id, purpose, bind, sealed.key_version)
            if sealed.bound
            else aad_for(tenant_id, purpose, sealed.key_version)
        )
        try:
            return AESGCM(self._key(tenant_id)).decrypt(sealed.nonce, sealed.ciphertext, aad)
        except InvalidTag as exc:
            raise InvalidInput("the sealed value does not open here") from exc

    def open_text(self, data: bytes, tenant_id: TenantId, purpose: SealPurpose, row: object) -> str:
        return self.open(
            Sealed.decode(data),
            tenant_id=tenant_id,
            purpose=purpose,
            vault=VAULT,
            conn=None,  # type: ignore[arg-type]
            bind=place(purpose, row),
        ).decode()


VAULT: Any = LocalKeyVault.from_spec(LocalKeyVault.generate_spec())
"""A real key vault: notify seals nothing itself (the fakes above do), but since migration
0012 its sender records each delivery under a MAC of the church's own key, and makes the
stop links' tokens, both through the vault (CONFIRM N3, N12)."""


def fake_decide(
    principal: Principal, action: Action, resource: Resource, policy: ChurchPolicy
) -> Decision:
    """The real, pure ``authz.decide`` (R6: no stand-in where the real one exists)."""
    return real_decide(principal, action, resource, policy)


class FakeGivers:
    """Identities live here (P02 seals them in ``givers.identity_sealed``); statuses and
    payment methods are read from the real tables."""

    def __init__(self) -> None:
        self.identities: dict[GiverId, GiverIdentity] = {}
        self.reads: list[GiverId] = []

    def get_giver(self, conn: Conn, giver_id: GiverId) -> GiverRecord:
        row = conn.execute(
            "select id, status, processor_customer_ref, created_at from givers where id = %s",
            (giver_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such giver")
        return GiverRecord(GiverId(row[0]), GiverStatus(row[1]), row[2], row[3])

    def read_identity(
        self, conn: Conn, giver_id: GiverId, *, decision: Decision, vault: KeyVault
    ) -> GiverIdentity:
        if not decision.allowed or decision.redact & {Field.GIVER_NAME, Field.GIVER_EMAIL}:
            raise PermissionDenied("decision does not allow identity")
        record = self.get_giver(conn, giver_id)  # another church's giver is not found
        (church,) = conn.execute("select id from tenants").fetchone()  # type: ignore[misc]
        require_decision_for(
            decision,
            tenant_id=TenantId(church),
            actions=frozenset({Action.LOOK_UP_GIVER, Action.SEND_MESSAGE}),
            kind=ResourceKind.GIVER_RECORD,
            owner_giver_id=giver_id,
            unredacted=frozenset({Field.GIVER_NAME, Field.GIVER_EMAIL}),
        )
        if record.status is GiverStatus.ERASED:
            raise NotFound("this giver's name and email were erased")
        self.reads.append(giver_id)
        return self.identities[giver_id]

    def get_payment_method(self, conn: Conn, method_id: PaymentMethodId) -> PaymentMethodRecord:
        row = conn.execute(
            "select id, giver_id, kind, processor_ref, card_brand, last4, funding, mandate_ref,"
            " status from payment_methods where id = %s",
            (method_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such method")
        return PaymentMethodRecord(
            id=PaymentMethodId(row[0]),
            giver_id=GiverId(row[1]),
            kind=MethodKind(row[2]),
            processor_ref=row[3],
            card_brand=None if row[4] is None else CardBrand(row[4]),
            last4=row[5],
            funding=Funding(row[6]),
            mandate_ref=row[7],
            status=PaymentMethodStatus(row[8]),
        )


class FakeLedger:
    def __init__(self) -> None:
        self.authorization_texts: dict[AuthorizationId, str] = {}

    def get_gift(self, conn: Conn, gift_id: GiftId) -> GiftRecord:
        row = conn.execute(
            "select id, giver_id, fund_id, schedule_id, due_date, provider_account_id,"
            " amount_cents, fee_cover_cents, total_cents, method_kind, payment_method_id,"
            " status, checkout_ref, payment_ref, next_attempt_on, effective_date, created_at"
            " from gifts where id = %s",
            (gift_id,),
        ).fetchone()
        if row is None:
            raise NotFound("no such gift")
        return GiftRecord(
            id=GiftId(row[0]),
            giver_id=GiverId(row[1]),
            fund_id=FundId(row[2]),
            schedule_id=None if row[3] is None else ScheduleId(row[3]),
            due_date=row[4],
            provider_account_id=ProviderAccountId(row[5]),
            amount_cents=Cents(row[6]),
            fee_cover_cents=Cents(row[7]),
            total_cents=Cents(row[8]),
            method_kind=None if row[9] is None else MethodKind(row[9]),
            payment_method_id=None if row[10] is None else PaymentMethodId(row[10]),
            status=GiftStatus(row[11]),
            checkout_ref=row[12],
            payment_ref=row[13],
            next_attempt_on=row[14],
            effective_date=row[15],
            created_at=row[16],
        )

    def list_funds(self, conn: Conn, *, include_archived: bool = False) -> list[FundRecord]:
        rows = conn.execute(
            "select id, name, description, status, created_at from funds order by name"
        ).fetchall()
        return [
            FundRecord(FundId(r[0]), r[1], r[2], FundStatus(r[3]), r[4])
            for r in rows
            if include_archived or r[3] == "active"
        ]

    def statement_lines(self, conn: Conn, giver_id: GiverId, year: int) -> list[StatementLine]:
        rows = conn.execute(
            "select g.id, g.effective_date, g.total_cents + coalesce(sum(a.amount_cents), 0),"
            " g.fund_id from gifts g left join adjustments a on a.gift_id = g.id"
            " where g.giver_id = %s and g.status = 'succeeded'"
            " and g.effective_date >= %s and g.effective_date < %s"
            " group by g.id having g.total_cents + coalesce(sum(a.amount_cents), 0) > 0",
            (giver_id, date(year, 1, 1), date(year + 1, 1, 1)),
        ).fetchall()
        return [StatementLine(GiftId(r[0]), r[1], Cents(int(r[2])), FundId(r[3])) for r in rows]

    def authorization_text(
        self, conn: Conn, authorization_id: AuthorizationId, *, vault: KeyVault
    ) -> str:
        return self.authorization_texts[authorization_id]

    def unsettled_gifts_in_year(self, conn: Conn, *, year: int, zone: str) -> int:
        """P03's contract: gifts that would be dated in ``year`` and are still pending,
        processing or unknown (here: begun in that year, in the church's zone)."""
        row = conn.execute(
            "select count(*) from gifts where status in ('pending', 'processing', 'unknown')"
            " and extract(year from created_at at time zone %s) = %s",
            (zone, year),
        ).fetchone()
        assert row is not None
        return int(row[0])


@dataclass
class FakeTenancy:
    profile: ChurchProfile
    time_zone: str = "America/New_York"
    policy: ChurchPolicy = field(default_factory=ChurchPolicy)
    display_name: str = "Test Church"

    def get_profile(self, conn: Conn) -> ChurchProfile:
        return self.profile

    def get_tenant(self, conn: Conn) -> TenantRecord:
        (church, slug, status, created) = conn.execute(
            "select id, slug, status, created_at from tenants"
        ).fetchone()  # type: ignore[misc]
        return TenantRecord(
            TenantId(church), slug, self.display_name, TenantStatus(status), created
        )

    def get_policy(self, conn: Conn) -> ChurchPolicy:
        return self.policy

    def get_settings(self, conn: Conn) -> Any:
        return SimpleNamespace(time_zone=self.time_zone)


class FakeLinks:
    BASE = "https://giving.example.test/c/test"

    def manage_giving(self, tenant_id: TenantId) -> str:
        return f"{self.BASE}/{tenant_id}/manage"

    def sign_in(self, tenant_id: TenantId, subject: SubjectKind, token: str) -> str:
        return f"{self.BASE}/{tenant_id}/sign-in/{subject.value}/{token}"

    def church_pages(self, tenant_id: TenantId) -> str:
        return f"{self.BASE}/{tenant_id}/church"


class RecordingSender:
    """An ``EmailSender`` that keeps what it was given, and can be told to fail."""

    def __init__(self) -> None:
        self.sent: list[OutgoingEmail] = []
        self.fail_next = 0
        self.fail_with: type[Exception] = GivingError

    def send(self, msg: OutgoingEmail) -> None:
        if self.fail_next:
            self.fail_next -= 1
            raise self.fail_with("the mail server said no")
        self.sent.append(msg)


def params_of(sealer: FakeSealer, tenant_id: TenantId, data: bytes, row: object) -> dict[str, Any]:
    return json.loads(sealer.open_text(data, tenant_id, SealPurpose.OUTBOX_PARAMS, row))


ONE_DAY = timedelta(days=1)


def at_local(day: date, hour: int, minute: int, zone: str = "America/New_York") -> datetime:
    from zoneinfo import ZoneInfo

    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(zone))
