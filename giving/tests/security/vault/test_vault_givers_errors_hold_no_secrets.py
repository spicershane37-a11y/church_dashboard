# SPDX-License-Identifier: AGPL-3.0-or-later
"""No error raised by ``vault/`` or ``givers/`` carries a name, email, bank name or key
(review vault-givers F5, F13; removals M5 and M22).

Every ``raise`` in the two packages is triggered here, with the secrets in every input
that could take them, and the exception is searched: its ``str`` and ``repr``, its
arguments (and the fields of any dataclass among them), its attributes, and the whole
``__cause__``/``__context__`` chain, including a decoding error's ``doc``/``object``. A
source scan keeps the list of triggered raise sites equal to the raise sites in the code,
so a new refusal without a case here fails."""

from __future__ import annotations

import ast
import base64
import copy
import dataclasses
import pickle
import re
import secrets
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest

from giving.contracts.authz import Decision, DenyReason, Effect
from giving.contracts.ledger import ClaimAnswer, ClaimStatus, PaymentMethodStatus
from giving.contracts.provider import CardBrand, PaymentMethodState
from giving.contracts.states import DataKeyKind
from giving.contracts.vault import Sealed, SealPurpose, WrappedKey, bind
from giving.core.clock import FakeClock
from giving.core.errors import InvalidInput
from giving.core.ids import GiverId, PaymentMethodId, TenantId
from giving.db.pool import Conn, Pool
from giving.db.tx import service_tx, tenant_tx
from giving.givers import GIVER_REINDEXERS, Givers, claims
from giving.givers.identity import check_last4, check_ref, clean_email, clean_name, parse_identity
from giving.vault import (
    LocalKeyVault,
    ensure_church_keys,
    keycheck,
    open_sealed,
    rotate_index_key,
    seal,
)
from giving.vault.crypto import open_with_key, seal_with_key
from giving.vault.keys import current_key, first_church_keys, load_key
from giving.vault.sealing import check_place
from tests.fixtures.factories import fake_ref, insert_user, make_church, restricted_key
from tests.integration.vault.support import bank_state, card_state, send_to

ROW = bind("givers", "identity_sealed", "11111111-1111-4111-8111-111111111111")

SRC = Path(__file__).resolve().parents[3] / "src" / "giving"
PACKAGES = ("givers", "vault")

NAME, EMAIL, BANK = "Test Giver 6161", "giver6161@example.test", "FAKE Test Bank 6161"
API_KEY = restricted_key(6161)
MASTER = secrets.token_bytes(32)
MASTER_TEXT = base64.b64encode(MASTER).decode()
API = Givers()

Site = tuple[str, str, str]
"""``(file under src/giving, function, message as written)``."""


# --- The raise sites in the code -------------------------------------------------------------


