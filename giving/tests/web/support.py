# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web app on the real stack (R6): every package real, the processor ``FakeProvider``.

``Site`` is one app with one browser (``TestClient`` on ``https``, so the ``Secure`` cookies
travel) for one ready church with one fund. It signs people in the way people do: a giver
asks for a link, the queue and the outbox run, and the link in the email is followed; an
officer does the same and types the code their authenticator would show.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from httpx import Response

from giving.auth import totp
from giving.contracts.authz import (
    OFFICER_GRANT_DELAY,
    STEWARD_GRANT_DELAY,
    Principal,
    PrincipalKind,
    Role,
)
from giving.contracts.email import ClaimLink, claim_mac
from giving.contracts.provider import MethodKind
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.core.ids import FundId, TenantId, UserId
from giving.db import tenant_tx
from giving.ops.compose import Services, rotation_lists
from giving.ops.jobs import publish_totals
from giving.ops.settings import Settings, load_settings
from giving.vault import LocalKeyVault, open_sealed
from giving.web.app import create_app
from tests.fixtures.client import TestClient
from tests.fixtures.factories import giver_email, giver_name, user_email, user_name
from tests.fixtures.real_stack import BASE_URL, ReadyChurch, RealStack, ready_church

ADDRESS = ("203.0.113.9", 50000)
_CSRF = re.compile(r'name="csrf" value="([^"]+)"')
_LINK = re.compile(r"/c/([a-z0-9-]+)/sign-in/(giver|user)/([A-Za-z0-9_-]+)")


def services_of(stack: RealStack) -> Services:
    """The stack's own objects as the app's ``Services`` (the same wiring: a test in
    ``tests/ops`` keeps ``ops.compose.build_services`` and ``real_stack`` equal)."""
    resealers, reindexers = rotation_lists(stack.auth)
    found = {f.name: getattr(stack, f.name) for f in fields(Services) if hasattr(stack, f.name)}
    return Services(**found, resealers=resealers, reindexers=reindexers)


def settings_for(base_url: str = BASE_URL, **more: str) -> Settings:
    """The program's settings as ``load_settings`` reads them (no database is opened)."""
    return load_settings(
        {
            "GIVING_ENVIRONMENT": "test",
            "GIVING_DATABASE_URL": "postgresql://giving_app@127.0.0.1/unused",
            "GIVING_MASTER_KEYS": LocalKeyVault.generate_spec(),
            "GIVING_PUBLIC_BASE_URL": base_url,
            **more,
        }
    )


def app_for(stack: RealStack) -> FastAPI:
    return create_app(services_of(stack), settings_for())


def browser(app: FastAPI, address: tuple[str, int] = ADDRESS) -> TestClient:
    return TestClient(app, base_url=BASE_URL, client=address, follow_redirects=False)


def csrf_of(response: Response) -> str:
    found = _CSRF.search(response.text)
    if found is None:
        raise AssertionError("the page has no form")
    return found.group(1)


