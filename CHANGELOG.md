# Changelog

## 0.1.0 — 2026-12-16

Initial release.

- `rowserve init DB`, `get`, `put`, `delete`, `list`, `batch`, `stats` and
  `token` manage one SQLite database offline; `--json` works before or after
  the subcommand.
- JSON values of any shape stored canonically (sorted keys, compact) with
  strict parsing that rejects `NaN` and `Infinity`.
- Per-key TTL in seconds with lazy expiry on read, list, stats and batch;
  revision numbers start at 1, increment on writes and reset after expiry or
  deletion.
- Atomic batch writes of 1 to 500 `put`, `get` and `delete` operations with
  full pre-validation, sequential visibility inside the transaction and a
  `missing` count.
- Standard-library HTTP/1.1 JSON API: `GET/PUT/DELETE /v1/kv/{key}`,
  `GET /v1/kv?prefix=&limit=`, `POST /v1/batch`, `GET /v1/stats` and an
  unauthenticated `GET /healthz`.
- Bearer authentication with SHA-256 digest comparison, tokens from
  `--token-file` or `ROWSERVE_TOKEN`, and loopback-only `--no-auth`.
- Per-client fixed-window rate limits with `429` and `Retry-After`, checked
  before authentication on `/v1/*` requests.
- Request limits: 2 MiB request bodies, 1 MiB values, 128-character keys,
  required `Content-Type: application/json` and `Content-Length`.
- Deterministic example database and batch files, README drift checks and a CI
  matrix for Python 3.9, 3.11, 3.13 and 3.14.
- Python 3.9+, zero runtime dependencies, 181 unit tests; MIT licensed.