class _Raises(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.stack: list[str] = []
        self.found: list[Site] = []

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = _function  # noqa: N815 - ast.NodeVisitor's naming
    visit_AsyncFunctionDef = _function  # noqa: N815

    def visit_Raise(self, node: ast.Raise) -> None:
        call = node.exc
        assert isinstance(call, ast.Call), f"{self.path}:{node.lineno}: raise a call"
        message = call.args[0]
        text = message.value if isinstance(message, ast.Constant) else ast.unparse(message)
        self.found.append((self.path, self.stack[-1], str(text)))


def raise_sites() -> set[Site]:
    found: set[Site] = set()
    for package in PACKAGES:
        for path in sorted((SRC / package).glob("*.py")):
            visitor = _Raises(f"{package}/{path.name}")
            visitor.visit(ast.parse(path.read_text()))
            found.update(visitor.found)
    return found


def _matches(written: str, message: str) -> bool:
    if not written.startswith("f"):
        return written == message
    parts = re.split(r"(\{[^}]*\})", written[2:-1])
    pattern = "".join(".+" if part.startswith("{") else re.escape(part) for part in parts)
    return re.fullmatch(pattern, message) is not None


# --- The world the refusals run in -------------------------------------------------------------


@dataclass
class World:
    pool: Pool
    clock: FakeClock
    vault: LocalKeyVault
    tenant: TenantId
    no_keys: TenantId
    giver: GiverId
    other: GiverId
    erased: GiverId
    pending_bank: PaymentMethodId
    removed: PaymentMethodId
    bank_ref: str

    def now(self) -> datetime:
        return self.clock.now()


@pytest.fixture(scope="module")
def world(app_pool: Pool) -> World:
    clock = FakeClock(datetime(2026, 3, 1, 15, tzinfo=UTC))
    vault = LocalKeyVault({1: MASTER})
    tenant = make_church(app_pool, clock).tenant_id
    no_keys = make_church(app_pool, clock).tenant_id
    emails = (EMAIL, "giver6162@example.test", "giver6163@example.test")
    unverified = bank_state(verified=False, mandate=False, bank=BANK)
    with tenant_tx(app_pool, tenant) as conn:
        ensure_church_keys(conn, tenant, vault=vault, at=clock.now())
        made = [
            API.find_or_create_by_email(conn, email=e, name=NAME, vault=vault, at=clock.now()).id
            for e in emails
        ]
        API.set_customer_ref(conn, made[0], fake_ref("cus"))
        API.set_customer_ref(conn, made[1], fake_ref("cus"))
        pending = API.save_payment_method(conn, made[0], unverified, vault=vault, at=clock.now())
        gone = API.save_payment_method(conn, made[0], card_state(), vault=vault, at=clock.now())
        API.set_payment_method_status(conn, gone.id, PaymentMethodStatus.REMOVED, at=clock.now())
        API.erase(conn, made[2], vault=vault, at=clock.now())
    return World(
        pool=app_pool,
        clock=clock,
        vault=vault,
        tenant=tenant,
        no_keys=no_keys,
        giver=made[0],
        other=made[1],
        erased=made[2],
        pending_bank=pending.id,
        removed=gone.id,
        bank_ref=pending.processor_ref,
    )


Trigger = Callable[[World], object]


def _in_church(work: Callable[[World, Conn], object]) -> Trigger:
    def run(w: World) -> object:
        with tenant_tx(w.pool, w.tenant) as conn:
            return work(w, conn)

    return run


def _bank(**changes: object) -> PaymentMethodState:
    return replace(bank_state(bank=BANK), **changes)  # type: ignore[arg-type]


def _save(state: Callable[[World], PaymentMethodState], giver: str = "giver") -> Trigger:
    def work(w: World, conn: Conn) -> object:
        owner = getattr(w, giver, None) or GiverId(uuid.uuid4())
        return API.save_payment_method(conn, owner, state(w), vault=w.vault, at=w.now())

    return _in_church(work)


def _set_status(method: str, status: PaymentMethodStatus) -> Trigger:
    def work(w: World, conn: Conn) -> object:
        target = getattr(w, method, None) or PaymentMethodId(uuid.uuid4())
        return API.set_payment_method_status(conn, target, status, at=w.now())

    return _in_church(work)


class _VaultThatRotatesMidway:
    def __init__(self) -> None:
        self.versions = iter([1, 2])

    def wrap(self, data_key: bytes, tenant_id: TenantId) -> WrappedKey:
        return LocalKeyVault({next(self.versions): MASTER}).wrap(data_key, tenant_id)

    def unwrap(self, wrapped: WrappedKey, tenant_id: TenantId) -> bytes:
        raise AssertionError("not used")

    def service_mac(self, message: bytes) -> bytes:
        raise AssertionError("not used")


def _service_get_giver(w: World) -> object:
    with service_tx(w.pool) as conn:
        return API.get_giver(conn, w.giver)


def _read(w: World, conn: Conn, giver: GiverId) -> object:
    return API.read_identity(conn, giver, decision=send_to(w.tenant, giver), vault=w.vault)


def _take_customer(w: World, conn: Conn) -> object:
    row = conn.execute("select processor_customer_ref from givers where id = %s", (w.other,))
    (taken,) = row.fetchone() or ("",)
    fresh = API.find_or_create_by_email(
        conn, email="giver6164@example.test", name=NAME, vault=w.vault, at=w.now()
    )
    return API.set_customer_ref(conn, fresh.id, taken)


def _broken_identity(w: World, conn: Conn) -> object:
    sealed = seal(
        f'{{"email":"{EMAIL}","name":"{NAME}"'.encode(),  # not valid JSON
        tenant_id=w.tenant,
        purpose=SealPurpose.GIVER_IDENTITY,
        vault=w.vault,
        conn=conn,
        bind=ROW,
    )
    opened = open_sealed(
        sealed,
        tenant_id=w.tenant,
        purpose=SealPurpose.GIVER_IDENTITY,
        vault=w.vault,
        conn=conn,
        bind=ROW,
    )
    return parse_identity(opened)


def _unknown_version(w: World, conn: Conn) -> object:
    sealed = Sealed(99, bytes(12), BANK.encode(), bound=True)
    return open_sealed(
        sealed,
        tenant_id=w.tenant,
        purpose=SealPurpose.BANK_NAME,
        vault=w.vault,
        conn=conn,
        bind=ROW,
    )


def _no_keys_current_key(w: World) -> object:
    with tenant_tx(w.pool, w.no_keys) as conn:
        return current_key(conn, w.no_keys, DataKeyKind.INDEX, vault=w.vault)


def _index_rotation_with_a_user(w: World, conn: Conn) -> object:
    insert_user(conn, w.tenant, w.clock)
    return rotate_index_key(conn, w.tenant, vault=w.vault, reindexers=GIVER_REINDEXERS, at=w.now())


def _sealed_bank(w: World) -> Sealed:
    return seal_with_key(
        MASTER, 1, BANK.encode(), tenant_id=w.tenant, purpose=SealPurpose.BANK_NAME, bind=ROW
    )


def _wrapped(w: World) -> WrappedKey:
    return w.vault.wrap(MASTER, w.tenant)  # the master key's bytes, as a data key


A, ID, C, K = "givers/api.py", "givers/identity.py", "vault/crypto.py", "vault/keys.py"
KC = "vault/keycheck.py"
_NOT_SET_UP = (
    "is not the key this database was set up with; nothing was done (check GIVING_MASTER_KEYS"
    " against the password manager)"
)
_NOT_HELD = (
    "are wrapped by master key version {info.kek_version}, which GIVING_MASTER_KEYS does not"
    " hold; nothing was done"
)
_NOT_OPEN = "does not open this database's keys; nothing was done (check GIVING_MASTER_KEYS)"
_RACE = "was just recorded with another key; nothing was done"
_NEW = (
    "is new to this database: check it against the password manager's copy, then run"
    " 'python -m giving confirm-master-key {version}'; nothing was done"
)


def _check(
    w: World, vault: LocalKeyVault, *, stored: list[dict[int, bytes]], churches: bool = False
) -> object:
    """``check_master_keys`` with the stored check values given (no row of the shared
    database is relied on; the last case records version 777777, which nothing uses)."""
    answers = iter(stored)
    with mock.patch.object(keycheck, "_stored", side_effect=lambda pool: next(answers)):
        return keycheck.check_master_keys(w.pool, vault, [w.tenant] if churches else [], at=w.now())


L, R, S = "vault/local.py", "vault/rotation.py", "vault/sealing.py"
NO_GIVER, NO_METHOD = "no such giver", "no such payment method"
CANNOT_COPY, CANNOT_OPEN_KEY = (
    "a key vault cannot be pickled or copied",
    "this vault cannot open that data key",
)
CHECK = "_check_method_state"
STATUS = "set_payment_method_status"
ACTIVE, BLOCKED = PaymentMethodStatus.ACTIVE, PaymentMethodStatus.BLOCKED

GC = "givers/claims.py"

TRIGGERS: dict[str, tuple[Site, Trigger]] = {
    # givers/claims.py (R3 F6, migration 0011)
    "claim-without-a-subject": (
        (GC, "record", "a claim is about one gift or one repeating gift"),
        _in_church(
            lambda w, c: claims.record(
                c, tenant_id=w.tenant, giver_id=w.giver, confirmed=False, at=w.now()
            )
        ),
    ),
    "claim-answered-unconfirmed": (
        (GC, "answer", "an answer confirms a claim or says it is not theirs"),
        _in_church(
            lambda w, c: claims.answer(
                c, uuid.uuid4(), ClaimStatus.UNCONFIRMED, by=ClaimAnswer.LINK, at=w.now()
            )
        ),
    ),
    "claim-answered-twice": (
        (GC, "answer", "this gift was already confirmed or disowned"),
        _in_church(
            lambda w, c: claims.answer(
                c, uuid.uuid4(), ClaimStatus.CONFIRMED, by=ClaimAnswer.LINK, at=w.now()
            )
        ),
    ),
    # givers/api.py
    "service-transaction": (
        (A, "church_of", "this is not one church's transaction"),
        _service_get_giver,
    ),
    "method-not-usable": (
        (A, CHECK, "a payment method the processor cannot use is not saved"),
        _save(lambda w: _bank(usable=False)),
    ),
    "card-with-bank-name": (
        (A, CHECK, "a card has no bank name"),
        _save(lambda w: replace(card_state(), bank_name=BANK)),
    ),
    "bank-with-card-brand": (
        (A, CHECK, "a bank account has no card brand and no card funding"),
        _save(lambda w: _bank(card_brand=CardBrand.VISA)),
    ),
    "bank-name-too-long (M5)": (
        (A, CHECK, "a bank name is 1 to 200 characters"),
        _save(lambda w: _bank(bank_name=BANK * 12)),
    ),
    "verified-bank-without-mandate": (
        (A, CHECK, "a verified bank account needs its mandate"),
        _save(lambda w: _bank(mandate_ref=None)),
    ),
    "save-for-unknown-giver": (
        (A, "_locked_giver", NO_GIVER),
        _save(lambda w: _bank(), giver="nobody"),
    ),
    "get-unknown-giver": (
        (A, "get_giver", NO_GIVER),
        _in_church(lambda w, c: API.get_giver(c, GiverId(uuid.uuid4()))),
    ),
    "read-unknown-giver": (
        (A, "read_identity", NO_GIVER),
        _in_church(lambda w, c: _read(w, c, GiverId(uuid.uuid4()))),
    ),
    "read-erased-giver": (
        (A, "read_identity", "this giver's name and email were erased"),
        _in_church(lambda w, c: _read(w, c, w.erased)),
    ),
    "customer-for-unknown-giver": (
        (A, "set_customer_ref", NO_GIVER),
        _in_church(lambda w, c: API.set_customer_ref(c, GiverId(uuid.uuid4()), fake_ref("cus"))),
    ),
    "second-customer": (
        (A, "set_customer_ref", "this giver already has another processor customer"),
        _in_church(lambda w, c: API.set_customer_ref(c, w.giver, fake_ref("cus"))),
    ),
    "another-givers-customer": (
        (A, "set_customer_ref", "that processor customer belongs to another giver"),
        _in_church(_take_customer),
    ),
    "save-for-erased-giver": (
        (A, "save_payment_method", "this giver cannot save a payment method"),
        _save(lambda w: _bank(), giver="erased"),
    ),
    "another-customers-method (M22)": (
        (A, "save_payment_method", "that payment method belongs to another processor customer"),
        _save(lambda w: _bank(customer_ref=fake_ref("cus"))),
    ),
    "method-of-another-giver": (
        (A, "_save_again", "that payment method is already saved for another giver"),
        _save(lambda w: _bank(payment_method_ref=w.bank_ref), giver="other"),
    ),
    "get-unknown-method": (
        (A, "get_payment_method", NO_METHOD),
        _in_church(lambda w, c: API.get_payment_method(c, PaymentMethodId(uuid.uuid4()))),
    ),
    "status-of-unknown-method": ((A, STATUS, NO_METHOD), _set_status("nothing", BLOCKED)),
    "removed-made-active": (
        (A, STATUS, "a payment method cannot move to that status from its current one"),
        _set_status("removed", ACTIVE),
    ),
    "bank-active-without-mandate": (
        (A, STATUS, "a bank account becomes active only with its mandate"),
        _set_status("pending_bank", ACTIVE),
    ),
    # givers/identity.py
    "bad-email": (
        (ID, "clean_email", "that is not an email address we can use"),
        lambda w: clean_email(f"{EMAIL} {NAME}"),
    ),
    "bad-name": (
        (ID, "clean_name", "a name is 1 to 200 visible characters"),
        lambda w: clean_name(f"{NAME}\x00{EMAIL}"),
    ),
    "identity-not-json (F13)": (
        (ID, "parse_identity", "a sealed identity is not valid JSON"),
        _in_church(_broken_identity),
    ),
    "identity-not-utf8 (F13)": (
        (ID, "parse_identity", "a sealed identity is not valid JSON"),
        lambda w: parse_identity(f"{NAME} {EMAIL} ".encode() + b"\xff"),
    ),
    "identity-wrong-shape": (
        (ID, "parse_identity", "a sealed identity is not a name and an email"),
        lambda w: parse_identity(f'{{"name":"{NAME}","email":"{EMAIL}","b":"{BANK}"}}'.encode()),
    ),
    "bad-reference": (
        (ID, "check_ref", "f'{what} is not a processor reference'"),
        lambda w: check_ref(EMAIL, "the customer"),
    ),
    "bad-last-four": (
        (ID, "check_last4", "last four must be four digits"),
        lambda w: check_last4(NAME),
    ),
    # vault/crypto.py, vault/sealing.py, vault/keys.py, vault/rotation.py
    "data-key-wrong-size": (
        (C, "_check_key", "a data key is 32 bytes"),
        lambda w: seal_with_key(
            MASTER[:31],
            1,
            BANK.encode(),
            tenant_id=w.tenant,
            purpose=SealPurpose.BANK_NAME,
            bind=ROW,
        ),
    ),
    "sealed-value-for-another-purpose": (
        (C, "open_with_key", "the sealed value does not open"),
        lambda w: open_with_key(
            MASTER,
            _sealed_bank(w),
            tenant_id=w.tenant,
            purpose=SealPurpose.GIVER_IDENTITY,
            bind=ROW,
        ),
    ),
    "sealed-value-unknown-version": (
        (S, "open_sealed", "the sealed value does not open"),
        _in_church(_unknown_version),
    ),
    "sealed-before-0013-not-where-found": (
        (S, "check_place", "the sealed value does not open"),
        _in_church(
            lambda w, c: check_place(
                c, w.tenant, Sealed(1, bytes(12), BANK.encode()), ROW, vault=w.vault
            )
        ),
    ),
    "no-such-key-version": (
        (K, "load_key", "the church has no such data key"),
        _in_church(lambda w, c: load_key(c, w.tenant, DataKeyKind.SEAL, 99, vault=w.vault)),
    ),
    "church-without-keys": (
        (K, "current_key", "the church has no data key yet"),
        _no_keys_current_key,
    ),
    "first-keys-under-two-master-keys": (
        (K, "make", "the vault changed its master key between two wraps"),
        lambda w: first_church_keys(_VaultThatRotatesMidway())(w.tenant),
    ),
    "index-rotation-leaves-users": (
        (R, "rotate_index_key", "f'{table}.{column} still has rows under an old index key'"),
        _in_church(_index_rotation_with_a_user),
    ),
    # vault/local.py
    "master-version-zero": (
        (L, "_check_master_key", "a master key version is from 1 to 2**31 - 1"),
        lambda w: LocalKeyVault({0: MASTER}),
    ),
    "master-too-short": (
        (L, "_check_master_key", "a master key is 32 bytes"),
        lambda w: LocalKeyVault({1: MASTER[:31]}),
    ),
    "master-a-pattern": (
        (L, "_check_master_key", "a master key must be random bytes, not a pattern"),
        lambda w: LocalKeyVault({1: MASTER[:4] * 8}),
    ),
    "no-master-key": (
        (L, "__init__", "the key vault needs at least one master key"),
        lambda w: LocalKeyVault({}),
    ),
    "setting-not-items": (
        (L, "from_spec", "the master key setting is not '<version>:<base64>' items"),
        lambda w: LocalKeyVault.from_spec(f"1;{MASTER_TEXT}"),
    ),
    "setting-repeats-version": (
        (L, "from_spec", "the master key setting repeats a version"),
        lambda w: LocalKeyVault.from_spec(f"1:{MASTER_TEXT},1:{MASTER_TEXT}"),
    ),
    "setting-not-base64": (
        (L, "from_spec", "a master key is not valid base64"),
        lambda w: LocalKeyVault.from_spec(f"1:{MASTER_TEXT[:20]}={MASTER_TEXT[20:]}"),
    ),
    "wrap-wrong-size": (
        (L, "wrap", "a data key is 32 bytes"),
        lambda w: w.vault.wrap(MASTER[:31], w.tenant),
    ),
    "unwrap-another-key-service": (
        (L, "unwrap", CANNOT_OPEN_KEY),
        lambda w: w.vault.unwrap(replace(_wrapped(w), kek_id="other"), w.tenant),
    ),
    "unwrap-for-another-church": (
        (L, "unwrap", CANNOT_OPEN_KEY),
        lambda w: w.vault.unwrap(_wrapped(w), w.no_keys),
    ),
    "pickle-the-vault": ((L, "__reduce__", CANNOT_COPY), lambda w: pickle.dumps(w.vault)),
    "copy-the-vault": ((L, "__copy__", CANNOT_COPY), lambda w: copy.copy(w.vault)),
    "deep-copy-the-vault": ((L, "__deepcopy__", CANNOT_COPY), lambda w: copy.deepcopy(w.vault)),
    "key-check-unknown-version": (
        (L, "key_check", "this vault holds no master key of that version"),
        lambda w: w.vault.key_check(99),
    ),
    # vault/keycheck.py (fix B item 4): each refusal names a version, never a key
    "key-check-differs": (
        (KC, "check_master_keys", f"f'master key version {{version}} {_NOT_SET_UP}'"),
        lambda w: _check(w, w.vault, stored=[{1: bytes(32)}]),
    ),
    "key-check-version-not-held": (
        (KC, "check_master_keys", f'f"a church\'s keys {_NOT_HELD}"'),
        lambda w: _check(w, LocalKeyVault({2: MASTER}), stored=[{}], churches=True),
    ),
    "key-check-does-not-open": (
        (KC, "check_master_keys", f'f"master key version {{info.kek_version}} {_NOT_OPEN}"'),
        lambda w: _check(
            w, LocalKeyVault({1: secrets.token_bytes(32)}), stored=[{}], churches=True
        ),
    ),
    "key-check-new-version-unconfirmed": (  # CONFIRM N13
        (KC, "check_master_keys", f'f"master key version {{version}} {_NEW}"'),
        lambda w: _check(
            w,
            LocalKeyVault({1: MASTER, 777778: secrets.token_bytes(32)}),
            stored=[{1: LocalKeyVault({1: MASTER}).key_check(1)}],
            churches=True,
        ),
    ),
    "key-check-recorded-by-another": (
        (KC, "check_master_keys", f"f'master key version {{version}} {_RACE}'"),
        lambda w: _check(w, LocalKeyVault({777777: MASTER}), stored=[{}, {777777: bytes(32)}]),
    ),
}


def _deny(w: World, conn: Conn) -> object:
    denied = Decision(effect=Effect.DENY, deny_reason=DenyReason.NOT_PERMITTED)
    return API.read_identity(conn, w.giver, decision=denied, vault=w.vault)


# Refusals that come from the contract or the database, searched all the same.
OTHER_REFUSALS: dict[str, Trigger] = {
    "denied-decision": _in_church(_deny),
    "decision-for-another-giver": _in_church(
        lambda w, c: API.read_identity(
            c, w.giver, decision=send_to(w.tenant, w.other), vault=w.vault
        )
    ),
    "unusable-address": _in_church(
        lambda w, c: API.find_or_create_by_email(
            c, email=f"{EMAIL}\x00{NAME}", name=NAME, vault=w.vault, at=w.now()
        )
    ),
}


# --- Searching an exception ------------------------------------------------------------------


def _texts(exc: BaseException, seen: set[int] | None = None) -> Iterator[str]:
    seen = set() if seen is None else seen
    if id(exc) in seen:
        return
    seen.add(id(exc))
    yield str(exc)
    yield repr(exc)
    values = list(exc.args) + list(getattr(exc, "__dict__", {}).values())
    values += [getattr(exc, name, None) for name in ("doc", "object", "diag", "__notes__")]
    for value in values:
        yield repr(value)
        yield str(value)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            for f in dataclasses.fields(value):
                yield repr(getattr(value, f.name))
    for chained in (exc.__cause__, exc.__context__):
        if chained is not None:
            yield from _texts(chained, seen)


def _secrets_in(exc: BaseException) -> list[str]:
    haystack = "\n".join(_texts(exc)).lower()
    words = [NAME, EMAIL, BANK, API_KEY, MASTER_TEXT[:16], MASTER.hex(), repr(MASTER)[2:-1]]
    return [word for word in words if word.lower() in haystack]


def _raised_at(exc: BaseException) -> tuple[str, str]:
    tb = exc.__traceback__
    assert tb is not None
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    return str(Path(code.co_filename).resolve().relative_to(SRC)), code.co_name


@pytest.mark.parametrize(("site", "trigger"), TRIGGERS.values(), ids=TRIGGERS.keys())
def test_every_refusal_holds_no_secret(world: World, site: Site, trigger: Trigger) -> None:
    with pytest.raises(Exception) as info:  # noqa: PT011 - each case names its exact site
        trigger(world)
    path, function, written = site
    assert _raised_at(info.value) == (path, function), info.value
    assert _matches(written, str(info.value)), info.value
    assert _secrets_in(info.value) == []


@pytest.mark.parametrize("trigger", OTHER_REFUSALS.values(), ids=OTHER_REFUSALS.keys())
def test_contract_refusals_hold_no_secret(world: World, trigger: Trigger) -> None:
    with pytest.raises(Exception) as info:  # noqa: PT011 - the point here is the content
        trigger(world)
    assert _secrets_in(info.value) == []


def test_every_raise_in_the_two_packages_is_triggered_above() -> None:
    assert raise_sites() == {site for site, _ in TRIGGERS.values()}


def test_the_scan_finds_a_new_raise() -> None:
    visitor = _Raises("givers/planted.py")
    visitor.visit(ast.parse("def f(bank):\n    raise InvalidInput(f'bank {bank} refused')\n"))
    assert visitor.found == [("givers/planted.py", "f", "f'bank {bank} refused'")]
    assert _matches("f'bank {bank} refused'", "bank X refused")
    assert not _matches("f'bank {bank} refused'", "bank refused")


def _chained() -> InvalidInput:
    try:
        try:
            (NAME.encode() + b"\xff").decode()
        except UnicodeDecodeError:
            raise InvalidInput("refused") from None  # the shape review F13 found
    except InvalidInput as exc:
        return exc
    raise AssertionError("unreachable")


def test_the_search_finds_a_secret_anywhere_in_the_chain() -> None:
    """The search itself works: a secret in a context's ``object``, in an argument's field
    or in the message is found (the shapes of F13 and removals M22 and M5)."""
    assert _secrets_in(_chained()) == [NAME]
    assert _secrets_in(ValueError("refused", _bank())) == [BANK]
    assert _secrets_in(ValueError(f"a bank name {BANK} is too long")) == [BANK]