@dataclass
class Site:
    stack: RealStack
    church: ReadyChurch
    fund_id: FundId
    app: FastAPI
    client: TestClient

    @property
    def base(self) -> str:
        return f"/c/{self.church.slug}"

    def now(self) -> Any:
        return self.stack.clock.now()

    def later(self, delta: timedelta) -> None:
        self.stack.clock.set(self.now() + delta)

    def tx(self, tenant_id: TenantId | None = None) -> Any:
        return tenant_tx(self.stack.pool, tenant_id or self.church.tenant_id)

    def rows(self, sql: str, *args: object) -> list[tuple[Any, ...]]:
        with self.tx() as conn:
            return conn.execute(sql, args).fetchall()

    def audited(self, action: str) -> list[tuple[str, str, str, str | None]]:
        """Every entry for ``action`` in order, its refusals included: a refusal is an
        ``access.denied`` entry naming the refused action in its data (migration 0004), shown
        here as ``denied:<deny reason>``; a done action as ``done``. Each is ``(outcome,
        subject kind, subject id, reason code)``."""
        return [
            (str(outcome), str(kind), str(subject), reason)
            for outcome, kind, subject, reason in self.rows(
                "select case when action = 'access.denied'"
                " then 'denied:' || (data::jsonb ->> 'deny_reason') else 'done' end,"
                " subject_kind, subject_id, reason_code from audit_log"
                " where action = %s"
                " or (action = 'access.denied' and data::jsonb ->> 'action' = %s)"
                " order by seq",
                action,
                action,
            )
        ]

    # --- Forms ---------------------------------------------------------------------------

    def csrf(self, page: str | None = None) -> str:
        return csrf_of(self.client.get(page or f"{self.base}/sign-in"))

    def post(self, path: str, data: dict[str, str] | None = None, **kw: Any) -> Response:
        """Post ``data`` with the browser's anti-forgery field."""
        return self.client.post(path, data={"csrf": self.csrf(), **(data or {})}, **kw)

    # --- Giving ----------------------------------------------------------------------------

    def gift_form(self, n: int = 1, **changes: str) -> dict[str, str]:
        values = {
            "amount": "50.00",
            "fund": str(self.fund_id),
            "frequency": "once",
            "start": "",
            "method": "card",
            "cover_fee": "",
            "name": giver_name(n),
            "email": giver_email(n),
        }
        values.update(changes)
        return values

    def reviewed(self, n: int = 1, **changes: str) -> dict[str, str]:
        """The review page's own form for a gift: what ``start`` is posted."""
        page = self.post(f"{self.base}/give/review", self.gift_form(n, **changes))
        assert page.status_code == 200, page.text
        shown = re.search(r'name="shown" value="([0-9a-f]*)"', page.text)
        assert shown is not None
        return {**self.gift_form(n, **changes), "shown": shown.group(1)}

    def give(self, n: int = 1, **changes: str) -> Response:
        return self.post(f"{self.base}/give/start", self.reviewed(n, **changes))

    def fake(self) -> Any:
        return self.stack.fakes.get(self.church.tenant_id, self.church.account_id)

    def paid_gift(self, n: int = 1, **changes: str) -> str:
        """Giver ``n`` gives on our pages, pays on the processor's, and comes back."""
        answer = self.give(n, **changes)
        found = re.search(r"(cs_[A-Za-z0-9_]+)", answer.headers["location"])
        assert found is not None, answer.text
        self.fake().complete_checkout(found.group(1), method_kind=MethodKind.CARD)
        ((gift_id,),) = self.rows(
            "select id::text from gifts where checkout_ref = %s", found.group(1)
        )
        assert "Thank you" in self.client.get(f"{self.base}/give/return/{gift_id}").text
        return str(gift_id)

    def payout(self) -> str:
        """The processor pays out what it holds, three days pass, and the church's payouts
        are pulled. (Sign in after this: three days end any church user's session.)"""
        ref = str(self.fake().add_payout())
        self.later(timedelta(days=3))
        self.fake().advance()  # the payout is paid
        self.stack.reconciler.pull_payouts(
            self.church.tenant_id, since=self.now().date() - timedelta(days=40)
        )
        ((payout_id,),) = self.rows(
            "select id::text from payouts where processor_payout_ref = %s", ref
        )
        return str(payout_id)

    def publish_totals(self) -> None:
        """What the daily totals job does (``ops.jobs.publish_totals``): publish a snapshot
        of the year, then decide how each deposit now ready is shown (follow-ups item 1)."""
        publish_totals(services_of(self.stack), self.church.tenant_id, self.now())

    # --- Signing in --------------------------------------------------------------------

    def run_mail(self) -> str:
        """Run the sign-in queue and the outbox; return everything sent so far."""
        with self.tx() as conn:
            self.stack.auth.process_sign_in_requests(conn, vault=self.stack.vault, at=self.now())
        self.stack.delivery.deliver_due(self.stack.pool, self.church.tenant_id)
        return self.stack.sent.getvalue()

    def last_link(self) -> str:
        links = _LINK.findall(self.run_mail())
        assert links, "no sign-in link was sent"
        slug, kind, token = links[-1]
        return f"/c/{slug}/sign-in/{kind}/{token}"

    def use_link(self, link: str) -> Response:
        kind, token = link.rsplit("/", 2)[-2:]
        page = self.client.get(link)
        return self.client.post(
            f"{self.base}/sign-in/{kind}", data={"csrf": csrf_of(page), "token": token}
        )

    def sign_in_giver(self, n: int = 1) -> None:
        self.post(f"{self.base}/sign-in", {"email": giver_email(n)})
        answer = self.use_link(self.last_link())
        assert answer.status_code == 303, answer.text

    def confirm_by_link(self, gift_id: str) -> None:
        """The owner of the address presses "Yes, this gift is mine" in the gift's receipt,
        in a browser of their own, with no sign-in (R3 F6; ``web.routes.claims``)."""
        ((claim,),) = self.rows(
            "select c.id::text from gift_claims c join gifts g on c.gift_id = g.id"
            " or (g.schedule_id is not null and c.schedule_id = g.schedule_id) where g.id = %s",
            gift_id,
        )
        mac = claim_mac(self.stack.vault, self.church.tenant_id, str(claim), ClaimLink.CONFIRM)
        link = f"{self.base}/claim/{claim}/confirm/{mac}"
        reader = browser(self.app, ("203.0.113.251", 1))
        answer = reader.post(link, data={"csrf": csrf_of(reader.get(link))})
        assert answer.status_code == 200, answer.text

    def confirmed_gift(self, n: int = 1, **changes: str) -> str:
        """``paid_gift``, then its giver confirms it from the receipt (R3 F6): a gift that is
        theirs, on their page and their statement."""
        gift = self.paid_gift(n, **changes)
        self.confirm_by_link(gift)
        return gift

    def confirm_gifts(self, n: int = 1) -> int:
        """Giver ``n`` signs in and answers "Yes, this is mine" for every gift given under
        their address that they have not answered yet (R3 F6: a gift given signed out is
        theirs only once they say so). Returns how many were confirmed."""
        self.sign_in_giver(n)
        page = self.client.get(f"{self.base}/manage").text
        asked = re.findall(r'/manage/claims/([0-9a-f-]{36})/confirm"', page)
        for claim in asked:
            answer = self.post(f"{self.base}/manage/claims/{claim}/confirm")
            assert answer.status_code == 303, answer.text
        return len(asked)

    def officer_code(self, user_id: UserId | None = None, offset: int = 0) -> str:
        user = user_id or self.church.officer
        with self.tx() as conn:
            ((sealed,),) = conn.execute(
                "select totp_secret_sealed from users where id = %s", (user,)
            ).fetchall()
            secret = open_sealed(
                Sealed.decode(bytes(sealed)), tenant_id=self.church.tenant_id,
                purpose=SealPurpose.USER_TOTP_SEED, vault=self.stack.vault, conn=conn,
                bind=place(SealPurpose.USER_TOTP_SEED, user),
            ).decode("ascii")  # fmt: skip
        return totp.code_for(secret, totp.step_at(self.now()) + offset)

    def sign_in_officer(self, email: str | None = None, user_id: UserId | None = None) -> None:
        from tests.fixtures.factories import user_email

        address = email or user_email(int(self.church.slug.rsplit("-", 1)[1]))
        self.post(f"{self.base}/church/sign-in", {"email": address})
        assert self.use_link(self.last_link()).status_code == 303
        self.later(timedelta(seconds=31))
        answer = self.post(
            f"{self.base}/church/code",
            {"code": self.officer_code(user_id)},
        )
        assert answer.status_code == 303, answer.text

    def step_up(self, user_id: UserId | None = None) -> None:
        self.later(timedelta(seconds=31))
        answer = self.post(
            f"{self.base}/church/step-up",
            {"code": self.officer_code(user_id), "next": f"{self.base}/church"},
        )
        assert answer.status_code == 303, answer.text

    def person(
        self, n: int, *roles: Role, by: Principal | None = None, settle: timedelta = timedelta(0)
    ) -> Site:
        """Church user ``n`` (``user_email(n)``) holding ``roles``, signed in (link, set-up
        of their authenticator, first code) in a browser of their own. A steward or an officer
        is granted by the church's officer and the clock moved past the 24 hours it waits
        (decision 16; hardening fix A item 2: only officers make officers, after a day; the
        church's officer is one of more than a week, ``ready_church``). ``by``: who grants
        those two roles (the church's officer if not given); ``settle``: how much longer to wait
        before they sign in (fix A: an officer approves others' changes after 7 days, 30 if
        the proposer brought them in)."""
        operator = Principal(kind=PrincipalKind.OPERATOR, tenant_id=self.church.tenant_id,
                             label="operator")  # fmt: skip
        waits = {Role.STEWARD: STEWARD_GRANT_DELAY, Role.OFFICER: OFFICER_GRANT_DELAY}
        with self.tx() as conn:
            user_id = self.stack.auth.invite_user(
                conn, name=user_name(n), email=user_email(n), vault=self.stack.vault, at=self.now()
            )
            for role in roles:
                granter = by or self.church.officer_principal()
                who = granter if role in waits else operator
                self.stack.roles.grant_role(conn, user_id, role, by=who, at=self.now())
        wait = max((waits[r] for r in roles if r in waits), default=None)
        if wait is not None:
            self.later(wait + timedelta(minutes=1))
        if settle:
            self.later(settle)
        other = Site(
            stack=self.stack, church=self.church, fund_id=self.fund_id, app=self.app,
            client=browser(self.app, (f"203.0.113.{100 + n % 100}", 1)),
        )  # fmt: skip
        other.post(f"{self.base}/church/sign-in", {"email": user_email(n)})
        other.use_link(other.last_link())
        enrolled = other.post(f"{self.base}/church/enrol")
        uri = enrolled.text.split("<pre>", 1)[1].split("</pre>", 1)[0].replace("&amp;", "&")
        other.secret = parse_qs(urlparse(uri).query)["secret"][0]
        other.later(timedelta(seconds=31))
        confirmed = other.post(f"{self.base}/church/code", {"code": other.code()})
        assert confirmed.status_code == 303, confirmed.text
        other.user_id = user_id
        return other

    secret: str = ""
    user_id: UserId | None = None

    def code(self) -> str:
        return totp.code_for(self.secret, totp.step_at(self.now()))

    def fresh_code(self) -> None:
        """A step-up with this person's own authenticator."""
        self.later(timedelta(seconds=31))
        answer = self.post(
            f"{self.base}/church/step-up", {"code": self.code(), "next": f"{self.base}/church"}
        )
        assert answer.status_code == 303, answer.text


def make_site(stack: RealStack) -> Site:
    church = ready_church(stack)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        fund_id = stack.ledger.create_fund(
            conn, name="General Fund", description=None, at=stack.clock.now()
        )
    app = app_for(stack)
    return Site(stack=stack, church=church, fund_id=fund_id, app=app, client=browser(app))


def query_of(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)
