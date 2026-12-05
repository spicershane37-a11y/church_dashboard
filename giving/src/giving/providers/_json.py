# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typed reading of processor JSON. Every field is checked for its type as it is read, so a
malformed or unexpected answer becomes ``BadShape`` (turned into ``ProviderError`` or
``WebhookRejected`` by the caller) instead of a wrong value travelling on."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from giving.contracts.provider import ProviderError

type Json = Mapping[str, Any]


class BadShape(ProviderError):  # noqa: N818 - "raise BadShape" reads plainly
    """The processor's JSON did not have the documented shape. A ``ProviderError``: nothing
    we asked for can be trusted to have happened from an answer we cannot read, except where
    the caller says otherwise (``charge_saved`` turns it into ``OutcomeUnknown``)."""


def obj(data: object, name: str = "object") -> Json:
    if not isinstance(data, Mapping) or not all(isinstance(k, str) for k in data):
        raise BadShape(f"{name} is not an object")
    return data


def opt_obj(data: Json, key: str) -> Json | None:
    value = data.get(key)
    return None if value is None else obj(value, key)


def text(data: Json, key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise BadShape(f"{key} is not a non-empty string")
    return value


def opt_text(data: Json, key: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BadShape(f"{key} is not a string")
    return value or None


def integer(data: Json, key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadShape(f"{key} is not a whole number")
    return value


def boolean(data: Json, key: str) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise BadShape(f"{key} is not true or false")
    return value


def items(data: Json, key: str) -> list[Json]:
    value = data.get(key)
    if not isinstance(value, list):
        raise BadShape(f"{key} is not a list")
    return [obj(item, key) for item in value]


def ref(data: Json, key: str) -> str | None:
    """An expandable field: either the id itself or the expanded object (its ``id``)."""
    value = data.get(key)
    if value is None or isinstance(value, str):
        return value or None
    return text(obj(value, key), "id")


def expanded(data: Json, key: str) -> Json | None:
    """An expandable field's object, or ``None`` if it is absent or was not expanded."""
    value = data.get(key)
    return obj(value, key) if isinstance(value, Mapping) else None


def instant(data: Json, key: str) -> datetime:
    """A Unix timestamp in seconds, as an aware UTC datetime."""
    seconds = integer(data, key)
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise BadShape(f"{key} is not a usable time") from exc


def metadata(data: Json) -> Json:
    value = data.get("metadata")
    return {} if value is None else obj(value, "metadata")
