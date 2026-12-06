# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign-in tests run against the real neighbouring packages (DECISIONS-AFTER-REVIEW R6):
P02's vault, sealing, blind index and ``Givers``, P11's ``Outbox``, P10's audit writer and
roles, through ``tests/fixtures/real_stack.py``. Nothing here accepts what a real neighbour
would refuse.

A test reads a sign-in link the way the email would carry it: the outbox row's sealed
parameters, opened with the church's key. ``Kit.process`` runs the sign-in queue worker and
remembers, in order, every sign-in email it caused.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from giving.auth import AuthService, totp
from giving.contracts.auth import NewSession
from giving.contracts.authz import OFFICER_GRANT_DELAY, Principal
from giving.contracts.states import SubjectKind
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.clock import FakeClock
from giving.core.ids import GiverId, TenantId, UserId
from giving.db.pool import Pool
from giving.db.tx import service_tx, tenant_tx
from giving.integrity import manifest
from giving.integrity.policy import CREATED, seal_policy
from giving.integrity.users import seal_contact
from giving.vault import LocalKeyVault, ensure_church_keys, open_sealed
from tests.fixtures.factories import (
    Church,
    church_name,
    church_profile,
    giver_email,
    grant_role_row,
    next_church_number,
    user_email,
)
from tests.fixtures.real_stack import RealStack

_numbers = itertools.count(500)


@dataclass(frozen=True)
class SentLink:
    """One sign-in email as the outbox holds it."""

    tenant_id: TenantId
    kind: str
    address: str
    login_token_id: str
    token: str


