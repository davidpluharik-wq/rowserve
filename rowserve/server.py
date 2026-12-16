"""Standard-library HTTP/1.1 JSON API for a rowserve store."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from rowserve import __version__
from rowserve.errors import InputError, ServerError, StoreError
from rowserve.jsonutil import loads_strict
from rowserve.ratelimit import RateLimiter, validate_rate
from rowserve.store import Store, extract_ops, validate_key, validate_limit

MAX_BODY_BYTES = 2 * 1024 * 1024
MIN_TOKEN_LENGTH = 16
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


class _ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


def _parse_limit(text: str) -> int:
    try:
        value = int(text, 10)
    except ValueError:
        raise _ApiError(
            400, "invalid_request", "limit must be an integer between 1 and 1000"
        ) from None
    try:
        return validate_limit(value)
    except InputError as exc:
        raise _ApiError(400, "invalid_request", str(exc)) from None


def _parse_query(raw_query: str) -> Tuple[str, int]:
    parsed = parse_qs(raw_query, keep_blank_values=True)
    unknown = sorted(set(parsed) - {"prefix", "limit"})
    if unknown:
        raise _ApiError(
            400, "invalid_request", "unsupported query parameter '{}'".format(unknown[0])
        )
    prefix = ""
    if "prefix" in parsed:
        if len(parsed["prefix"]) != 1:
            raise _ApiError(400, "invalid_request", "query parameter 'prefix' must be given once")
        prefix = parsed["prefix"][0]
    limit = 100
    if "limit" in parsed:
        if len(parsed["limit"]) != 1:
            raise _ApiError(400, "invalid_request", "query parameter 'limit' must be given once")
        limit = _parse_limit(parsed["limit"][0])
    return prefix, limit


class RowServeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "rowserve/" + __version__

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if getattr(self.server, "verbose", False):
            sys.stderr.write("rowserve: {} - {}\n".format(self.address_string(), format % args))

    # -- responses ---------------------------------------------------------

    def _send_bytes(self, status: int, body: bytes, headers: Dict[str, str]) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(
        self, status: int, payload: Any, headers: Optional[Dict[str, str]] = None
    ) -> None:
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._send_bytes(status, body, headers or {})

    def _send_api_error(
        self,
        status: int,
        code: str,
        message: str,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        self._send_json(
            status,
            {"error": {"code": code, "message": message}},
            headers,
        )

    # -- request helpers ---------------------------------------------------

    def _read_json_object(self) -> Dict[str, Any]:
        media = self.headers.get("Content-Type")
        if media is None:
            raise _ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
        if media.split(";", 1)[0].strip().lower() != "application/json":
            raise _ApiError(415, "unsupported_media_type", "Content-Type must be application/json")
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise _ApiError(411, "length_required", "Content-Length is required")
        raw_length = raw_length.strip()
        if not raw_length.isdigit():
            raise _ApiError(400, "invalid_request", "invalid Content-Length")
        length = int(raw_length, 10)
        if length > MAX_BODY_BYTES:
            raise _ApiError(
                413,
                "payload_too_large",
                "request body is larger than {} bytes".format(MAX_BODY_BYTES),
            )
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise _ApiError(400, "invalid_json", "request body is incomplete")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise _ApiError(400, "invalid_json", "request body must be valid UTF-8 JSON") from None
        if not text.strip():
            raise _ApiError(400, "invalid_json", "request body must be valid JSON")
        try:
            value = loads_strict(text)
        except ValueError as exc:
            raise _ApiError(400, "invalid_json", "invalid JSON: {}".format(exc)) from None
        if not isinstance(value, dict):
            raise _ApiError(400, "invalid_request", "request body must be a JSON object")
        return value

    def _require_auth(self) -> None:
        if getattr(self.server, "no_auth", False):
            return
        header = self.headers.get("Authorization")
        if not header:
            raise _ApiError(
                401,
                "unauthorized",
                "missing or invalid bearer token",
                {"WWW-Authenticate": "Bearer"},
            )
        parts = header.strip().split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
            raise _ApiError(
                401,
                "unauthorized",
                "missing or invalid bearer token",
                {"WWW-Authenticate": "Bearer"},
            )
        digest = hashlib.sha256(parts[1].encode("utf-8")).digest()
        expected = getattr(self.server, "token_sha256", None)
        if expected is None or not hmac.compare_digest(digest, expected):
            raise _ApiError(
                401,
                "unauthorized",
                "missing or invalid bearer token",
                {"WWW-Authenticate": "Bearer"},
            )

    def _method_not_allowed(self, allow: str) -> None:
        raise _ApiError(405, "method_not_allowed", "method not allowed", {"Allow": allow})

    # -- dispatch ----------------------------------------------------------

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("HEAD")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PATCH(self) -> None:
        self._dispatch("PATCH")

    def do_OPTIONS(self) -> None:
        self._dispatch("OPTIONS")

    def _dispatch(self, method: str) -> None:
        try:
            parts = urlsplit(self.path)
            path = parts.path
            if path == "/healthz":
                if method not in ("GET", "HEAD"):
                    self._method_not_allowed("GET")
                self._send_json(
                    200,
                    {"ok": True, "service": "rowserve", "version": __version__},
                )
                return
            if not (path == "/v1" or path.startswith("/v1/")):
                raise _ApiError(404, "not_found", "route not found")
            client = str(self.client_address[0])
            decision = self.server.rate_limiter.check(client)
            if not decision.allowed:
                raise _ApiError(
                    429,
                    "rate_limited",
                    "rate limit exceeded",
                    {"Retry-After": str(decision.retry_after)},
                )
            self._require_auth()
            self._route(method, path, parts.query)
        except _ApiError as exc:
            self._send_api_error(exc.status, exc.code, exc.message, exc.headers)
        except InputError as exc:
            self._send_api_error(400, "invalid_request", str(exc))
        except StoreError as exc:
            if getattr(self.server, "verbose", False):
                sys.stderr.write("rowserve: storage error: {}\n".format(exc))
            self._send_api_error(500, "internal_error", "storage error")
        except Exception as exc:  # pragma: no cover - defensive boundary
            if getattr(self.server, "verbose", False):
                sys.stderr.write("rowserve: unexpected error: {}\n".format(exc))
            self._send_api_error(500, "internal_error", "internal server error")

    def _route(self, method: str, path: str, query: str) -> None:
        store: Store = self.server.store
        if path == "/v1/kv":
            if method != "GET":
                self._method_not_allowed("GET")
            prefix, limit = _parse_query(query)
            entries = store.list(prefix, limit)
            self._send_json(200, {"ok": True, "count": len(entries), "entries": entries})
            return
        if path.startswith("/v1/kv/"):
            raw_key = path[len("/v1/kv/") :]
            try:
                key = validate_key(unquote(raw_key))
            except InputError as exc:
                raise _ApiError(400, "invalid_key", str(exc)) from None
            if method == "GET":
                entry = store.get(key)
                if entry is None:
                    raise _ApiError(404, "not_found", "key not found: {}".format(key))
                self._send_json(200, entry)
                return
            if method == "PUT":
                body = self._read_json_object()
                unknown = sorted(set(body) - {"value", "ttl"})
                if unknown:
                    if len(unknown) == 1:
                        message = "unknown field '{}'".format(unknown[0])
                    else:
                        message = "unknown fields {}".format(
                            ", ".join("'{}'".format(name) for name in unknown)
                        )
                    raise _ApiError(400, "invalid_request", message)
                if "value" not in body:
                    raise _ApiError(400, "invalid_request", "missing required field 'value'")
                entry = store.put(key, body["value"], body.get("ttl"))
                status = 201 if entry["revision"] == 1 else 200
                self._send_json(status, entry)
                return
            if method == "DELETE":
                if not store.delete(key):
                    raise _ApiError(404, "not_found", "key not found: {}".format(key))
                self._send_json(200, {"deleted": True, "key": key})
                return
            self._method_not_allowed("GET, PUT, DELETE")
        if path == "/v1/batch":
            if method != "POST":
                self._method_not_allowed("POST")
            body = self._read_json_object()
            ops = extract_ops(body)
            result = store.batch(ops)
            self._send_json(
                200,
                {
                    "ok": result["missing"] == 0,
                    "count": result["count"],
                    "results": result["results"],
                    "missing": result["missing"],
                },
            )
            return
        if path == "/v1/stats":
            if method != "GET":
                self._method_not_allowed("GET")
            payload: Dict[str, Any] = {"ok": True}
            payload.update(store.stats())
            self._send_json(200, payload)
            return
        raise _ApiError(404, "not_found", "route not found")


class RowServeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: Tuple[str, int],
        store: Store,
        limiter: RateLimiter,
        token_sha256: Optional[bytes],
        no_auth: bool,
        verbose: bool = False,
    ) -> None:
        self.store = store
        self.rate_limiter = limiter
        self.token_sha256 = token_sha256
        self.no_auth = no_auth
        self.verbose = verbose
        super().__init__(address, RowServeHandler)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.store.close()


def create_server(
    db_path: Any,
    host: str = "127.0.0.1",
    port: int = 8787,
    token: Optional[str] = None,
    no_auth: bool = False,
    rate_limit: int = 120,
    rate_window: int = 60,
    clock: Optional[Callable[[], float]] = None,
    verbose: bool = False,
) -> RowServeHTTPServer:
    if not isinstance(host, str) or not host:
        raise InputError("host must not be empty")
    if isinstance(port, bool) or not isinstance(port, int) or port < 0 or port > 65535:
        raise InputError("port must be an integer between 0 and 65535")
    rate_limit, rate_window = validate_rate(rate_limit, rate_window)
    if no_auth:
        if host not in LOOPBACK_HOSTS:
            raise InputError("--no-auth is only allowed on a loopback host")
        if token is not None:
            raise InputError("cannot combine no_auth with a token")
        token_sha256: Optional[bytes] = None
    else:
        if not isinstance(token, str) or not token:
            raise InputError(
                "a bearer token is required (use --token-file, ROWSERVE_TOKEN "
                "or --no-auth on loopback)"
            )
        if any(char.isspace() for char in token):
            raise InputError("bearer token must not contain whitespace")
        if len(token) < MIN_TOKEN_LENGTH:
            raise InputError("bearer token must be at least {} characters".format(MIN_TOKEN_LENGTH))
        token_sha256 = hashlib.sha256(token.encode("utf-8")).digest()
    store = Store(db_path, clock=clock)
    limiter = RateLimiter(rate_limit, rate_window, clock=clock)
    try:
        return RowServeHTTPServer((host, port), store, limiter, token_sha256, no_auth, verbose)
    except OSError as exc:
        store.close()
        detail = exc.strerror or str(exc)
        raise ServerError("cannot listen on {}:{}: {}".format(host, port, detail)) from None
