"""Tests for the rowserve command line interface."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import select
import subprocess
import sys
import unittest
from unittest import mock

from rowserve import __version__
from tests.support import (
    ROOT,
    TOKEN,
    TempDirTestCase,
    invoke_cli,
    run_cli,
    run_tool,
)


class BasicCliTests(TempDirTestCase):
    def test_version_in_process(self):
        code, out, err = invoke_cli("--version")
        self.assertEqual(code, 0)
        self.assertEqual(out, "rowserve {}\n".format(__version__))
        self.assertEqual(err, "")

    def test_version_subprocess(self):
        proc = run_cli("--version")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "rowserve 0.1.0\n")
        self.assertEqual(proc.stderr, "")

    def test_help(self):
        code, out, err = invoke_cli("--help")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertIn("usage: rowserve", out)
        for name in ("init", "get", "put", "delete", "list", "batch", "stats", "token", "serve"):
            self.assertIn(name, out)

    def test_subcommand_help(self):
        for name in ("init", "get", "put", "delete", "list", "batch", "stats", "serve"):
            with self.subTest(command=name):
                code, out, err = invoke_cli(name, "--help")
                self.assertEqual(code, 0)
                self.assertEqual(err, "")
                self.assertIn("usage: rowserve", out)

    def test_no_command_is_error(self):
        code, out, err = invoke_cli()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "rowserve: a command is required "
            "(init, get, put, delete, list, batch, stats, token, serve)\n",
        )

    def test_unknown_command_and_missing_arguments(self):
        code, out, err = invoke_cli("frobnicate")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage: rowserve", err)
        code, out, err = invoke_cli("get", "only-one-arg")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("usage: rowserve", err)

    def test_module_entry_point_roundtrip(self):
        db = str(self.tmp / "cli.db")
        proc = run_tool("-m", "rowserve", "init", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "initialized {}\n".format(db))
        proc = run_tool("-m", "rowserve", "put", db, "greeting", '"hello"')
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "stored greeting (revision 1)\n")
        proc = run_tool("-m", "rowserve", "get", db, "greeting")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, '"hello"\n')
        self.assertEqual(proc.stderr, "")


class InitPutGetDeleteTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.db = str(self.tmp / "data.db")

    def init(self):
        code, out, err = invoke_cli("init", self.db)
        self.assertEqual((code, err), (0, ""))
        return out

    def test_init_text_json_and_idempotent(self):
        self.assertEqual(self.init(), "initialized {}\n".format(self.db))
        invoke_cli("put", self.db, "kept", "1")
        self.assertEqual(self.init(), "initialized {}\n".format(self.db))
        code, out, err = invoke_cli("--json", "init", self.db)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"ok": True, "database": self.db})
        code, out, err = invoke_cli("get", self.db, "kept")
        self.assertEqual((code, out, err), (0, "1\n", ""))

    def test_put_get_delete_text(self):
        self.init()
        code, out, err = invoke_cli(
            "put", self.db, "greeting", '{"b": 1, "a": "hi"}', "--ttl", "60"
        )
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "stored greeting (revision 1)\n")
        code, out, err = invoke_cli("get", self.db, "greeting")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, '{"a":"hi","b":1}\n')
        code, out, err = invoke_cli("delete", self.db, "greeting")
        self.assertEqual((code, out, err), (0, "deleted greeting\n", ""))
        code, out, err = invoke_cli("get", self.db, "greeting")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "rowserve: key not found: greeting\n")
        code, out, err = invoke_cli("delete", self.db, "greeting")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "rowserve: key not found: greeting\n")

    def test_put_json_output_after_subcommand(self):
        self.init()
        code, out, err = invoke_cli("put", self.db, "greeting", '"hello"', "--ttl", "30", "--json")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(
            list(data),
            ["ok", "key", "value", "expires_at", "updated_at", "revision"],
        )
        self.assertTrue(data["ok"])
        self.assertEqual((data["key"], data["value"], data["revision"]), ("greeting", "hello", 1))
        self.assertEqual(data["expires_at"] - data["updated_at"], 30)
        code, out, err = invoke_cli("--json", "get", self.db, "greeting")
        self.assertEqual((code, err), (0, ""))
        fetched = json.loads(out)
        self.assertEqual(list(fetched), list(data))
        self.assertEqual(fetched, data)
        self.assertEqual(fetched["value"], "hello")

    def test_update_revision(self):
        self.init()
        invoke_cli("put", self.db, "a", "1")
        code, out, err = invoke_cli("put", self.db, "a", "2")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "stored a (revision 2)\n")

    def test_falsy_and_null_values(self):
        self.init()
        for key, text, expected in (
            ("null", "null", "null\n"),
            ("false", "false", "false\n"),
            ("zero", "0", "0\n"),
            ("empty", '""', '""\n'),
            ("list", "[1, 2]", "[1,2]\n"),
        ):
            with self.subTest(key=key):
                code, _, err = invoke_cli("put", self.db, key, text)
                self.assertEqual((code, err), (0, ""))
                code, out, err = invoke_cli("get", self.db, key)
                self.assertEqual((code, out, err), (0, expected, ""))

    def test_dash_value_and_json_literal_after_double_dash(self):
        self.init()
        code, out, err = invoke_cli("put", self.db, "neg", "--", "-1")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "stored neg (revision 1)\n")
        code, out, err = invoke_cli("put", self.db, "lit", "--", '"--json"')
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "stored lit (revision 1)\n")
        code, out, err = invoke_cli("get", self.db, "lit")
        self.assertEqual((code, out, err), (0, '"--json"\n', ""))

    def test_put_invalid_ttl(self):
        self.init()
        for value in ("0", "-2", "abc", "1.5", "1_0"):
            with self.subTest(value=value):
                code, out, err = invoke_cli("put", self.db, "a", "1", "--ttl", value)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, "rowserve: ttl must be a positive integer\n")

    def test_put_invalid_json_value(self):
        self.init()
        for text, prefix in (
            ("{bad", "rowserve: invalid JSON value: "),
            ("NaN", "rowserve: invalid JSON value: invalid JSON constant NaN"),
            ("1 2", "rowserve: invalid JSON value: "),
        ):
            with self.subTest(text=text):
                code, out, err = invoke_cli("put", self.db, "a", text)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith(prefix), err)

    def test_put_invalid_key(self):
        self.init()
        code, out, err = invoke_cli("put", self.db, "bad key", "1")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("rowserve: key contains invalid characters"))
        code, out, err = invoke_cli("get", self.db, "bad key")
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("rowserve: key contains invalid characters"))


class ListStatsBatchTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.db = str(self.tmp / "data.db")
        invoke_cli("init", self.db)

    def test_list_empty_and_populated(self):
        code, out, err = invoke_cli("list", self.db)
        self.assertEqual((code, out, err), (0, "no keys\n", ""))
        for key, value in (("b", "2"), ("a", "1"), ("config.x", '"x"')):
            invoke_cli("put", self.db, key, value)
        code, out, err = invoke_cli("list", self.db)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("key "))
        self.assertEqual([line.split()[0] for line in lines[1:4]], ["a", "b", "config.x"])
        self.assertEqual(lines[-1], "3 keys")
        code, out, err = invoke_cli("list", self.db, "--prefix", "config.")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("config.x", out)
        self.assertNotIn("\na ", out)
        code, out, err = invoke_cli("list", self.db, "--limit", "1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 key\n", out)
        code, out, err = invoke_cli("list", self.db, "--json", "--limit", "2")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(list(data), ["ok", "count", "entries"])
        self.assertEqual(data["count"], 2)
        self.assertEqual([e["key"] for e in data["entries"]], ["a", "b"])

    def test_list_limit_errors(self):
        for value in ("0", "1001", "abc", "1.0"):
            with self.subTest(value=value):
                code, out, err = invoke_cli("list", self.db, "--limit", value)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, "rowserve: limit must be an integer between 1 and 1000\n")

    def test_stats_text_and_json(self):
        invoke_cli("put", self.db, "a", '"hello"', "--ttl", "60")
        invoke_cli("put", self.db, "b", "[1, 2]")
        code, out, err = invoke_cli("stats", self.db)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out,
            "keys: 2\nbytes: 12\nkeys with ttl: 1\nexpired purged: 0\n",
        )
        code, out, err = invoke_cli("--json", "stats", self.db)
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(list(data), ["ok", "keys", "bytes", "ttl_keys", "expired_purged"])
        self.assertEqual(
            data,
            {"ok": True, "keys": 2, "bytes": 12, "ttl_keys": 1, "expired_purged": 0},
        )

    def seed_file(self, body) -> str:
        path = self.tmp / "batch.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        return str(path)

    def test_batch_file_text_and_json(self):
        path = self.seed_file(
            {
                "ops": [
                    {"op": "put", "key": "a", "value": 1},
                    {"op": "get", "key": "a"},
                    {"op": "delete", "key": "a"},
                ]
            }
        )
        code, out, err = invoke_cli("batch", self.db, path)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out,
            "put a -> revision 1\nget a -> 1\ndelete a -> deleted\n\n3 operations applied\n",
        )
        code, out, err = invoke_cli("--json", "batch", self.db, path)
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(list(data), ["ok", "count", "results", "missing"])
        self.assertEqual((data["ok"], data["count"], data["missing"]), (True, 3, 0))

    def test_batch_missing_operation_exits_one_with_output(self):
        path = self.seed_file({"ops": [{"op": "get", "key": "absent"}]})
        code, out, err = invoke_cli("batch", self.db, path)
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(out, "get absent -> missing\n\n1 operation applied\n")

    def test_batch_from_stdin(self):
        body = '{"ops": [{"op": "put", "key": "stdin", "value": true}]}'
        old = sys.stdin
        sys.stdin = io.StringIO(body)
        self.addCleanup(setattr, sys, "stdin", old)
        code, out, err = invoke_cli("batch", self.db, "-")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("put stdin -> revision 1", out)
        code, out, err = invoke_cli("get", self.db, "stdin")
        self.assertEqual((code, out, err), (0, "true\n", ""))

    def test_batch_input_errors(self):
        cases = [
            ({"ops": []}, "rowserve: batch must contain at least one operation\n"),
            ({"ops": {}, "x": 1}, "rowserve: unknown field 'x'\n"),
            ({}, "rowserve: missing required field 'ops'\n"),
            ({"ops": "x"}, "rowserve: 'ops' must be a list\n"),
            ([], "rowserve: batch must be a JSON object\n"),
            (
                {"ops": [{"op": "get"}]},
                "rowserve: ops[0]: missing required field 'key'\n",
            ),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                path = self.seed_file(body)
                code, out, err = invoke_cli("batch", self.db, path)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, message)
        path = self.tmp / "broken.json"
        path.write_text("{bad", encoding="utf-8")
        code, out, err = invoke_cli("batch", self.db, str(path))
        self.assertEqual((code, out), (2, ""))
        self.assertTrue(err.startswith("rowserve: invalid JSON: "))

    def test_batch_file_errors(self):
        missing = self.tmp / "nope.json"
        code, out, err = invoke_cli("batch", self.db, str(missing))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: cannot read {}: file not found\n".format(missing))
        directory = self.tmp / "folder"
        directory.mkdir()
        code, out, err = invoke_cli("batch", self.db, str(directory))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: cannot read {}: is a directory\n".format(directory))
        binary = self.tmp / "binary.json"
        binary.write_bytes(b"\xff\xfe")
        code, out, err = invoke_cli("batch", self.db, str(binary))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: {} is not valid UTF-8\n".format(binary))


class ErrorAndTokenTests(TempDirTestCase):
    def test_missing_database_errors(self):
        missing = self.tmp / "missing.db"
        for args in (
            ("get", str(missing), "a"),
            ("put", str(missing), "a", "1"),
            ("delete", str(missing), "a"),
            ("list", str(missing)),
            ("stats", str(missing)),
        ):
            with self.subTest(args=args):
                code, out, err = invoke_cli(*args)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(
                    err,
                    "rowserve: database not found: {} (run rowserve init {})\n".format(
                        missing, missing
                    ),
                )

    def test_uninitialized_and_directory_database_errors(self):
        plain = self.tmp / "plain.db"
        plain.write_bytes(b"")
        code, out, err = invoke_cli("stats", str(plain))
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("database not initialized:", err)
        directory = self.tmp / "folder"
        directory.mkdir()
        code, out, err = invoke_cli("stats", str(directory))
        self.assertEqual(code, 2)
        self.assertEqual(err, "rowserve: cannot use {}: is a directory\n".format(directory))

    def test_token_is_64_hex_and_unique(self):
        code, first, err = invoke_cli("token")
        self.assertEqual((code, err), (0, ""))
        self.assertRegex(first.strip(), re.compile(r"^[0-9a-f]{64}$"))
        code, second, err = invoke_cli("token")
        self.assertEqual(code, 0)
        self.assertNotEqual(first, second)
        code, out, err = invoke_cli("--json", "token")
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(list(data), ["ok", "token"])
        self.assertTrue(data["ok"])
        self.assertRegex(data["token"], re.compile(r"^[0-9a-f]{64}$"))


class ServeValidationTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.db = str(self.tmp / "data.db")
        invoke_cli("init", self.db)

    def run_serve(self, *extra, env_token=None):
        environment = dict(os.environ)
        environment.pop("ROWSERVE_TOKEN", None)
        if env_token is not None:
            environment["ROWSERVE_TOKEN"] = env_token
        with mock.patch.dict(os.environ, environment, clear=True):
            return invoke_cli("serve", self.db, *extra)

    def test_serve_requires_token_configuration(self):
        code, out, err = self.run_serve()
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertEqual(
            err,
            "rowserve: a bearer token is required (use --token-file, ROWSERVE_TOKEN "
            "or --no-auth on loopback)\n",
        )

    def test_serve_token_file_errors(self):
        missing = self.tmp / "token.txt"
        code, out, err = self.run_serve("--token-file", str(missing))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: cannot read {}: file not found\n".format(missing))
        empty = self.tmp / "empty.txt"
        empty.write_text("  \n", encoding="utf-8")
        code, out, err = self.run_serve("--token-file", str(empty))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: token file {} is empty\n".format(empty))
        short = self.tmp / "short.txt"
        short.write_text("short\n", encoding="utf-8")
        code, out, err = self.run_serve("--token-file", str(short))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: bearer token must be at least 16 characters\n")
        spaced = self.tmp / "spaced.txt"
        spaced.write_text("valid-token-12345 with space\n", encoding="utf-8")
        code, out, err = self.run_serve("--token-file", str(spaced))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: bearer token must not contain whitespace\n")
        binary = self.tmp / "binary.txt"
        binary.write_bytes(b"\xff\xfe")
        code, out, err = self.run_serve("--token-file", str(binary))
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: {} is not valid UTF-8\n".format(binary))

    def test_serve_no_auth_loopback_only(self):
        code, out, err = self.run_serve("--no-auth", "--host", "0.0.0.0")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: --no-auth is only allowed on a loopback host\n")
        code, out, err = self.run_serve("--no-auth", "--token-file", "x")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(err, "rowserve: --no-auth cannot be combined with --token-file\n")

    def test_serve_environment_token_is_used(self):
        missing = self.tmp / "missing.db"
        environment = dict(os.environ)
        environment["ROWSERVE_TOKEN"] = TOKEN
        with mock.patch.dict(os.environ, environment, clear=True):
            code, out, err = invoke_cli("serve", str(missing), "--no-auth", "--host", "127.0.0.1")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(
            err,
            "rowserve: database not found: {} (run rowserve init {})\n".format(missing, missing),
        )

    def test_serve_argument_validation(self):
        cases = [
            (("--port", "abc"), "port must be an integer between 0 and 65535"),
            (("--port", "65536"), "port must be an integer between 0 and 65535"),
            (("--port", "-1"), "port must be an integer between 0 and 65535"),
            (("--rate-limit", "-1"), "rate limit must be a non-negative integer"),
            (("--rate-limit", "x"), "rate limit must be a non-negative integer"),
            (("--rate-window", "0"), "rate window must be a positive integer"),
            (("--rate-window", "-5"), "rate window must be a positive integer"),
        ]
        for extra, message in cases:
            with self.subTest(extra=extra):
                code, out, err = self.run_serve("--no-auth", *extra)
                self.assertEqual(code, 2)
                self.assertEqual(out, "")
                self.assertEqual(err, "rowserve: {}\n".format(message))

    def test_serve_process_end_to_end(self):
        environment = {key: value for key, value in os.environ.items() if key != "ROWSERVE_TOKEN"}
        environment["ROWSERVE_TOKEN"] = TOKEN
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "rowserve",
                "serve",
                self.db,
                "--port",
                "0",
                "--rate-limit",
                "0",
            ],
            cwd=str(ROOT),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ready, _, _ = select.select([process.stdout], [], [], 10)
            self.assertTrue(ready, "server did not print its listening line")
            line = process.stdout.readline()
            match = re.match(r"^rowserve listening on http://127\.0\.0\.1:(\d+)$", line.strip())
            self.assertIsNotNone(match, line)
            self.assertNotIn(TOKEN, line)
            port = int(match.group(1))
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("GET", "/healthz")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["service"], "rowserve")
                connection.request("GET", "/v1/stats")
                response = connection.getresponse()
                self.assertEqual(response.status, 401)
                response.read()
                connection.request("GET", "/v1/stats", headers={"Authorization": "Bearer " + TOKEN})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["keys"], 0)
            finally:
                connection.close()
        finally:
            process.terminate()
            try:
                _, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                process.kill()
                _, stderr = process.communicate()
        self.assertNotIn(TOKEN, stderr)


if __name__ == "__main__":
    unittest.main()
