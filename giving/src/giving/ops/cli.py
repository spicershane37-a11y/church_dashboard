# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's command line: ``python -m giving <command>`` (decision D22).

Run ``python -m giving --help`` for the list. Every command reads its settings from the
environment (``ops.settings``), checks them before doing anything, and prints plain
``name: value`` lines: ids, codes and counts, never a giver's or a person's name, an email
address, an amount tied to a person, or a secret.

Exit codes:

* ``0``: done, nothing wrong;
* ``1``: done, but something needs a person (a job failed for a church, a check found a
  problem, a chain is broken, another runner held the job);
* ``2``: the command or the settings are wrong (nothing was done);
* ``3``: refused (no such church, a rule said no); nothing was changed.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Final, TextIO

import uvicorn

from giving.contracts.reasons import SwitchReason
from giving.contracts.states import DataKeyKind
from giving.core.clock import SystemClock
from giving.core.errors import ConfigError, GivingError
from giving.core.ids import TenantId, UserId, parse_id
from giving.db import make_pool, service_tx, tenant_tx
from giving.db.stuck import stuck_items
from giving.ops import backup, commands, switches
from giving.ops.compose import Services, open_services
from giving.ops.health import check_health
from giving.ops.jobs import JOBS, Churches, JobReport, JobRunner, error_code
from giving.ops.recover import recover_integrity
from giving.ops.retire import retire_master_key
from giving.ops.settings import Settings, load_settings, open_mail_file
from giving.ops.upgrade import upgrade_integrity
from giving.vault.keycheck import check_master_keys
from giving.vault.keys import current_version
from giving.web.serve import run_server, serve_config

if TYPE_CHECKING:
    from giving.core.clock import Clock

_CHURCH_WORDS: Final = {
    Churches.CHARGING: "active",
    Churches.EVER_ACTIVE: "ever active",
    Churches.ALL: "all",
}
"""The words ``docs/self-host/run.md`` uses for each job's churches (R4 finding 10)."""

EXIT_OK: Final = 0
EXIT_PROBLEMS: Final = 1
EXIT_USAGE: Final = 2
EXIT_REFUSED: Final = 3
ADMIN_URL: Final = "GIVING_ADMIN_DATABASE_URL"

type Connect = Callable[[Settings, "Clock", ExitStack], Services]


