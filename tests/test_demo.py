"""Examples, README output and packaging documentation stay in sync."""

from __future__ import annotations

import ast
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import List

from rowserve import __version__
from tests.support import ROOT, FixedClock, run_tool

EXAMPLES = ROOT / "examples"
EXPECTED_UNIT_TESTS = 181

DEMO_FILES = ["demo.db", "query.json", "seed.json"]
DEMO_BASE = 1768478400

MIT_TEXT = (
    "MIT License\n"
    "\n"
    "Copyright (c) 2026 David Pluhařík\n"
    "\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
    'of this software and associated documentation files (the "Software"), to deal\n'
    "in the Software without restriction, including without limitation the rights\n"
    "to use, copy, modify, merge, publish, distribute, sublicense, and/or sell\n"
    "copies of the Software, and to permit persons to whom the Software is\n"
    "furnished to do so, subject to the following conditions:\n"
    "\n"
    "The above copyright notice and this permission notice shall be included in all\n"
    "copies or substantial portions of the Software.\n"
    "\n"
    'THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR\n'
    "IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,\n"
    "FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE\n"
    "AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER\n"
    "LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,\n"
    "OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE\n"
    "SOFTWARE.\n"
)


def directory_files(directory: Path) -> List[str]:
    return sorted(
        path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file()
    )


def read_rows(path: Path) -> List[dict]:
    uri = path.resolve().as_uri() + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute(
            "SELECT key, value, expires_at, updated_at, revision FROM kv ORDER BY key ASC"
        ).fetchall()
    finally:
        connection.close()
    return [
        {
            "key": row["key"],
            "value": json.loads(row["value"]),
            "expires_at": row["expires_at"],
            "updated_at": row["updated_at"],
            "revision": row["revision"],
        }
        for row in rows
    ]


