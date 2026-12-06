# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 mutation review, vault (docs/build-notes/hardening/R1-mutation.md).

The "random bytes, not a pattern" rule for a master key was tried only with 4 distinct byte
values, so moving its threshold (``< 8`` to ``<= 8`` or ``< 9``) went unnoticed."""

from __future__ import annotations

import pytest

from giving.core.errors import ConfigError
from giving.vault.local import _check_master_key


def test_a_master_key_of_exactly_eight_distinct_bytes_is_accepted() -> None:
    # mutants vault/local.py:72 "len(set(key)) < 8" -> "<= 8", and 8 -> 9
    _check_master_key(1, bytes(range(8)) * 4)
    with pytest.raises(ConfigError, match="pattern"):
        _check_master_key(1, bytes(range(7)) * 4 + bytes(4))