@dataclass
class Kit:
    """Everything a sign-in test needs, on the real stack."""

    stack: RealStack
    sent: list[SentLink] = field(default_factory=list)

    @property
    def pool(self) -> Pool:
        return self.stack.pool

    @property
    def clock(self) -> FakeClock:
        return self.stack.clock

    @property
    def auth(self) -> AuthService:
        return self.stack.auth

    @property
    def vault(self) -> LocalKeyVault:
        return self.stack.vault

    def now(self) -> datetime:
        return self.clock.now()

    # --- Churches and people -------------------------------------------------------------

    def church(self) -> Church:
        """A pending church with its first data keys, made through P01 and P02."""
        n = next_church_number()
        slug = f"test-church-{n:03d}"
        with service_tx(self.pool) as conn:
            tenant_id = self.stack.tenancy.create_church(
                conn,
                slug=slug,
                display_name=church_name(n),
                time_zone="America/New_York",
                at=self.now(),
                profile=church_profile(n),
            )
        with tenant_tx(self.pool, tenant_id) as conn:
            ensure_church_keys(conn, tenant_id, vault=self.vault, at=self.now())
            # As ``create-church`` does: the contact address's MAC (fix-integrity item 2).
            seal_contact(conn, tenant_id, church_profile(n).contact_email, set_by_change=None,
                         vault=self.vault, at=self.now())  # fmt: skip
            seal_policy(conn, tenant_id, set_by=CREATED, vault=self.vault, at=self.now())
            manifest.create(conn, tenant_id, vault=self.vault, at=self.now())
        return Church(tenant_id=tenant_id, number=n, slug=slug)

    def add_giver(self, church: Church, *, status: str = "active") -> tuple[GiverId, str]:
        """A giver made by P02; ``status`` other than active is set as P02's own rows hold
        it (P02 has no call that disables a giver)."""
        email = giver_email(next(_numbers))
        with tenant_tx(self.pool, church.tenant_id) as conn:
            giver = self.stack.givers.find_or_create_by_email(
                conn, email=email, name="Test Giver 500", vault=self.vault, at=self.now()
            )
            if status != "active":
                conn.execute("update givers set status = %s where id = %s", (status, giver.id))
        return giver.id, email

    def invite(self, church: Church, *, email: str | None = None) -> tuple[UserId, str]:
        address = email or user_email(next(_numbers))
        with tenant_tx(self.pool, church.tenant_id) as conn:
            user_id = self.auth.invite_user(
                conn, email=address, name="Test Officer 500", vault=self.vault, at=self.now()
            )
        return user_id, address

    # --- Links ---------------------------------------------------------------------------

    def ask(
        self, church: Church, email: str, kind: SubjectKind, *, address: str = "192.0.2.1"
    ) -> None:
        """``request_link`` only (the queue is not run)."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            self.auth.request_link(
                conn, email=email, kind=kind, client_address=address, vault=self.vault,
                at=self.now(),
            )  # fmt: skip

    def process(self, church: Church, *, at: datetime | None = None) -> int:
        """Run the queue worker once and remember the sign-in emails it queued."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            before = {r[0] for r in conn.execute("select id from outbox_emails").fetchall()}
            done = self.auth.process_sign_in_requests(conn, vault=self.vault, at=at or self.now())
            rows = conn.execute(
                "select id, kind, recipient_sealed, params_sealed from outbox_emails"
                " where kind in ('giver_sign_in_link', 'user_sign_in_link')"
                " order by created_at, dedupe_key"
            ).fetchall()
            for row_id, kind, recipient, params in rows:
                if row_id in before:
                    continue
                opened = json.loads(
                    self._open(conn, church, row_id, params, SealPurpose.OUTBOX_PARAMS)
                )
                self.sent.append(
                    SentLink(
                        tenant_id=church.tenant_id,
                        kind=str(kind),
                        address=self._open(
                            conn, church, row_id, recipient, SealPurpose.OUTBOX_RECIPIENT
                        ),
                        login_token_id=opened["login_token_id"],
                        token=opened["token"],
                    )
                )
        return done

    def _open(
        self, conn: object, church: Church, row: object, sealed: bytes, purpose: SealPurpose
    ) -> str:
        return open_sealed(
            Sealed.decode(bytes(sealed)),
            tenant_id=church.tenant_id,
            purpose=purpose,
            vault=self.vault,
            conn=conn,  # type: ignore[arg-type]
            bind=place(purpose, row),
        ).decode()

    def request_giver_link(self, church: Church, email: str, *, address: str = "192.0.2.1") -> None:
        self.ask(church, email, SubjectKind.GIVER, address=address)
        self.process(church)

    def request_user_link(self, church: Church, email: str, *, address: str = "192.0.2.1") -> None:
        self.ask(church, email, SubjectKind.USER, address=address)
        self.process(church)

    def last_token(self) -> str:
        return self.sent[-1].token

    def redeem(
        self,
        church: Church,
        token: str,
        *,
        expect: SubjectKind = SubjectKind.GIVER,
        previous: str | None = None,
        at: datetime | None = None,
    ) -> NewSession:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.redeem_link(
                conn, token=token, expect=expect, at=at or self.now(), previous_token=previous
            )

    def giver_session(self, church: Church, email: str) -> NewSession:
        self.request_giver_link(church, email)
        return self.redeem(church, self.last_token())

    def user_link_session(self, church: Church, email: str) -> NewSession:
        self.request_user_link(church, email)
        return self.redeem(church, self.last_token(), expect=SubjectKind.USER)

    # --- Codes ---------------------------------------------------------------------------

    def enrol(self, church: Church, session_token: str) -> str:
        """Enrol through the pending session and return the secret, read from the
        provisioning address."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            uri = self.auth.enrol_totp(conn, session_token, vault=self.vault, at=self.now())
        return parse_qs(urlparse(uri).query)["secret"][0]

    def code(self, secret: str, *, offset: int = 0) -> str:
        return totp.code_for(secret, totp.step_at(self.now()) + offset)

    def confirm(
        self, church: Church, token: str, code: str, *, step_up: bool = False
    ) -> NewSession | None:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.confirm_totp(
                conn, token, code, vault=self.vault, at=self.now(), step_up=step_up
            )

    def principal(
        self, church: Church, token: str, *, tenant: TenantId | None = None
    ) -> Principal | None:
        with tenant_tx(self.pool, church.tenant_id) as conn:
            return self.auth.principal_for(conn, tenant or church.tenant_id, token, at=self.now())

    def signed_in_user(
        self, church: Church, *, roles: tuple[str, ...] = ("officer",)
    ) -> SignedInUser:
        user_id, email = self.invite(church)
        with tenant_tx(self.pool, church.tenant_id) as conn:
            waits = "officer" in roles and conn.execute(
                "select church_had_officer()"
            ).fetchone() == (True,)
            for role in roles:
                grant_role_row(conn, user_id, role, self.clock, vault=self.vault)
        if waits:  # a second officer takes effect a day later (migration 0009)
            self.clock.advance(OFFICER_GRANT_DELAY + timedelta(minutes=1))
        pending = self.user_link_session(church, email)
        secret = self.enrol(church, pending.token)
        session = self.confirm(church, pending.token, self.code(secret))
        assert session is not None
        return SignedInUser(user_id, email, secret, session)

    # --- Reading rows --------------------------------------------------------------------

    def audit_actions(self, church: Church) -> list[tuple[str, str, dict[str, object]]]:
        """``(action, subject id, data)`` of every audit entry, in order."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            rows = conn.execute("select action, subject_id, data from audit_log order by seq")
            return [
                (str(a), str(s), json.loads(d) if isinstance(d, str) else d) for a, s, d in rows
            ]

    def alerts(self, church: Church) -> list[str]:
        """The de-duplication keys of every officer alert and notice queued."""
        with tenant_tx(self.pool, church.tenant_id) as conn:
            rows = conn.execute(
                "select dedupe_key from outbox_emails"
                " where kind in ('officer_alert', 'operator_access_notice') order by dedupe_key"
            ).fetchall()
        return [str(r[0]) for r in rows]


@dataclass
class SignedInUser:
    user_id: UserId
    email: str
    secret: str
    session: NewSession


@pytest.fixture
def kit(real_stack: RealStack) -> Kit:
    return Kit(real_stack)