class DemoFileTests(unittest.TestCase):
    def test_make_demo_check_passes(self):
        proc = run_tool("tools/make_demo.py", "--check")
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertEqual(proc.stdout, "examples is up to date (3 files)\n")
        self.assertEqual(proc.stderr, "")

    def test_expected_demo_files_exist(self):
        self.assertEqual(directory_files(EXAMPLES), DEMO_FILES)
        for name in DEMO_FILES:
            path = EXAMPLES / name
            self.assertLess(path.stat().st_size, 100_000, name)
            self.assertGreater(path.stat().st_size, 0, name)
        for name in ("query.json", "seed.json"):
            text = (EXAMPLES / name).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("{\n"), name)
            self.assertTrue(text.endswith("\n"), name)

    def test_demo_database_rows(self):
        path = EXAMPLES / "demo.db"
        connection = sqlite3.connect(str(path))
        try:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            journal = connection.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(version, 1)
        self.assertEqual(journal.lower(), "delete")
        self.assertEqual(
            read_rows(path),
            [
                {
                    "key": "config.region",
                    "value": "eu-west-1",
                    "expires_at": None,
                    "updated_at": DEMO_BASE,
                    "revision": 1,
                },
                {
                    "key": "config.retries",
                    "value": 3,
                    "expires_at": None,
                    "updated_at": DEMO_BASE + 1,
                    "revision": 1,
                },
                {
                    "key": "feature.flags",
                    "value": {"search": True, "beta": False},
                    "expires_at": None,
                    "updated_at": DEMO_BASE + 2,
                    "revision": 1,
                },
                {
                    "key": "service.name",
                    "value": "checkout",
                    "expires_at": None,
                    "updated_at": DEMO_BASE + 3,
                    "revision": 1,
                },
                {
                    "key": "session:demo",
                    "value": {"roles": ["reader"], "user": "demo"},
                    "expires_at": DEMO_BASE + 4 + 315360000,
                    "updated_at": DEMO_BASE + 4,
                    "revision": 1,
                },
            ],
        )

    def test_seed_and_query_contents(self):
        seed = json.loads((EXAMPLES / "seed.json").read_text(encoding="utf-8"))
        query = json.loads((EXAMPLES / "query.json").read_text(encoding="utf-8"))
        self.assertEqual(list(seed), ["ops"])
        self.assertEqual(len(seed["ops"]), 5)
        self.assertEqual(
            [(op["op"], op["key"]) for op in seed["ops"]],
            [
                ("put", "config.region"),
                ("put", "config.retries"),
                ("put", "feature.flags"),
                ("put", "service.name"),
                ("put", "session:demo"),
            ],
        )
        self.assertEqual(seed["ops"][4]["ttl"], 315360000)
        self.assertEqual(
            query,
            {
                "ops": [
                    {"op": "get", "key": "config.region"},
                    {"op": "get", "key": "feature.flags"},
                ]
            },
        )

    def test_make_demo_out_writes_expected_files(self):
        with tempfile.TemporaryDirectory(prefix="rowserve-demo-test-") as tmp:
            out = Path(tmp) / "examples"
            proc = run_tool("tools/make_demo.py", "--out", str(out))
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertEqual(proc.stdout, "wrote 3 files to {}\n".format(out))
            self.assertEqual(proc.stderr, "")
            self.assertEqual(directory_files(out), DEMO_FILES)
            for name in ("query.json", "seed.json"):
                self.assertEqual((out / name).read_bytes(), (EXAMPLES / name).read_bytes(), name)
            self.assertEqual(read_rows(out / "demo.db"), read_rows(EXAMPLES / "demo.db"))
            check = run_tool("tools/make_demo.py", "--out", str(out), "--check")
            self.assertEqual(check.returncode, 0, check.stdout + check.stderr)

    def test_generator_is_deterministic(self):
        with tempfile.TemporaryDirectory(prefix="rowserve-demo-a-") as first:
            with tempfile.TemporaryDirectory(prefix="rowserve-demo-b-") as second:
                for directory in (first, second):
                    proc = run_tool("tools/make_demo.py", "--out", directory)
                    self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
                    self.assertEqual(proc.stderr, "")
                for name in ("query.json", "seed.json"):
                    self.assertEqual(
                        (Path(first) / name).read_bytes(),
                        (Path(second) / name).read_bytes(),
                        name,
                    )
                self.assertEqual(
                    read_rows(Path(first) / "demo.db"),
                    read_rows(Path(second) / "demo.db"),
                )

    def test_check_demo_detects_extra_missing_or_modified_files(self):
        for case in ("extra", "missing_seed", "changed_query", "changed_db", "changed_version"):
            with self.subTest(case=case):
                with tempfile.TemporaryDirectory(prefix="rowserve-demo-stale-") as tmp:
                    copy = Path(tmp) / "examples"
                    shutil.copytree(str(EXAMPLES), str(copy))
                    if case == "extra":
                        (copy / "extra.txt").write_text("stray", encoding="utf-8")
                    elif case == "missing_seed":
                        (copy / "seed.json").unlink()
                    elif case == "changed_query":
                        path = copy / "query.json"
                        path.write_text(
                            path.read_text(encoding="utf-8").replace(
                                "config.region", "config.zone"
                            ),
                            encoding="utf-8",
                        )
                    elif case == "changed_db":
                        connection = sqlite3.connect(str(copy / "demo.db"))
                        try:
                            connection.execute(
                                "UPDATE kv SET value = '\"eu-central-1\"' "
                                "WHERE key = 'config.region'"
                            )
                            connection.commit()
                        finally:
                            connection.close()
                    else:
                        connection = sqlite3.connect(str(copy / "demo.db"))
                        try:
                            connection.execute("PRAGMA user_version = 9")
                            connection.commit()
                        finally:
                            connection.close()
                    proc = run_tool("tools/make_demo.py", "--out", str(copy), "--check")
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("out of date", proc.stdout)
                    self.assertEqual(proc.stderr, "")
                    if case == "changed_db":
                        self.assertIn("changed    demo.db", proc.stdout)
                        self.assertIn("key config.region field value", proc.stdout)
                    elif case == "changed_version":
                        self.assertIn("user_version is 9, expected 1", proc.stdout)

    def test_check_demo_missing_directory(self):
        with tempfile.TemporaryDirectory(prefix="rowserve-demo-missing-") as tmp:
            missing = Path(tmp) / "examples-not-here"
            proc = run_tool("tools/make_demo.py", "--out", str(missing), "--check")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("does not exist", proc.stdout)
        self.assertEqual(proc.stderr, "")

    def test_demo_database_works_with_store(self):
        from rowserve.store import Store

        store = Store(EXAMPLES / "demo.db", clock=FixedClock(DEMO_BASE))
        try:
            self.assertEqual(store.get("config.region")["value"], "eu-west-1")
            self.assertEqual(store.get("feature.flags")["value"], {"beta": False, "search": True})
            self.assertEqual(len(store.list()), 5)
            stats = store.stats()
            self.assertEqual(stats["keys"], 5)
            self.assertEqual(stats["ttl_keys"], 1)
            self.assertEqual(stats["bytes"], 84)
        finally:
            store.close()


