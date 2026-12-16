# rowserve

[![CI](https://github.com/davidpluharik-wq/rowserve/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/davidpluharik-wq/rowserve/actions/workflows/ci.yml)

Embedded SQLite-backed JSON key-value store with TTL, atomic batch writes,
bearer auth, rate limits and a standard-library HTTP API.

## Purpose

`rowserve` is a small, dependency-free key-value store for one machine. Values
are JSON documents kept in a single SQLite file, the optional HTTP server
exposes a JSON API with bearer authentication and per-client rate limiting, and
the same file can be managed offline with the `rowserve` CLI. It is meant for
local services, prototypes, test fixtures and small tools that need persistent
JSON state without running a database server or installing a web framework.

## Problem

Small tools often need a little shared state: feature flags, session data,
cached responses or configuration snippets with an expiry. A full key-value
service is heavy to operate, and hand-rolled JSON files lose concurrency and
atomic updates. `rowserve` keeps that state in one portable SQLite database,
supports expiry and all-or-nothing batches, and can be read and written either
directly from the CLI or through a tiny HTTP API.

## Features

- **JSON values** of any shape: objects, arrays, strings, numbers, booleans and
  `null` are stored canonically (sorted keys, compact) and returned as JSON.
- **TTL expiry** per key in seconds, evaluated lazily on access; expired keys
  behave as missing and are removed on read, list, stats or batch.
- **Atomic batch writes**: a batch of `put`, `get` and `delete` operations runs
  in one SQLite transaction; validation happens before anything is applied.
- **HTTP JSON API** with `GET`, `PUT` and `DELETE` on `/v1/kv/{key}`, prefix
  listing on `/v1/kv`, atomic `POST /v1/batch`, `GET /v1/stats` and an
  unauthenticated `GET /healthz`.
- **Bearer authentication** using a token from a file or `ROWSERVE_TOKEN`,
  compared in constant time by SHA-256 digest; tokens are never logged.
- **Per-client fixed-window rate limits** (default 120 requests per 60 seconds)
  returning `429` with `Retry-After`; configure or disable with CLI flags.
- **Offline CLI** with `init`, `get`, `put`, `delete`, `list`, `batch`, `stats`
  and `token`, plus `--json` output on every data command.
- **Safe defaults**: binds `127.0.0.1` by default, requires a token of at least
  16 characters, caps request bodies at 2 MiB and values at 1 MiB, and only
  allows `--no-auth` on a loopback bind address.

## How it works

### Storage model

Every row in the `kv` table has a key, a canonical JSON value, an optional
`expires_at` timestamp in Unix seconds, `updated_at` in Unix seconds and a
per-key `revision` that starts at 1 and increments on each write. Keys are
1 to 128 characters from letters, digits, `.`, `_`, `:` and `-`, and must start
with a letter or digit. Timestamps are exposed as integer seconds in JSON;
human-readable UTC timestamps appear only in the CLI table output.

A key expires when `expires_at <= now`. Recreating an expired or deleted key
starts again at revision 1. `rowserve init` enables WAL mode and a five-second
busy timeout; the store is thread-safe inside one process and SQLite handles
cross-process locking. Reads of the CLI and server can share the same file.

### Batch semantics

A batch is a JSON object with an `ops` list of 1 to 500 operations:

| Operation | Fields | Result |
| --- | --- | --- |
| `put` | `key`, `value`, optional `ttl` | `{"op":"put","key":...,"ok":true,"entry":...}` |
| `get` | `key` | `{"op":"get","key":...,"ok":true,"entry":... or null}` |
| `delete` | `key` | `{"op":"delete","key":...,"ok":true,"deleted":true or false}` |

Operations are validated completely before the transaction starts. Inside the
transaction they run in list order, so a later `get` sees an earlier `put` or
`delete` from the same batch. Expired rows are purged at the start of the
batch. `missing` counts operations whose target did not exist: a `get` with a
`null` entry and a `delete` with `deleted: false`. `ok` is true only when
`missing` is zero; the HTTP API still answers `200` and the CLI exits 1 when
some operation missed, after reporting the results.

### HTTP request handling

`/v1/*` requests pass through the per-client rate limiter first and then bearer
authentication, so rejected credentials also count against the limit. Bodies
must use `Content-Type: application/json`, send a valid `Content-Length` and be
a JSON object. Unknown fields, wrong types, invalid keys and oversized bodies
are rejected with a JSON error object and a matching HTTP status. Every
response closes the connection, includes `X-Content-Type-Options: nosniff` and
`Cache-Control: no-store`, and carries `Content-Length`.

## Requirements

Python 3.9 or newer. No third-party packages; SQLite comes from the standard
library. The tool works entirely offline and makes no network access itself
except when you run `rowserve serve`, which listens on the address you pass.

## Installation

From a checkout of this repository:

```bash
python -m pip install .
# or, isolated:
pipx install .
```

`rowserve --version` prints `rowserve 0.1.0`.

For development:

```bash
python -m pip install -e .
python -m unittest discover -s tests -t .
```

## Quick start

Initialize a database, store a value and read it back offline:

```bash
python -m rowserve init demo.db
python -m rowserve put demo.db config.region '"eu-west-1"'
python -m rowserve put demo.db feature.flags '{"beta": false, "search": true}' --ttl 3600
python -m rowserve get demo.db feature.flags
python -m rowserve list demo.db
python -m rowserve stats demo.db
```

The repository ships a deterministic example database and batch files. These
console blocks are reproduced from `examples/` by the test suite:

```console
$ rowserve list examples/demo.db
key             revision  expires_at            updated_at
config.region          1  -                     2026-01-15T12:00:00Z
config.retries         1  -                     2026-01-15T12:00:01Z
feature.flags          1  -                     2026-01-15T12:00:02Z
service.name           1  -                     2026-01-15T12:00:03Z
session:demo           1  2036-01-13T12:00:04Z  2026-01-15T12:00:04Z

5 keys
```

```console
$ rowserve get examples/demo.db feature.flags
{"beta":false,"search":true}
```

```console
$ rowserve --json stats examples/demo.db
{
  "ok": true,
  "keys": 5,
  "bytes": 84,
  "ttl_keys": 1,
  "expired_purged": 0
}
```

```console
$ rowserve batch examples/demo.db examples/query.json
get config.region -> "eu-west-1"
get feature.flags -> {"beta":false,"search":true}

2 operations applied
```

Start the HTTP API with a generated token:

```bash
rowserve token > token.txt
chmod 600 token.txt
rowserve serve demo.db --port 8787 --token-file token.txt
```

The server prints `rowserve listening on http://127.0.0.1:8787` and then serves
requests until interrupted. Call it from another terminal:

```bash
curl -s http://127.0.0.1:8787/healthz
curl -s -H "Authorization: Bearer $(cat token.txt)" http://127.0.0.1:8787/v1/kv/config.region
curl -s -X PUT -H "Authorization: Bearer $(cat token.txt)" -H "Content-Type: application/json" \
  -d '{"value": {"retries": 3}, "ttl": 60}' http://127.0.0.1:8787/v1/kv/config.retry
```

## CLI reference

| Command | Purpose |
| --- | --- |
| `rowserve init DB` | Create or upgrade a database file (idempotent). |
| `rowserve get DB KEY` | Print the key's JSON value, or exit 1 if missing. |
| `rowserve put DB KEY JSON [--ttl N]` | Store a JSON value with optional expiry in seconds. |
| `rowserve delete DB KEY` | Remove a key, or exit 1 if missing. |
| `rowserve list DB [--prefix P] [--limit N]` | List live keys sorted by name (limit 1 to 1000, default 100). |
| `rowserve batch DB FILE` | Apply a batch JSON file atomically; use `-` to read standard input. |
| `rowserve stats DB` | Show live key count, value bytes, keys with TTL and expired rows purged. |
| `rowserve token` | Print a random 64-character hexadecimal bearer token. |
| `rowserve serve DB [options]` | Run the HTTP JSON API server. |

`--json` may be given before or after the subcommand. On success, data
commands print pretty JSON; for single-key results `ok: true` is added before
the entry fields. `token --json` returns `{"ok": true, "token": "..."}`.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success. |
| `1` | `get` or `delete` key not found, or a batch had a missing target. |
| `2` | Usage, I/O, JSON, validation, database or server startup error; the message is printed to stderr as `rowserve: ...`. |

## HTTP API

Set `Authorization: Bearer TOKEN` on every `/v1/*` request. `/healthz` needs no
authentication and is not rate limited.

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/healthz` | `{"ok":true,"service":"rowserve","version":"0.1.0"}` |
| `GET` | `/v1/kv?prefix=P&limit=N` | List live entries sorted by key (`{"ok":true,"count":N,"entries":[...]}`). |
| `GET` | `/v1/kv/{key}` | Return one entry, or `404` if missing or expired. |
| `PUT` | `/v1/kv/{key}` | Body `{"value": ..., "ttl": N}` (`value` required, `ttl` optional); `201` on first revision and `200` on updates. |
| `DELETE` | `/v1/kv/{key}` | `{"deleted":true,"key":"..."}` or `404` when missing. |
| `POST` | `/v1/batch` | Body `{"ops": [...]}`; returns `ok`, `count`, `results`, `missing`. |
| `GET` | `/v1/stats` | `ok`, `keys`, `bytes`, `ttl_keys`, `expired_purged`. |

An entry object has exactly five fields in this order: `key`, `value`,
`expires_at` (integer Unix seconds or `null`), `updated_at` (integer Unix
seconds) and `revision`. Errors use one shape:

```text
{"error": {"code": "not_found", "message": "key not found: config.region"}}
```

Error codes are `unauthorized` (401, also carries `WWW-Authenticate: Bearer`),
`not_found` (404), `invalid_key` (400), `invalid_request` (400), `invalid_json`
(400), `unsupported_media_type` (415), `length_required` (411),
`payload_too_large` (413), `rate_limited` (429, with `Retry-After` seconds),
`method_not_allowed` (405, with `Allow`) and `internal_error` (500). Unsupported
paths return `404`; unsupported methods on known paths return `405`.

## JSON output

Statistics from `rowserve --json stats examples/demo.db`:

```json
{
  "ok": true,
  "keys": 5,
  "bytes": 84,
  "ttl_keys": 1,
  "expired_purged": 0
}
```

The `--json` forms of `list`, `batch` and `stats` include `ok`; `batch` sets
`ok` false when `missing` is greater than zero. `get` and `put` add `ok: true`
in front of the entry fields; `delete` prints `{"ok":true,"deleted":true,"key":"..."}`.

## Configuration

| Option | Default | Meaning |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address for `serve`. |
| `--port` | `8787` | Bind port; `0` chooses any free port and prints the actual port. |
| `--token-file` | none | File whose trimmed contents are the bearer token; at least 16 characters, no whitespace. |
| `ROWSERVE_TOKEN` | none | Environment variable used when `--token-file` is not given. |
| `--rate-limit` | `120` | Allowed `/v1/*` requests per client per window; `0` disables limiting. |
| `--rate-window` | `60` | Fixed window length in seconds (positive integer). |
| `--no-auth` | off | Disable bearer auth; only allowed with a loopback host. |

Use `--token-file` or `ROWSERVE_TOKEN`; there is intentionally no `--token`
flag, so the token does not appear in the process list. `--no-auth` cannot be
combined with `--token-file`.

## Security notes

- The token is compared by SHA-256 digest with `hmac.compare_digest` and is
  never written to stdout, stderr or the database.
- `rowserve serve` does not terminate TLS. Bind it to loopback or put it behind a
  TLS-terminating reverse proxy before exposing it beyond the machine.
- Rate limits are checked before authentication for `/v1/*` requests. The
  limiter is in-memory per process and resets on restart.
- Request bodies are capped at 2097152 bytes and stored values at 1048576
  bytes; `Content-Length` is required and negative or non-numeric lengths are
  rejected.
- Keys are restricted to ASCII letters, digits and `.`, `_`, `:`, `-`; path
  segments are percent-decoded before validation and anything else is refused.

## Limitations

- Single-node only: one SQLite file, one writer at a time, no replication,
  clustering or multi-process rate limiting.
- No conditional writes or compare-and-swap: `revision` is reported for
  information but there is no `If-Match` or version precondition.
- Expiry is lazy; there is no background sweeper, so expired rows linger until
  a read, list, stats or batch touches them.
- Only JSON values are stored (no binary blobs), and keys are limited to 128
  ASCII characters from the allowed set.
- One bearer token per server process; there are no scopes, per-key permissions
  or user accounts.
- The HTTP API speaks JSON over plain HTTP/1.1 only; there is no CORS handling,
  WebSocket support or chunked request bodies.

## Development

- `python -m unittest discover -s tests -t .` runs the test suite.
- `python tools/make_demo.py --check` verifies the checked-in examples.
- `python scripts/check_readme.py` verifies the documented console output.
- `ruff check .` and `ruff format --check .` run the style checks.

## License

MIT. See [LICENSE](LICENSE).
