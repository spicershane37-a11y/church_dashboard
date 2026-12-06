# SPDX-License-Identifier: AGPL-3.0-or-later
"""A few of the R1 mutation review's LOW boundary gaps, closed at the join of fixes A and B
(``R1-mutation.md``, ``join-A-B.md``): each test passes on the real code and failed on its
mutant in a scratch copy (R1's ids)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from giving.audit.log import read_rows
from giving.contracts.authz import Role
from giving.contracts.provider import ProviderEvent, ProviderObjectKind
from giving.db import tenant_tx
from giving.webhooks.repository import MAX_REF_LENGTH, storable
from tests.fixtures.factories import user_email, user_name
from tests.fixtures.real_stack import RealStack, ready_church

AT = datetime(2026, 12, 1, 15, tzinfo=UTC)


def _event(object_ref: str) -> ProviderEvent:
    return ProviderEvent(
        event_id="evt_FAKE1", type="payment_intent.succeeded",
        object_kind=ProviderObjectKind.PAYMENT, object_ref=object_ref, livemode=False,
        created_at=AT,
    )  # fmt: skip


def test_an_id_of_exactly_the_longest_length_is_stored() -> None:
    # mutant webhooks/repository.py:53 "<= MAX_REF_LENGTH" -> "<" (2791)
    assert storable(_event("p" * MAX_REF_LENGTH))
    assert not storable(_event("p" * (MAX_REF_LENGTH + 1)))


@pytest.mark.db
def test_the_record_reads_one_entry_at_a_time_when_asked(real_stack: RealStack) -> None:
    # mutant audit/log.py:119 "1 <= limit" -> "1 < limit" (4404)
    church = ready_church(real_stack)
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        assert len(read_rows(conn, limit=1)) == 1
        assert len(read_rows(conn)) > 1


@pytest.mark.db
def test_a_role_is_held_from_the_very_moment_it_takes_effect(real_stack: RealStack) -> None:
    # mutant authz/roles.py:165 "when > at" -> ">=" (4144): at its effective moment a role
    # is held, not still to come
    church = ready_church(real_stack)
    now = real_stack.clock.now()
    with tenant_tx(real_stack.pool, church.tenant_id) as conn:
        person = real_stack.auth.invite_user(conn, name=user_name(9701),
                                             email=user_email(9701), vault=real_stack.vault,
                                             at=now)  # fmt: skip
        real_stack.roles.grant_role(conn, person, Role.LEADER, by=church.officer_principal(),
                                    at=now)  # fmt: skip
        ((effective,),) = conn.execute(
            "select effective_at from user_roles where user_id = %s", (person,)
        ).fetchall()
        mine = [u for u in real_stack.roles.church_users(conn, at=effective)
                if u.user_id == person]  # fmt: skip
        before = [u for u in real_stack.roles.church_users(conn, at=effective
                                                           - timedelta(microseconds=1))
                  if u.user_id == person]  # fmt: skip
    assert mine[0].roles == (Role.LEADER,)
    assert mine[0].pending == ()
    if effective > now:  # a role that waits is still to come a moment before
        assert before[0].roles == ()
