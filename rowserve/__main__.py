"""Run the rowserve command line interface as a module."""

from __future__ import annotations

import sys

from rowserve.cli import main

if __name__ == "__main__":
    sys.exit(main())
