# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web app on the real stack (R6): every package real, the processor ``FakeProvider``.

``Site`` is one app with one browser (``TestClient`` on ``https``, so the ``Secure`` cookies
travel) for one ready church with one fund. It signs people in the way people do: a giver
asks for a link, the queue and the outbox run, and the link in the email is followed; an
officer does the same and types the code their authenticator would show.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, fields
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

from fastapi import FastAPI
from httpx import Response
from starlette.exceptions import StarletteDeprecationWarning

from giving.auth import totp
from giving.contracts.vault import Sealed, SealPurpose
from giving.core.ids import FundId, TenantId, UserId
from giving.db import tenant_tx
from giving.vault import open_sealed
from giving.web.app import create_app
from giving.web.settings import WebSettings
from giving.web.wiring import Services
from tests.fixtures.factories import giver_email, giver_name
from tests.fixtures.real_stack import BASE_URL, ReadyChurch, RealStack, ready_church

with warnings.catch_warnings():
    # Starlette 1.x asks for "httpx2", a library this project does not use (decision D6);
    # the test client works the same with the locked httpx.
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from starlette.testclient import TestClient

ADDRESS = ("203.0.113.9", 50000)
_CSRF = re.compile(r'name="csrf" value="([^"]+)"')
_LINK = re.compile(r"/c/([a-z0-9-]+)/sign-in/(giver|user)/([A-Za-z0-9_-]+)")


def services_of(stack: RealStack) -> Services:
    """The stack's own objects as the app's ``Services`` (the same wiring)."""
    return Services(**{f.name: getattr(stack, f.name) for f in fields(Services)})


def app_for(stack: RealStack) -> FastAPI:
    return create_app(services_of(stack), WebSettings(public_base_url=BASE_URL))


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

    def officer_code(self, user_id: UserId | None = None, offset: int = 0) -> str:
        user = user_id or self.church.officer
        with self.tx() as conn:
            ((sealed,),) = conn.execute(
                "select totp_secret_sealed from users where id = %s", (user,)
            ).fetchall()
            secret = open_sealed(
                Sealed.decode(bytes(sealed)), tenant_id=self.church.tenant_id,
                purpose=SealPurpose.USER_TOTP_SEED, vault=self.stack.vault, conn=conn,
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
