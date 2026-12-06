# SPDX-License-Identifier: AGPL-3.0-or-later
"""The blindness walk's tools (I2 item 5).

* ``sentinel_texts(cents)``: every way an amount could be written (``$313.37``, ``313.37``,
  ``31337``, ``1,313.37``).
* ``Walk``: everything a church user can reach, read from **the app's own route table**:
  every GET page (its address filled with this church's real ids, each deposit in turn) and
  every POST that only shows something (``READ_POSTS``: deposit lines, the look-up, the
  record's download, the church's data export, whose zip is opened and read). Every POST
  route must be classified here as a read or a change; a new one fails the walk until it
  is (``classify_posts``). The walk keeps each response's
  status, headers and body, and the address asked for.
* ``officer_emails(sent)``: the emails to church users in the console sender's stream.
* ``money_figures(texts)`` and ``isolating_combinations``: the oracle. It reads every dollar
  figure shown and tries every sum and difference of up to three of them against each
  individual amount.
"""

from __future__ import annotations

import io
import itertools
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

from giving.web.app import route_table
from tests.web.support import Site

MONEY = re.compile(r"-?\$[0-9][0-9,]*\.[0-9]{2}")
PARAM = re.compile(r"\{(\w+)\}")

READ_POSTS: frozenset[str] = frozenset(
    {
        "/c/{slug}/church/deposits/{payout}/lines",
        "/c/{slug}/church/look-up",
        "/c/{slug}/church/audit/export",
        "/c/{slug}/church/export",
    }
)
"""POST routes that only show or download something: walked with a reason."""

CHANGE_POSTS: frozenset[str] = frozenset(
    {
        "/hooks/{tenant_id}/{account_id}",
        "/practice/pay/{tenant_id}/{account_id}/{checkout_ref}",  # practice mode only
        "/c/{slug}/give/review",
        "/c/{slug}/give/edit",
        "/c/{slug}/give/start",
        "/c/{slug}/manage/schedules/{schedule}/{what}",
        "/c/{slug}/manage/schedules/{schedule}/change/review",
        "/c/{slug}/manage/schedules/{schedule}/change/confirm",
        "/c/{slug}/sign-in",
        "/c/{slug}/church/sign-in",
        "/c/{slug}/sign-in/{kind}",
        "/c/{slug}/church/enrol",
        "/c/{slug}/church/code",
        "/c/{slug}/church/step-up",
        "/c/{slug}/sign-out",
        "/c/{slug}/church/settings/{part}",
        "/c/{slug}/church/switches",
        "/c/{slug}/church/status",
        "/c/{slug}/church/processor",
        "/c/{slug}/church/processor/{account}/secret",
        "/c/{slug}/church/processor/{account}/activate",
        "/c/{slug}/church/funds",
        "/c/{slug}/church/funds/{fund}/archive",
        "/c/{slug}/church/explain/{what}/{item}",
        "/c/{slug}/church/deposits/{payout}/lines/{line}/explain",
        "/c/{slug}/church/sign-off",
        "/c/{slug}/church/rate/{step}",
        "/c/{slug}/church/people",
        "/c/{slug}/church/people/{person}/{what}",
        "/c/{slug}/church/settings/proposals/{seq}/{what}",
        "/c/{slug}/church/changes/{change}/{what}",  # hardening fix A
        "/c/{slug}/church/invite/{person}/{proof}",  # hardening fix A
        "/c/{slug}/manage/claims/{claim}/{answer}",  # R3 F6 (join of fixes A and B)
        "/c/{slug}/claim/{claim}/{answer}/{mac}",  # R3 F6
        "/c/{slug}/stop/{token}",  # migration 0012: the stop link (shows no amount)
        "/c/{slug}/church/settle/{attempt}",
        "/c/{slug}/manage/statements/{statement}/resend",
        "/c/{slug}/church/look-up/{giver}/statements/{statement}/resend",
    }
)
"""POST routes that change something (and show only what their GET page shows)."""


def sentinel_texts(cents: int) -> list[str]:
    dollars, rest = divmod(cents, 100)
    return [f"{dollars:,}.{rest:02d}", f"{dollars}.{rest:02d}", str(cents)]


