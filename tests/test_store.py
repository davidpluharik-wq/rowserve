"""Tests for the SQLite key-value store."""

from __future__ import annotations

import sqlite3
import threading
import unittest

from rowserve.errors import InputError, StoreError
from rowserve.jsonutil import canonical_json, loads_strict
from rowserve.store import (
    MAX_BATCH_OPS,
    MAX_VALUE_BYTES,
    Store,
    extract_ops,
    init_db,
    validate_key,
    validate_limit,
    validate_prefix,
    validate_ttl,
    validate_value,
)
from tests.support import FixedClock, TempDirTestCase

ENTRY_KEYS = ["key", "value", "expires_at", "updated_at", "revision"]


class InitAndOpenTests(TempDirTestCase):
    def test_init_creates_database_and_is_idempotent(self):
        path = self.tmp / "data.db"
        self.assertEqual(init_db(path), path)
        self.assertTrue(path.is_file())
        clock = FixedClock()
        with Store(path, clock=clock) as store:
            store.put("kept", 1)
        init_db(path)
        with Store(path, clock=clock) as store:
            self.assertEqual(store.get("kept")["value"], 1)

    def test_init_rejects_directory(self):
        directory = self.tmp / "folder"
        directory.mkdir()
        with self.assertRaises(StoreError) as caught:
            init_db(directory)
        self.assertEqual(str(caught.exception), "cannot use {}: is a directory".format(directory))

    def test_init_rejects_missing_parent(self):
        path = self.tmp / "missing" / "data.db"
        with self.assertRaises(StoreError) as caught:
            init_db(path)
        self.assertEqual(
            str(caught.exception),
            "cannot initialize {}: parent directory does not exist".format(path),
        )

    def test_store_rejects_missing_file(self):
        path = self.tmp / "nope.db"
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertEqual(
            str(caught.exception),
            "database not found: {} (run rowserve init {})".format(path, path),
        )
        self.assertFalse(path.exists())

    def test_store_rejects_directory(self):
        directory = self.tmp / "folder"
        directory.mkdir()
        with self.assertRaises(StoreError) as caught:
            Store(directory)
        self.assertEqual(str(caught.exception), "cannot use {}: is a directory".format(directory))

    def test_store_rejects_uninitialized_sqlite_file(self):
        path = self.tmp / "plain.db"
        connection = sqlite3.connect(str(path))
        connection.execute("CREATE TABLE other (id INTEGER)")
        connection.commit()
        connection.close()
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertEqual(
            str(caught.exception),
            "database not initialized: {} (run rowserve init {})".format(path, path),
        )

    def test_close_is_via_context_manager(self):
        path = self.make_db()
        with Store(path, clock=FixedClock()) as store:
            store.put("a", 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            store.get("a")


class ValidationTests(unittest.TestCase):
    def test_valid_keys(self):
        for key in ("a", "A1._:-", "x" * 128, "0", "session:abc", "a_b"):
            with self.subTest(key=key):
                self.assertEqual(validate_key(key), key)

    def test_invalid_keys(self):
        cases = [
            ("", "key must not be empty"),
            ("x" * 129, "key must be at most 128 characters"),
            (
                ".start",
                "key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
            ),
            (
                "-start",
                "key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
            ),
            (
                "has space",
                "key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
            ),
            (
                "a/b",
                "key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
            ),
            (
                "caf\u00e9",
                "key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
            ),
        ]
        for key, message in cases:
            with self.subTest(key=key):
                with self.assertRaises(InputError) as caught:
                    validate_key(key)
                self.assertEqual(str(caught.exception), message)

    def test_key_must_be_string(self):
        for value in (1, None, ["a"], b"a"):
            with self.assertRaises(InputError) as caught:
                validate_key(value)
            self.assertEqual(str(caught.exception), "key must be a string")

    def test_ttl_validation(self):
        self.assertIsNone(validate_ttl(None))
        self.assertEqual(validate_ttl(1), 1)
        self.assertEqual(validate_ttl(3600), 3600)
        for value in (0, -1, True, False, 1.5, "5", [1]):
            with self.subTest(value=value):
                with self.assertRaises(InputError) as caught:
                    validate_ttl(value)
                self.assertEqual(str(caught.exception), "ttl must be a positive integer")

    def test_limit_validation(self):
        self.assertEqual(validate_limit(1), 1)
        self.assertEqual(validate_limit(1000), 1000)
        for value in (0, -1, 1001, True, "10", None):
            with self.subTest(value=value):
                with self.assertRaises(InputError) as caught:
                    validate_limit(value)
                self.assertEqual(
                    str(caught.exception), "limit must be an integer between 1 and 1000"
                )

    def test_prefix_validation(self):
        self.assertEqual(validate_prefix("config."), "config.")
        self.assertEqual(validate_prefix(""), "")
        with self.assertRaises(InputError) as caught:
            validate_prefix(5)
        self.assertEqual(str(caught.exception), "prefix must be a string")
        with self.assertRaises(InputError) as caught:
            validate_prefix("x" * 129)
        self.assertEqual(str(caught.exception), "prefix must be at most 128 characters")

    def test_value_canonicalization(self):
        self.assertEqual(
            canonical_json({"b": 1, "a": [True, None, "\u00e9"]}),
            '{"a":[true,null,"\u00e9"],"b":1}',
        )
        self.assertEqual(validate_value({"b": 1, "a": 2}), '{"a":2,"b":1}')

    def test_value_size_limit(self):
        payload = "x" * MAX_VALUE_BYTES
        with self.assertRaises(InputError) as caught:
            validate_value(payload)
        self.assertEqual(str(caught.exception), "value is larger than 1048576 bytes")
        accepted = "x" * (MAX_VALUE_BYTES - 2)
        self.assertEqual(len(validate_value(accepted)), MAX_VALUE_BYTES)

    def test_non_serializable_value(self):
        with self.assertRaises(InputError) as caught:
            validate_value({"bad": {1, 2}})
        self.assertEqual(str(caught.exception), "value is not JSON serializable")

    def test_extract_ops(self):
        self.assertEqual(extract_ops({"ops": []}), [])
        cases = [
            ([], "batch must be a JSON object"),
            ({"ops": [], "x": 1}, "unknown field 'x'"),
            ({"ops": [], "x": 1, "y": 2}, "unknown fields 'x', 'y'"),
            ({}, "missing required field 'ops'"),
            ({"ops": {}}, "'ops' must be a list"),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                with self.assertRaises(InputError) as caught:
                    extract_ops(body)
                self.assertEqual(str(caught.exception), message)


class StoreBehaviourTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FixedClock(1000.0)
        self.path = self.make_db()
        self.store = Store(self.path, clock=self.clock)
        self.addCleanup(self.store.close)

    def test_put_get_roundtrip_and_field_order(self):
        entry = self.store.put("greeting", {"b": 2, "a": "hi"}, ttl=30)
        self.assertEqual(list(entry), ENTRY_KEYS)
        self.assertEqual(entry["key"], "greeting")
        self.assertEqual(entry["value"], {"a": "hi", "b": 2})
        self.assertEqual(entry["expires_at"], 1030)
        self.assertEqual(entry["updated_at"], 1000)
        self.assertEqual(entry["revision"], 1)
        self.assertEqual(self.store.get("greeting"), entry)
        self.assertEqual(list(self.store.get("greeting")), ENTRY_KEYS)

    def test_falsy_values_roundtrip(self):
        values = [None, False, 0, "", [], {}]
        for index, value in enumerate(values):
            key = "k{}".format(index)
            entry = self.store.put(key, value)
            self.assertEqual(entry["value"], value)
            self.assertEqual(self.store.get(key)["value"], value)
        self.assertEqual(len(self.store.list()), len(values))

    def test_unicode_roundtrip(self):
        entry = self.store.put(
            "note", {"text": "P\u0159\u00edli\u0161 \u017elu\u0165ou\u010dk\u00fd"}
        )
        self.assertEqual(self.store.get("note")["value"], entry["value"])
        self.assertEqual(
            entry["value"], {"text": "P\u0159\u00edli\u0161 \u017elu\u0165ou\u010dk\u00fd"}
        )

    def test_update_increments_revision_and_timestamp(self):
        first = self.store.put("count", 1)
        self.clock.advance(5)
        second = self.store.put("count", 2)
        third = self.store.put("count", 3, ttl=10)
        self.assertEqual((first["revision"], second["revision"], third["revision"]), (1, 2, 3))
        self.assertEqual(
            (first["updated_at"], second["updated_at"], third["updated_at"]), (1000, 1005, 1005)
        )
        self.assertEqual(third["expires_at"], 1015)
        self.assertEqual(self.store.get("count")["value"], 3)

    def test_put_without_ttl_clears_expiry(self):
        self.store.put("temp", "x", ttl=5)
        entry = self.store.put("temp", "y")
        self.assertIsNone(entry["expires_at"])
        self.assertEqual(entry["revision"], 2)

    def test_expiry_boundary_and_reset_revision(self):
        self.store.put("temp", "x", ttl=5)
        self.clock.advance(4)
        self.assertEqual(self.store.get("temp")["value"], "x")
        self.clock.advance(1)
        self.assertIsNone(self.store.get("temp"))
        row = sqlite3.connect(str(self.path)).execute("SELECT COUNT(*) FROM kv").fetchone()[0]
        self.assertEqual(row, 0)
        recreated = self.store.put("temp", "y", ttl=5)
        self.assertEqual(recreated["revision"], 1)
        self.assertEqual(recreated["expires_at"], 1010)

    def test_get_missing_returns_none(self):
        self.assertIsNone(self.store.get("absent"))

    def test_get_does_not_delete_live_expiring_key(self):
        self.store.put("temp", "x", ttl=100)
        self.clock.advance(90)
        self.assertIsNotNone(self.store.get("temp"))
        self.assertIsNotNone(self.store.get("temp"))
        self.assertEqual(self.store.stats()["keys"], 1)

    def test_delete_active_missing_and_expired(self):
        self.store.put("a", 1)
        self.assertTrue(self.store.delete("a"))
        self.assertFalse(self.store.delete("a"))
        self.store.put("b", 2, ttl=5)
        self.clock.advance(5)
        self.assertFalse(self.store.delete("b"))

    def test_delete_removes_expired_row(self):
        self.store.put("b", 2, ttl=5)
        self.clock.advance(5)
        self.assertFalse(self.store.delete("b"))
        connection = sqlite3.connect(str(self.path))
        try:
            count = connection.execute("SELECT COUNT(*) FROM kv").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

    def test_delete_validation(self):
        with self.assertRaises(InputError):
            self.store.delete("bad key")

    def test_list_sorted_prefix_and_limit(self):
        for key in ("b", "a", "ab", "aa", "ac"):
            self.store.put(key, key)
        self.assertEqual([e["key"] for e in self.store.list()], ["a", "aa", "ab", "ac", "b"])
        self.assertEqual([e["key"] for e in self.store.list(prefix="a")], ["a", "aa", "ab", "ac"])
        self.assertEqual([e["key"] for e in self.store.list(prefix="a", limit=2)], ["a", "aa"])
        self.assertEqual([e["key"] for e in self.store.list(prefix="zzz")], [])
        self.assertEqual(len(self.store.list(limit=1000)[0]), 5)

    def test_list_escapes_like_wildcards(self):
        for key in ("a_b", "axb"):
            self.store.put(key, 1)
        self.assertEqual([e["key"] for e in self.store.list(prefix="a_")], ["a_b"])

    def test_list_purges_expired(self):
        self.store.put("live", 1)
        self.store.put("dead", 2, ttl=5)
        self.clock.advance(5)
        self.assertEqual([e["key"] for e in self.store.list()], ["live"])
        self.assertEqual(self.store.stats()["keys"], 1)

    def test_list_validation(self):
        with self.assertRaises(InputError):
            self.store.list(limit=0)
        with self.assertRaises(InputError):
            self.store.list(prefix=3)

    def test_purge_expired_counts(self):
        self.store.put("a", 1, ttl=1)
        self.store.put("b", 2, ttl=2)
        self.store.put("c", 3)
        self.clock.advance(1)
        self.assertEqual(self.store.purge_expired(), 1)
        self.assertEqual(self.store.purge_expired(), 0)
        self.clock.advance(1)
        self.assertEqual(self.store.purge_expired(), 1)

    def test_stats_empty_and_populated(self):
        self.assertEqual(
            self.store.stats(),
            {"keys": 0, "bytes": 0, "ttl_keys": 0, "expired_purged": 0},
        )
        self.store.put("a", "hi", ttl=5)
        self.store.put("b", [1, 2])
        stats = self.store.stats()
        self.assertEqual(stats["keys"], 2)
        self.assertEqual(stats["ttl_keys"], 1)
        self.assertEqual(stats["expired_purged"], 0)
        self.assertEqual(stats["bytes"], len('"hi"') + len("[1,2]"))

    def test_stats_purges_expired(self):
        self.store.put("a", 1, ttl=5)
        self.store.put("b", 2, ttl=5)
        self.clock.advance(5)
        stats = self.store.stats()
        self.assertEqual(stats["expired_purged"], 2)
        self.assertEqual(stats["keys"], 0)
        self.assertEqual(stats["bytes"], 0)

    def test_batch_sequential_operations(self):
        result = self.store.batch(
            [
                {"op": "put", "key": "a", "value": 1},
                {"op": "get", "key": "a"},
                {"op": "put", "key": "a", "value": 2, "ttl": 10},
                {"op": "get", "key": "a"},
                {"op": "delete", "key": "a"},
                {"op": "get", "key": "a"},
                {"op": "delete", "key": "a"},
            ]
        )
        self.assertEqual(result["count"], 7)
        self.assertEqual(result["missing"], 2)
        ops = [item["op"] for item in result["results"]]
        self.assertEqual(ops, ["put", "get", "put", "get", "delete", "get", "delete"])
        self.assertEqual(result["results"][1]["entry"]["value"], 1)
        self.assertEqual(result["results"][3]["entry"]["value"], 2)
        self.assertEqual(result["results"][3]["entry"]["revision"], 2)
        self.assertEqual(result["results"][4]["deleted"], True)
        self.assertIsNone(result["results"][5]["entry"])
        self.assertEqual(result["results"][6]["deleted"], False)
        self.assertIsNone(self.store.get("a"))

    def test_batch_result_shapes(self):
        result = self.store.batch(
            [
                {"op": "put", "key": "x", "value": {"b": 1, "a": 2}},
                {"op": "get", "key": "x"},
                {"op": "delete", "key": "missing"},
            ]
        )
        put, get, delete = result["results"]
        self.assertEqual(list(put), ["op", "key", "ok", "entry"])
        self.assertEqual(put["op"], "put")
        self.assertTrue(put["ok"])
        self.assertEqual(put["entry"]["value"], {"a": 2, "b": 1})
        self.assertEqual(list(get), ["op", "key", "ok", "entry"])
        self.assertEqual(get["entry"], put["entry"])
        self.assertEqual(delete, {"op": "delete", "key": "missing", "ok": True, "deleted": False})
        self.assertEqual(result["missing"], 1)

    def test_batch_get_missing_and_expired(self):
        self.store.put("old", 1, ttl=5)
        self.clock.advance(5)
        result = self.store.batch([{"op": "get", "key": "old"}, {"op": "delete", "key": "old"}])
        self.assertIsNone(result["results"][0]["entry"])
        self.assertFalse(result["results"][1]["deleted"])
        self.assertEqual(result["missing"], 2)

    def test_batch_put_recreates_expired_key(self):
        self.store.put("old", 1, ttl=5)
        self.clock.advance(10)
        result = self.store.batch([{"op": "put", "key": "old", "value": 2}])
        self.assertEqual(result["results"][0]["entry"]["revision"], 1)
        self.assertEqual(self.store.get("old")["value"], 2)

    def test_batch_is_atomic_across_operations(self):
        ops = [
            {"op": "put", "key": "a", "value": 1},
            {"op": "put", "key": "b", "value": 2},
            {"op": "delete", "key": "a"},
        ]
        self.store.batch(ops)
        self.assertIsNone(self.store.get("a"))
        self.assertEqual(self.store.get("b")["value"], 2)

    def test_batch_prevalidates_before_applying(self):
        with self.assertRaises(InputError) as caught:
            self.store.batch(
                [
                    {"op": "put", "key": "ok", "value": 1},
                    {"op": "delete", "key": "ok"},
                    {"op": "put", "key": "bad key", "value": 2},
                ]
            )
        self.assertEqual(
            str(caught.exception),
            "ops[2]: key contains invalid characters; use letters, digits, '.', '_', ':', '-' and start with a letter or digit",
        )
        self.assertIsNone(self.store.get("ok"))

    def test_batch_validation_messages(self):
        cases = [
            ("not a list", "'ops' must be a list"),
            ([], "batch must contain at least one operation"),
            (
                [{"op": "put", "key": "a"}] * (MAX_BATCH_OPS + 1),
                "batch must contain at most 500 operations",
            ),
            ([1], "ops[0]: must be an object"),
            ([{"key": "a"}], "ops[0]: 'op' must be one of put, delete, get"),
            ([{"op": "noop", "key": "a"}], "ops[0]: 'op' must be one of put, delete, get"),
            ([{"op": "get", "key": "a", "x": 1}], "ops[0]: unknown field 'x'"),
            ([{"op": "get", "key": "a", "x": 1, "y": 2}], "ops[0]: unknown fields 'x', 'y'"),
            ([{"op": "put", "value": 1}], "ops[0]: missing required field 'key'"),
            ([{"op": "put", "key": "a"}], "ops[0]: missing required field 'value'"),
            (
                [{"op": "put", "key": "a", "value": 1, "ttl": 0}],
                "ops[0]: ttl must be a positive integer",
            ),
            (
                [{"op": "put", "key": "a", "value": 1, "ttl": True}],
                "ops[0]: ttl must be a positive integer",
            ),
            ([{"op": "put", "key": "", "value": 1}], "ops[0]: key must not be empty"),
        ]
        for ops, message in cases:
            with self.subTest(ops=ops if not isinstance(ops, list) or len(ops) < 3 else "many"):
                with self.assertRaises(InputError) as caught:
                    self.store.batch(ops)
                self.assertEqual(str(caught.exception), message)

    def test_batch_allows_500_operations(self):
        ops = [{"op": "put", "key": "k", "value": index} for index in range(MAX_BATCH_OPS)]
        result = self.store.batch(ops)
        self.assertEqual(result["count"], 500)
        self.assertEqual(result["results"][-1]["entry"]["revision"], 500)
        self.assertEqual(self.store.get("k")["value"], 499)

    def test_batch_rejects_oversized_value(self):
        with self.assertRaises(InputError) as caught:
            self.store.batch([{"op": "put", "key": "big", "value": "x" * MAX_VALUE_BYTES}])
        self.assertEqual(str(caught.exception), "ops[0]: value is larger than 1048576 bytes")

    def test_now_override_parameter(self):
        self.store.put("a", 1, ttl=10, now=5000)
        self.assertEqual(self.store.get("a", now=5009)["value"], 1)
        self.assertIsNone(self.store.get("a", now=5010))
        self.store.put("b", 2, ttl=10, now=5000)
        stats = self.store.stats(now=5010)
        self.assertEqual(stats["expired_purged"], 1)
        self.assertEqual(stats["keys"], 0)

    def test_clock_float_is_truncated_to_int(self):
        clock = FixedClock(1000.9)
        store = Store(self.path, clock=clock)
        try:
            entry = store.put("f", 1, ttl=1)
            self.assertEqual(entry["updated_at"], 1000)
            self.assertEqual(entry["expires_at"], 1001)
        finally:
            store.close()

    def test_concurrent_puts_from_threads(self):
        errors = []

        def worker(prefix):
            try:
                for index in range(40):
                    self.store.put("{}-{}".format(prefix, index), index)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=("t{}".format(i),)) for i in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(len(self.store.list(limit=1000)), 120)

    def test_values_loads_strict_canonical(self):
        entry = self.store.put("n", 12)
        self.assertEqual(loads_strict(canonical_json(entry["value"])), 12)
        self.assertNotIn("\n", canonical_json(entry))


if __name__ == "__main__":
    unittest.main()
