# SPDX-License-Identifier: AGPL-3.0-or-later
"""A broken guarantee stops the work instead of guessing."""

from __future__ import annotations

import pytest

from giving.core.errors import InvalidInput
from giving.scheduler.charging import present


def test_present_passes_a_value_through_and_refuses_none() -> None:
    assert present(0) == 0
    assert present("") == ""
    with pytest.raises(InvalidInput):
        present(None)
