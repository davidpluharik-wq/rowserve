"""Tests for deterministic CLI text rendering."""

from __future__ import annotations

import unittest

from rowserve.render import (
    format_time,
    render_batch,
    render_entry_line,
    render_list,
    render_stats,
    render_value,
)


class RenderHelperTests(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(format_time(None), "-")
        self.assertEqual(format_time(0), "1970-01-01T00:00:00Z")
        self.assertEqual(format_time(1768478400), "2026-01-15T12:00:00Z")
        self.assertEqual(format_time(2083838404), "2036-01-13T12:00:04Z")

    def test_render_value_is_canonical(self):
        self.assertEqual(render_value({"b": 1, "a": [True, None]}), '{"a":[true,null],"b":1}')
        self.assertEqual(render_value("hi"), '"hi"')
        self.assertEqual(
            render_value({"text": "P\u0159\u00edli\u0161"}), '{"text":"P\u0159\u00edli\u0161"}'
        )

    def test_render_entry_line(self):
        self.assertEqual(
            render_entry_line({"key": "config.region", "revision": 2}),
            "stored config.region (revision 2)",
        )


class RenderListTests(unittest.TestCase):
    def test_empty_list(self):
        self.assertEqual(render_list([]), "no keys\n")

    def test_exact_single_entry_table(self):
        entry = {
            "key": "a",
            "value": 1,
            "expires_at": None,
            "updated_at": 1768478400,
            "revision": 1,
        }
        self.assertEqual(
            render_list([entry]),
            "key  revision  expires_at            updated_at\n"
            "a           1  -                     2026-01-15T12:00:00Z\n"
            "\n"
            "1 key\n",
        )

    def test_multiple_entries_and_plural_footer(self):
        entries = [
            {"key": "a", "value": 1, "expires_at": None, "updated_at": 0, "revision": 3},
            {
                "key": "much.longer.key",
                "value": 2,
                "expires_at": 1768478460,
                "updated_at": 10,
                "revision": 12,
            },
        ]
        text = render_list(entries)
        lines = text.splitlines()
        self.assertEqual(lines[0], "key              revision  expires_at            updated_at")
        self.assertEqual(
            lines[1], "a                       3  -                     1970-01-01T00:00:00Z"
        )
        self.assertEqual(
            lines[2],
            "much.longer.key        12  2026-01-15T12:01:00Z  1970-01-01T00:00:10Z",
        )
        self.assertEqual(lines[3], "")
        self.assertEqual(lines[4], "2 keys")
        self.assertTrue(text.endswith("\n"))


class RenderBatchTests(unittest.TestCase):
    def test_all_operation_kinds(self):
        result = {
            "count": 5,
            "missing": 2,
            "results": [
                {
                    "op": "put",
                    "key": "a",
                    "ok": True,
                    "entry": {"key": "a", "value": 1, "revision": 2},
                },
                {"op": "delete", "key": "b", "ok": True, "deleted": True},
                {"op": "delete", "key": "c", "ok": True, "deleted": False},
                {
                    "op": "get",
                    "key": "d",
                    "ok": True,
                    "entry": {"key": "d", "value": {"x": 1}},
                },
                {"op": "get", "key": "e", "ok": True, "entry": None},
            ],
        }
        self.assertEqual(
            render_batch(result),
            "put a -> revision 2\n"
            "delete b -> deleted\n"
            "delete c -> missing\n"
            'get d -> {"x":1}\n'
            "get e -> missing\n"
            "\n"
            "5 operations applied\n",
        )

    def test_singular_operation(self):
        result = {
            "count": 1,
            "missing": 0,
            "results": [{"op": "delete", "key": "a", "ok": True, "deleted": True}],
        }
        self.assertEqual(render_batch(result), "delete a -> deleted\n\n1 operation applied\n")


class RenderStatsTests(unittest.TestCase):
    def test_stats_lines(self):
        stats = {"keys": 5, "bytes": 84, "ttl_keys": 1, "expired_purged": 2}
        self.assertEqual(
            render_stats(stats),
            "keys: 5\nbytes: 84\nkeys with ttl: 1\nexpired purged: 2\n",
        )


if __name__ == "__main__":
    unittest.main()