def connect(settings: Settings, clock: Clock, stack: ExitStack) -> Services:
    """The program's services (``open_services``), closed when ``stack`` closes. Emails go
    to ``GIVING_MAIL_FILE`` or nowhere, never to the terminal (module docstring)."""
    mail = stack.enter_context(open_mail_file(settings.mail_file))
    services = open_services(settings, clock=clock, mail_stream=mail)
    stack.callback(services.pool.close)
    return services


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="giving", description="Operate the giving platform (no web login: D22)."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="run the web process (no access log: web.serve)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument(
        "--forwarded-allow-ips",
        default="127.0.0.1",
        help="the HTTPS proxy's address, trusted for the client's address",
    )
    sub.add_parser("setup-database", help="once: roles, database, hardening, migrations")
    sub.add_parser("migrate", help="apply pending database migrations (owner login)")
    p = sub.add_parser("backup", help="a complete, checked backup (the backup login)")
    p.add_argument("--file", required=True, help="the new backup file (refused if it exists)")
    p = sub.add_parser("restore", help="restore a backup into a NEW database (superuser)")
    p.add_argument("--file", required=True, help="the backup file")
    p.add_argument("--database", required=True, help="the new database's name")
    p = sub.add_parser(
        "confirm-master-key",
        help="record a NEW master key version, after checking it against the password manager",
    )
    p.add_argument("version", type=int)
    p = sub.add_parser("restore-check", help="restore into scratch, check it, drop it")
    p.add_argument("--file", required=True, help="the backup file")
    p.add_argument("--keep", action="store_true", help="keep the scratch copy afterwards")
    p = sub.add_parser("create-church", help="a new pending church with its first keys")
    p.add_argument("slug")
    p.add_argument("--name", required=True, help="the church's display name")
    p.add_argument("--time-zone", required=True, help="an IANA zone, e.g. America/New_York")
    p.add_argument(
        "--contact-email", required=True,
        help="the church's contact address (told of every sensitive change; not yours)",
    )  # fmt: skip
    p = sub.add_parser(
        "invite-officer",
        help="invite an officer to a church with no officer account at all (its first, or"
        " recovery: waits 72 hours, the church's contact address told)",
    )
    p.add_argument("slug")
    p.add_argument("--name", required=True)
    p.add_argument("--email", required=True)
    p = sub.add_parser("rotate-key", help="new seal key, then re-seal everything (resumable)")
    p.add_argument("slug")
    p.add_argument("--resume", action="store_true", help="only re-seal what is left")
    p = sub.add_parser("rotate-index-key", help="new blind-index key, every index recomputed")
    p.add_argument("slug")
    p = sub.add_parser("rewrap-keys", help="re-wrap a church's keys under the newest master key")
    p.add_argument("slug")
    p = sub.add_parser(
        "upgrade-integrity", help="once after migration 0013, program stopped: MAC today's rows"
    )
    p.add_argument("slug")
    p = sub.add_parser(
        "retire-master-key",
        help="say what dropping a master key version ends; refuse while changes are open",
    )
    p.add_argument("version", type=int)
    p.add_argument("--force", action="store_true", help="tell each church with an open change")
    p = sub.add_parser(
        "recover-integrity",
        help="accept a church's records as they stand: tell everyone, then 72 hours later finish",
    )
    p.add_argument("slug")
    p = sub.add_parser("verify-audit", help="walk a church's audit chain (all churches if none)")
    p.add_argument("slug", nargs="?")
    p.add_argument(
        "--expect-head", help="NUMBER:FINGERPRINT from a weekly digest email (CONFIRM N4)"
    )
    p.add_argument(
        "--expect-count", type=int, help="the sealed-entries count from that digest email"
    )
    p.add_argument(
        "--expect-manifest", help="the signed list's VERSION:FINGERPRINT from that digest email"
    )
    p = sub.add_parser("list-users", help="a church's users by id, status and roles (no names)")
    p.add_argument("slug")
    p = sub.add_parser("reset-authenticator", help="reset a church's only officer (decision 23)")
    p.add_argument("slug")
    p.add_argument("user_id")
    p.add_argument(
        "--identity-confirmed",
        action="store_true",
        help="you confirmed who is asking by the steps of runbooks/officer-changing.md",
    )
    p = sub.add_parser("run-scheduler", help="today's recurring gifts (church time) now")
    p.add_argument("slug", nargs="?")
    p = sub.add_parser("run-job", help="run one job once now")
    p.add_argument("job", choices=[job.name for job in JOBS])
    p.add_argument("slug", nargs="?")
    sub.add_parser("run-due", help="run every job that is due")
    sub.add_parser("jobs", help="the job table and each job's last run")
    sub.add_parser("checks", help="self-checks and everything waiting for a person")
    p = sub.add_parser(
        "unmatched", help="a church's payments waiting for its steward's decision (no amounts)"
    )
    p.add_argument("slug")
    sub.add_parser("status", help="every off switch")
    sub.add_parser("health", help="what the readiness page shows")
    p = sub.add_parser("switch", help="turn an off switch on or off (audited)")
    where = p.add_subparsers(dest="scope", required=True)
    g = where.add_parser("global", help="for every church")
    g.add_argument("name", choices=[n.value for n in switches.SwitchName])
    g.add_argument("state", choices=["off", "on"])
    g.add_argument("--reason", required=True, choices=[r.value for r in SwitchReason])
    c = where.add_parser("church", help="for one church")
    c.add_argument("slug")
    c.add_argument("name", choices=[n.value for n in switches.SwitchName])
    c.add_argument("state", choices=["off", "on"])
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    clock: Clock | None = None,
    connector: Connect = connect,
    server: Callable[[uvicorn.Config], None] = run_server,
) -> int:
    """Run one command; returns the exit code (module docstring)."""
    out = out or sys.stdout
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:  # argparse has printed the usage
        return EXIT_OK if exc.code == 0 else EXIT_USAGE
    try:
        settings = load_settings(os.environ if env is None else env)
    except ConfigError as exc:
        _say(f"error: {exc}", file=out)
        return EXIT_USAGE
    clock = clock or SystemClock()
    if settings.trial and args.command in _IN_SERVE_WHEN_PRACTISING:
        _say(
            "error: in practice mode the jobs run inside the serve process, beside the pretend"
            " processor (docs/self-host/trial.md); this command is not used",
            file=out,
        )
        return EXIT_USAGE
    if args.command == "serve":
        given = os.environ if env is None else env
        server(serve_config(given, host=args.host, port=args.port,
                            forwarded_allow_ips=args.forwarded_allow_ips))  # fmt: skip
        return EXIT_OK
    try:
        if args.command == "setup-database":
            applied = commands.setup_database(settings, _admin_url(env), clock)
            _say(f"applied: {', '.join(f'{v:04d}' for v in applied) or 'none'}", file=out)
            if settings.backup_database_url is None:
                _say("backup login: not made (GIVING_BACKUP_DATABASE_URL not set)", file=out)
            else:
                _say("backup login: giving_backup (read only)", file=out)
            return EXIT_OK
        if args.command in _NO_SERVICES:
            code = _NO_SERVICES[args.command](settings, env, args, out, clock)
            if code == EXIT_OK and args.command in _RECORDED_EVERYWHERE:
                # CONFIRM N10: a backup and a restore check read every church's sealed
                # values; each church's record says so (after, as the backup login itself
                # writes nothing).
                try:
                    with ExitStack() as stack:
                        services = connector(settings, clock, stack)
                        told = commands.record_access_everywhere(
                            services, args.command.replace("-", "_"), ["all"]
                        )
                except (ConfigError, GivingError) as exc:
                    _say(f"NOT recorded in the churches' records: {exc}", file=out)
                    return EXIT_PROBLEMS
                _say(f"recorded in each church's record: {len(told)} churches", file=out)
            return code
        if args.command == "migrate":
            applied = commands.run_migrations(settings, clock)
            _say(f"applied: {', '.join(f'{v:04d}' for v in applied) or 'none'}", file=out)
            return EXIT_OK
        args.settings = settings
        with ExitStack() as stack:
            services = connector(settings, clock, stack)
            return _COMMANDS[args.command](services, args, out)
    except ConfigError as exc:
        _say(f"error: {exc}", file=out)
        return EXIT_USAGE
    except GivingError as exc:
        _say(f"refused: {exc}", file=out)
        return EXIT_REFUSED