class DocumentationTests(unittest.TestCase):
    def test_check_readme_script_matches_current_output(self):
        proc = run_tool("scripts/check_readme.py")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "4 of 4 documented command blocks match real output\n")
        self.assertEqual(proc.stderr, "")

    def test_readme_documents_commands_sections_and_behavior(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for phrase in (
            "# rowserve",
            "## Purpose",
            "## Problem",
            "## Features",
            "## How it works",
            "## Requirements",
            "## Installation",
            "## Quick start",
            "## CLI reference",
            "## HTTP API",
            "## JSON output",
            "## Configuration",
            "## Security notes",
            "## Limitations",
            "## Development",
            "## License",
            "rowserve init DB",
            "rowserve get DB KEY",
            "rowserve put DB KEY JSON [--ttl N]",
            "rowserve delete DB KEY",
            "rowserve list DB [--prefix P] [--limit N]",
            "rowserve batch DB FILE",
            "rowserve stats DB",
            "rowserve token",
            "rowserve serve DB [options]",
            "rowserve batch examples/demo.db examples/query.json",
            "--token-file",
            "ROWSERVE_TOKEN",
            "--no-auth",
            "--rate-limit",
            "--rate-window",
            "--json",
            "Python 3.9",
            "No third-party packages",
            "MIT",
            "0.1.0",
            "offline",
            "network access",
            "fixed-window",
            "expires_at",
            "revision",
            "atomic",
            "Content-Length",
            "Retry-After",
            "WWW-Authenticate",
            "X-Content-Type-Options",
            "Cache-Control: no-store",
            "429",
            "500",
            "1 to 1000",
            "1048576",
            "2097152",
            "counts operations whose target did not exist",
            "checked before authentication",
        ):
            self.assertIn(phrase, text, phrase)
        self.assertNotIn("row" + "seve", text)
        self.assertNotIn("@@" + "media", text)
        self.assertNotIn("TO" + "DO", text)

    def test_readme_console_blocks_are_only_the_checked_ones(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        blocks = text.split("```console\n")[1:]
        self.assertEqual(len(blocks), 4)
        commands = [block.splitlines()[0] for block in blocks]
        self.assertEqual(
            commands,
            [
                "$ rowserve list examples/demo.db",
                "$ rowserve get examples/demo.db feature.flags",
                "$ rowserve --json stats examples/demo.db",
                "$ rowserve batch examples/demo.db examples/query.json",
            ],
        )

    def test_readme_json_example_matches_cli(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        parts = text.split("```json\n")
        blocks = [part.split("```")[0] for part in parts[1:]]
        self.assertEqual(len(blocks), 1)
        documented = json.loads(blocks[0])
        proc = run_tool("-m", "rowserve", "--json", "stats", "examples/demo.db")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), documented)
        self.assertEqual(
            list(documented),
            ["ok", "keys", "bytes", "ttl_keys", "expired_purged"],
        )
        self.assertTrue(documented["ok"])
        self.assertEqual(documented["keys"], 5)
        self.assertEqual(documented["ttl_keys"], 1)

    def test_changelog_is_current(self):
        text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertTrue(
            text.startswith("# Changelog\n\n## 0.1.0 — 2026-12-16\n\nInitial release.\n")
        )
        for phrase in (
            "rowserve init DB",
            "Per-key TTL",
            "Atomic batch writes",
            "Bearer authentication",
            "fixed-window rate limits",
            "Deterministic example database",
            "matrix for Python 3.9, 3.11, 3.13 and 3.14.",
            "Python 3.9, 3.11, 3.13 and 3.14.",
        ):
            self.assertIn(phrase, text, phrase)
        self.assertEqual(
            text.rstrip("\n").splitlines()[-1],
            "- Python 3.9+, zero runtime dependencies, {} unit tests; MIT licensed.".format(
                EXPECTED_UNIT_TESTS
            ),
        )

    def test_ci_workflow_shape(self):
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        for phrase in (
            'python-version: ["3.9", "3.11", "3.13", "3.14"]',
            "actions/checkout@v7",
            "actions/setup-python@v7",
            "python -m pip install -e .",
            "python -m unittest discover -s tests -t . -v",
            "rowserve --version",
            "rowserve init smoke.db",
            "rowserve batch smoke.db examples/seed.json",
            "rowserve batch smoke.db examples/query.json",
            "rowserve --json stats smoke.db",
            "missing.json",
            "broken.json",
            "test $? -eq 1",
            "test $? -eq 2",
            'python-version: "3.12"',
            "python tools/make_demo.py --check",
            "python scripts/check_readme.py",
            "ruff==0.17.7",
            "ruff check .",
            "ruff format --check .",
        ):
            self.assertIn(phrase, text, phrase)

    def test_publish_script_metadata(self):
        path = ROOT / "publish.sh"
        text = path.read_text(encoding="utf-8")
        for phrase in (
            'REPO="davidpluharik-wq/rowserve"',
            "v0.1.0",
            "Embedded SQLite-backed JSON key-value store with TTL",
            '"key-value","sqlite","http-api","json","ttl","rate-limiting","cli","store"',
            "8 topics",
            "repository exists",
            "already exists",
            "set -euo pipefail",
        ):
            self.assertIn(phrase, text, phrase)
        self.assertNotIn("git push --force", text)
        self.assertEqual(text.count('"names":'), 1)
        self.assertTrue(path.stat().st_mode & 0o111)
        proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class PackagingTests(unittest.TestCase):
    def pyproject(self) -> str:
        return (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    def test_readme_is_shipped_as_project_readme(self):
        pyproject = self.pyproject()
        self.assertIn('readme = "README.md"', pyproject)
        self.assertIn('rowserve = "rowserve.cli:main"', pyproject)
        self.assertIn('license-files = ["LICENSE"]', pyproject)
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        for phrase in (
            "include LICENSE",
            "include README.md",
            "include CHANGELOG.md",
            "recursive-include examples *",
            "recursive-include tests *.py",
            "recursive-include scripts *.py",
            "recursive-include tools *.py",
        ):
            self.assertIn(phrase, manifest, phrase)

    def test_pyproject_metadata(self):
        pyproject = self.pyproject()
        for phrase in (
            'name = "rowserve"',
            'version = "0.1.0"',
            'requires-python = ">=3.9"',
            'license = "MIT"',
            "David Pluhařík",
            "https://github.com/davidpluharik-wq/rowserve",
            "Embedded SQLite-backed JSON key-value store with TTL",
            "line-length = 100",
            'target-version = "py39"',
            'select = ["E", "F", "I", "B"]',
            'ignore = ["E501"]',
            'known-first-party = ["rowserve"]',
            'rowserve = ["py.typed"]',
            'packages = ["rowserve"]',
            '"key-value"',
            '"sqlite"',
            '"http-api"',
            '"json"',
            '"ttl"',
            '"rate-limiting"',
            '"cli"',
            '"store"',
        ):
            self.assertIn(phrase, pyproject, phrase)

    def test_no_runtime_dependencies_declared(self):
        pyproject = self.pyproject()
        self.assertNotIn("dependencies =", pyproject)
        self.assertNotIn("[project.optional-dependencies]", pyproject)

    def test_package_imports_only_stdlib(self):
        allowed = {
            "__future__",
            "argparse",
            "dataclasses",
            "datetime",
            "errno",
            "hashlib",
            "hmac",
            "http",
            "json",
            "math",
            "os",
            "pathlib",
            "re",
            "secrets",
            "sqlite3",
            "sys",
            "threading",
            "time",
            "typing",
            "urllib",
            "rowserve",
        }
        for path in sorted((ROOT / "rowserve").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                for name in names:
                    self.assertIn(name, allowed, "{} imports {}".format(path.name, name))

    def test_package_module_list(self):
        names = sorted(path.name for path in (ROOT / "rowserve").glob("*.py"))
        self.assertEqual(
            names,
            [
                "__init__.py",
                "__main__.py",
                "cli.py",
                "errors.py",
                "files.py",
                "jsonutil.py",
                "ratelimit.py",
                "render.py",
                "server.py",
                "store.py",
            ],
        )

    def test_tools_and_scripts_import_only_stdlib(self):
        allowed = {
            "__future__",
            "argparse",
            "json",
            "pathlib",
            "shutil",
            "sqlite3",
            "subprocess",
            "sys",
            "tempfile",
            "typing",
            "rowserve",
        }
        for directory in ("tools", "scripts"):
            for path in sorted((ROOT / directory).glob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    names = []
                    if isinstance(node, ast.Import):
                        names = [alias.name.split(".")[0] for alias in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        names = [node.module.split(".")[0]]
                    for name in names:
                        self.assertIn(name, allowed, "{} imports {}".format(path.name, name))

    def test_version_is_consistent(self):
        self.assertEqual(__version__, "0.1.0")
        init = (ROOT / "rowserve" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn('__version__ = "0.1.0"', init)
        self.assertTrue((ROOT / "rowserve" / "py.typed").is_file())
        self.assertEqual((ROOT / "rowserve" / "py.typed").read_bytes(), b"")
        self.assertEqual((ROOT / "LICENSE").read_text(encoding="utf-8"), MIT_TEXT)


if __name__ == "__main__":
    unittest.main()
