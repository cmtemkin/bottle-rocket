"""The `nanit` command-line tool.

One small function per command. Every command that talks to Nanit builds its service with
``NanitService(config)`` (looked up in this module, so tests can swap it) and runs under a
single ``asyncio.run``. Errors end up in ``main``, which turns each into a short message and
an exit code: 1 for Nanit/network problems, 2 for input the person can fix.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import inspect
import json
import logging
import sys
import traceback
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

from . import auth, export, phrases, summary
from .config import Config, load_config
from .errors import AuthError, NanitError, ParseError, WriteRejected
from .models import (
    DIAPER_TO_NANIT,
    NANIT_TO_DIAPER,
    TEST_NOTE,
    TYPE_BOTTLE,
    TYPE_DIAPER,
    TYPE_NURSING,
    TYPE_PUMPING,
    BottleFeed,
    DiaperChange,
    Entry,
    Nursing,
    Pumping,
    WireRequest,
    WriteRequest,
    WriteResult,
    note_for,
)
from .parser import MAX_NURSING_SIDE_S, parse_command
from .service import RAW_METHODS, NanitService
from .stores import open_store
from .timeparse import parse_date_bound, parse_since, parse_when
from .units import format_amount, format_duration, parse_amount, parse_duration

LOG_TYPES = {
    "bottle": {TYPE_BOTTLE},
    "nursing": {TYPE_NURSING},
    "diaper": {TYPE_DIAPER},
    "pumping": {TYPE_PUMPING},
    "sleep": set(phrases.SLEEP_TYPES),
}

AMOUNT_TOLERANCE_ML = 0.5
DURATION_TOLERANCE_S = 1.5


def _now(tz: tzinfo) -> datetime:
    """The current moment in ``tz``. The one clock the CLI reads (tests replace it)."""
    return datetime.now(tz)


# --- Small helpers ---------------------------------------------------------------------------


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _local(dt: datetime | None, tz: tzinfo) -> str:
    """"2026-12-05 4:52 PM EST", or "unknown"."""
    if dt is None:
        return "unknown"
    local = dt.astimezone(tz)
    return f"{local:%Y-%m-%d} {phrases.clock_time(local, tz)} {local:%Z}"


def _expiry(dt: datetime | None, tz: tzinfo) -> str:
    return "expiry unknown" if dt is None else _local(dt, tz)


_note = note_for  # --test marks the entry so it is easy to find and delete in the app


def _at(args: argparse.Namespace, now: datetime, tz: tzinfo) -> datetime | None:
    """The --at time, or None when it was not given."""
    return parse_when(args.at, now, tz) if args.at else None


def _print_wire(wire: WireRequest) -> None:
    print(f"{wire.method} {wire.path}")
    if wire.json is not None:
        print(json.dumps(wire.json, indent=2, ensure_ascii=False))


# --- Session commands (no service) ----------------------------------------------------------


def cmd_login(args: argparse.Namespace, config: Config, now: datetime) -> int:
    email = config.email or input("Nanit email: ").strip()
    if not email:
        raise ValueError("An email is needed. Set NANIT_EMAIL or type it when asked.")
    password = getpass.getpass("Nanit password: ")  # never an argument or environment variable

    def get_mfa_code() -> str:
        return input("MFA code from Nanit: ").strip()

    info = asyncio.run(auth.login(config, email, password, get_mfa_code))
    tz = config.tz
    print(f"Logged in as {info.email or email}")
    print(f"Session stored in: {info.location}")
    print(f"Access token expires:  {_expiry(info.access_expires_at, tz)}")
    print(f"Refresh token expires: {_expiry(info.refresh_expires_at, tz)}")
    return 0


def cmd_status(args: argparse.Namespace, config: Config, now: datetime) -> int:
    info = asyncio.run(auth.session_info(config))
    if info is None:
        _err("Not logged in. Run: nanit login")
        return 1
    tz = config.tz
    logged_in = "unknown"
    if info.logged_in_at is not None:
        logged_in = f"{_local(info.logged_in_at, tz)} ({phrases.time_ago(info.logged_in_at, now)})"
    refreshed = "never"
    if info.refreshed_at is not None:
        refreshed = f"{_local(info.refreshed_at, tz)} ({phrases.time_ago(info.refreshed_at, now)})"
    print(f"Email:                 {info.email or 'unknown'}")
    print(f"Session stored in:     {info.location}")
    print(f"Logged in:             {logged_in}")
    print(f"Last refresh:          {refreshed}")
    print(f"Access token expires:  {_expiry(info.access_expires_at, tz)}")
    print(f"Refresh token expires: {_expiry(info.refresh_expires_at, tz)}")
    return 0


def cmd_logout(args: argparse.Namespace, config: Config, now: datetime) -> int:
    where = open_store(config).label
    if asyncio.run(auth.logout(config)):
        print(f"Logged out. Deleted the session in {where}")
    else:
        print(f"No session in {where}; nothing to delete.")
    return 0


# --- Reads ---------------------------------------------------------------------------------


async def cmd_babies(args: argparse.Namespace, config: Config, now: datetime) -> int:
    async with NanitService(config) as service:
        babies = await service.babies()
    for baby in babies:
        born = baby.birth_date.isoformat() if baby.birth_date else "unknown"
        print(f"{baby.name}  uid: {baby.uid}  born: {born}")
    if not babies:
        print("No babies on this account.")
    return 0


def _parse_until(text: str, now: datetime, tz: tzinfo) -> datetime:
    """A time like parse_when reads it, or a date (then the end of that day)."""
    try:
        return parse_when(text, now, tz)
    except ValueError as when_error:
        try:
            return parse_date_bound(text, tz, end=True, now=now)
        except ValueError:
            raise when_error from None


async def cmd_logs(args: argparse.Namespace, config: Config, now: datetime) -> int:
    tz = config.tz
    start = parse_since(args.since, now, tz)
    end = _parse_until(args.until, now, tz) if args.until else now
    async with NanitService(config) as service:
        entries = await service.entries(start, end)
    if args.type != "all":
        entries = [e for e in entries if e.type in LOG_TYPES[args.type]]
    if args.raw:
        print(json.dumps([e.raw for e in entries], indent=2, ensure_ascii=False, default=str))
    elif args.json:
        print(export.to_json(entries, tz))
    else:
        for entry in entries:
            print(phrases.entry_line(entry, tz, config.units))
        print(f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'}")
    return 0


async def cmd_summary(args: argparse.Namespace, config: Config, now: datetime) -> int:
    async with NanitService(config) as service:
        result = await summary.get_summary(service, config, now=now)
    print(result.text)
    return 0


async def cmd_export(args: argparse.Namespace, config: Config, now: datetime) -> int:
    tz = config.tz
    start = parse_date_bound(args.date_from, tz, now=now)
    end = parse_date_bound(args.date_to, tz, end=True, now=now)
    if end < start:
        raise ValueError("--to is before --from.")
    async with NanitService(config) as service:
        entries = await service.entries(start, end)
    text = export.to_csv(entries, tz) if args.format == "csv" else export.to_json(entries, tz)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", newline="")
        _err(f"Wrote {len(entries)} {'entry' if len(entries) == 1 else 'entries'} to {args.out}")
    else:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


# --- Writes --------------------------------------------------------------------------------


def _differences(request: WriteRequest, entry: Entry) -> list[str]:
    """What Nanit stored that is not what was asked for, one line each (empty when it matches)."""
    found: list[str] = []
    if isinstance(request, BottleFeed):
        got = entry.feed_amount_ml
        if got is None or abs(got - request.amount_ml) > AMOUNT_TOLERANCE_ML:
            asked_text = format_amount(request.amount_ml, request.unit)
            got_text = "no amount" if got is None else format_amount(got, request.unit)
            found.append(f"amount: asked for {asked_text}, Nanit has {got_text}")
    elif isinstance(request, DiaperChange):
        wanted = DIAPER_TO_NANIT[request.kind]
        if entry.change_type != wanted:
            got_kind = NANIT_TO_DIAPER.get(entry.change_type or "", entry.change_type or "none")
            found.append(f"diaper kind: asked for {request.kind}, Nanit has {got_kind}")
    elif isinstance(request, Nursing):
        for side, asked, got in (
            ("left", request.left_duration_s, entry.left_duration_s),
            ("right", request.right_duration_s, entry.right_duration_s),
        ):
            if abs((asked or 0) - (got or 0)) > DURATION_TOLERANCE_S:
                found.append(
                    f"{side} duration: asked for {format_duration(asked) if asked else 'none'}, "
                    f"Nanit has {format_duration(got) if got else 'none'}"
                )
    elif isinstance(request, Pumping):
        for what, asked, got, tolerance in (
            ("duration", request.duration_s, entry.duration_s, DURATION_TOLERANCE_S),
            ("left amount", request.left_amount_ml, entry.left_amount_ml, AMOUNT_TOLERANCE_ML),
            ("right amount", request.right_amount_ml, entry.right_amount_ml, AMOUNT_TOLERANCE_ML),
        ):
            if abs((asked or 0) - (got or 0)) > tolerance:
                found.append(f"{what}: asked for {asked or 'none'}, Nanit has {got or 'none'}")
    # The milk type is written into the comment, so a longer comment is fine; a note that is
    # missing from it is not.
    if request.note and request.note not in (entry.comment or ""):
        found.append(f"note: asked for {request.note!r}, Nanit has {entry.comment!r}")
    return found


# Exit code when Nanit accepted a write but what it stored could not be confirmed.
EXIT_CHECK_ENTRY = 3


def _report_log(result: WriteResult, request: WriteRequest, config: Config, now: datetime) -> int:
    """Print what happened. Returns the exit code: 3 when the stored entry needs a look."""
    dry = result.dry_run
    print(phrases.confirmation(request, config.tz, dry_run=dry, now=now))
    if result.entry_uid:
        print(f"id: {result.entry_uid}")
    if dry:
        print("DRY RUN: nothing was sent to Nanit.")
        if result.wire is not None:
            print("This is the request that would be sent:")
            _print_wire(result.wire)
        return 0
    if result.entry is None:
        _err(
            "WARNING: Nanit accepted the entry but it could not be read back. "
            "Check the Nanit app to see what was stored."
        )
        return EXIT_CHECK_ENTRY
    differences = _differences(request, result.entry)
    if differences:
        _err("WARNING: Nanit stored something different from what was asked:")
        for line in differences:
            _err(f"  {line}")
        _err(f"Check the entry in the Nanit app (id: {result.entry.uid}).")
        return EXIT_CHECK_ENTRY
    return 0


async def _send_log(
    request: WriteRequest, args: argparse.Namespace, config: Config, now: datetime
) -> int:
    async with NanitService(config) as service:
        result = await service.log(request, dry_run=args.dry_run)
    return _report_log(result, request, config, now)


async def cmd_log_bottle(args: argparse.Namespace, config: Config, now: datetime) -> int:
    ml, unit = parse_amount(args.amount)
    at = _at(args, now, config.tz) or now
    request = BottleFeed(
        at=at, amount_ml=ml, unit=unit, milk=args.milk, note=_note(args.note, args.test)
    )
    return await _send_log(request, args, config, now)


async def cmd_log_nurse(args: argparse.Namespace, config: Config, now: datetime) -> int:
    left = right = None
    if args.duration:
        seconds = parse_duration(args.duration)
        per_side = seconds / 2 if args.side == "both" else seconds
        if per_side > MAX_NURSING_SIDE_S:
            raise ValueError("That nursing duration is over 2 hours a side. Please check it.")
        if per_side < 1:
            raise ValueError("That nursing duration is too short. Please check it.")
        if args.side == "both":
            left = right = seconds / 2
        elif args.side == "left":
            left = seconds
        else:
            right = seconds
    at = _at(args, now, config.tz)
    total = (left or 0) + (right or 0)
    if at is None:  # same rule as the spoken parser: it was logged after the feed
        # Subtracted in UTC: local arithmetic would be an hour off across a clock change.
        at = (now.astimezone(UTC) - timedelta(seconds=total)).astimezone(config.tz)
    elif at + timedelta(seconds=total) > now + timedelta(minutes=2):
        raise ValueError("That session would end in the future. --at is when it started.")
    request = Nursing(
        at=at,
        left_duration_s=left,
        right_duration_s=right,
        side=args.side,
        note=_note(args.note, args.test),
    )
    return await _send_log(request, args, config, now)


async def cmd_log_pump(args: argparse.Namespace, config: Config, now: datetime) -> int:
    seconds = parse_duration(args.duration) if args.duration else None
    left = parse_amount(args.left) if args.left else None
    right = parse_amount(args.right) if args.right else None
    if not (seconds or left or right):
        raise ValueError("Give --duration, --left or --right: Nanit needs at least one.")
    at = _at(args, now, config.tz)
    if at is None:  # logged afterwards, so it began this long ago
        at = (now.astimezone(UTC) - timedelta(seconds=seconds or 0)).astimezone(config.tz)
    request = Pumping(
        at=at,
        duration_s=seconds,
        left_amount_ml=left[0] if left else None,
        right_amount_ml=right[0] if right else None,
        unit=(left or right or (0, config.units))[1],
        note=_note(args.note, args.test),
    )
    return await _send_log(request, args, config, now)


async def cmd_log_diaper(args: argparse.Namespace, config: Config, now: datetime) -> int:
    at = _at(args, now, config.tz) or now
    request = DiaperChange(at=at, kind=args.kind, note=_note(args.note, args.test))
    return await _send_log(request, args, config, now)


async def cmd_say(args: argparse.Namespace, config: Config, now: datetime) -> int:
    request = parse_command(args.text, now, config.tz)
    if args.test:
        request = replace(request, note=_note(request.note, True))
    return await _send_log(request, args, config, now)


async def cmd_delete(args: argparse.Namespace, config: Config, now: datetime) -> int:
    async with NanitService(config) as service:
        result = await service.delete(args.entry_id, dry_run=args.dry_run)
    print(phrases.deletion(result, config.tz, config.units, now=now))
    if result.entry_uid:
        print(f"id: {result.entry_uid}")
    if result.dry_run:
        print("DRY RUN: nothing was sent to Nanit.")
        if result.wire is not None:
            print("This is the request that would be sent:")
            _print_wire(result.wire)
    return 0


# --- Discovery -----------------------------------------------------------------------------


async def cmd_api(args: argparse.Namespace, config: Config, now: datetime) -> int:
    method = args.method.upper()
    if method not in RAW_METHODS:
        raise ValueError(f"Method must be one of {', '.join(sorted(RAW_METHODS))}")
    body = None
    if args.json is not None:
        try:
            body = json.loads(args.json)
        except ValueError as exc:
            raise ValueError(f"--json is not valid JSON: {exc}") from None
        if not isinstance(body, dict):
            raise ValueError("--json must be a JSON object, like '{\"a\": 1}'.")
    async with NanitService(config) as service:
        path = args.path
        if method != "GET" and not args.yes:
            if "{baby}" in path:
                path = path.replace("{baby}", (await service.baby()).uid)
            if body is not None:
                print(json.dumps(body, indent=2, ensure_ascii=False))
            answer = input(f"Send {method} {path} to Nanit? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                print("Cancelled. Nothing was sent.")
                return 1
        status, text = await service.raw_request(method, path, body)
    print(f"HTTP {status}")
    try:
        print(json.dumps(json.loads(text), indent=2, ensure_ascii=False))
    except ValueError:
        print(text if text else "(empty body)")
    return 0 if status < 400 else 1


# --- Servers (imported late: they pull in fastapi/mcp, which no other command needs) ----------


def cmd_serve(args: argparse.Namespace, config: Config, now: datetime) -> int:
    from .server import run

    run(config, args.host, args.port)
    return 0


def cmd_mcp(args: argparse.Namespace, config: Config, now: datetime) -> int:
    from .mcp_server import run

    run(config)
    return 0


# --- Argument parsing ----------------------------------------------------------------------

DESCRIPTION = """\
Read and write your baby's Nanit care logs (bottles, nursing, diapers).

