# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every audit entry the program writes uses an action and data keys from the one registry,
``contracts.audit.AUDIT_ACTIONS`` (decision 39; reviews tenancy T1, providers P04-3).

The source scan reads every call of an audit writer in ``src/`` (``audit(...)``,
``self._audit(...)``) and works out the action and the data keys it passes: a string, a
module constant, or a parameter of a small wrapper (whose callers are then read). An action
that comes from ``Action`` (``action.value``) is checked through ``AUDITED`` instead, and
``guard.require`` passes its caller's data on, which the writer checks when it runs.
"""

from __future__ import annotations

import ast
from pathlib import Path

from giving.contracts.audit import AUDIT_ACTIONS
from giving.contracts.authz import AUDITED
from tests.security._scan import SRC, python_files, relative

WRITERS = {"audit", "_audit"}


def _constants(tree: ast.Module) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            for target in targets:
                if isinstance(target, ast.Name):
                    found[target.id] = value.value
    return found


def _called_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _enclosing(tree: ast.Module) -> dict[ast.AST, ast.FunctionDef]:
    """The innermost function around each node (outer functions are walked first)."""
    owner: dict[ast.AST, ast.FunctionDef] = {}
    for func in ast.walk(tree):
        if isinstance(func, ast.FunctionDef):
            for node in ast.walk(func):
                owner[node] = func
    return owner


def _dict_keys(expr: ast.expr) -> set[str] | None:
    if isinstance(expr, ast.Dict) and all(
        isinstance(k, ast.Constant) and isinstance(k.value, str) for k in expr.keys
    ):
        return {k.value for k in expr.keys if isinstance(k, ast.Constant)}
    return None


def _local_dict_keys(func: ast.FunctionDef, name: str) -> set[str] | None:
    """Keys of a local ``name = {...}`` plus every ``name["k"] = ...`` in ``func``."""
    keys: set[str] | None = None
    for node in ast.walk(func):
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id == name and node.value is not None:
                    keys = (keys or set()) | (_dict_keys(node.value) or set())
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Name)
                    and target.value.id == name
                    and isinstance(target.slice, ast.Constant)
                ):
                    keys = (keys or set()) | {str(target.slice.value)}
    return keys


def _resolve_through_callers(
    tree: ast.Module, func: ast.FunctionDef, param: str, constants: dict[str, str]
) -> list[tuple[str, set[str]]]:
    """For a wrapper whose ``param`` is the action and ``**kwargs`` the data: every caller's
    action and keyword names."""
    params = [a.arg for a in func.args.args]
    index = params.index(param)
    results: list[tuple[str, set[str]]] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or _called_name(call) != func.name:
            continue
        offset = 1 if params and params[0] == "self" else 0
        arg = call.args[index - offset] if len(call.args) > index - offset else None
        for kw in call.keywords:
            if kw.arg == param:
                arg = kw.value
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            action = arg.value
        elif isinstance(arg, ast.Name) and arg.id in constants:
            action = constants[arg.id]
        else:
            action = "<unresolved>"
        keys = {kw.arg for kw in call.keywords if kw.arg is not None} - set(params)
        results.append((action, keys))
    return results


def audit_calls(path: Path) -> list[tuple[str, str, set[str] | None]]:
    """``(where, action, data keys or None when only known at run time)``."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = _constants(tree)
    owner = _enclosing(tree)
    found: list[tuple[str, str, set[str] | None]] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or _called_name(call) not in WRITERS:
            continue
        where = f"{relative(path)}:{call.lineno}"
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
        if "action" not in kwargs:
            continue  # not an audit writer call
        action_expr, data_expr = kwargs["action"], kwargs.get("data")
        func = owner.get(call)
        if isinstance(action_expr, ast.Attribute) and action_expr.attr == "value":
            found.append((where, "<decided>", None))
            continue
        if isinstance(action_expr, ast.Constant) and isinstance(action_expr.value, str):
            action = action_expr.value
        elif isinstance(action_expr, ast.Name) and action_expr.id in constants:
            action = constants[action_expr.id]
        elif isinstance(action_expr, ast.Name) and func is not None:
            for wrapped, keys in _resolve_through_callers(tree, func, action_expr.id, constants):
                found.append((where, wrapped, keys))
            continue
        else:
            action = "<unresolved>"
        keys = None if data_expr is None else _dict_keys(data_expr)
        if keys is None and isinstance(data_expr, ast.Name) and func is not None:
            keys = _local_dict_keys(func, data_expr.id)
        found.append((where, action, keys))
    return found


def all_calls() -> list[tuple[str, str, set[str] | None]]:
    return [call for path in python_files(SRC) for call in audit_calls(path)]


def test_every_audit_call_in_src_uses_a_registered_action_and_keys() -> None:
    calls = all_calls()
    assert len(calls) >= 5, "the scan found too few audit calls: it is broken"
    problems = []
    for where, action, keys in calls:
        if action == "<decided>":
            continue
        spec = AUDIT_ACTIONS.get(action)
        if spec is None:
            problems.append(f"{where}: action {action!r} is not in AUDIT_ACTIONS")
        elif keys is not None and not keys <= spec.keys:
            problems.append(f"{where}: keys {sorted(keys - spec.keys)} not allowed for {action}")
    assert problems == []


def test_every_decided_action_is_registered_under_its_own_name() -> None:
    assert {action.value for action in AUDITED} <= set(AUDIT_ACTIONS)


def test_the_scan_catches_an_unregistered_action_and_an_extra_key(tmp_path: Path) -> None:
    """Proof that the scan works: a module with one bad call of each kind."""
    bad = tmp_path / "bad.py"
    bad.write_text(
        "KEY = 'provider.key_opened'\n"
        "def f(audit):\n"
        "    audit(None, actor=None, action='made.up', subject=None, data={}, occurred_at=0,"
        " vault=None)\n"
        "    audit(None, actor=None, action=KEY, subject=None, data={'secret': 1},"
        " occurred_at=0, vault=None)\n",
        encoding="utf-8",
    )
    found = {(action, frozenset(keys or ())) for _, action, keys in _scan_outside_src(bad)}
    assert ("made.up", frozenset()) in found
    assert ("provider.key_opened", frozenset({"secret"})) in found


def _scan_outside_src(path: Path) -> list[tuple[str, str, set[str] | None]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    constants = _constants(tree)
    out: list[tuple[str, str, set[str] | None]] = []
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and _called_name(call) in WRITERS:
            kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg is not None}
            action_expr = kwargs["action"]
            action = (
                action_expr.value
                if isinstance(action_expr, ast.Constant)
                else constants[action_expr.id]  # type: ignore[attr-defined]
            )
            out.append(("bad.py", str(action), _dict_keys(kwargs["data"])))
    return out
