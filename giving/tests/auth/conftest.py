# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small in-test fakes of the packages P09 calls (P02's vault functions and ``GiversApi``,
P11's ``enqueue_email``), and helpers that sign people in.

The fakes are faithful where it matters to sign-in: sealing is real AES-GCM bound to the
church and purpose (so a value sealed for one church does not open for another), the blind
index is a keyed hash bound to the church, and ``enqueue_email`` records what it was asked
to send so a test can read the link's token as the email would carry it. All keys are
obviously fake constants.
"""

from __future__ import annotations

import hashlib
import hmac
import itertools
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from giving.auth import AuthService, DbRateLimiter, totp
from giving.contracts.auth import NewSession
from giving.contracts.authz import Principal
from giving.contracts.email import Recipient, TemplateKind
from giving.contracts.givers import GiverRecord
from giving.contracts.ledger import GiverStatus
from giving.contracts.vault import (
    IndexPurpose,
    KeyVault,
    Sealed,
    SealPurpose,
    WrappedKey,
    aad_for,
    index_message,
)
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.ids import GiverId, OutboxEmailId, TenantId, UserId, new_uuid
from giving.db.pool import Conn, Pool
from giving.db.tx import tenant_tx
from tests.fixtures.factories import Church, fake_bidx, giver_email, make_church, user_email

FAKE_SEAL_ROOT = b"FAKE-test-seal-root-not-a-secret"
FAKE_INDEX_ROOT = b"FAKE-test-index-root-not-a-secret"
FAKE_SERVICE_MAC_KEY = b"FAKE-test-service-mac-not-a-secret"

_numbers = itertools.count(500)


# --- P02 fakes ------------------------------------------------------------------------------


class FakeVault:
    """``KeyVault``: only ``service_mac`` is used by P09."""

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:  # pragma: no cover
        raise NotImplementedError

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:  # pragma: no cover
        raise NotImplementedError

    def service_mac(self, message: bytes) -> bytes:
        return hmac.new(FAKE_SERVICE_MAC_KEY, message, hashlib.sha256).digest()


def _seal_key(tenant_id: TenantId) -> bytes:
    return hashlib.sha256(FAKE_SEAL_ROOT + tenant_id.bytes).digest()


def fake_seal(
    plaintext: bytes, *, tenant_id: TenantId, purpose: SealPurpose, vault: KeyVault, conn: Conn
) -> Sealed:
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_seal_key(tenant_id)).encrypt(nonce, plaintext, aad_for(tenant_id, purpose, 1))
    return Sealed(key_version=1, nonce=nonce, ciphertext=ct)


def fake_open(
    sealed: Sealed, *, tenant_id: TenantId, purpose: SealPurpose, vault: KeyVault, conn: Conn
) -> bytes:
    try:
        return AESGCM(_seal_key(tenant_id)).decrypt(
            sealed.nonce, sealed.ciphertext, aad_for(tenant_id, purpose, sealed.key_version)
        )
    except InvalidTag as exc:
        raise InvalidInput("the sealed value does not open here") from exc


def fake_blind_index(
    value: str, *, tenant_id: TenantId, purpose: IndexPurpose, vault: KeyVault, conn: Conn
) -> bytes:
    key = hashlib.sha256(FAKE_INDEX_ROOT + tenant_id.bytes).digest()
    return hmac.new(key, index_message(purpose, value), hashlib.sha256).digest()


class FakeGivers:
    """``GiversApi.find_by_email`` over the givers rows the tests insert (``add_giver``)."""

    def __init__(self) -> None:
        self.lookups = 0

    def find_by_email(self, conn: Conn, *, email: str, vault: KeyVault) -> GiverRecord | None:
        self.lookups += 1
        row = conn.execute(
            "select id, status, processor_customer_ref, created_at from givers"
            " where email_bidx = %s",
            (fake_bidx(IndexPurpose.GIVER_EMAIL, email),),
        ).fetchone()
        if row is None:
            return None
        return GiverRecord(GiverId(row[0]), GiverStatus(row[1]), row[2], row[3])


# --- P11 fake -------------------------------------------------------------------------------


@dataclass
class QueuedEmail:
    tenant_id: TenantId
    kind: TemplateKind
    recipient: Recipient
    params: Mapping[str, object]
    at: datetime


@dataclass
class FakeOutbox:
    """``EnqueueEmail``: records each request, as the email would carry it."""

    queued: list[QueuedEmail] = field(default_factory=list)

    def __call__(
        self,
        conn: Conn,
        *,
        kind: TemplateKind,
        recipient: Recipient,
        params: Mapping[str, object],
        vault: KeyVault,
        at: datetime,
        send_after: datetime | None = None,
    ) -> OutboxEmailId | None:
        row = conn.execute("select app_tenant_id()").fetchone()
        assert row is not None
        self.queued.append(QueuedEmail(TenantId(row[0]), kind, recipient, dict(params), at))
        return OutboxEmailId(new_uuid())

    def last_token(self) -> str:
        token = self.queued[-1].params["token"]
        assert isinstance(token, str)
        return token


# --- Fixtures -------------------------------------------------------------------------------


@dataclass
class Kit:
    """Everything a sign-in test needs."""

    pool: Pool
    clock: FakeClock
    auth: AuthService
    outbox: FakeOutbox
    givers: FakeGivers
    vault: FakeVault

    def now(self) -> datetime:
        return self.clock.now()

    def church(self) -> Church:
        church = make_church(self.pool, self.clock)
        with tenant_tx(self.pool, church.tenant_id) as conn:
            conn.execute(
                "insert into tenant_keys (tenant_id, kind, version, kek_id, kek_version,"
                " wrapped_key, created_at) values (%s, 'index', 1, 'local-test', 1, %s, %s)",
                (church.tenant_id, b"FAKE-wrapped", self.now()),
            )
        return church

    def add_giver(self, church: Church, *, status: str = "active") -> tuple[GiverId, str]:
        n = next(_numbers)
        email = giver_email(n)
        now = self.now()
        with tenant_tx(self.pool, church.tenant_id) as conn:
            row = conn.execute(
                "insert into givers (tenant_id, email_bidx, email_bidx_key_version,"
                " identity_sealed, status, created_at, updated_at)"
                " values (%s, %s, 1, %s, %s, %s, %s) returning id",
                (
                    church.tenant_id,
                    fake_bidx(IndexPurpose.GIVER_EMAIL, email),
                    b"FAKE-sealed-identity",
                    status,
                    now,
                    now,
                ),
            ).fetchone()
        assert row is not None
        return GiverId(row[0]), email

    def request_giver_link(self, church: Church, email: str, *, address: str = "192.0.2.1") -> None:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            self.auth.request_giver_link(
                conn, email=email, client_address=address, vault=self.vault, at=self.now()
            )

    def request_user_link(self, church: Church, email: str, *, address: str = "192.0.2.1") -> None:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            self.auth.request_user_link(
                conn, email=email, client_address=address, vault=self.vault, at=self.now()
            )

    def redeem(self, church: Church, token: str, *, previous: str | None = None) -> NewSession:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.redeem_link(conn, token=token, at=self.now(), previous_token=previous)

    def giver_session(self, church: Church, email: str) -> NewSession:
        self.request_giver_link(church, email)
        return self.redeem(church, self.outbox.last_token())

    def invite(self, church: Church) -> tuple[UserId, str]:
        email = user_email(next(_numbers))
        with tenant_tx(self.pool, church.tenant_id) as conn:
            user_id = self.auth.invite_user(
                conn, email=email, name="Test Officer 500", vault=self.vault, at=self.now()
            )
        return user_id, email

    def enrol(self, church: Church, user_id: UserId) -> str:
        """Enrol and return the secret, read from the provisioning address."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            uri = self.auth.enrol_totp(conn, user_id, vault=self.vault, at=self.now())
        return parse_qs(urlparse(uri).query)["secret"][0]

    def code(self, secret: str, *, offset: int = 0) -> str:
        return totp.code_for(secret, totp.step_at(self.now()) + offset)

    def confirm(self, church: Church, token: str, code: str, *, step_up: bool = False) -> bool:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.confirm_totp(
                conn, token, code, vault=self.vault, at=self.now(), step_up=step_up
            )

    def principal(
        self, church: Church, token: str, *, tenant: TenantId | None = None
    ) -> Principal | None:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.principal_for(conn, tenant or church.tenant_id, token, at=self.now())

    def user_link_session(self, church: Church, email: str) -> NewSession:
        self.request_user_link(church, email)
        return self.redeem(church, self.outbox.last_token())

    def signed_in_user(
        self, church: Church, *, roles: tuple[str, ...] = ("officer",)
    ) -> SignedInUser:
        user_id, email = self.invite(church)
        with tenant_tx(self.pool, church.tenant_id) as conn:
            for role in roles:
                conn.execute(
                    "insert into user_roles (tenant_id, user_id, role, granted_at)"
                    " values (%s, %s, %s, %s)",
                    (church.tenant_id, user_id, role, self.now()),
                )
        session = self.user_link_session(church, email)
        secret = self.enrol(church, user_id)
        assert self.confirm(church, session.token, self.code(secret))
        return SignedInUser(user_id, email, secret, session)


@dataclass
class SignedInUser:
    user_id: UserId
    email: str
    secret: str
    session: NewSession


@pytest.fixture
def kit(app_pool: Pool, clock: FakeClock) -> Kit:
    outbox = FakeOutbox()
    givers = FakeGivers()
    auth = AuthService(
        givers=givers,
        enqueue_email=outbox,
        seal=fake_seal,
        open_sealed=fake_open,
        blind_index=fake_blind_index,
        rate_limiter=DbRateLimiter(blind_index=fake_blind_index),
    )
    return Kit(app_pool, clock, auth, outbox, givers, FakeVault())