The Nanit API is unofficial and can change. Use --dry-run to see exactly what
would be sent, and `nanit api` to try requests by hand.
"""


def build_parser() -> argparse.ArgumentParser:
    # -v works before or after the command name. Subparsers use SUPPRESS so that they do not
    # reset a -v given before the command.
    top_v = argparse.ArgumentParser(add_help=False)
    top_v.add_argument("-v", "--verbose", action="store_true", help="log INFO lines to stderr")
    sub_v = argparse.ArgumentParser(add_help=False)
    sub_v.add_argument(
        "-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )

    parser = argparse.ArgumentParser(
        prog="nanit",
        description=DESCRIPTION,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[top_v],
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(group, name: str, help: str, **kw) -> argparse.ArgumentParser:
        return group.add_parser(
            name, help=help, description=help, parents=[sub_v], allow_abbrev=False, **kw
        )

    add(commands, "login", "sign in to Nanit (asks for the password)").set_defaults(func=cmd_login)
    add(commands, "status", "show the stored session (no network)").set_defaults(func=cmd_status)
    add(commands, "logout", "delete the stored session").set_defaults(func=cmd_logout)
    add(commands, "babies", "list the babies on the account").set_defaults(func=cmd_babies)

    p = add(commands, "logs", "list care log entries, oldest first")
    p.add_argument("--since", default="24h", help="start: 24h, 90m, 7d, 2w or a date (default 24h)")
    p.add_argument("--until", help="end: a time like '10 min ago' or a date (default now)")
    p.add_argument("--type", default="all", choices=[*LOG_TYPES, "all"], help="only this type")
    shape = p.add_mutually_exclusive_group()
    shape.add_argument("--json", action="store_true", help="print entries as JSON")
    shape.add_argument("--raw", action="store_true", help="print Nanit's rows untouched")
    p.set_defaults(func=cmd_logs)

    add(commands, "summary", "the last day in a few sentences").set_defaults(func=cmd_summary)

    p = add(commands, "export", "export entries between two dates")
    p.add_argument("--from", dest="date_from", required=True, metavar="DATE", help="first day")
    p.add_argument("--to", dest="date_to", required=True, metavar="DATE", help="last day")
    p.add_argument("--format", choices=["csv", "json"], default="csv")
    p.add_argument("--out", metavar="FILE", help="write here instead of stdout")
    p.set_defaults(func=cmd_export)

    # `nanit log ...` and `nanit say ...` share these options.
    write_opts = argparse.ArgumentParser(add_help=False)
    write_opts.add_argument("--at", metavar="WHEN", help="'10 min ago', '4:52 pm' (default now)")
    write_opts.add_argument("--note", help="a note stored with the entry")
    write_opts.add_argument("--test", action="store_true", help=f"mark the entry as {TEST_NOTE!r}")
    write_opts.add_argument(
        "--dry-run", action="store_true", help="show the request, send nothing"
    )

    log = add(commands, "log", "log a bottle, nursing session, diaper or pumping")
    kinds = log.add_subparsers(dest="log_kind", metavar="KIND", required=True)

    p = kinds.add_parser(
        "bottle", help="log a bottle", parents=[write_opts, sub_v], allow_abbrev=False
    )
    p.add_argument("--amount", required=True, help="for example 3oz or 90ml")
    p.add_argument("--type", dest="milk", choices=["breastmilk", "formula"], help="kind of milk")
    p.set_defaults(func=cmd_log_bottle)

    p = kinds.add_parser(
        "nurse", help="log nursing", parents=[write_opts, sub_v], allow_abbrev=False
    )
    p.add_argument("--side", required=True, choices=["left", "right", "both"])
    p.add_argument("--duration", help="for example 15m (split evenly with --side both)")
    p.set_defaults(func=cmd_log_nurse)

    p = kinds.add_parser(
        "diaper", help="log a diaper", parents=[write_opts, sub_v], allow_abbrev=False
    )
    p.add_argument("--kind", required=True, choices=["wet", "dirty", "both", "dry"])
    p.set_defaults(func=cmd_log_diaper)

    p = kinds.add_parser(
        "pump", help="log pumping", parents=[write_opts, sub_v], allow_abbrev=False
    )
    p.add_argument("--duration", help="for example 15m")
    p.add_argument("--left", help="amount from the left, for example 1oz or 30ml")
    p.add_argument("--right", help="amount from the right")
    p.set_defaults(func=cmd_log_pump)

    p = add(commands, "say", "log one sentence, like 'bottle 3 ounces 10 minutes ago'")
    p.add_argument("text", help="the sentence")
    p.add_argument("--test", action="store_true", help=f"mark the entry as {TEST_NOTE!r}")
    p.add_argument("--dry-run", action="store_true", help="show the request, send nothing")
    p.set_defaults(func=cmd_say)

    p = add(commands, "delete", "delete an entry by id (see `nanit logs`)")
    p.add_argument("entry_id", metavar="ENTRY_ID")
    p.add_argument("--dry-run", action="store_true", help="look the entry up, delete nothing")
    p.set_defaults(func=cmd_delete)

    p = add(commands, "api", "send a raw request to Nanit (to work out the write endpoints)")
    p.add_argument("method", metavar="METHOD", help="GET, POST, PUT, PATCH or DELETE")
    p.add_argument("path", metavar="PATH", help="for example /babies/{baby}/calendar")
    p.add_argument("--json", metavar="BODY", help="request body: a JSON object")
    p.add_argument("--yes", action="store_true", help="do not ask before a non-GET request")
    p.set_defaults(func=cmd_api)

    p = add(commands, "serve", "run the HTTP endpoint")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    add(commands, "mcp", "run the MCP server (stdio)").set_defaults(func=cmd_mcp)
    return parser


# --- main ----------------------------------------------------------------------------------


def _setup_logging(verbose: bool, long_running: bool = False) -> None:
    """Send the nanit_logger lines to stderr. Safe to call again: it replaces its own handler.

    The servers (``serve``, ``mcp``) always log INFO with timestamps, so token refreshes and
    each logged sentence can be looked up later. stderr only: with MCP, stdout is the protocol.
    """
    logger = logging.getLogger("nanit_logger")
    for handler in list(logger.handlers):
        if getattr(handler, "_nanit_cli", False):
            logger.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler._nanit_cli = True  # type: ignore[attr-defined]
    fmt = "%(asctime)s %(levelname)s %(message)s" if long_running else "%(levelname)s %(message)s"
    handler.setFormatter(logging.Formatter(fmt))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO if verbose or long_running else logging.WARNING)
    logger.propagate = False  # the servers also configure the root logger: avoid double lines


def _fail(exc: BaseException, command: str, verbose: bool) -> int:
    """Print one error without a traceback (unless -v) and return the exit code."""
    if verbose:
        traceback.print_exception(exc, file=sys.stderr)
    if isinstance(exc, ParseError | ValueError):
        _err(f"error: {exc}")
        return 2
    if isinstance(exc, WriteRejected):
        _err(f"error: {exc}")
        _err(f"HTTP status: {exc.status}")
        _err(f"Nanit said: {exc.detail}" if exc.detail else "Nanit said: (nothing)")
        return 1
    if isinstance(exc, AuthError):
        text = str(exc)
        if command != "login" and "nanit login" not in text:
            text += " Run: nanit login"
        _err(f"error: {text}")
        return 1
    _err(f"error: {exc}")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit_:  # argparse exits on --help (0) and on bad usage (2)
        return exit_.code if isinstance(exit_.code, int) else 2
    verbose = args.verbose
    _setup_logging(verbose, long_running=args.command in ("serve", "mcp"))
    try:
        config = load_config()
        now = _now(config.tz)
        result = args.func(args, config, now)
        if inspect.iscoroutine(result):
            result = asyncio.run(result)
        return result or 0
    except KeyboardInterrupt:
        _err("Cancelled.")
        return 130
    except (NanitError, ValueError) as exc:
        return _fail(exc, args.command, verbose)
    except OSError as exc:
        if verbose:
            traceback.print_exc()
        _err(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
