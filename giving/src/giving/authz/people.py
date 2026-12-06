# SPDX-License-Identifier: AGPL-3.0-or-later
"""Counting people for the small-group rule (R3 F5; ADR 0035, decision 12).

The rule hides any total or deposit split from fewer than *k* givers. A giver is an email
address, and anyone can give under invented addresses: an officer who gives three small gifts
under three made-up addresses with their own card makes any cell reach *k* = 3 "givers", then
subtracts their own gifts and learns the rest. So the rule counts **people**, as well as
software can:

* **The same card or bank account is the same person.** Every succeeded gift carries the
  payer's processor fingerprint as a keyed hash (``gifts.payer_key``, migration 0011; never
  the processor's value). Givers that paid with the same card or account are joined, and
  joined again through every card they share, into one *person* (connected components over
  giver and payer). Within any group of gifts the number of people is then at most the number
  of distinct givers and at most the number of distinct payers: the smaller of the two, or
  smaller still.
* **The church's own people are not counted.** A giver whose address is that of any user of
  the church, whatever their role (officer, steward, bookkeeper, leader, reviewer: CONFIRM
  N8; ``users.giver_email_bidx``: the same blind index as a giver's address) is the church's
  own, and so is everyone joined to them by a card: they
  count as nobody (``STAFF``). Their money is still in the totals; a cell or region that holds
  only their money is treated as small (hidden), never as "from nobody".

``person_tokens`` maps each giver to a token (its person, or ``STAFF``); the planners in
``authz.totals`` and ``authz.deposits`` work on tokens exactly as they worked on givers, and
count with ``people`` and ``small``.

**What it cannot do** (``threat-model.md`` T23): an officer with several cards or bank
accounts under several invented addresses still counts as several people; a gift whose
processor reported no fingerprint is counted by its giver only; after the church's index key
is rotated, a card used before and after counts twice (the hash is under the key of its
time); someone giving under another person's address is that person (R3 F6 limits that).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Final

from giving.core.ids import GiverId

if TYPE_CHECKING:
    from giving.db.pool import Conn

STAFF: Final = GiverId(uuid.UUID(int=0xFFFFFFFF_FFFF_FFFF_FFFF_FFFFFFFFFFFF))
"""The token of every giver who is the church's own officer, steward or bookkeeper (or
shares a card with one). It is never counted as a person."""


def people(who: Iterable[GiverId]) -> int:
    """How many people a set of tokens holds: ``STAFF`` counts as nobody."""
    return len(set(who) - {STAFF})


def small(who: frozenset[GiverId] | set[GiverId], k: int) -> bool:
    """A group the rule must hide: some money is there (``who`` is not empty) and it comes
    from fewer than ``k`` people. Money only the church's own people gave is small."""
    return bool(who) and people(who) < k


def person_tokens(
    paid: Iterable[tuple[GiverId, bytes | None]], staff: Iterable[GiverId]
) -> dict[GiverId, GiverId]:
    """Each giver's token: givers joined through every payer they share (a union-find over
    givers and payers), the smallest giver id of each group as its token, and ``STAFF`` for
    every group holding a giver in ``staff``. ``paid``: (giver, payer key or ``None``) for
    every succeeded gift. A giver seen in neither is its own token (``token_of``)."""
    parent: dict[object, object] = {}

    def find(node: object) -> object:
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def join(a: object, b: object) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb, key=str)] = min(ra, rb, key=str)

    givers: set[GiverId] = set()
    for giver, payer in paid:
        givers.add(giver)
        find(("giver", giver))
        if payer is not None:
            join(("giver", giver), ("payer", bytes(payer)))
    staff_roots = {find(("giver", g)) for g in staff}
    groups: dict[object, list[GiverId]] = {}
    for giver in givers:
        groups.setdefault(find(("giver", giver)), []).append(giver)
    tokens: dict[GiverId, GiverId] = {}
    for root, members in groups.items():
        token = STAFF if root in staff_roots else min(members, key=str)
        for giver in members:
            tokens[giver] = token
    for giver in staff:
        tokens.setdefault(giver, STAFF)
    return tokens


def token_of(tokens: Mapping[GiverId, GiverId], giver: GiverId) -> GiverId:
    return tokens.get(giver, giver)


_PAID: Final = "select giver_id, payer_key from gifts where status = 'succeeded'"
_STAFF: Final = (
    "select g.id from givers g join users u"
    " on u.tenant_id = g.tenant_id and u.giver_email_bidx = g.email_bidx"
    " and u.giver_email_bidx_key_version = g.email_bidx_key_version"
)
"""Every church user, whatever their role (CONFIRM N8: leaders and reviewers read the totals
too) or status: a church user's own gifts never count as a person toward the small-group
rule. Counting too few people only hides more."""


def church_tokens(conn: Conn) -> dict[GiverId, GiverId]:
    """``person_tokens`` for the church of ``conn`` (its ``tenant_tx``): every succeeded
    gift's giver and payer, and the givers who are its own users (any role)."""
    paid = [
        (GiverId(giver), None if payer is None else bytes(payer))
        for giver, payer in conn.execute(_PAID).fetchall()
    ]
    staff = [GiverId(giver) for (giver,) in conn.execute(_STAFF).fetchall()]
    return person_tokens(paid, staff)


__all__ = ["STAFF", "church_tokens", "people", "person_tokens", "small", "token_of"]
