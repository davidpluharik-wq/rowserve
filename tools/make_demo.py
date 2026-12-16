#!/usr/bin/env python3
"""Generate the synthetic rowserve example database and batch files.

Usage:
    python tools/make_demo.py           # write examples/
    python tools/make_demo.py --check   # verify examples/ without byte-comparing SQLite
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rowserve.store import Store, init_db  # noqa: E402

DEFAULT_OUT = ROOT / "examples"
DEMO_FILE = "demo.db"
SEED_FILE = "seed.json"
QUERY_FILE = "query.json"
EXPECTED_FILES = [DEMO_FILE, QUERY_FILE, SEED_FILE]

DEMO_BASE = 1768478400  # 2026-01-15T12:00:00Z


class _Clock:
    def __init__(self) -> None:
        self.now = DEMO_BASE

    def __call__(self) -> float:
        return float(self.now)

    def at(self, offset: int) -> None:
        self.now = DEMO_BASE + offset


SEED_BODY: Dict[str, Any] = {
    "ops": [
        {"op": "put", "key": "config.region", "value": "eu-west-1"},
        {"op": "put", "key": "config.retries", "value": 3},
        {"op": "put", "key": "feature.flags", "value": {"beta": False, "search": True}},
        {"op": "put", "key": "service.name", "value": "checkout"},
        {
            "op": "put",
            "key": "session:demo",
            "value": {"user": "demo", "roles": ["reader"]},
            "ttl": 315360000,
        },
    ]
}

QUERY_BODY: Dict[str, Any] = {
    "ops": [
        {"op": "get", "key": "config.region"},
        {"op": "get", "key": "feature.flags"},
    ]
}


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def build_demo_db(path: Path) -> None:
    if path.exists():
        path.unlink()
    init_db(path)
    clock = _Clock()
    store = Store(path, clock=clock)
    try:
        entries = [
            ("config.region", "eu-west-1", None),
            ("config.retries", 3, None),
            ("feature.flags", {"beta": False, "search": True}, None),
            ("service.name", "checkout", None),
            ("session:demo", {"user": "demo", "roles": ["reader"]}, 315360000),
        ]
        for index, (key, value, ttl) in enumerate(entries):
            clock.at(index)
            store.put(key, value, ttl)
    finally:
        store.close()
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("PRAGMA journal_mode = DELETE")
    finally:
        connection.close()


def _connect_read_only(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def logical_snapshot(path: Path) -> Dict[str, Any]:
    connection = _connect_read_only(path)
    try:
        user_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        rows = []
        for row in connection.execute(
            "SELECT key, value, expires_at, updated_at, revision FROM kv ORDER BY key ASC"
        ).fetchall():
            rows.append(
                {
                    "key": row["key"],
                    "value": json.loads(row["value"]),
                    "expires_at": row["expires_at"],
                    "updated_at": row["updated_at"],
                    "revision": row["revision"],
                }
            )
        return {"user_version": user_version, "rows": rows}
    finally:
        connection.close()


def _expected_snapshot() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="rowserve-demo-") as tmp:
        db_path = Path(tmp) / DEMO_FILE
        build_demo_db(db_path)
        return logical_snapshot(db_path)


def _snapshot_files(out: Path) -> Dict[str, Any]:
    snapshot: Dict[str, Any] = {}
    for path in sorted(out.iterdir()):
        if path.name == DEMO_FILE:
            snapshot[path.name] = ("logical", logical_snapshot(path))
        elif path.is_file():
            snapshot[path.name] = ("bytes", path.read_bytes())
    return snapshot


def _describe_difference(expected: Dict[str, Any], actual: Dict[str, Any]) -> List[str]:
    problems: List[str] = []
    if expected["user_version"] != actual["user_version"]:
        problems.append(
            "user_version is {!r}, expected {!r}".format(
                actual["user_version"], expected["user_version"]
            )
        )
    expected_rows = expected["rows"]
    actual_rows = actual["rows"]
    if [row["key"] for row in expected_rows] != [row["key"] for row in actual_rows]:
        problems.append("key set or order differs from the expected rows")
        return problems
    for wanted, got in zip(expected_rows, actual_rows):
        for field in ("value", "expires_at", "updated_at", "revision"):
            if wanted[field] != got[field]:
                problems.append(
                    "key {} field {} is {!r}, expected {!r}".format(
                        got["key"], field, got[field], wanted[field]
                    )
                )
    return problems


def write_demo(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rowserve-demo-") as tmp:
        temp_db = Path(tmp) / DEMO_FILE
        build_demo_db(temp_db)
        for suffix in ("-wal", "-shm"):
            side = out / (DEMO_FILE + suffix)
            if side.exists():
                side.unlink()
        shutil.copyfile(str(temp_db), str(out / DEMO_FILE))
    (out / SEED_FILE).write_bytes(_json_bytes(SEED_BODY))
    (out / QUERY_FILE).write_bytes(_json_bytes(QUERY_BODY))


def _display(path: Path) -> str:
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def check_demo(out: Path) -> int:
    if not out.exists():
        print("{} does not exist; run tools/make_demo.py".format(_display(out)))
        return 1
    expected_snapshot = _expected_snapshot()
    actual_files = _snapshot_files(out)
    expected_names = set(EXPECTED_FILES)
    failed = False
    for name in sorted(expected_names - set(actual_files)):
        print("missing    {}".format(name))
        failed = True
    for name in sorted(set(actual_files) - expected_names):
        print("unexpected {}".format(name))
        failed = True
    if DEMO_FILE in actual_files:
        problems = _describe_difference(expected_snapshot, actual_files[DEMO_FILE][1])
        if problems:
            failed = True
            print("changed    {}".format(DEMO_FILE))
            for problem in problems:
                print("  {}".format(problem))
    expected_bytes = {
        SEED_FILE: _json_bytes(SEED_BODY),
        QUERY_FILE: _json_bytes(QUERY_BODY),
    }
    for name in (SEED_FILE, QUERY_FILE):
        if name in actual_files and actual_files[name][1] != expected_bytes[name]:
            failed = True
            print("changed    {}".format(name))
    if failed:
        print("{} is out of date; run tools/make_demo.py".format(_display(out)))
        return 1
    print("{} is up to date ({} files)".format(_display(out), len(expected_names)))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the rowserve demo files.")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output directory")
    parser.add_argument("--check", action="store_true", help="verify instead of writing")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if args.check:
        return check_demo(out)
    write_demo(out)
    print("wrote {} files to {}".format(len(EXPECTED_FILES), out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
