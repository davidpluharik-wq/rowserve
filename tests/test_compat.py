"""Guard the Python 3.9 floor claimed by ``requires-python``.

This machine runs one interpreter, so the matrix in CI is the only place older versions
are exercised. A syntax check against the 3.9 grammar catches mistakes that would
otherwise surface there, and a short deny-list catches standard-library calls and
features that did not exist yet.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "rowserve"

# Added after 3.9; using one would break the floor at runtime without breaking the syntax.
POST_39_CALLS = {
    "removeprefix",
    "removesuffix",
    "pairwise",
    "batched",
    "getargs",
    "getargvalues",
    "bit_count",
    "UTC",
}

# Whole modules added after 3.9.
POST_39_MODULES = {"tomllib"}


def modules():
    paths = set(PACKAGE.glob("*.py"))
    paths.update((ROOT / "tools").glob("*.py"))
    paths.update((ROOT / "scripts").glob("*.py"))
    paths.update((ROOT / "tests").glob("*.py"))
    return sorted(paths)


class SyntaxTests(unittest.TestCase):
    def test_package_parses_as_python_39(self):
        for path in modules():
            with self.subTest(module=path.name):
                source = path.read_text(encoding="utf-8")
                ast.parse(source, filename=str(path), feature_version=(3, 9))

    def test_no_standard_library_additions_after_39(self):
        for path in modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in POST_39_CALLS:
                    self.fail(
                        "{} uses {!r} at line {}, which does not exist in Python 3.9".format(
                            path.name, node.attr, node.lineno
                        )
                    )
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_text", "write_text")
                    and any(keyword.arg == "newline" for keyword in node.keywords)
                ):
                    self.fail(
                        "{} passes newline= to {} at line {}, which Python 3.9 "
                        "does not accept".format(path.name, node.func.attr, node.lineno)
                    )

    def test_no_modules_added_after_39(self):
        for path in modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                else:
                    continue
                for name in names:
                    if name in POST_39_MODULES:
                        self.fail(
                            "{} imports {!r}, which does not exist in Python 3.9".format(
                                path.name, name
                            )
                        )

    def test_no_structural_pattern_matching(self):
        match_node = getattr(ast, "Match", ())
        if not isinstance(match_node, type):
            self.skipTest("this interpreter cannot represent match statements")
        for path in modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                self.assertNotIsInstance(
                    node,
                    match_node,
                    "{} uses match statements, which need Python 3.10".format(path.name),
                )

    def test_annotations_are_deferred(self):
        # Deferred annotations keep ``X | Y`` and ``dict[str, X]`` in annotations safe
        # on Python 3.9, where they are not evaluated at definition time.
        for path in modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            has_future = any(
                isinstance(node, ast.ImportFrom)
                and node.module == "__future__"
                and any(alias.name == "annotations" for alias in node.names)
                for node in tree.body
            )
            self.assertTrue(
                has_future,
                "{} is missing 'from __future__ import annotations'".format(path.name),
            )

    def test_no_runtime_generic_subscripts_in_isinstance(self):
        # ``isinstance(x, list[str])`` raises TypeError; annotations are fine, calls are not.
        for path in modules():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in ("isinstance", "issubclass")
                ):
                    for arg in node.args[1:]:
                        self.assertNotIsInstance(
                            arg,
                            ast.Subscript,
                            "{} uses a subscripted type at line {}".format(path.name, node.lineno),
                        )


if __name__ == "__main__":
    unittest.main()
