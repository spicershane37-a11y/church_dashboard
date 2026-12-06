# SPDX-License-Identifier: AGPL-3.0-or-later
"""Counting people for the small-group rule (``authz.people``; R3 F5)."""

from __future__ import annotations

import uuid

from giving.authz.people import STAFF, people, person_tokens, small, token_of
from giving.core.ids import GiverId

A, B, C, D, E = (GiverId(uuid.UUID(int=n)) for n in range(1, 6))
CARD_1, CARD_2, CARD_3 = b"card-1", b"card-2", b"card-3"


def test_addresses_sharing_a_card_are_one_person_and_the_smallest_id_names_it() -> None:
    tokens = person_tokens([(C, CARD_1), (A, CARD_1), (B, CARD_1), (D, CARD_2)], [])
    assert tokens == {A: A, B: A, C: A, D: D}
    assert people(tokens.values()) == 2


def test_people_are_joined_through_every_card_they_share() -> None:
    # A and B share card 1, B and C card 2: one person. D alone, E with no fingerprint.
    tokens = person_tokens(
        [(A, CARD_1), (B, CARD_1), (B, CARD_2), (C, CARD_2), (D, CARD_3), (E, None)], []
    )
    assert {tokens[A], tokens[B], tokens[C]} == {A}
    assert tokens[D] == D
    assert tokens[E] == E
    # Fewer people than givers, and fewer than cards: the smaller of the two, or less.
    assert people(set(tokens.values())) == 3 <= min(5, 3 + 1)


def test_the_churchs_own_count_as_nobody_with_everyone_sharing_their_card() -> None:
    tokens = person_tokens([(A, CARD_1), (B, CARD_1), (C, CARD_2)], [A, E])
    assert tokens[A] == tokens[B] == STAFF  # B is the officer's invented address
    assert tokens[C] == C
    assert tokens[E] == STAFF  # a church user who never gave
    assert people({tokens[A], tokens[B], tokens[C]}) == 1


def test_a_giver_never_seen_is_their_own_token() -> None:
    assert token_of({}, A) == A
    assert token_of({A: B}, A) == B


def test_small_means_some_money_from_fewer_than_k_people() -> None:
    assert not small(set(), 3)  # nobody's money: nothing to hide
    assert small({STAFF}, 3)  # only the church's own: hidden, never "from nobody"
    assert small({A, B, STAFF}, 3)
    assert not small({A, B, C}, 3)
    assert not small({A, B, C, STAFF}, 3)
    assert people({A, B, STAFF}) == 2
