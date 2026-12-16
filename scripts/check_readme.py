#!/usr/bin/env python3
"""Verify that every console block in README.md matches real output.

Usage:
    python scripts/check_readme.py
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"


def console_blocks(text: str) -> List[str]:
    parts = text.split("```console\n")
    return [part.split("```")[0] for part in parts[1:]]


def run(*args: str, expect: int) -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "rowserve", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != expect:
        raise SystemExit(
            "command exited {}, expected {}: rowserve {}\n{}".format(
                proc.returncode, expect, " ".join(args), proc.stderr
            )
        )
    return proc.stdout


def expected_blocks() -> List[Tuple[str, str]]:
    specs = [
        (
            "list",
            ("list", "examples/demo.db"),
            0,
            "$ rowserve list examples/demo.db\n",
        ),
        (
            "get",
            ("get", "examples/demo.db", "feature.flags"),
            0,
            "$ rowserve get examples/demo.db feature.flags\n",
        ),
        (
            "stats-json",
            ("--json", "stats", "examples/demo.db"),
            0,
            "$ rowserve --json stats examples/demo.db\n",
        ),
        (
            "batch",
            ("batch", "examples/demo.db", "examples/query.json"),
            0,
            "$ rowserve batch examples/demo.db examples/query.json\n",
        ),
    ]
    return [(label, command + run(*args, expect=expect)) for label, args, expect, command in specs]


def _closest(blocks: List[str], wanted: str) -> str:
    def score(block: str) -> int:
        return len(set(block.splitlines()) & set(wanted.splitlines()))

    return max(blocks, key=score)


def main() -> int:
    documented = console_blocks(README.read_text(encoding="utf-8"))
    expected = expected_blocks()
    failures = 0
    checked = 0
    for label, wanted in expected:
        if wanted not in documented:
            failures += 1
            print("DRIFT  {}".format(label))
            closest = _closest(documented, wanted)
            for real, shown in zip(wanted.splitlines(), closest.splitlines()):
                if real != shown:
                    print("   real:   {}".format(real))
                    print("   README: {}".format(shown))
            continue
        checked += 1
    print("{} of {} documented command blocks match real output".format(checked, len(expected)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
