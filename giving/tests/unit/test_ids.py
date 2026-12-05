# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ids are random UUIDs with one accepted spelling."""

from __future__ import annotations

import uuid

import pytest

from giving.core.errors import InvalidId
from giving.core.ids import TenantId, new_uuid, parse_id


def test_new_ids_are_random_version_4_uuids() -> None:
    first, second = new_uuid(), new_uuid()
    assert first != second
    assert first.version == 4


def test_the_canonical_spelling_parses_in_either_case() -> None:
    value = new_uuid()
    assert TenantId(parse_id(str(value))) == value
    assert parse_id(str(value).upper()) == value


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not-an-id",
        "{12345678-1234-5678-1234-567812345678}",
        "12345678123456781234567812345678",
        "urn:uuid:12345678-1234-5678-1234-567812345678",
        "12345678-1234-5678-1234-56781234567g",
        "1234567-81234-5678-1234-567812345678",
    ],
)
def test_other_spellings_and_garbage_are_refused(text: str) -> None:
    with pytest.raises(InvalidId):
        parse_id(text)


def test_parse_returns_a_uuid() -> None:
    assert isinstance(parse_id("12345678-1234-5678-1234-567812345678"), uuid.UUID)
