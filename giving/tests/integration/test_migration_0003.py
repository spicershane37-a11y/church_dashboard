# SPDX-License-Identifier: AGPL-3.0-or-later
"""Migration 0003 (integration-seams.md): the outbox's guard and ``sealed_value_upgrade``, each
refused the wrong way and allowed the right way, on the real stack (real keys and sealing).
The disabled-user rule is proved in ``tests/auth/test_auth_sessions.py``, the acknowledgement
notes in ``tests/integration/reconcile/test_reconcile_real_stack.py`` and the payout pulls in
``tests/integration/reconcile/test_reconcile_signoff.py``."""

from __future__ import annotations

import pytest
from psycopg import errors

from giving.contracts.email import Recipient, RecipientKind, TemplateKind
from giving.contracts.vault import SealPurpose, place
from giving.core.ids import TenantId
from giving.db import tenant_tx
from giving.db.pool import Conn
from giving.vault import seal
from giving.vault.rotation import rotate_seal_key
from tests.fixtures.real_stack import RealStack, ready_church

pytestmark = pytest.mark.db


def _queue(stack: RealStack, tenant_id: TenantId) -> object:
    with tenant_tx(stack.pool, tenant_id) as conn:
        made = stack.outbox(
            conn, kind=TemplateKind.OFFICER_ALERT, recipient=Recipient(RecipientKind.OFFICERS),
            params={"alert": "deposit_mismatch", "subject_id": "po_FAKE1", "day": "2026-12-01"},
            vault=stack.vault, at=stack.clock.now(),
        )  # fmt: skip
    assert made is not None
    return made


def _address(stack: RealStack, conn: Conn, tenant_id: TenantId, text: bytes, row: object) -> bytes:
    return seal(
        text, tenant_id=tenant_id, purpose=SealPurpose.OUTBOX_RECIPIENT, vault=stack.vault,
        conn=conn, bind=place(SealPurpose.OUTBOX_RECIPIENT, row),
    ).encode()  # fmt: skip


def test_an_email_that_was_sent_given_up_or_cancelled_stays_so(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    row = _queue(real_stack, church.tenant_id)
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        conn.execute("update outbox_emails set status = 'cancelled' where id = %s", (row,))
    with (
        pytest.raises(errors.RaiseException, match="stays so"),
        tenant_tx(real_stack.pool, church.tenant_id) as conn,
    ):
        conn.execute("update outbox_emails set status = 'queued' where id = %s", (row,))


def test_an_address_is_wiped_only_on_a_cancelled_email(real_stack: RealStack) -> None:
    church = ready_church(real_stack)
    row = _queue(real_stack, church.tenant_id)
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        other = _address(real_stack, conn, church.tenant_id, b"someone@example.test", row)
    with (
        pytest.raises(errors.RaiseException, match="recipient changes only"),
        tenant_tx(real_stack.pool, church.tenant_id) as conn,
    ):
        conn.execute("update outbox_emails set recipient_sealed = %s where id = %s", (other, row))
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        wiped = _address(real_stack, conn, church.tenant_id, b"", row)
        conn.execute(
            "update outbox_emails set status = 'cancelled', recipient_sealed = %s where id = %s",
            (wiped, row),
        )


def test_an_address_is_resealed_only_under_the_churchs_current_newer_key(
    real_stack: RealStack,
) -> None:
    """``sealed_value_upgrade``: newer than the stored value's key and the church's current
    seal key; nothing older, nothing in between."""
    stack = real_stack
    church = ready_church(stack)
    tid = church.tenant_id
    row = _queue(stack, tid)
    with tenant_tx(stack.pool, tid) as conn:
        (first,) = conn.execute(
            "select recipient_sealed from outbox_emails where id = %s", (row,)
        ).fetchone()  # type: ignore[misc]
        same_key = _address(stack, conn, tid, b"other@example.test", row)
        rotate_seal_key(conn, tid, vault=stack.vault, at=stack.clock.now())
    with tenant_tx(stack.pool, tid) as conn:
        between = _address(stack, conn, tid, b"officer@example.test", row)
        rotate_seal_key(conn, tid, vault=stack.vault, at=stack.clock.now())
    for stale in (same_key, between):  # the same key, then a newer one but not current
        with (
            pytest.raises(errors.RaiseException, match="recipient changes only"),
            tenant_tx(stack.pool, tid) as conn,
        ):
            conn.execute(
                "update outbox_emails set recipient_sealed = %s where id = %s", (stale, row)
            )
    with tenant_tx(stack.pool, tid) as conn:
        current = _address(stack, conn, tid, b"officer@example.test", row)
        conn.execute("update outbox_emails set recipient_sealed = %s where id = %s", (current, row))
        older = conn.execute(
            "select sealed_value_upgrade(tenant_id, %s, %s) from outbox_emails where id = %s",
            (current, bytes(first), row),
        ).fetchone()
    assert older == (False,)  # never back to an older key
