"""SQLite-backed JSON key-value store with TTL and atomic batch writes."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from rowserve.errors import InputError, StoreError
from rowserve.jsonutil import canonical_json, loads_strict

MAX_KEY_LENGTH = 128
MAX_VALUE_BYTES = 1024 * 1024
MAX_LIMIT = 1000
MAX_BATCH_OPS = 500
SCHEMA_VERSION = 1

_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


def validate_key(key: Any) -> str:
    if not isinstance(key, str):
        raise InputError("key must be a string")
    if not key:
        raise InputError("key must not be empty")
    if len(key) > MAX_KEY_LENGTH:
        raise InputError("key must be at most {} characters".format(MAX_KEY_LENGTH))
    if not _KEY_RE.match(key):
        raise InputError(
            "key contains invalid characters; use letters, digits, '.', '_', ':', '-' "
            "and start with a letter or digit"
        )
    return key


def validate_ttl(ttl: Any) -> Optional[int]:
    if ttl is None:
        return None
    if isinstance(ttl, bool) or not isinstance(ttl, int):
        raise InputError("ttl must be a positive integer")
    if ttl < 1:
        raise InputError("ttl must be a positive integer")
    return ttl


def validate_value(value: Any) -> str:
    try:
        encoded = canonical_json(value)
    except (TypeError, ValueError):
        raise InputError("value is not JSON serializable") from None
    size = len(encoded.encode("utf-8"))
    if size > MAX_VALUE_BYTES:
        raise InputError("value is larger than {} bytes".format(MAX_VALUE_BYTES))
    return encoded


def validate_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise InputError("limit must be an integer between 1 and {}".format(MAX_LIMIT))
    if limit < 1 or limit > MAX_LIMIT:
        raise InputError("limit must be an integer between 1 and {}".format(MAX_LIMIT))
    return limit


def validate_prefix(prefix: Any) -> str:
    if not isinstance(prefix, str):
        raise InputError("prefix must be a string")
    if len(prefix) > MAX_KEY_LENGTH:
        raise InputError("prefix must be at most {} characters".format(MAX_KEY_LENGTH))
    return prefix


def extract_ops(body: Any) -> List[Any]:
    """Pull the ops list out of a batch request body."""
    if not isinstance(body, dict):
        raise InputError("batch must be a JSON object")
    unknown = sorted(set(body) - {"ops"})
    if unknown:
        if len(unknown) == 1:
            raise InputError("unknown field '{}'".format(unknown[0]))
        raise InputError("unknown fields {}".format(", ".join("'{}'".format(n) for n in unknown)))
    if "ops" not in body:
        raise InputError("missing required field 'ops'")
    ops = body["ops"]
    if not isinstance(ops, list):
        raise InputError("'ops' must be a list")
    return ops


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _entry_dict(
    key: str, value_text: str, expires_at: Optional[int], updated_at: int, revision: int
) -> Dict[str, Any]:
    return {
        "key": key,
        "value": loads_strict(value_text),
        "expires_at": expires_at,
        "updated_at": updated_at,
        "revision": revision,
    }


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        str(path), timeout=5.0, isolation_level=None, check_same_thread=False
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def init_db(path: Any) -> Path:
    """Create or upgrade a rowserve database file."""
    target = Path(path)
    if target.exists() and target.is_dir():
        raise StoreError("cannot use {}: is a directory".format(path))
    if not target.parent.exists():
        raise StoreError("cannot initialize {}: parent directory does not exist".format(path))
    connection: Optional[sqlite3.Connection] = None
    try:
        connection = sqlite3.connect(str(target))
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS kv ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL, "
            "expires_at INTEGER, "
            "updated_at INTEGER NOT NULL, "
            "revision INTEGER NOT NULL)"
        )
        connection.execute("PRAGMA user_version = {}".format(SCHEMA_VERSION))
        connection.commit()
    except sqlite3.Error as exc:
        raise StoreError("cannot initialize {}: {}".format(path, exc)) from None
    finally:
        if connection is not None:
            connection.close()
    return target


class Store:
    """Thread-safe key-value store backed by one SQLite database."""

    def __init__(self, path: Any, clock: Optional[Callable[[], float]] = None) -> None:
        self.path = Path(path)
        if not self.path.exists():
            raise StoreError("database not found: {} (run rowserve init {})".format(path, path))
        if self.path.is_dir():
            raise StoreError("cannot use {}: is a directory".format(path))
        self._clock = clock if clock is not None else time.time
        self._lock = threading.RLock()
        try:
            self._conn = _connect(self.path)
        except sqlite3.Error as exc:
            raise StoreError("cannot open {}: {}".format(path, exc)) from None
        try:
            row = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'kv'"
            ).fetchone()
            version = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.Error as exc:
            self._conn.close()
            raise StoreError("cannot open {}: {}".format(path, exc)) from None
        if row is None or version != SCHEMA_VERSION:
            self._conn.close()
            raise StoreError(
                "database not initialized: {} (run rowserve init {})".format(path, path)
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _now(self) -> int:
        return int(self._clock())

    def _row_to_entry(self, row: sqlite3.Row) -> Dict[str, Any]:
        return _entry_dict(
            row["key"], row["value"], row["expires_at"], row["updated_at"], row["revision"]
        )

    def get(self, key: Any, now: Optional[int] = None) -> Optional[Dict[str, Any]]:
        key = validate_key(key)
        with self._lock:
            current = self._now() if now is None else now
            row = self._conn.execute("SELECT * FROM kv WHERE key = ?", (key,)).fetchone()
            if row is None:
                return None
            expires_at = row["expires_at"]
            if expires_at is not None and expires_at <= current:
                with self._conn:
                    self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
                return None
            return self._row_to_entry(row)

    def put(
        self, key: Any, value: Any, ttl: Optional[int] = None, now: Optional[int] = None
    ) -> Dict[str, Any]:
        key = validate_key(key)
        ttl = validate_ttl(ttl)
        canonical = validate_value(value)
        with self._lock:
            current = self._now() if now is None else now
            with self._conn:
                row = self._conn.execute(
                    "SELECT revision, expires_at FROM kv WHERE key = ?", (key,)
                ).fetchone()
                active = row is not None and (
                    row["expires_at"] is None or row["expires_at"] > current
                )
                revision = int(row["revision"]) + 1 if active else 1
                expires_at = current + ttl if ttl is not None else None
                self._conn.execute(
                    "INSERT OR REPLACE INTO kv (key, value, expires_at, updated_at, revision) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (key, canonical, expires_at, current, revision),
                )
            return _entry_dict(key, canonical, expires_at, current, revision)

    def delete(self, key: Any, now: Optional[int] = None) -> bool:
        key = validate_key(key)
        with self._lock:
            current = self._now() if now is None else now
            with self._conn:
                row = self._conn.execute(
                    "SELECT expires_at FROM kv WHERE key = ?", (key,)
                ).fetchone()
                if row is None:
                    return False
                active = row["expires_at"] is None or row["expires_at"] > current
                self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
                return active

    def list(
        self, prefix: str = "", limit: int = 100, now: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        prefix = validate_prefix(prefix)
        limit = validate_limit(limit)
        with self._lock:
            current = self._now() if now is None else now
            with self._conn:
                self._conn.execute(
                    "DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (current,),
                )
                pattern = _escape_like(prefix) + "%"
                rows = self._conn.execute(
                    "SELECT * FROM kv WHERE key LIKE ? ESCAPE '\\' ORDER BY key ASC LIMIT ?",
                    (pattern, limit),
                ).fetchall()
            return [self._row_to_entry(row) for row in rows]

    def purge_expired(self, now: Optional[int] = None) -> int:
        with self._lock:
            current = self._now() if now is None else now
            with self._conn:
                cursor = self._conn.execute(
                    "DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (current,),
                )
                return int(cursor.rowcount)

    def stats(self, now: Optional[int] = None) -> Dict[str, Any]:
        with self._lock:
            current = self._now() if now is None else now
            with self._conn:
                purged = self._conn.execute(
                    "DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (current,),
                ).rowcount
                row = self._conn.execute(
                    "SELECT COUNT(*) AS keys, "
                    "COALESCE(SUM(LENGTH(CAST(value AS BLOB))), 0) AS bytes, "
                    "COALESCE(SUM(CASE WHEN expires_at IS NOT NULL THEN 1 ELSE 0 END), 0) "
                    "AS ttl_keys FROM kv"
                ).fetchone()
            return {
                "keys": int(row["keys"]),
                "bytes": int(row["bytes"]),
                "ttl_keys": int(row["ttl_keys"]),
                "expired_purged": int(purged),
            }

    def _prepare_ops(self, ops: Any) -> List[Dict[str, Any]]:
        if not isinstance(ops, list):
            raise InputError("'ops' must be a list")
        if not ops:
            raise InputError("batch must contain at least one operation")
        if len(ops) > MAX_BATCH_OPS:
            raise InputError("batch must contain at most {} operations".format(MAX_BATCH_OPS))
        prepared: List[Dict[str, Any]] = []
        for index, raw in enumerate(ops):
            label = "ops[{}]".format(index)
            if not isinstance(raw, dict):
                raise InputError("{}: must be an object".format(label))
            op = raw.get("op")
            if op not in ("put", "delete", "get"):
                raise InputError("{}: 'op' must be one of put, delete, get".format(label))
            allowed = {"op", "key", "value", "ttl"} if op == "put" else {"op", "key"}
            unknown = sorted(set(raw) - allowed)
            if unknown:
                if len(unknown) == 1:
                    raise InputError("{}: unknown field '{}'".format(label, unknown[0]))
                raise InputError(
                    "{}: unknown fields {}".format(
                        label, ", ".join("'{}'".format(name) for name in unknown)
                    )
                )
            if "key" not in raw:
                raise InputError("{}: missing required field 'key'".format(label))
            try:
                key = validate_key(raw["key"])
            except InputError as exc:
                raise InputError("{}: {}".format(label, exc)) from None
            if op == "put":
                if "value" not in raw:
                    raise InputError("{}: missing required field 'value'".format(label))
                try:
                    canonical = validate_value(raw["value"])
                    ttl = validate_ttl(raw.get("ttl"))
                except InputError as exc:
                    raise InputError("{}: {}".format(label, exc)) from None
                prepared.append({"op": "put", "key": key, "canonical": canonical, "ttl": ttl})
            else:
                prepared.append({"op": op, "key": key})
        return prepared

    def batch(self, ops: Any, now: Optional[int] = None) -> Dict[str, Any]:
        prepared = self._prepare_ops(ops)
        with self._lock:
            current = self._now() if now is None else now
            results: List[Dict[str, Any]] = []
            missing = 0
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "DELETE FROM kv WHERE expires_at IS NOT NULL AND expires_at <= ?",
                    (current,),
                )
                for item in prepared:
                    key = item["key"]
                    op = item["op"]
                    row = self._conn.execute("SELECT * FROM kv WHERE key = ?", (key,)).fetchone()
                    if op == "put":
                        revision = int(row["revision"]) + 1 if row is not None else 1
                        ttl = item["ttl"]
                        expires_at = current + ttl if ttl is not None else None
                        canonical = item["canonical"]
                        self._conn.execute(
                            "INSERT OR REPLACE INTO kv "
                            "(key, value, expires_at, updated_at, revision) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (key, canonical, expires_at, current, revision),
                        )
                        entry = _entry_dict(key, canonical, expires_at, current, revision)
                        results.append({"op": "put", "key": key, "ok": True, "entry": entry})
                    elif op == "delete":
                        deleted = row is not None
                        if row is not None:
                            self._conn.execute("DELETE FROM kv WHERE key = ?", (key,))
                        if not deleted:
                            missing += 1
                        results.append(
                            {
                                "op": "delete",
                                "key": key,
                                "ok": True,
                                "deleted": deleted,
                            }
                        )
                    else:
                        entry = self._row_to_entry(row) if row is not None else None
                        if entry is None:
                            missing += 1
                        results.append({"op": "get", "key": key, "ok": True, "entry": entry})
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    self._conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise StoreError("batch failed: {}".format(exc)) from None
            return {"count": len(results), "results": results, "missing": missing}
