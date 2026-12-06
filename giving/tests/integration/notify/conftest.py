# SPDX-License-Identifier: AGPL-3.0-or-later
"""One church with notify wired to fakes of the packages it calls, and helpers that write
rows the way their owning packages must (through ``tests/fixtures/factories.py``)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from giving.contracts.email import OutboxStatus
from giving.contracts.givers import GiverIdentity
from giving.contracts.ledger import effective_date_for
from giving.contracts.provider import MethodKind
from giving.contracts.vault import SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.ids import AttemptId, FundId, GiftId, GiverId, TenantId, UserId
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from giving.integrity import manifest
from giving.integrity.users import seal_contact, seal_user_status
from giving.notify import Delivery, NotifyDeps, Outbox, Statements
from giving.vault import audit_key
from tests.fixtures import factories as f
from tests.integration.notify.fakes import (
    VAULT,
    FakeGivers,
    FakeLedger,
    FakeLinks,
    FakeSealer,
    FakeTenancy,
    RecordingSender,
    fake_decide,
)


@dataclass
class Env:
    pool: Pool
    clock: FakeClock
    church: f.Church
    sealer: FakeSealer
    givers: FakeGivers
    ledger: FakeLedger
    tenancy: FakeTenancy
    sender: RecordingSender
    deps: NotifyDeps
    outbox: Outbox
    delivery: Delivery
    statements: Statements

    @property
    def tid(self) -> TenantId:
        return self.church.tenant_id

    @contextmanager
    def tx(self) -> Iterator[Conn]:
        with tenant_tx(self.pool, self.tid) as conn:
            yield conn

    # --- Rows -----------------------------------------------------------------------------

    def giver(self, conn: Conn, n: int | None = None) -> GiverId:
        giver_id = f.insert_giver(conn, self.tid, self.clock)
        number = n if n is not None else len(self.givers.identities) + 1
        self.givers.identities[giver_id] = GiverIdentity(
            name=f.giver_name(number), email=f.giver_email(number)
        )
        return giver_id

    def fund(self, conn: Conn, name: str = "General Fund") -> FundId:
        found = conn.execute("select id from funds where name = %s", (name,)).fetchone()
        if found is not None:
            return FundId(found[0])
        return f.insert_fund(conn, self.tid, self.clock, name)

    def gift(
        self,
        conn: Conn,
        giver_id: GiverId,
        fund_id: FundId,
        *,
        amount: int = 5000,
        succeeded: datetime | None = None,
        initiated: datetime | None = None,
        method: MethodKind = MethodKind.CARD,
        **kwargs: Any,
    ) -> GiftId:
        """A gift; with ``succeeded``, moved to succeeded at that instant, with its date
        from ``effective_date_for`` in the church's zone, as P03 does."""
        first = conn.execute("select not exists (select 1 from provider_accounts)").fetchone()
        gift_id = f.insert_gift(
            conn, self.tid, giver_id, fund_id, self.clock, amount_cents=amount, **kwargs
        )
        if first is not None and first[0]:
            # The factories open the church's first account, standing in for the program.
            f.resigned_state(conn, self.tid, vault=VAULT, at=self.clock.now())
        if succeeded is not None:
            f.insert_event(conn, self.tid, gift_id, "created", "succeeded", self.clock,
                           reason="payment_succeeded")  # fmt: skip
            effective = effective_date_for(
                method, initiated or succeeded, succeeded, self.tenancy.time_zone
            )
            conn.execute(
                "update gifts set status = 'succeeded', succeeded_at = %s, effective_date = %s,"
                " payment_ref = %s, method_kind = %s, updated_at = %s where id = %s",
                (succeeded, effective, f.fake_ref("pi"), method.value, self.clock.now(), gift_id),
            )
        return gift_id

    def adjust(
        self, conn: Conn, gift_id: GiftId, kind: str, amount: int, occurred: datetime
    ) -> None:
        conn.execute(
            "insert into adjustments (tenant_id, gift_id, kind, amount_cents, processor_ref,"
            " occurred_at, recorded_at, effective_date) values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (self.tid, gift_id, kind, amount, f.fake_ref("re"), occurred, occurred,
             occurred.date()),
        )  # fmt: skip

    def user(self, conn: Conn, n: int, *, officer: bool = True, status: str = "active") -> UserId:
        identity = json.dumps({"name": f.user_name(n), "email": f.user_email(n)}).encode()
        user_id = UserId(uuid4())
        sealed = self.sealer.seal(
            identity, tenant_id=self.tid, purpose=SealPurpose.USER_IDENTITY, vault=VAULT, conn=conn,
            bind=place(SealPurpose.USER_IDENTITY, user_id),
        ).encode()  # fmt: skip
        now = self.clock.now()
        conn.execute(
            "insert into users (tenant_id, id, email_bidx, email_bidx_key_version,"
            " identity_sealed, totp_secret_sealed, status, created_at, updated_at)"
            " values (%s, %s, %s, 1, %s, %s, %s, %s, %s)",
            (self.tid, user_id, f.fake_bidx(f.IndexPurpose.USER_EMAIL, f.user_email(n)), sealed,
             f.fake_sealed(), status, now, now),
        )  # fmt: skip
        seal_user_status(conn, self.tid, user_id, status, vault=VAULT, at=now)
        if officer:
            waits = conn.execute("select church_had_officer()").fetchone() == (True,)
            f.grant_role_row(conn, user_id, "officer", self.clock, vault=VAULT)
            if waits:  # migration 0009: a second officer takes effect a day later
                self.clock.advance(timedelta(days=1, minutes=1))
        # This helper stands in for the program's invitation and grant, and the factories
        # for the church's first account: their rows, signed (fix-integrity-2).
        f.resigned_state(conn, self.tid, vault=VAULT, at=now)
        return user_id

    def login_token(
        self, conn: Conn, *, giver_id: GiverId | None = None, user_id: UserId | None = None
    ) -> str:
        now = self.clock.now()
        row = conn.execute(
            "insert into login_tokens (tenant_id, token_hash, purpose, giver_id, user_id,"
            " created_at, expires_at) values (%s, %s, %s, %s, %s, %s, %s) returning id",
            (self.tid, hashlib.sha256(f.fake_ref("tok").encode()).digest(),
             "giver_sign_in" if giver_id else "user_sign_in", giver_id, user_id, now,
             now + timedelta(minutes=15)),
        ).fetchone()  # fmt: skip
        assert row is not None
        return str(row[0])

    def attempt(self, conn: Conn, gift_id: GiftId) -> AttemptId:
        return f.insert_attempt(conn, self.tid, gift_id, self.clock)

    # --- Reading back ---------------------------------------------------------------------

    def outbox_rows(self, conn: Conn) -> list[dict[str, Any]]:
        cur = conn.execute(
            "select id, kind, template_version, dedupe_key, status, tries, last_error_code,"
            " sent_at, send_after, recipient_sealed, params_sealed from outbox_emails"
            " order by created_at, dedupe_key"
        )
        names = [c.name for c in cur.description or []]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]

    def address_of(self, row: dict[str, Any]) -> str:
        return self.sealer.open_text(
            bytes(row["recipient_sealed"]), self.tid, SealPurpose.OUTBOX_RECIPIENT, row["id"]
        )

    def deliver(self) -> Any:
        return self.delivery.deliver_due(self.pool, self.tid)

    def statuses(self) -> list[OutboxStatus]:
        with self.tx() as conn:
            return [OutboxStatus(r["status"]) for r in self.outbox_rows(conn)]


