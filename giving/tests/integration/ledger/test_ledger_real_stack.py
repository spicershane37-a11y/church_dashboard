# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ledger with its real neighbour (DECISIONS-AFTER-REVIEW R6): P02's ``seal`` and
``open_sealed`` under the real ``LocalKeyVault``, in a church made by the real packages
(``tests/fixtures/real_stack``)."""

from __future__ import annotations

import pytest

from giving.contracts.ledger import AuthorizationKind
from giving.contracts.vault import Sealed, SealPurpose, place
from giving.db import tenant_tx
from giving.vault import open_sealed
from giving.vault.crypto import SealedValueDoesNotOpen
from tests.fixtures.factories import insert_giver
from tests.fixtures.real_stack import RealStack, ready_church

WORDING = "DRAFT. I agree to give this one-time bank gift to the test church. é"


def test_the_wording_is_sealed_and_opened_by_the_real_vault(real_stack: object) -> None:
    stack = real_stack
    assert isinstance(stack, RealStack)
    church = ready_church(stack)
    other = ready_church(stack)
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        giver = insert_giver(conn, church.tenant_id, stack.clock)
        made = stack.ledger.record_authorization(
            conn,
            giver,
            kind=AuthorizationKind.ONE_TIME_BANK,
            wording_version="draft-1",
            text=WORDING,
            schedule_id=None,
            payment_method_id=None,
            accepted_at=stack.clock.now(),
            vault=stack.vault,
        )
        stored = conn.execute(
            "select text_sealed, text_key_version from authorizations where id = %s", (made,)
        ).fetchone()
    assert stored is not None
    assert WORDING.encode() not in bytes(stored[0])
    assert stored[1] >= 1
    with tenant_tx(stack.pool, church.tenant_id) as conn:
        assert stack.ledger.authorization_text(conn, made, vault=stack.vault) == WORDING
    # Sealed for this church: the bytes do not open as another church's.
    with tenant_tx(stack.pool, other.tenant_id) as conn, pytest.raises(SealedValueDoesNotOpen):
        open_sealed(
            Sealed.decode(bytes(stored[0])),
            tenant_id=other.tenant_id,
            purpose=SealPurpose.AUTHORIZATION_TEXT,
            vault=stack.vault,
            conn=conn,
            bind=place(SealPurpose.AUTHORIZATION_TEXT, made),
        )