def _admin_url(env: Mapping[str, str] | None) -> str:
    admin_url = (os.environ if env is None else env).get(ADMIN_URL)
    if not admin_url:
        raise ConfigError(f"{ADMIN_URL} is required for this command (a superuser login)")
    return admin_url


def _backup(
    settings: Settings, env: Mapping[str, str] | None, args: argparse.Namespace, out: TextIO,
    clock: Clock,
) -> int:  # fmt: skip
    url = settings.backup_database_url
    if url is None:
        raise ConfigError("GIVING_BACKUP_DATABASE_URL is required to back up")
    tools = backup.PgTools.find(settings.pg_bin)
    try:
        counts = backup.backup(url, Path(args.file), tools)
    except backup.BackupFailed as exc:
        _say(f"FAILED: {exc}", "no backup was kept", file=out)
        return EXIT_PROBLEMS
    _say(f"backup: {args.file}", f"tables: {len(counts)}, rows: {sum(counts.values())}",
         "checked: every table's rows are in the file", file=out)  # fmt: skip
    return EXIT_OK


def _confirm_master_key(
    settings: Settings, env: Mapping[str, str] | None, args: argparse.Namespace, out: TextIO,
    clock: Clock,
) -> int:  # fmt: skip
    """CONFIRM N13: a new master key version that wraps nothing yet is recorded only here,
    by hand, so a mistyped one is never kept for good the first time it is seen."""
    vault = settings.vault()
    if args.version not in vault.versions:
        raise ConfigError("GIVING_MASTER_KEYS does not hold that version")
    pool = make_pool(settings.config.database_url, min_size=1, max_size=2)
    try:
        with service_tx(pool) as conn:
            churches = [TenantId(r[0]) for r in conn.execute("select id from tenants")]
        recorded = check_master_keys(
            pool, vault, churches, at=clock.now(), confirmed=frozenset({args.version})
        )
    finally:
        pool.close()
    _say(f"recorded: {', '.join(str(v) for v in recorded) or 'nothing new'}", file=out)
    return EXIT_OK


