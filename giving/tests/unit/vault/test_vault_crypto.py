# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sealing and blind indexes, with no database: a value opens only for its own church,
purpose, key and version, and any change to it is noticed (BUILD.md P02)."""

from __future__ import annotations

import secrets
import uuid

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from hypothesis import given
from hypothesis import strategies as st

from giving.contracts.vault import IndexPurpose, RowBinding, Sealed, SealPurpose, aad_for
from giving.core.errors import InvalidInput
from giving.core.ids import TenantId
from giving.vault.crypto import (
    SealedValueDoesNotOpen,
    index_with_key,
    new_data_key,
    open_with_key,
    seal_with_key,
)

ROW = RowBinding("payment_methods", "bank_name_sealed", "11111111-1111-4111-8111-111111111111")
keys = st.binary(min_size=32, max_size=32)
places = st.builds(
    RowBinding,
    st.sampled_from(["givers", "users", "outbox_emails", "provider_accounts"]),
    st.sampled_from(["identity_sealed", "recipient_sealed", "key_sealed"]),
    st.uuids().map(str),
)
tenants = st.uuids(version=4).map(TenantId)
purposes = st.sampled_from(list(SealPurpose))
versions = st.integers(min_value=1, max_value=2**31 - 1)
plaintexts = st.binary(max_size=2048)


@given(keys, versions, plaintexts, tenants, purposes)
def test_a_sealed_value_opens_to_what_was_sealed(
    key: bytes, version: int, plaintext: bytes, tenant: TenantId, purpose: SealPurpose
) -> None:
    sealed = seal_with_key(key, version, plaintext, tenant_id=tenant, purpose=purpose, bind=ROW)
    again = Sealed.decode(sealed.encode())
    assert open_with_key(key, again, tenant_id=tenant, purpose=purpose, bind=ROW) == plaintext
    assert again.key_version == version


@given(keys, plaintexts, tenants, tenants, purposes)
def test_a_sealed_value_will_not_open_as_another_church(
    key: bytes, plaintext: bytes, a: TenantId, b: TenantId, purpose: SealPurpose
) -> None:
    sealed = seal_with_key(key, 1, plaintext, tenant_id=a, purpose=purpose, bind=ROW)
    if a != b:
        with pytest.raises(SealedValueDoesNotOpen):
            open_with_key(key, sealed, tenant_id=b, purpose=purpose, bind=ROW)


@given(keys, plaintexts, tenants, purposes, purposes)
def test_a_sealed_value_will_not_open_under_another_purpose(
    key: bytes, plaintext: bytes, tenant: TenantId, p1: SealPurpose, p2: SealPurpose
) -> None:
    sealed = seal_with_key(key, 1, plaintext, tenant_id=tenant, purpose=p1, bind=ROW)
    if p1 != p2:
        with pytest.raises(SealedValueDoesNotOpen):
            open_with_key(key, sealed, tenant_id=tenant, purpose=p2, bind=ROW)


@given(keys, keys, plaintexts, tenants)
def test_a_sealed_value_will_not_open_under_another_key(
    k1: bytes, k2: bytes, plaintext: bytes, tenant: TenantId
) -> None:
    sealed = seal_with_key(
        k1, 1, plaintext, tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW
    )
    if k1 != k2:
        with pytest.raises(SealedValueDoesNotOpen):
            open_with_key(k2, sealed, tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW)


@given(keys, plaintexts, tenants, purposes, st.data())
def test_any_change_to_a_stored_sealed_value_is_noticed(
    key: bytes, plaintext: bytes, tenant: TenantId, purpose: SealPurpose, data: st.DataObject
) -> None:
    encoded = bytearray(
        seal_with_key(key, 7, plaintext, tenant_id=tenant, purpose=purpose, bind=ROW).encode()
    )
    position = data.draw(st.integers(min_value=0, max_value=len(encoded) - 1))
    encoded[position] ^= data.draw(st.integers(min_value=1, max_value=255))
    # A changed format byte is not a sealed value; a changed version, nonce, ciphertext or
    # tag does not open (a version changed to 0 is refused when decoded).
    with pytest.raises(InvalidInput):
        open_with_key(
            key, Sealed.decode(bytes(encoded)), tenant_id=tenant, purpose=purpose, bind=ROW
        )


@given(keys, plaintexts, tenants, st.integers(min_value=1, max_value=200))
def test_a_truncated_or_lengthened_value_does_not_open(
    key: bytes, plaintext: bytes, tenant: TenantId, cut: int
) -> None:
    encoded = seal_with_key(
        key, 1, plaintext, tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW
    ).encode()
    for changed in (encoded[:-cut], encoded + bytes(cut)):
        with pytest.raises(InvalidInput):
            open_with_key(
                key,
                Sealed.decode(changed),
                tenant_id=tenant,
                purpose=SealPurpose.BANK_NAME,
                bind=ROW,
            )


def test_sealing_the_same_value_twice_gives_different_bytes() -> None:
    key, tenant = new_data_key(), TenantId(uuid.uuid4())
    a = seal_with_key(
        key, 1, b"same", tenant_id=tenant, purpose=SealPurpose.GIVER_IDENTITY, bind=ROW
    )
    b = seal_with_key(
        key, 1, b"same", tenant_id=tenant, purpose=SealPurpose.GIVER_IDENTITY, bind=ROW
    )
    assert a.nonce != b.nonce
    assert a.ciphertext != b.ciphertext


def test_the_ciphertext_does_not_contain_the_plaintext() -> None:
    key, tenant = new_data_key(), TenantId(uuid.uuid4())
    plaintext = b"Test Giver 001 giver001@example.test"
    sealed = seal_with_key(
        key, 1, plaintext, tenant_id=tenant, purpose=SealPurpose.GIVER_IDENTITY, bind=ROW
    )
    assert plaintext not in sealed.encode()
    assert b"giver001" not in sealed.encode()
    assert "giver001" not in repr(sealed)


@pytest.mark.parametrize("length", [0, 16, 31, 33, 64])
def test_a_key_of_the_wrong_size_is_refused(length: int) -> None:
    tenant = TenantId(uuid.uuid4())
    key = secrets.token_bytes(length)
    with pytest.raises(InvalidInput):
        seal_with_key(key, 1, b"x", tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW)
    sealed = seal_with_key(
        new_data_key(), 1, b"x", tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW
    )
    with pytest.raises(InvalidInput):
        open_with_key(key, sealed, tenant_id=tenant, purpose=SealPurpose.BANK_NAME, bind=ROW)
    with pytest.raises(InvalidInput):
        index_with_key(key, "giver001@example.test", purpose=IndexPurpose.GIVER_EMAIL)


def test_data_keys_are_random_and_32_bytes() -> None:
    made = {new_data_key() for _ in range(50)}
    assert len(made) == 50
    assert all(len(k) == 32 for k in made)


# --- Blind indexes ------------------------------------------------------------------------


@given(keys, st.text(max_size=100))
def test_an_index_is_32_bytes_and_the_same_every_time(key: bytes, value: str) -> None:
    a = index_with_key(key, value, purpose=IndexPurpose.GIVER_EMAIL)
    assert len(a) == 32
    assert a == index_with_key(key, value, purpose=IndexPurpose.GIVER_EMAIL)


@given(keys, st.from_regex(r"[a-z0-9]{1,10}@[a-z]{1,10}\.test", fullmatch=True))
def test_an_index_ignores_case_and_surrounding_space(key: bytes, email: str) -> None:
    assert index_with_key(key, email, purpose=IndexPurpose.GIVER_EMAIL) == index_with_key(
        key, f"  {email.upper()}\t", purpose=IndexPurpose.GIVER_EMAIL
    )


@given(keys, keys, st.text(min_size=1, max_size=50))
def test_an_index_depends_on_the_key_and_the_purpose(k1: bytes, k2: bytes, value: str) -> None:
    by_purpose = {index_with_key(k1, value, purpose=p) for p in IndexPurpose}
    assert len(by_purpose) == len(IndexPurpose)
    if k1 != k2:
        assert index_with_key(k1, value, purpose=IndexPurpose.GIVER_EMAIL) != index_with_key(
            k2, value, purpose=IndexPurpose.GIVER_EMAIL
        )


# --- Bound to the row (fix-integrity item 1) -------------------------------------------------


@given(keys, plaintexts, tenants, purposes, places, places)
def test_a_sealed_value_will_not_open_in_another_table_column_or_row(
    key: bytes, plaintext: bytes, tenant: TenantId, purpose: SealPurpose, a: RowBinding,
    b: RowBinding,
) -> None:  # fmt: skip
    sealed = seal_with_key(key, 1, plaintext, tenant_id=tenant, purpose=purpose, bind=a)
    assert sealed.bound
    assert open_with_key(key, sealed, tenant_id=tenant, purpose=purpose, bind=a) == plaintext
    if a != b:
        with pytest.raises(SealedValueDoesNotOpen):
            open_with_key(key, sealed, tenant_id=tenant, purpose=purpose, bind=b)


def test_a_value_sealed_before_the_row_binding_opens_with_what_it_was_made_with() -> None:
    """Format 1 (before migration 0013): church, purpose and key version only. Whether such
    a value may open at all is ``vault.sealing``'s question (``sealed_before_0013``)."""
    key, tenant = new_data_key(), TenantId(uuid.uuid4())
    nonce = secrets.token_bytes(12)
    aad = aad_for(tenant, SealPurpose.BANK_NAME, 1)
    old = Sealed(1, nonce, AESGCM(key).encrypt(nonce, b"FAKE Bank", aad))
    assert old.encode()[0] == 1
    assert Sealed.decode(old.encode()) == old
    assert open_with_key(key, old, tenant_id=tenant, purpose=SealPurpose.BANK_NAME,
                         bind=ROW) == b"FAKE Bank"  # fmt: skip


@pytest.mark.parametrize(
    ("table", "column", "row"),
    [("Givers", "identity_sealed", "x"), ("givers", "identity sealed", "x"),
     ("givers", "identity_sealed", ""), ("givers", "identity_sealed", "x" * 201)],
)  # fmt: skip
def test_a_place_is_named_plainly(table: str, column: str, row: str) -> None:
    """A sealed value's place: lower-case table and column names, a row key of 1 to 200
    characters (fix-integrity item 1)."""
    with pytest.raises(InvalidInput):
        RowBinding(table, column, row)
