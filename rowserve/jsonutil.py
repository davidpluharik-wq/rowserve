"""Strict JSON helpers shared by the store, server and CLI."""

from __future__ import annotations

import json
from typing import Any


def _reject_constant(token: str) -> Any:
    raise ValueError("invalid JSON constant {}".format(token))


def loads_strict(text: str) -> Any:
    """Parse JSON, rejecting NaN and Infinity constants."""
    return json.loads(text, parse_constant=_reject_constant)


def canonical_json(value: Any) -> str:
    """Serialize a JSON value with sorted keys and no extra whitespace."""
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def pretty_json(value: Any) -> str:
    """Serialize a value for CLI JSON output."""
    return json.dumps(value, ensure_ascii=False, indent=2)
