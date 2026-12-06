# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings (``ops.settings``) are checked at start and never show a secret; the program's
one wiring (``ops.compose``) is the wiring map, the same graph as the tests' real stack."""

from __future__ import annotations

import io
import logging

import pytest

from giving.core.clock import FakeClock
from giving.core.errors import ConfigError, NotFound
from giving.core.ids import TenantId, new_uuid
from giving.givers import GIVER_REINDEXERS, GIVER_RESEALERS
from giving.notify.rotation import outbox_resealers
from giving.ops.compose import TenancySlugs, build_services, open_services
from giving.ops.settings import Settings, load_settings
from giving.providers.rotation import provider_resealers
from giving.reconcile.resealer import AckNoteResealer
from giving.vault import LocalKeyVault, open_sealed, seal
from tests.conftest import EPOCH, TestDatabase
from tests.fixtures.real_stack import BASE_URL, RealStack, build_real_stack, ready_church
from tests.ops.conftest import Ops, as_url

SPEC = LocalKeyVault.generate_spec()
SECRET = "s3cret-FAKE-password"


def _env(**more: str) -> dict[str, str]:
    env = {
        "GIVING_ENVIRONMENT": "test",
        "GIVING_DATABASE_URL": f"postgresql://giving_app:{SECRET}@127.0.0.1/giving",
        "GIVING_MASTER_KEYS": SPEC,
        "GIVING_PUBLIC_BASE_URL": BASE_URL,
    }
    env.update(more)
    return {k: v for k, v in env.items() if v != "<unset>"}


def test_good_settings_load_and_show_no_secret() -> None:
    settings = load_settings(_env(GIVING_MAIL_FILE="/var/lib/giving/mail.txt"))
    assert settings.public_base_url == BASE_URL
    assert settings.mail_file == "/var/lib/giving/mail.txt"
    assert settings.vault().current_version == 1
    shown = repr(settings)
    assert SECRET not in shown
    assert SPEC.split(":", 1)[1] not in shown
    assert load_settings(_env()).mail_file is None


@pytest.mark.parametrize(
    ("change", "names"),
    [
        ({"GIVING_MASTER_KEYS": "<unset>"}, "GIVING_MASTER_KEYS is required"),
        ({"GIVING_MASTER_KEYS": "1:not-base64!"}, "GIVING_MASTER_KEYS is not a valid"),
        ({"GIVING_MASTER_KEYS": "1:" + "A" * 8}, "GIVING_MASTER_KEYS is not a valid"),
        ({"GIVING_PUBLIC_BASE_URL": "<unset>"}, "GIVING_PUBLIC_BASE_URL is required"),
        ({"GIVING_PUBLIC_BASE_URL": "http://giving.example.test"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://giving.example.test/"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://u:p@giving.example.test"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://giving.example.test?x=1"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://giving.example.test#x"}, "plain https"),
        ({"GIVING_PUBLIC_BASE_URL": "https://giving.example.test/a b"}, "plain https"),
        ({"GIVING_MAIL_FILE": "mail.txt"}, "absolute path"),
        ({"GIVING_MAIL_KEYS": "x"}, "unknown setting"),
    ],
)
def test_bad_settings_are_refused_by_name_never_by_value(
    change: dict[str, str], names: str
) -> None:
    with pytest.raises(ConfigError, match=names) as refused:
        load_settings(_env(**change))
    for value in change.values():
        if value not in {"<unset>", "https://"}:
            assert value not in str(refused.value)


def test_the_wiring_is_the_tests_real_stack(app_pool: object, clock: FakeClock) -> None:
    """Every package the program wires is built as ``real_stack`` builds it: the same
    classes, and each service handed the one shared neighbour (no package makes its own)."""
    stack: RealStack = build_real_stack(app_pool, clock)  # type: ignore[arg-type]
    services = build_services(
        pool=app_pool, clock=clock, vault=stack.vault, public_base_url=BASE_URL,  # type: ignore[arg-type]
        mail_stream=io.StringIO(), fakes=stack.fakes,
    )  # fmt: skip
    for name in vars(stack):
        if name in {"sent", "fakes"}:
            continue
        assert type(getattr(services, name)) is type(getattr(stack, name)), name
    s = services
    assert s.webhooks._applier._scheduler is s.scheduler
    assert s.auth._vault is s.vault
    assert s.auth._audit is s.audit
    assert s.roles._enqueue is s.outbox
    assert s.checkout._transactions.args == (s.pool,)  # type: ignore[union-attr]
    assert s.reconciler._audit is s.audit
    # Every package's resealer and reindexer (the wiring map's rotation lists).
    assert [type(r) for r in s.resealers] == [
        *(type(r) for r in GIVER_RESEALERS),
        *(type(r) for r in stack.auth.resealers()),
        *(type(r) for r in provider_resealers(seal=seal, open_sealed=open_sealed)),
        *(type(r) for r in outbox_resealers(seal=seal, open_sealed=open_sealed)),
        AckNoteResealer,
    ]
    assert [type(r) for r in s.reindexers] == [
        *(type(r) for r in GIVER_REINDEXERS),
        *(type(r) for r in stack.auth.reindexers()),
    ]
    assert logging.getLogger("stripe").level == logging.WARNING


def test_the_slug_lookup_reads_the_church(ops: Ops) -> None:
    church = ready_church(ops.services)  # type: ignore[arg-type]
    slugs = TenancySlugs(ops.services.pool, ops.services.tenancy)
    assert slugs.slug_for(church.tenant_id) == church.slug
    with pytest.raises(NotFound):
        slugs.slug_for(TenantId(new_uuid()))


def test_the_program_opens_its_services_from_its_settings(test_db: TestDatabase) -> None:
    settings = load_settings(
        _env(GIVING_DATABASE_URL=as_url(test_db.app_url), GIVING_POOL_MAX_SIZE="3")
    )
    services = open_services(
        settings, clock=FakeClock(EPOCH), mail_stream=io.StringIO(), web_workers=2, job_workers=1
    )
    try:
        assert services.pool.max_size == 6  # two connections per request and per job
        with services.pool.connection() as conn:
            assert conn.execute("select 1").fetchone() == (1,)
    finally:
        services.pool.close()
    assert isinstance(settings, Settings)