def _restore(
    settings: Settings, env: Mapping[str, str] | None, args: argparse.Namespace, out: TextIO,
    clock: Clock,
) -> int:  # fmt: skip
    tools = backup.PgTools.find(settings.pg_bin)
    try:
        counts = backup.restore(_admin_url(env), Path(args.file), args.database, tools)
    except backup.BackupFailed as exc:
        _say(f"FAILED: {exc}", "the new database was removed", file=out)
        return EXIT_PROBLEMS
    _say(f"restored into: {args.database}", f"tables: {len(counts)}, rows: {sum(counts.values())}",
         "next: restore-check, then see docs/self-host/backup-restore.md", file=out)  # fmt: skip
    return EXIT_OK


def _restore_check(
    settings: Settings, env: Mapping[str, str] | None, args: argparse.Namespace, out: TextIO,
    clock: Clock,
) -> int:  # fmt: skip
    tools = backup.PgTools.find(settings.pg_bin)
    try:
        admin_url, dump = _admin_url(env), Path(args.file)
        report = backup.restore_check(
            admin_url, dump, tools, vault=settings.vault(), clock=clock, keep=args.keep
        )
    except backup.BackupFailed as exc:
        _say(f"FAILED: {exc}", file=out)
        return EXIT_PROBLEMS
    _say(
        f"restored: {report.tables} tables, {report.rows} rows",
        f"churches: {report.churches}, audit entries checked: {report.audit_entries}"
        f" (keyed MACs vouch for {report.audit_macs_through} of them)",
        f"sealed values opened: {report.sealed_opened}",
        f"scratch copy: {report.database} ({'kept' if args.keep else 'removed'})",
        file=out,
    )
    for problem in report.problems:
        _say(f"PROBLEM: {problem}", file=out)
    _say(f"result: {'FAILED' if report.problems else 'ok'}", file=out)
    return EXIT_PROBLEMS if report.problems else EXIT_OK


def _sign_in_address(args: argparse.Namespace, slug: str) -> str:
    """The officers' sign-in page of a church, in full (R4 finding 8)."""
    settings: Settings | None = getattr(args, "settings", None)
    base = "" if settings is None else settings.public_base_url
    return f"{base}/c/{slug}/church/sign-in"


def _say(*lines: str, file: TextIO) -> None:
    for line in lines:
        file.write(line + "\n")