def build_env(pool: Pool, clock: FakeClock) -> Env:
    church = f.make_church(pool, clock)
    # Every church has its audit key from its first audit entry; the sender's delivery MACs
    # use it (migration 0012). Made here, as the church's first entry would.
    with tenant_tx(pool, church.tenant_id) as conn:
        audit_key(conn, church.tenant_id, vault=VAULT, at=clock.now())
        # As ``create-church`` does: the contact address's MAC (fix-integrity item 2).
        ((contact,),) = conn.execute(
            "select profile ->> 'contact_email' from tenant_settings"
        ).fetchall()
        seal_contact(conn, church.tenant_id, contact, set_by_change=None, vault=VAULT,
                     at=clock.now())  # fmt: skip
        manifest.create(conn, church.tenant_id, vault=VAULT, at=clock.now())
    sealer = FakeSealer()
    givers = FakeGivers()
    ledger = FakeLedger()
    tenancy = FakeTenancy(profile=f.church_profile(church.number))
    deps = NotifyDeps(
        givers=givers,  # type: ignore[arg-type]
        ledger=ledger,  # type: ignore[arg-type]
        tenancy=tenancy,  # type: ignore[arg-type]
        decide=fake_decide,
        seal=sealer.seal,
        open_sealed=sealer.open,
        links=FakeLinks(),
    )
    outbox = Outbox(deps)
    sender = RecordingSender()
    return Env(
        pool=pool,
        clock=clock,
        church=church,
        sealer=sealer,
        givers=givers,
        ledger=ledger,
        tenancy=tenancy,
        sender=sender,
        deps=deps,
        outbox=outbox,
        delivery=Delivery(deps, sender, clock=clock, vault=VAULT),
        statements=Statements(deps, outbox),
    )


@pytest.fixture
def env(app_pool: Pool, clock: FakeClock) -> Env:
    return build_env(app_pool, clock)


def day(text: str) -> date:
    return date.fromisoformat(text)
