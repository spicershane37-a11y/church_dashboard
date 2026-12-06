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
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.tenancy import FirstChurchKeys
from giving.contracts.vault import WrappedKey
from giving.core.errors import ConfigError, InvalidInput
from giving.core.ids import TenantId
from giving.vault.crypto import new_data_key
from giving.vault.keys import first_church_keys
from giving.vault.local import LEGACY_KEK_ID, LOCAL_KEK_ID, LocalKeyVault, WrappedKeyDoesNotOpen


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


# --- After the Phase 1 review (reviews/vault-givers.md) ------------------------------------


def test_every_wrap_has_a_fresh_nonce() -> None:
    """Review F6 (removal M2): two wraps of one key for one church differ in nonce and
    blob; a repeated nonce under one master key would give away the GCM key stream."""
    tenant, key = _tenant(), new_data_key()
    first, second = VAULT.wrap(key, tenant), VAULT.wrap(key, tenant)
    assert first.blob[:12] != second.blob[:12]
    assert first.blob != second.blob
    assert VAULT.unwrap(first, tenant) == VAULT.unwrap(second, tenant) == key


@given(st.integers(min_value=2, max_value=60))
def test_wrap_nonces_never_repeat(count: int) -> None:
    tenant, key = _tenant(), new_data_key()
    nonces = {VAULT.wrap(key, tenant).blob[:12] for _ in range(count)}
    assert len(nonces) == count


def _hkdf(master: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)


def test_the_wrap_format_is_fixed() -> None:
    """The stored format (``vault.local`` docstring): nonce, then AES-256-GCM under the
    wrapping key derived from the master key (``giving-wrap-v2``; fix B item 4), with
    associated data naming the key service, the master version and the church (review F9,
    removal M17: dropping the key service from it is noticed). The master key itself does
    not open it (removal: wrapping under the master key again fails here)."""
    master, tenant, key = _master(), _tenant(), new_data_key()
    wrapped = LocalKeyVault({7: master}).wrap(key, tenant)
    assert wrapped.kek_id == LOCAL_KEK_ID == "local-v2"
    nonce, sealed = wrapped.blob[:12], wrapped.blob[12:]
    aad = f"giving-wrap-v1|{LOCAL_KEK_ID}|7|{tenant}".encode()
    wrap_key = _hkdf(master, b"giving-wrap-v2")
    assert AESGCM(wrap_key).decrypt(nonce, sealed, aad) == key
    with pytest.raises(InvalidTag):
        AESGCM(master).decrypt(nonce, sealed, aad)
    for other in (f"giving-wrap-v1|7|{tenant}", f"giving-wrap-v1|other|7|{tenant}"):
        with pytest.raises(InvalidTag):
            AESGCM(wrap_key).decrypt(nonce, sealed, other.encode())


def test_every_derived_key_differs_from_the_master_key_and_from_each_other() -> None:
    """R2 F11: one key, one purpose. Wrapping, the service MAC and the key check each use
    their own HKDF label; none is the master key."""
    master = _master()
    vault = LocalKeyVault({1: master})
    wrap_key = _hkdf(master, b"giving-wrap-v2")
    mac_key = _hkdf(master, b"giving-service-mac-v1")
    check = vault.key_check(1)
    assert check == _hkdf(master, b"giving-key-check-v1")
    assert len({master, wrap_key, mac_key, check}) == 4
    assert vault.service_mac(b"m") == hmac.new(mac_key, b"m", hashlib.sha256).digest()
    assert vault.versions == (1,)
    with pytest.raises(InvalidInput):
        vault.key_check(2)


def test_a_key_wrapped_before_fix_b_still_opens_and_is_rewrapped_in_the_new_format() -> None:
    """The migration path for keys wrapped under the master key itself (``kek_id``
    ``local``): they still open with the same master key, and the vault would now wrap the
    same data key as ``local-v2`` (so ``rewrap_church_keys`` moves it)."""
    master, tenant, key = _master(), _tenant(), new_data_key()
    nonce = b"\x01" * 12
    aad = f"giving-wrap-v1|{LEGACY_KEK_ID}|3|{tenant}".encode()
    legacy = WrappedKey(LEGACY_KEK_ID, 3, nonce + AESGCM(master).encrypt(nonce, key, aad))
    vault = LocalKeyVault({3: master})
    assert vault.unwrap(legacy, tenant) == key
    fresh = vault.wrap(vault.unwrap(legacy, tenant), tenant)
    assert (fresh.kek_id, fresh.kek_version) == (LOCAL_KEK_ID, 3)
    assert vault.unwrap(fresh, tenant) == key
    with pytest.raises(WrappedKeyDoesNotOpen):  # another master key does not open it
        LocalKeyVault({3: _master()}).unwrap(legacy, tenant)
    with pytest.raises(WrappedKeyDoesNotOpen):  # nor is it taken for the new format
        vault.unwrap(WrappedKey(LOCAL_KEK_ID, 3, legacy.blob), tenant)


def test_the_service_mac_survives_adding_a_master_key() -> None:
    """Review F12: the service MAC comes from the lowest master version, so adding a new
    version (or a process that has it and one that does not yet) keeps every global
    rate-limit key the same."""
    m1, m2 = _master(), _master()
    message = b"203.0.113.7"
    mac = LocalKeyVault({1: m1}).service_mac(message)
    assert LocalKeyVault({1: m1, 2: m2}).service_mac(message) == mac
    assert LocalKeyVault({2: m2}).service_mac(message) != mac


def test_first_church_keys_are_two_fresh_keys_wrapped_for_the_church() -> None:
    """Decision 26, contract-gaps 3: ``vault.first_church_keys`` is the ``FirstChurchKeys``
    ``Tenancy`` is built with; pure."""
    tenant = _tenant()
    make: FirstChurchKeys = first_church_keys(VAULT)
    kek_id, kek_version, seal_blob, index_blob = make(tenant)
    seal_key = VAULT.unwrap(WrappedKey(kek_id, kek_version, seal_blob), tenant)
    index_key = VAULT.unwrap(WrappedKey(kek_id, kek_version, index_blob), tenant)
    assert (kek_id, kek_version) == (LOCAL_KEK_ID, 1)
    assert len(seal_key) == len(index_key) == 32
    assert seal_key != index_key
    assert make(tenant)[2] != seal_blob
    with pytest.raises(WrappedKeyDoesNotOpen):
        VAULT.unwrap(WrappedKey(kek_id, kek_version, seal_blob), _tenant())


class _VaultThatRotatesMidway:
    """A vault whose master version changes between two wraps."""

    def __init__(self) -> None:
        self.versions = iter([1, 2])

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        version = next(self.versions)
        return LocalKeyVault({version: _master()}).wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        raise AssertionError("not used")

    def service_mac(self, message: bytes) -> bytes:
        raise AssertionError("not used")


def test_first_church_keys_refuse_two_keys_under_different_master_keys() -> None:
    """The database stores one master version for both first keys: a vault that changed
    its master key between the two wraps would leave the index key unopenable."""
    with pytest.raises(InvalidInput):
        first_church_keys(_VaultThatRotatesMidway())(_tenant())