def _create_church(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.create_church(
        s, slug=args.slug, display_name=args.name, time_zone=args.time_zone,
        contact_email=args.contact_email, operator_email=_operator_email(args),
    )  # fmt: skip
    _say(
        f"church: {tid}\nslug: {args.slug}\nstatus: pending\ncontact address: set (every"
        " change to where its gifts go or to its officers is emailed there)",
        file=out,
    )
    return EXIT_OK


def _operator_email(args: argparse.Namespace) -> str | None:
    settings: Settings | None = getattr(args, "settings", None)
    return None if settings is None else settings.operator_email


def _invite_officer(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    done = commands.invite_officer(s, tid, name=args.name, email=args.email)
    at_once = done.effective_at <= s.clock.now()
    _say(
        f"officer: {done.user_id}",
        "takes effect: now (the church's first officer)"
        if at_once
        else f"takes effect: {done.effective_at.isoformat(timespec='minutes')} (72 hours)",
        f"next: they ask for a sign-in link at {_sign_in_address(args, args.slug)}",
        file=out,
    )
    if done.told:
        who = ", ".join("the church's contact address" if t == "contact" else f"officer {t}"
                        for t in done.told)  # fmt: skip
        _say(f"told (an email with a link that cancels it): {who}", file=out)
    else:
        _say("told: nobody (a new church's first officer is not announced)", file=out)
    return EXIT_OK


def _rotate_key(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    left = commands.rotate_seal_key(s, tid, resume=args.resume)
    with tenant_tx(s.pool, tid) as conn:
        current = current_version(conn, tid, DataKeyKind.SEAL)
    behind = 0
    for column in left:
        if column.column.endswith("_key_version"):
            continue  # an index column, not sealed
        old = sum(count for version, count in column.by_version.items() if version != current)
        behind += old
        if old:
            _say(f"left under an older key: {column.table}.{column.column}: {old}", file=out)
    _say(f"seal key version: {current}\nvalues left under older keys: {behind}", file=out)
    return EXIT_OK


def _rotate_index(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    _say(f"index key version: {commands.rotate_index(s, tid)}", file=out)
    return EXIT_OK


def _upgrade_integrity(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    done = upgrade_integrity(s, tid)
    for table, count in sorted(done.sealed.items()):
        _say(f"given a MAC: {table}: {count}", file=out)
    for ref in done.refused:
        _say(f"REFUSED, its older MAC does not check: {ref}", file=out)
    _say(
        "rows trusted as they stand now; sessions and sign-in links end (people sign in again)",
        file=out,
    )
    return EXIT_PROBLEMS if done.refused else EXIT_OK


def _retire_master_key(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    done = retire_master_key(s, args.version, force=args.force)
    if not done.lowest:
        _say("not the lowest version: no link or sign-in ends; remove it when ready", file=out)
        return EXIT_OK
    for c in done.churches:
        _say(
            f"{c.slug}: ends {c.sessions} sessions, {c.sign_in_links} sign-in links,"
            f" {c.stop_links} stop links; open changes: {c.open_changes}",
            file=out,
        )
    for slug in done.told:
        _say(f"{slug}: officers and contact address told", file=out)
    _say("now remove that version from GIVING_MASTER_KEYS and restart", file=out)
    return EXIT_OK


def _recover_integrity(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    done = recover_integrity(s, tid)
    if done.step == "requested":
        _say(
            "requested: every officer and the contact address are told now; run this again"
            f" from {done.ready_at.isoformat() if done.ready_at else ''} to finish",
            file=out,
        )
    else:
        _say(
            f"finished: {done.cancelled} open changes cancelled; records accepted as they"
            f" stand, signed list {done.fingerprint}; everyone told",
            file=out,
        )
    return EXIT_OK


def _rewrap(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    _say(f"keys re-wrapped: {commands.rewrap_keys(s, tid)}", file=out)
    return EXIT_OK


def _verify_audit(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    if args.slug:
        records = [commands.church_by_slug(s, args.slug)]
    else:
        with service_tx(s.pool) as conn:
            ids = s.tenancy.churches_for_mail(conn)
            records = [r for r in (s.tenancy.tenant_by_id(conn, t) for t in ids) if r is not None]
    expect_head = _expected_head(args.expect_head)
    broken = 0
    for record in records:
        check = commands.verify_audit(
            s, record.id, expect_head=expect_head, expect_count=args.expect_count,
            expect_manifest=_expected_head(args.expect_manifest, "--expect-manifest"),
        )  # fmt: skip
        result = check.verification
        state = "ok" if result.ok else f"BROKEN at {result.bad_seq} ({result.problem})"
        if result.ok and check.digest_problem is not None:
            state = f"DIFFERS from the digest: {check.digest_problem}"
        elif result.ok and check.manifest_problem is not None:
            state = f"SIGNED LIST: {check.manifest_problem}"
        broken += not check.ok
        sealed = result.sealed_through or 0
        _say(
            f"{record.slug}: {state}, {result.checked} entries checked,"
            f" keyed MACs right through entry {sealed}",
            file=out,
        )
        if result.head is not None:
            _say(f"head: {result.head.seq}:{result.head.short_hash}", file=out)
        _say(f"sealed entries: {check.sealed}", file=out)
        _say(f"signed list: {check.manifest or 'none'}", file=out)
    return EXIT_PROBLEMS if broken else EXIT_OK


def _expected_head(text: str | None, flag: str = "--expect-head") -> tuple[int, str] | None:
    """``SEQ:HEX`` from a weekly digest (at least the 16 hex digits officer emails show)."""
    if text is None:
        return None
    seq, _, prefix = text.partition(":")
    if not seq.isdigit() or len(prefix) < 16 or any(c not in "0123456789abcdefABCDEF"
                                                    for c in prefix):  # fmt: skip
        raise ConfigError(f"{flag} is NUMBER:FINGERPRINT (16 or more hex digits)")
    return int(seq), prefix


def _list_users(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    tid = commands.church_by_slug(s, args.slug).id
    for user in commands.list_users(s, tid):
        _say(
            f"user {user.id}: {user.status}, roles: {', '.join(user.roles) or 'none'},"
            f" since {user.created_on}",
            file=out,
        )
    return EXIT_OK


def _reset_authenticator(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    """Only after the identity check of the runbook (R4 finding 12); says truthfully who
    was told."""
    if not args.identity_confirmed:
        _say(
            "refused: confirm who is asking first (runbooks/officer-changing.md, 'Before a"
            " reset'), then run this again with --identity-confirmed",
            file=out,
        )
        return EXIT_REFUSED
    tid = commands.church_by_slug(s, args.slug).id
    told = commands.reset_authenticator(s, tid, UserId(parse_id(args.user_id)))
    _say("reset: done; the officer signs in with a new link and sets up a new app", file=out)
    if told:
        _say("told: the church's contact address (an alert and the operator notice)", file=out)
    else:
        _say(
            "NOT told: the church has no contact address on its profile, so nobody else"
            " hears of this reset; ask the church to add one",
            file=out,
        )
    return EXIT_OK


def _print_report(report: JobReport, out: TextIO) -> int:
    if report.locked:
        _say(f"{report.job}: another runner has this job; nothing done", file=out)
        return EXIT_PROBLEMS
    _say(
        f"{report.job}: {'ok' if report.ok else 'FAILED'}, {report.visited} churches,"
        f" {len(report.failed)} failed, {len(report.skipped)} skipped",
        file=out,
    )
    for tenant_id, code in report.failed:
        _say(f"  failed: church {tenant_id}: {code}", file=out)
    if report.service_failed:
        _say(f"  failed: service step: {report.service_failed}", file=out)
    return EXIT_OK if report.ok else EXIT_PROBLEMS


def _run_job(s: Services, name: str, slug: str | None, out: TextIO) -> int:
    only = None if slug is None else commands.church_by_slug(s, slug).id
    if only is not None:  # the operator runs a job for one church by hand (CONFIRM N10)
        commands.record_access(s, only, f"run_job_{name}", ["all"])
    return _print_report(JobRunner(s).run(name, only=only), out)


def _run_scheduler(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    return _run_job(s, "daily_run", args.slug, out)


def _run_one(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    return _run_job(s, args.job, args.slug, out)


def _run_due(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    reports = JobRunner(s).run_due()
    codes = [_print_report(report, out) for report in reports]
    if not reports:
        _say("nothing due", file=out)
    return max(codes, default=EXIT_OK)


def _jobs(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    health = check_health(s)
    for job, state in zip(JOBS, health.jobs, strict=True):
        _say(
            f"{job.name}: every {job.every}, {_CHURCH_WORDS[job.churches]} churches;"
            f" last ok {state.last_ok_at or 'never'}{' (OVERDUE)' if state.overdue else ''}",
            file=out,
        )
    return EXIT_OK


def _checks(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    """Every church on its own (fix B item 5; R4 finding 9): one church's error is printed
    as that church's line and the rest are still checked."""
    problems = 0
    with service_tx(s.pool) as conn:
        churches = [
            r
            for r in (
                s.tenancy.tenant_by_id(conn, t)
                for t in s.tenancy.churches_for_jobs(conn, charging=False)
            )
            if r is not None
        ]
    for record in churches:
        try:
            # Fix A item 3: the access is written to the church's record first; if that
            # cannot be written, the church is not checked unrecorded.
            commands.record_checks(s, record.id)
            report = s.reconciler.run_self_check(record.id)
            with tenant_tx(s.pool, record.id) as conn:
                aside = stuck_items.set_aside_items(conn)
        except Exception as exc:  # noqa: BLE001 - R2: one church never hides the others
            _say(f"{record.slug}: ERROR {error_code(exc)} (the check could not run)", file=out)
            problems += 1
            continue
        codes = sorted({f.code.value for f in report.findings})
        _say(
            f"{record.slug}: {len(report.findings)} findings {codes}, {len(aside)} items set aside",
            file=out,
        )
        problems += bool(report.findings or aside)
    health = check_health(s)
    for name in health.failing_jobs:
        _say(f"job failing: {name} (run-job {name} names each church)", file=out)
    for name in health.overdue_jobs:
        _say(f"job overdue: {name}", file=out)
    if health.oldest_waiting_since is not None:
        _say(
            f"oldest item waiting: since {health.oldest_waiting_since}"
            f" (church {health.oldest_waiting_church})",
            file=out,
        )
    return EXIT_PROBLEMS if problems or health.overdue_jobs or health.failing_jobs else EXIT_OK


def _unmatched(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    """Hardening fix A item 4: the payments a church's steward must explain, so the operator
    can point the church to them. Recorded in the church's log; never an amount or a giver;
    the operator decides nothing (only the steward does, or the processor's refund)."""
    tid = commands.church_by_slug(s, args.slug).id
    waiting = commands.unmatched_payments(s, tid)
    for seen, reason, payout in waiting:
        where = f"deposit {payout}" if payout else "not in a deposit yet"
        _say(f"seen {seen:%Y-%m-%d}: {reason}; {where}", file=out)
    _say(f"{args.slug}: {len(waiting)} payments waiting for the steward", file=out)
    return EXIT_PROBLEMS if waiting else EXIT_OK


def _status(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    state = switches.status(s)
    service = state.service
    _say(
        f"service: giving {'OFF' if service.all_giving_off else 'on'},"
        f" recurring {'OFF' if service.recurring_runs_off else 'on'},"
        f" mail {'OFF' if service.outgoing_mail_off else 'on'}",
        file=out,
    )
    for church in state.churches:
        _say(
            f"{church.slug} ({church.status.value}):"
            f" giving {'on' if church.giving_enabled else 'OFF'},"
            f" recurring {'OFF' if church.recurring_paused else 'on'},"
            f" mail {'OFF' if church.mail_paused else 'on'}",
            file=out,
        )
    return EXIT_OK


def _health(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    """``ready`` means the database, the migrations **and** the jobs (``ops.health``)."""
    health = check_health(s)
    _say(
        f"ready: {'yes' if health.ready else 'NO'}\ndatabase: {'ok' if health.database else 'DOWN'}"
        f"\nmigrations: {'current' if health.migrations_current else 'NOT CURRENT'}",
        file=out,
    )
    _say(f"failing jobs: {', '.join(health.failing_jobs) or 'none'}", file=out)
    _say(f"overdue jobs: {', '.join(health.overdue_jobs) or 'none'}", file=out)
    _say(f"oldest item waiting: {health.oldest_waiting_since or 'none'}", file=out)
    return EXIT_OK if health.ready else EXIT_PROBLEMS


def _switch(s: Services, args: argparse.Namespace, out: TextIO) -> int:
    name, off = switches.SwitchName(args.name), args.state == "off"
    at = s.clock.now()
    if args.scope == "global":
        change = switches.set_global(s, name, off=off, reason=SwitchReason(args.reason), at=at)
        _say(
            f"{change.switch.value}: {'OFF' if off else 'on'};"
            f" recorded in {len(change.audited)} churches' logs",
            file=out,
        )
        for tenant_id in change.failed:
            _say(f"  NOT recorded: church {tenant_id}", file=out)
        return EXIT_PROBLEMS if change.failed else EXIT_OK
    tid = commands.church_by_slug(s, args.slug).id
    switches.set_church(s, tid, name, off=off, at=at)
    _say(f"{args.slug}: {name.value} {'OFF' if off else 'on'}; officers told", file=out)
    return EXIT_OK


_IN_SERVE_WHEN_PRACTISING: Final = frozenset({"run-due", "run-job", "run-scheduler", "checks"})
"""Commands that ask the processor: in practice mode it lives in the web process (ops.trial)."""

_RECORDED_EVERYWHERE: Final = frozenset({"backup", "restore-check"})

_NO_SERVICES: Final[
    Mapping[
        str,
        Callable[[Settings, Mapping[str, str] | None, argparse.Namespace, TextIO, Clock], int],
    ]
] = {
    "backup": _backup,
    "restore": _restore,
    "restore-check": _restore_check,
    "confirm-master-key": _confirm_master_key,
}

_COMMANDS: Final[Mapping[str, Callable[[Services, argparse.Namespace, TextIO], int]]] = {
    "create-church": _create_church,
    "invite-officer": _invite_officer,
    "rotate-key": _rotate_key,
    "rotate-index-key": _rotate_index,
    "rewrap-keys": _rewrap,
    "upgrade-integrity": _upgrade_integrity,
    "recover-integrity": _recover_integrity,
    "retire-master-key": _retire_master_key,
    "verify-audit": _verify_audit,
    "list-users": _list_users,
    "reset-authenticator": _reset_authenticator,
    "run-scheduler": _run_scheduler,
    "run-job": _run_one,
    "run-due": _run_due,
    "jobs": _jobs,
    "checks": _checks,
    "unmatched": _unmatched,
    "status": _status,
    "health": _health,
    "switch": _switch,
}


def run() -> None:  # pragma: no cover - the process entry point; main() is what is tested
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    sys.exit(main())
