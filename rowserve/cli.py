"""Command line interface for rowserve."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from typing import Any, Dict, List, Optional, Tuple

from rowserve import __version__
from rowserve.errors import InputError, RowServeError
from rowserve.files import read_text_file, read_token_file
from rowserve.jsonutil import loads_strict, pretty_json
from rowserve.render import (
    render_batch,
    render_entry_line,
    render_list,
    render_stats,
    render_value,
)
from rowserve.server import create_server
from rowserve.store import Store, extract_ops, init_db, validate_limit, validate_ttl

_INT_RE = re.compile(r"^-?[0-9]+$")
COMMANDS = ("init", "get", "put", "delete", "list", "batch", "stats", "token", "serve")


def _extract_json(argv: List[str]) -> Tuple[bool, List[str]]:
    json_mode = False
    cleaned: List[str] = []
    literal = False
    for token in argv:
        if token == "--" and not literal:
            literal = True
            cleaned.append(token)
            continue
        if not literal and token == "--json":
            json_mode = True
            continue
        cleaned.append(token)
    return json_mode, cleaned


def _parse_int(text: str, message: str) -> int:
    if not isinstance(text, str) or not _INT_RE.match(text):
        raise InputError(message)
    return int(text, 10)


def _parse_ttl(text: Optional[str]) -> Optional[int]:
    if text is None:
        return None
    value = _parse_int(text, "ttl must be a positive integer")
    try:
        return validate_ttl(value)
    except InputError:
        raise InputError("ttl must be a positive integer") from None


def _parse_limit(text: str) -> int:
    message = "limit must be an integer between 1 and 1000"
    value = _parse_int(text, message)
    try:
        return validate_limit(value)
    except InputError:
        raise InputError(message) from None


def _parse_port(text: str) -> int:
    message = "port must be an integer between 0 and 65535"
    value = _parse_int(text, message)
    if value < 0 or value > 65535:
        raise InputError(message)
    return value


def _parse_rate_limit(text: str) -> int:
    message = "rate limit must be a non-negative integer"
    value = _parse_int(text, message)
    if value < 0:
        raise InputError(message)
    return value


def _parse_rate_window(text: str) -> int:
    message = "rate window must be a positive integer"
    value = _parse_int(text, message)
    if value < 1:
        raise InputError(message)
    return value


def _emit_json(payload: Any) -> None:
    sys.stdout.write(pretty_json(payload) + "\n")


def _with_ok(entry: Dict[str, Any]) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"ok": True}
    payload.update(entry)
    return payload


def _parse_json_value(text: str) -> Any:
    try:
        return loads_strict(text)
    except ValueError as exc:
        raise InputError("invalid JSON value: {}".format(exc)) from None


def _load_batch_body(path: str) -> Any:
    if path == "-":
        text = sys.stdin.read()
    else:
        text = read_text_file(path)
    try:
        return loads_strict(text)
    except ValueError as exc:
        raise InputError("invalid JSON: {}".format(exc)) from None


def _cmd_init(args: argparse.Namespace, json_mode: bool) -> int:
    target = init_db(args.db)
    if json_mode:
        _emit_json({"ok": True, "database": str(target)})
    else:
        sys.stdout.write("initialized {}\n".format(target))
    return 0


def _cmd_get(args: argparse.Namespace, json_mode: bool) -> int:
    with Store(args.db) as store:
        entry = store.get(args.key)
    if entry is None:
        sys.stderr.write("rowserve: key not found: {}\n".format(args.key))
        return 1
    if json_mode:
        _emit_json(_with_ok(entry))
    else:
        sys.stdout.write(render_value(entry["value"]) + "\n")
    return 0


def _cmd_put(args: argparse.Namespace, json_mode: bool) -> int:
    ttl = _parse_ttl(args.ttl)
    value = _parse_json_value(args.value)
    with Store(args.db) as store:
        entry = store.put(args.key, value, ttl)
    if json_mode:
        _emit_json(_with_ok(entry))
    else:
        sys.stdout.write(render_entry_line(entry) + "\n")
    return 0


def _cmd_delete(args: argparse.Namespace, json_mode: bool) -> int:
    with Store(args.db) as store:
        deleted = store.delete(args.key)
    if not deleted:
        sys.stderr.write("rowserve: key not found: {}\n".format(args.key))
        return 1
    if json_mode:
        _emit_json({"ok": True, "deleted": True, "key": args.key})
    else:
        sys.stdout.write("deleted {}\n".format(args.key))
    return 0


def _cmd_list(args: argparse.Namespace, json_mode: bool) -> int:
    limit = _parse_limit(args.limit)
    with Store(args.db) as store:
        entries = store.list(args.prefix, limit)
    if json_mode:
        _emit_json({"ok": True, "count": len(entries), "entries": entries})
    else:
        sys.stdout.write(render_list(entries))
    return 0


def _cmd_batch(args: argparse.Namespace, json_mode: bool) -> int:
    body = _load_batch_body(args.file)
    ops = extract_ops(body)
    with Store(args.db) as store:
        result = store.batch(ops)
    payload = {
        "ok": result["missing"] == 0,
        "count": result["count"],
        "results": result["results"],
        "missing": result["missing"],
    }
    if json_mode:
        _emit_json(payload)
    else:
        sys.stdout.write(render_batch(result))
    return 0 if result["missing"] == 0 else 1


def _cmd_stats(args: argparse.Namespace, json_mode: bool) -> int:
    with Store(args.db) as store:
        stats = store.stats()
    if json_mode:
        payload: Dict[str, Any] = {"ok": True}
        payload.update(stats)
        _emit_json(payload)
    else:
        sys.stdout.write(render_stats(stats))
    return 0


def _cmd_token(args: argparse.Namespace, json_mode: bool) -> int:
    token = secrets.token_hex(32)
    if json_mode:
        _emit_json({"ok": True, "token": token})
    else:
        sys.stdout.write(token + "\n")
    return 0


def _cmd_serve(args: argparse.Namespace, json_mode: bool) -> int:
    port = _parse_port(args.port)
    rate_limit = _parse_rate_limit(args.rate_limit)
    rate_window = _parse_rate_window(args.rate_window)
    token: Optional[str]
    if args.no_auth:
        if args.token_file:
            raise InputError("--no-auth cannot be combined with --token-file")
        token = None
    elif args.token_file:
        token = read_token_file(args.token_file)
    else:
        env_token = os.environ.get("ROWSERVE_TOKEN", "")
        token = env_token.strip() or None
    server = create_server(
        args.db,
        host=args.host,
        port=port,
        token=token,
        no_auth=args.no_auth,
        rate_limit=rate_limit,
        rate_window=rate_window,
    )
    host = args.host
    display = "[{}]".format(host) if ":" in host else host
    actual_port = server.server_address[1]
    sys.stdout.write("rowserve listening on http://{}:{}\n".format(display, actual_port))
    sys.stdout.flush()
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rowserve",
        description=(
            "Embedded SQLite-backed JSON key-value store with TTL, atomic batch "
            "writes, bearer auth, rate limits and an HTTP API."
        ),
    )
    parser.add_argument("--version", action="version", version="rowserve {}".format(__version__))
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    init_parser = subparsers.add_parser("init", help="create or upgrade a database file")
    init_parser.add_argument("db", help="SQLite database file")

    get_parser = subparsers.add_parser("get", help="read one key and print its JSON value")
    get_parser.add_argument("db", help="SQLite database file")
    get_parser.add_argument("key", help="key name")

    put_parser = subparsers.add_parser("put", help="write one key with a JSON value")
    put_parser.add_argument("db", help="SQLite database file")
    put_parser.add_argument("key", help="key name")
    put_parser.add_argument("value", help="value as JSON text")
    put_parser.add_argument("--ttl", default=None, help="expiry in seconds (positive integer)")

    delete_parser = subparsers.add_parser("delete", help="remove one key")
    delete_parser.add_argument("db", help="SQLite database file")
    delete_parser.add_argument("key", help="key name")

    list_parser = subparsers.add_parser("list", help="list live keys in sorted order")
    list_parser.add_argument("db", help="SQLite database file")
    list_parser.add_argument("--prefix", default="", help="only keys starting with this prefix")
    list_parser.add_argument("--limit", default="100", help="maximum keys to show (1-1000)")

    batch_parser = subparsers.add_parser("batch", help="apply a batch JSON file atomically")
    batch_parser.add_argument("db", help="SQLite database file")
    batch_parser.add_argument("file", help="batch JSON file, or - for standard input")

    stats_parser = subparsers.add_parser("stats", help="show live key counts and sizes")
    stats_parser.add_argument("db", help="SQLite database file")

    subparsers.add_parser("token", help="generate a random bearer token")

    serve_parser = subparsers.add_parser("serve", help="run the HTTP JSON API server")
    serve_parser.add_argument("db", help="SQLite database file")
    serve_parser.add_argument("--host", default="127.0.0.1", help="bind address")
    serve_parser.add_argument("--port", default="8787", help="bind port (0 chooses any free port)")
    serve_parser.add_argument("--token-file", default=None, help="file containing the bearer token")
    serve_parser.add_argument(
        "--rate-limit", default="120", help="requests per client per window (0 disables)"
    )
    serve_parser.add_argument("--rate-window", default="60", help="rate limit window in seconds")
    serve_parser.add_argument(
        "--no-auth", action="store_true", help="disable bearer auth (loopback hosts only)"
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    json_mode, cleaned = _extract_json(arguments)
    parser = build_parser()
    try:
        args = parser.parse_args(cleaned)
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.command is None:
        sys.stderr.write("rowserve: a command is required ({})\n".format(", ".join(COMMANDS)))
        return 2
    handlers = {
        "init": _cmd_init,
        "get": _cmd_get,
        "put": _cmd_put,
        "delete": _cmd_delete,
        "list": _cmd_list,
        "batch": _cmd_batch,
        "stats": _cmd_stats,
        "token": _cmd_token,
        "serve": _cmd_serve,
    }
    try:
        return handlers[args.command](args, json_mode)
    except RowServeError as exc:
        sys.stderr.write("rowserve: {}\n".format(exc))
        return exc.exit_code