def contains_sentinel(text: str, cents: int) -> bool:
    """Whether ``text`` writes the amount as dollars, or as bare cents standing alone (not
    inside a longer run of letters and digits, such as a request id or a record id)."""
    return any(
        re.search(rf"(?<![0-9A-Za-z]){re.escape(s)}(?![0-9A-Za-z])", text)
        for s in sentinel_texts(cents)
    )


def classify_posts(site: Site) -> None:
    posts = {p for m, p in route_table(site.app) if m == "POST"}
    unknown = posts - READ_POSTS - CHANGE_POSTS
    assert not unknown, f"POST routes the blindness walk does not know: {sorted(unknown)}"


@dataclass
class Seen:
    who: str
    method: str
    url: str
    status: int
    headers: dict[str, str]
    body: str

    def text(self) -> str:
        return "\n".join([self.url, *self.headers.values(), self.body])


@dataclass
class Walk:
    """Everything one person could reach (module docstring)."""

    site: Site
    who: str
    ids: dict[str, list[str]]
    seen: list[Seen] = field(default_factory=list)

    def _urls(self, path: str) -> list[str]:
        names = PARAM.findall(path)
        values = [self.ids[name] for name in names]  # a new name fails here: add its ids
        urls = []
        for combo in itertools.product(*values):
            filled = dict(zip(names, combo, strict=True))
            urls.append(PARAM.sub(lambda m, f=filled: f[m.group(1)], path))  # type: ignore[misc]
        return urls

    def _keep(self, method: str, url: str, answer: Any) -> None:
        self.seen.append(
            Seen(self.who, method, url, answer.status_code, dict(answer.headers), _body(answer))
        )

    def run(self) -> Walk:
        reason = {"reason": "board_review", "note": "the walk"}
        for method, path in route_table(self.site.app):
            if path.startswith(("/hooks/", "/practice/")):
                continue
            if method == "GET":
                for url in self._urls(path):
                    self._keep(method, url, self.site.client.get(url))
            elif path in READ_POSTS:
                for url in self._urls(path):
                    givers = self.ids["giver"] if path.endswith("look-up") else [""]
                    for giver in givers:
                        answer = self.site.post(url, {**reason, "giver": giver})
                        self._keep(method, url, answer)
        return self

    def texts(self) -> list[str]:
        return [s.text() for s in self.seen]


def _body(answer: Any) -> str:
    """The response's text; a download (the church export's zip) is opened and every file
    in it read, so the walk searches what the person would read, not compressed bytes."""
    if answer.headers.get("content-type", "").startswith("application/zip"):
        with zipfile.ZipFile(io.BytesIO(answer.content)) as archive:
            return "\n".join(
                f"--- {name}\n" + archive.read(name).decode() for name in archive.namelist()
            )
    return str(answer.text)


_EMAIL = re.compile(
    r"----- outbox email \S+ \((\w+), [^)]*\) -----\n(.*?)----- end of email -----", re.S
)
CHURCH_USER_KINDS = frozenset(
    {"user_sign_in_link", "officer_alert", "audit_monthly_summary", "operator_access_notice",
     "audit_digest"}
)  # fmt: skip


def officer_emails(sent: str) -> list[str]:
    return [body for kind, body in _EMAIL.findall(sent) if kind in CHURCH_USER_KINDS]


def money_figures(texts: list[str]) -> list[int]:
    """Every distinct dollar figure in ``texts``, in cents."""
    found = set()
    for text in texts:
        for figure in MONEY.findall(text):
            negative = figure.startswith("-")
            cents = int(figure.lstrip("-$").replace(",", "").replace(".", ""))
            found.add(-cents if negative else cents)
    return sorted(found)


def isolating_combinations(
    figures: list[int], targets: dict[int, str], size: int = 3
) -> list[tuple[str, tuple[int, ...]]]:
    """Every sum or difference of 1 to ``size`` distinct figures that equals a target."""
    hits = []
    for n in range(1, size + 1):
        for combo in itertools.combinations(figures, n):
            for signs in itertools.product((1, -1), repeat=n):
                value = sum(s * f for s, f in zip(signs, combo, strict=True))
                if value in targets:
                    hits.append(
                        (targets[value], tuple(s * f for s, f in zip(signs, combo, strict=True)))
                    )
    return hits
