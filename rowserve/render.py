"""Deterministic text rendering for the rowserve CLI."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from rowserve.jsonutil import canonical_json


def format_time(value: Optional[int]) -> str:
    if value is None:
        return "-"
    return datetime.fromtimestamp(value, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def render_value(value: Any) -> str:
    return canonical_json(value)


def render_entry_line(entry: Dict[str, Any]) -> str:
    return "stored {} (revision {})".format(entry["key"], entry["revision"])


def render_list(entries: List[Dict[str, Any]]) -> str:
    if not entries:
        return "no keys\n"
    width = max([len("key")] + [len(entry["key"]) for entry in entries])
    lines = [
        "{}  {}  {}  {}".format(
            "key".ljust(width), "revision".rjust(8), "expires_at".ljust(20), "updated_at"
        )
    ]
    for entry in entries:
        lines.append(
            "{}  {:>8}  {}  {}".format(
                entry["key"].ljust(width),
                entry["revision"],
                format_time(entry["expires_at"]).ljust(20),
                format_time(entry["updated_at"]),
            )
        )
    count = len(entries)
    lines.append("")
    lines.append("{} key{}".format(count, "" if count == 1 else "s"))
    return "\n".join(lines) + "\n"


def render_batch(result: Dict[str, Any]) -> str:
    lines: List[str] = []
    for item in result["results"]:
        op = item["op"]
        key = item["key"]
        if op == "put":
            lines.append("put {} -> revision {}".format(key, item["entry"]["revision"]))
        elif op == "delete":
            state = "deleted" if item["deleted"] else "missing"
            lines.append("delete {} -> {}".format(key, state))
        else:
            entry = item["entry"]
            if entry is None:
                lines.append("get {} -> missing".format(key))
            else:
                lines.append("get {} -> {}".format(key, render_value(entry["value"])))
    count = len(result["results"])
    lines.append("")
    lines.append("{} operation{} applied".format(count, "" if count == 1 else "s"))
    return "\n".join(lines) + "\n"


def render_stats(stats: Dict[str, Any]) -> str:
    return "keys: {}\nbytes: {}\nkeys with ttl: {}\nexpired purged: {}\n".format(
        stats["keys"],
        stats["bytes"],
        stats["ttl_keys"],
        stats["expired_purged"],
    )
