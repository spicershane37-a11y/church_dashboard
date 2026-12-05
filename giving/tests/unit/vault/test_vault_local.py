# SPDX-License-Identifier: AGPL-3.0-or-later
"""``LocalKeyVault``: data keys wrapped for one church open only for that church, under a
master key the vault holds, and the master key never leaves it."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import pickle
import secrets
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.vault import WrappedKey
from giving.core.errors import ConfigError, InvalidInput
from giving.core.ids import TenantId
from giving.vault.crypto import new_data_key
from giving.vault.local import LOCAL_KEK_ID, LocalKeyVault, WrappedKeyDoesNotOpen


def _tenant() -> TenantId:
    return TenantId(uuid.uuid4())


def _master() -> bytes:
    return secrets.token_bytes(32)


VAULT = LocalKeyVault({1: _master()})


def test_a_wrapped_key_opens_for_its_own_church() -> None:
    tenant, key = _tenant(), new_data_key()
    wrapped = VAULT.wrap(key, tenant)
    assert VAULT.unwrap(wrapped, tenant) == key
    assert wrapped.kek_id == LOCAL_KEK_ID
    assert wrapped.kek_version == 1
    assert key not in wrapped.blob


def test_a_wrapped_key_will_not_open_for_another_church() -> None:
    wrapped = VAULT.wrap(new_data_key(), _tenant())
    with pytest.raises(WrappedKeyDoesNotOpen):
        VAULT.unwrap(wrapped, _tenant())


def test_a_wrapped_key_will_not_open_in_another_vault() -> None:
    tenant = _tenant()
    wrapped = VAULT.wrap(new_data_key(), tenant)
    with pytest.raises(WrappedKeyDoesNotOpen):
        LocalKeyVault({1: _master()}).unwrap(wrapped, tenant)


@given(st.data())
def test_any_change_to_a_wrapped_key_is_noticed(data: st.DataObject) -> None:
    tenant = _tenant()
    wrapped = VAULT.wrap(new_data_key(), tenant)
    blob = bytearray(wrapped.blob)
    blob[data.draw(st.integers(0, len(blob) - 1))] ^= data.draw(st.integers(1, 255))
    with pytest.raises(WrappedKeyDoesNotOpen):
        VAULT.unwrap(WrappedKey(wrapped.kek_id, wrapped.kek_version, bytes(blob)), tenant)


@pytest.mark.parametrize(
    "change",
    [
        lambda w: WrappedKey("cloud", w.kek_version, w.blob),
        lambda w: WrappedKey(w.kek_id, 2, w.blob),
        lambda w: WrappedKey(w.kek_id, w.kek_version, w.blob[:-1]),
        lambda w: WrappedKey(w.kek_id, w.kek_version, w.blob + b"\x00"),
    ],
    ids=["other-kek-id", "unknown-version", "short", "long"],
)
def test_a_wrapped_key_with_the_wrong_label_or_size_does_not_open(change: object) -> None:
    tenant = _tenant()
    wrapped = VAULT.wrap(new_data_key(), tenant)
    with pytest.raises(WrappedKeyDoesNotOpen):
        VAULT.unwrap(change(wrapped), tenant)  # type: ignore[operator]


def test_the_wrapped_master_version_is_bound_in() -> None:
    """A blob wrapped under version 1 relabelled as version 2 does not open, even though
    the vault holds a version 2."""
    m1, m2 = _master(), _master()
    tenant = _tenant()
    wrapped = LocalKeyVault({1: m1}).wrap(new_data_key(), tenant)
    both = LocalKeyVault({1: m1, 2: m1})  # same bytes, different label
    with pytest.raises(WrappedKeyDoesNotOpen):
        both.unwrap(WrappedKey(wrapped.kek_id, 2, wrapped.blob), tenant)
    assert LocalKeyVault({1: m1, 2: m2}).current_version == 2


@pytest.mark.parametrize("length", [0, 16, 31, 33])
def test_only_32_byte_data_keys_are_wrapped(length: int) -> None:
    with pytest.raises(InvalidInput):
        VAULT.wrap(secrets.token_bytes(length), _tenant())


def test_master_key_rotation_keeps_old_data_keys_opening() -> None:
    m1, m2 = _master(), _master()
    tenant, key = _tenant(), new_data_key()
    old = LocalKeyVault({1: m1}).wrap(key, tenant)
    rotated = LocalKeyVault({1: m1, 2: m2})
    assert rotated.unwrap(old, tenant) == key
    new = rotated.wrap(key, tenant)
    assert new.kek_version == 2
    assert LocalKeyVault({2: m2}).unwrap(new, tenant) == key
    with pytest.raises(WrappedKeyDoesNotOpen):
        LocalKeyVault({2: m2}).unwrap(old, tenant)


def test_the_service_mac_is_keyed_stable_and_not_the_master_key() -> None:
    master = _master()
    vault = LocalKeyVault({1: master})
    mac = vault.service_mac(b"203.0.113.7")
    assert len(mac) == 32
    assert mac == LocalKeyVault({1: master}).service_mac(b"203.0.113.7")
    assert mac != vault.service_mac(b"203.0.113.8")
    assert mac != LocalKeyVault({1: _master()}).service_mac(b"203.0.113.7")
    assert mac != hmac.new(master, b"203.0.113.7", hashlib.sha256).digest()


# --- Configuration ------------------------------------------------------------------------


def test_the_master_key_setting_is_read() -> None:
    m1, m2 = _master(), _master()
    spec = f"1:{base64.b64encode(m1).decode()}, 2:{base64.urlsafe_b64encode(m2).decode()}"
    vault = LocalKeyVault.from_spec(spec)
    tenant, key = _tenant(), new_data_key()
    assert vault.current_version == 2
    assert LocalKeyVault({2: m2}).unwrap(vault.wrap(key, tenant), tenant) == key
    assert vault.unwrap(LocalKeyVault({1: m1}).wrap(key, tenant), tenant) == key


def test_a_generated_setting_makes_a_working_vault() -> None:
    spec = LocalKeyVault.generate_spec(3)
    vault = LocalKeyVault.from_spec(spec)
    assert vault.current_version == 3
    assert spec != LocalKeyVault.generate_spec(3)


SECRET_TEXT = base64.b64encode(b"\x01" * 16).decode()


@pytest.mark.parametrize(
    "spec",
    [
        "",
        "1",
        f"0:{base64.b64encode(_master()).decode()}",
        f"x:{base64.b64encode(_master()).decode()}",
        f"1:{SECRET_TEXT}",  # 16 bytes
        f"1:{base64.b64encode(bytes(32)).decode()}",  # all zero
        f"1:{base64.b64encode(bytes(range(4)) * 8).decode()}",  # a short pattern
        "1:not*base64",
        "1:YWJj=YWJj",  # padding in the middle
        f"1:{base64.b64encode(_master()).decode()},1:{base64.b64encode(_master()).decode()}",
        f"1:{base64.b64encode(_master()).decode()};2:{base64.b64encode(_master()).decode()}",
    ],
)
def test_a_bad_master_key_setting_is_refused_without_repeating_it(spec: str) -> None:
    with pytest.raises(ConfigError) as info:
        LocalKeyVault.from_spec(spec)
    for part in spec.replace(",", ":").split(":"):
        if len(part) > 4:
            assert part.strip() not in str(info.value)


def test_an_empty_vault_and_out_of_range_versions_are_refused() -> None:
    with pytest.raises(ConfigError):
        LocalKeyVault({})
    for version in (0, -1, 2**31):
        with pytest.raises(ConfigError):
            LocalKeyVault({version: _master()})


def test_the_vault_never_shows_or_gives_up_its_master_key() -> None:
    master = _master()
    vault = LocalKeyVault({1: master})
    for text in (repr(vault), str(vault)):
        assert master.hex() not in text
        assert base64.b64encode(master).decode() not in text
        assert "hidden" in text
    for attempt in (
        lambda: pickle.dumps(vault),
        lambda: copy.copy(vault),
        lambda: copy.deepcopy(vault),
    ):
        with pytest.raises(TypeError):
            attempt()
    assert not hasattr(vault, "__dict__")
    wrapped = vault.wrap(new_data_key(), _tenant())
    assert wrapped.blob.hex() not in repr(wrapped)
