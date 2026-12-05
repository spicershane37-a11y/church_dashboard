# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ledger's small database helpers (``giving.ledger._db``)."""

from __future__ import annotations

from datetime import datetime

import pytest
from psycopg import errors

from giving.core.errors import Conflict, DatabaseError, InvalidInput, NotFound
from giving.ledger._db import refusals, require_aware, returned


def test_a_missing_certain_row_is_an_error_not_a_value() -> None:
    assert returned((1,)) == (1,)
    with pytest.raises(DatabaseError):
        returned(None)


def test_naive_times_are_refused() -> None:
    with pytest.raises(InvalidInput, match="at must be timezone-aware"):
        require_aware(datetime(2026, 12, 1), "at")  # noqa: DTZ001 - the point of the test


@pytest.mark.parametrize(
    ("raised", "becomes"),
    [
        (errors.ForeignKeyViolation, NotFound),
        (errors.UniqueViolation, Conflict),
        (errors.RaiseException, Conflict),
        (errors.CheckViolation, InvalidInput),
        (errors.NotNullViolation, InvalidInput),
    ],
)
def test_database_refusals_become_the_programs_errors_without_their_details(
    raised: type[Exception], becomes: type[Exception]
) -> None:
    with pytest.raises(becomes) as caught, refusals("the thing"):
        raise raised("Key (payment_ref)=(pi_FAKE_secret) already exists")
    assert str(caught.value) == "the database refused the thing"
    assert isinstance(caught.value.__cause__, raised)


def test_other_database_errors_pass_through() -> None:
    with pytest.raises(errors.InsufficientPrivilege), refusals("the thing"):
        raise errors.InsufficientPrivilege("row-level security")
