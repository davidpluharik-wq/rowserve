"""Tests for the rowserve HTTP JSON API."""

from __future__ import annotations

import json
import unittest

from rowserve import __version__
from rowserve.errors import InputError, ServerError, StoreError
from rowserve.server import MAX_BODY_BYTES, MIN_TOKEN_LENGTH, create_server
from rowserve.store import init_db
from tests.support import (
    TOKEN,
    FixedClock,
    Response,
    RunningServer,
    TempDirTestCase,
    list_requests,
)

ENTRY_KEYS = ["key", "value", "expires_at", "updated_at", "revision"]


class HttpTestCase(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.clock = FixedClock(1768478400.0)
        self.db = init_db(self.tmp / "test.db")

    def start(
        self,
        token: str = TOKEN,
        no_auth: bool = False,
        rate_limit: int = 0,
        rate_window: int = 60,
    ) -> RunningServer:
        harness = RunningServer(
            self.db,
            token=token,
            no_auth=no_auth,
            rate_limit=rate_limit,
            rate_window=rate_window,
            clock=self.clock,
        )
        self.addCleanup(harness.close)
        return harness

    def assert_error(
        self,
        response: Response,
        status: int,
        code: str,
        message: str = None,
    ) -> None:
        self.assertEqual(response.status, status, response.raw)
        payload = response.json
        self.assertIsInstance(payload, dict, response.raw)
        self.assertEqual(list(payload), ["error"])
        self.assertEqual(list(payload["error"]), ["code", "message"])
        self.assertEqual(payload["error"]["code"], code)
        if message is not None:
            self.assertEqual(payload["error"]["message"], message)


class HealthAndAuthTests(HttpTestCase):
    def test_healthz_needs_no_auth_or_rate_limit(self):
        server = self.start(rate_limit=1)
        response = server.request("GET", "/healthz")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json, {"ok": True, "service": "rowserve", "version": __version__})
        self.assertEqual(response.headers["Content-Type"], "application/json; charset=utf-8")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Connection"], "close")
        for _ in range(3):
            self.assertEqual(server.request("GET", "/healthz").status, 200)

    def test_head_healthz_has_no_body(self):
        server = self.start()
        response = server.request("HEAD", "/healthz")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.raw, b"")
        self.assertGreater(int(response.headers["Content-Length"]), 0)

    def test_post_healthz_is_method_not_allowed(self):
        server = self.start()
        response = server.request("POST", "/healthz", body={})
        self.assert_error(response, 405, "method_not_allowed", "method not allowed")
        self.assertEqual(response.headers["Allow"], "GET")

    def test_missing_token_is_unauthorized(self):
        server = self.start()
        response = server.request("GET", "/v1/kv")
        self.assert_error(response, 401, "unauthorized", "missing or invalid bearer token")
        self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

    def test_wrong_token_is_unauthorized(self):
        server = self.start()
        response = server.request("GET", "/v1/stats", token="wrong-token-0123456789")
        self.assert_error(response, 401, "unauthorized", "missing or invalid bearer token")

    def test_malformed_authorization_headers(self):
        server = self.start()
        for header in ("", "Bearer", "Bearer ", "Basic abc", "bearerx " + TOKEN, "Bearer a b"):
            with self.subTest(header=header):
                response = server.request(
                    "GET", "/v1/stats", headers={"Authorization": header}, token=None
                )
                self.assert_error(response, 401, "unauthorized", "missing or invalid bearer token")

    def test_bearer_scheme_is_case_insensitive(self):
        server = self.start()
        response = server.request(
            "GET", "/v1/stats", headers={"Authorization": "bearer " + TOKEN}, token=None
        )
        self.assertEqual(response.status, 200)
        self.assertTrue(response.json["ok"])

    def test_no_auth_allows_requests_without_header(self):
        server = self.start(no_auth=True)
        response = server.request("GET", "/v1/kv")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.json, {"ok": True, "count": 0, "entries": []})

    def test_unknown_route_requires_auth_first(self):
        server = self.start()
        self.assert_error(server.request("GET", "/v1/nope"), 401, "unauthorized")
        self.assert_error(
            server.request("GET", "/elsewhere", token=TOKEN),
            404,
            "not_found",
            "route not found",
        )

    def test_unknown_v1_route_with_auth(self):
        server = self.start()
        for path in ("/v1", "/v1/nope", "/v1/kvx"):
            with self.subTest(path=path):
                response = server.request("GET", path, token=TOKEN)
                self.assert_error(response, 404, "not_found", "route not found")

    def test_verbose_setting_is_accepted(self):
        harness = RunningServer(self.db, token=TOKEN, rate_limit=0, clock=self.clock, verbose=True)
        self.addCleanup(harness.close)
        response = harness.request("GET", "/healthz")
        self.assertEqual(response.status, 200)


class ItemEndpointTests(HttpTestCase):
    def test_put_get_delete_roundtrip(self):
        server = self.start()
        created = server.request(
            "PUT", "/v1/kv/config.region", body={"value": "eu-west-1"}, token=TOKEN
        )
        self.assertEqual(created.status, 201)
        self.assertEqual(list(created.json), ENTRY_KEYS)
        self.assertEqual(
            created.json,
            {
                "key": "config.region",
                "value": "eu-west-1",
                "expires_at": None,
                "updated_at": 1768478400,
                "revision": 1,
            },
        )
        fetched = server.request("GET", "/v1/kv/config.region", token=TOKEN)
        self.assertEqual(fetched.status, 200)
        self.assertEqual(fetched.json, created.json)
        updated = server.request(
            "PUT", "/v1/kv/config.region", body={"value": "us-east-1"}, token=TOKEN
        )
        self.assertEqual(updated.status, 200)
        self.assertEqual(updated.json["revision"], 2)
        self.assertEqual(updated.json["value"], "us-east-1")
        deleted = server.request("DELETE", "/v1/kv/config.region", token=TOKEN)
        self.assertEqual(deleted.status, 200)
        self.assertEqual(deleted.json, {"deleted": True, "key": "config.region"})
        self.assert_error(
            server.request("GET", "/v1/kv/config.region", token=TOKEN),
            404,
            "not_found",
            "key not found: config.region",
        )
        self.assert_error(
            server.request("DELETE", "/v1/kv/config.region", token=TOKEN),
            404,
            "not_found",
            "key not found: config.region",
        )

    def test_value_types_roundtrip(self):
        server = self.start()
        values = [None, False, True, 0, -1.5, "", "text", [], {}, {"a": [1, {"b": None}]}]
        for index, value in enumerate(values):
            with self.subTest(value=value):
                response = server.request(
                    "PUT", "/v1/kv/k{}".format(index), body={"value": value}, token=TOKEN
                )
                self.assertEqual(response.status, 201)
                self.assertEqual(response.json["value"], value)
                fetched = server.request("GET", "/v1/kv/k{}".format(index), token=TOKEN)
                self.assertEqual(fetched.status, 200)
                self.assertEqual(fetched.json["value"], value)

    def test_recreate_after_delete_returns_201(self):
        server = self.start()
        server.request("PUT", "/v1/kv/a", body={"value": 1}, token=TOKEN)
        server.request("DELETE", "/v1/kv/a", token=TOKEN)
        response = server.request("PUT", "/v1/kv/a", body={"value": 2}, token=TOKEN)
        self.assertEqual(response.status, 201)
        self.assertEqual(response.json["revision"], 1)

    def test_ttl_expiry_with_clock(self):
        server = self.start()
        created = server.request("PUT", "/v1/kv/temp", body={"value": "x", "ttl": 10}, token=TOKEN)
        self.assertEqual(created.json["expires_at"], 1768478410)
        self.clock.advance(9)
        self.assertEqual(server.request("GET", "/v1/kv/temp", token=TOKEN).status, 200)
        self.clock.advance(1)
        self.assert_error(
            server.request("GET", "/v1/kv/temp", token=TOKEN),
            404,
            "not_found",
            "key not found: temp",
        )

    def test_put_validation_errors(self):
        server = self.start()
        cases = [
            ({"ttl": 5}, "missing required field 'value'"),
            ({"value": 1, "extra": 2}, "unknown field 'extra'"),
            ({"value": 1, "ttl": 0}, "ttl must be a positive integer"),
            ({"value": 1, "ttl": "5"}, "ttl must be a positive integer"),
            ({"value": 1, "ttl": True}, "ttl must be a positive integer"),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                response = server.request("PUT", "/v1/kv/a", body=body, token=TOKEN)
                self.assert_error(response, 400, "invalid_request", message)
        self.assertEqual(server.request("GET", "/v1/kv/a", token=TOKEN).status, 404)

    def test_put_multiple_unknown_fields(self):
        server = self.start()
        response = server.request("PUT", "/v1/kv/a", body={"value": 1, "x": 1, "y": 2}, token=TOKEN)
        self.assert_error(response, 400, "invalid_request", "unknown fields 'x', 'y'")

    def test_invalid_keys(self):
        server = self.start()
        for path in ("/v1/kv/", "/v1/kv/bad%20key", "/v1/kv/bad%2Fkey", "/v1/kv/.start"):
            with self.subTest(path=path):
                response = server.request("PUT", path, body={"value": 1}, token=TOKEN)
                self.assertEqual(response.status, 400)
                self.assertEqual(response.json["error"]["code"], "invalid_key")

    def test_key_percent_encoding_decodes(self):
        server = self.start()
        response = server.request(
            "PUT", "/v1/kv/session%3Ademo", body={"value": {"user": "demo"}}, token=TOKEN
        )
        self.assertEqual(response.status, 201)
        self.assertEqual(response.json["key"], "session:demo")
        self.assertEqual(server.request("GET", "/v1/kv/session:demo", token=TOKEN).status, 200)


class BodyHandlingTests(HttpTestCase):
    def test_content_type_required(self):
        server = self.start()
        for content_type in (None, "text/plain", "application/jsonx"):
            with self.subTest(content_type=content_type):
                response = server.request(
                    "PUT",
                    "/v1/kv/a",
                    body={"value": 1},
                    token=TOKEN,
                    content_type=content_type,
                )
                self.assert_error(
                    response,
                    415,
                    "unsupported_media_type",
                    "Content-Type must be application/json",
                )

    def test_content_type_parameters_accepted(self):
        server = self.start()
        response = server.request(
            "PUT",
            "/v1/kv/a",
            body={"value": 1},
            token=TOKEN,
            content_type="application/json; charset=utf-8",
        )
        self.assertEqual(response.status, 201)

    def test_invalid_json_bodies(self):
        server = self.start()
        cases = [
            (b"{bad", "invalid_json", "invalid JSON: "),
            (b"", "invalid_json", "request body must be valid JSON"),
            (b"\xff\xfe", "invalid_json", "request body must be valid UTF-8 JSON"),
            (b'{"value": NaN}', "invalid_json", "invalid JSON: invalid JSON constant NaN"),
            (b"[1, 2]", "invalid_request", "request body must be a JSON object"),
            (b'"text"', "invalid_request", "request body must be a JSON object"),
        ]
        for body, code, message in cases:
            with self.subTest(body=body):
                response = server.request("PUT", "/v1/kv/a", body=body, token=TOKEN)
                self.assertEqual(response.status, 400, response.raw)
                self.assertEqual(response.json["error"]["code"], code)
                if message.endswith(": "):
                    self.assertTrue(response.json["error"]["message"].startswith(message))
                else:
                    self.assertEqual(response.json["error"]["message"], message)

    def test_missing_content_length_is_411(self):
        server = self.start()
        request = (
            "PUT /v1/kv/a HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Authorization: Bearer {}\r\n"
            "Content-Type: application/json\r\n"
            "Connection: close\r\n\r\n".format(TOKEN)
        )
        status, raw = list_requests("127.0.0.1", server.port, request)
        self.assertEqual(status, 411, raw)
        payload = json.loads(raw.split("\r\n\r\n", 1)[1])
        self.assertEqual(payload["error"]["code"], "length_required")
        self.assertEqual(payload["error"]["message"], "Content-Length is required")

    def test_oversized_content_length_is_413(self):
        server = self.start()
        request = (
            "PUT /v1/kv/a HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Authorization: Bearer {}\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: {}\r\n"
            "Connection: close\r\n\r\n".format(TOKEN, MAX_BODY_BYTES + 1)
        )
        status, raw = list_requests("127.0.0.1", server.port, request)
        self.assertEqual(status, 413, raw)
        payload = json.loads(raw.split("\r\n\r\n", 1)[1])
        self.assertEqual(payload["error"]["code"], "payload_too_large")
        self.assertEqual(
            payload["error"]["message"],
            "request body is larger than {} bytes".format(MAX_BODY_BYTES),
        )

    def test_invalid_content_length_is_400(self):
        server = self.start()
        request = (
            "PUT /v1/kv/a HTTP/1.1\r\n"
            "Host: localhost\r\n"
            "Authorization: Bearer {}\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: nope\r\n"
            "Connection: close\r\n\r\n".format(TOKEN)
        )
        status, raw = list_requests("127.0.0.1", server.port, request)
        self.assertEqual(status, 400, raw)
        payload = json.loads(raw.split("\r\n\r\n", 1)[1])
        self.assertEqual(payload["error"]["message"], "invalid Content-Length")


class ListAndStatsTests(HttpTestCase):
    def seed(self, server: RunningServer) -> None:
        for key, value in (("b", 2), ("a", 1), ("config.x", "x"), ("config.y", "y")):
            response = server.request("PUT", "/v1/kv/" + key, body={"value": value}, token=TOKEN)
            self.assertEqual(response.status, 201)

    def test_list_all_sorted(self):
        server = self.start()
        self.seed(server)
        response = server.request("GET", "/v1/kv", token=TOKEN)
        self.assertEqual(response.status, 200)
        self.assertEqual(list(response.json), ["ok", "count", "entries"])
        self.assertTrue(response.json["ok"])
        self.assertEqual(response.json["count"], 4)
        self.assertEqual(
            [entry["key"] for entry in response.json["entries"]],
            ["a", "b", "config.x", "config.y"],
        )
        self.assertEqual(list(response.json["entries"][0]), ENTRY_KEYS)

    def test_list_prefix_and_limit(self):
        server = self.start()
        self.seed(server)
        response = server.request("GET", "/v1/kv?prefix=config.&limit=1", token=TOKEN)
        self.assertEqual(response.status, 200)
        self.assertEqual([entry["key"] for entry in response.json["entries"]], ["config.x"])
        self.assertEqual(response.json["count"], 1)
        empty = server.request("GET", "/v1/kv?prefix=zzz", token=TOKEN)
        self.assertEqual(empty.json, {"ok": True, "count": 0, "entries": []})

    def test_list_query_validation(self):
        server = self.start()
        cases = [
            "/v1/kv?limit=0",
            "/v1/kv?limit=1001",
            "/v1/kv?limit=abc",
            "/v1/kv?limit=",
            "/v1/kv?prefix=a&prefix=b",
            "/v1/kv?limit=1&limit=2",
            "/v1/kv?other=1",
        ]
        for path in cases:
            with self.subTest(path=path):
                response = server.request("GET", path, token=TOKEN)
                self.assertEqual(response.status, 400, response.raw)
                self.assertEqual(response.json["error"]["code"], "invalid_request")

    def test_stats_endpoint(self):
        server = self.start()
        self.seed(server)
        server.request("PUT", "/v1/kv/with-ttl", body={"value": "v", "ttl": 60}, token=TOKEN)
        response = server.request("GET", "/v1/stats", token=TOKEN)
        self.assertEqual(response.status, 200)
        self.assertEqual(
            list(response.json),
            ["ok", "keys", "bytes", "ttl_keys", "expired_purged"],
        )
        self.assertTrue(response.json["ok"])
        self.assertEqual(response.json["keys"], 5)
        self.assertEqual(response.json["ttl_keys"], 1)
        self.assertEqual(response.json["expired_purged"], 0)
        self.assertGreater(response.json["bytes"], 0)

    def test_stats_purges_expired_keys(self):
        server = self.start()
        server.request("PUT", "/v1/kv/temp", body={"value": 1, "ttl": 5}, token=TOKEN)
        self.clock.advance(5)
        response = server.request("GET", "/v1/stats", token=TOKEN)
        self.assertEqual(response.json["expired_purged"], 1)
        self.assertEqual(response.json["keys"], 0)
        self.assertEqual(response.json["ttl_keys"], 0)


class BatchEndpointTests(HttpTestCase):
    def test_batch_roundtrip(self):
        server = self.start()
        response = server.request(
            "POST",
            "/v1/batch",
            body={
                "ops": [
                    {"op": "put", "key": "a", "value": 1},
                    {"op": "put", "key": "b", "value": {"x": True}},
                    {"op": "get", "key": "a"},
                    {"op": "delete", "key": "b"},
                    {"op": "get", "key": "b"},
                ]
            },
            token=TOKEN,
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(list(response.json), ["ok", "count", "results", "missing"])
        self.assertFalse(response.json["ok"])
        self.assertEqual(response.json["count"], 5)
        self.assertEqual(response.json["missing"], 1)
        results = response.json["results"]
        self.assertEqual([item["op"] for item in results], ["put", "put", "get", "delete", "get"])
        self.assertEqual(results[2]["entry"]["value"], 1)
        self.assertTrue(results[3]["deleted"])
        self.assertIsNone(results[4]["entry"])

    def test_batch_all_found_is_ok(self):
        server = self.start()
        response = server.request(
            "POST",
            "/v1/batch",
            body={"ops": [{"op": "put", "key": "a", "value": 1}, {"op": "get", "key": "a"}]},
            token=TOKEN,
        )
        self.assertEqual(response.status, 200)
        self.assertTrue(response.json["ok"])
        self.assertEqual(response.json["missing"], 0)

    def test_batch_validation_errors_are_atomic(self):
        server = self.start()
        cases = [
            ({}, "missing required field 'ops'"),
            ({"ops": {}}, "'ops' must be a list"),
            ({"ops": [], "x": 1}, "unknown field 'x'"),
            (
                {"ops": [{"op": "put", "key": "a", "value": 1}, {"op": "bad", "key": "a"}]},
                "ops[1]: 'op' must be one of put, delete, get",
            ),
            ({"ops": [{"op": "get"}]}, "ops[0]: missing required field 'key'"),
        ]
        for body, message in cases:
            with self.subTest(body=body):
                response = server.request("POST", "/v1/batch", body=body, token=TOKEN)
                self.assert_error(response, 400, "invalid_request", message)
        self.assertEqual(server.request("GET", "/v1/kv/a", token=TOKEN).status, 404)

    def test_batch_requires_json_object_body(self):
        server = self.start()
        response = server.request("POST", "/v1/batch", body=[], token=TOKEN)
        self.assert_error(response, 400, "invalid_request", "request body must be a JSON object")


class MethodAndRateLimitTests(HttpTestCase):
    def test_method_not_allowed_on_collection(self):
        server = self.start()
        response = server.request("DELETE", "/v1/kv", token=TOKEN)
        self.assert_error(response, 405, "method_not_allowed", "method not allowed")
        self.assertEqual(response.headers["Allow"], "GET")

    def test_method_not_allowed_on_item(self):
        server = self.start()
        for method in ("POST", "PATCH", "OPTIONS", "HEAD"):
            with self.subTest(method=method):
                response = server.request(method, "/v1/kv/a", body={"value": 1}, token=TOKEN)
                self.assertEqual(response.status, 405, response.raw)
                self.assertEqual(response.headers["Allow"], "GET, PUT, DELETE")
                if method == "HEAD":
                    self.assertEqual(response.raw, b"")

    def test_method_not_allowed_on_batch_and_stats(self):
        server = self.start()
        response = server.request("GET", "/v1/batch", token=TOKEN)
        self.assert_error(response, 405, "method_not_allowed", "method not allowed")
        self.assertEqual(response.headers["Allow"], "POST")
        response = server.request("POST", "/v1/stats", body={}, token=TOKEN)
        self.assert_error(response, 405, "method_not_allowed", "method not allowed")
        self.assertEqual(response.headers["Allow"], "GET")

    def test_rate_limit_returns_429_with_retry_after(self):
        server = self.start(no_auth=True, rate_limit=2, rate_window=60)
        self.assertEqual(server.request("GET", "/v1/stats").status, 200)
        self.assertEqual(server.request("GET", "/v1/stats").status, 200)
        response = server.request("GET", "/v1/stats")
        self.assert_error(response, 429, "rate_limited", "rate limit exceeded")
        self.assertEqual(response.headers["Retry-After"], "60")
        self.assertEqual(server.request("GET", "/healthz").status, 200)
        self.clock.advance(59)
        response = server.request("GET", "/v1/stats")
        self.assertEqual(response.status, 429)
        self.assertEqual(response.headers["Retry-After"], "1")
        self.clock.advance(1)
        self.assertEqual(server.request("GET", "/v1/stats").status, 200)

    def test_unauthorized_requests_count_toward_rate_limit(self):
        server = self.start(rate_limit=1, rate_window=60)
        self.assertEqual(
            server.request("GET", "/v1/stats", token="wrong-token-0123456789").status, 401
        )
        response = server.request("GET", "/v1/stats", token=TOKEN)
        self.assertEqual(response.status, 429)
        self.assertEqual(response.headers["Retry-After"], "60")

    def test_rate_limit_counts_across_endpoints(self):
        server = self.start(no_auth=True, rate_limit=2, rate_window=60)
        self.assertEqual(server.request("GET", "/v1/kv").status, 200)
        self.assertEqual(server.request("GET", "/v1/stats").status, 200)
        self.assertEqual(server.request("GET", "/v1/kv").status, 429)


class CreateServerTests(TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.db = init_db(self.tmp / "test.db")

    def test_no_auth_requires_loopback_host(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, host="0.0.0.0", no_auth=True)
        self.assertEqual(str(caught.exception), "--no-auth is only allowed on a loopback host")

    def test_no_auth_cannot_combine_with_token(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, host="127.0.0.1", no_auth=True, token=TOKEN)
        self.assertEqual(str(caught.exception), "cannot combine no_auth with a token")

    def test_token_is_required(self):
        for token in (None, ""):
            with self.subTest(token=token):
                with self.assertRaises(InputError) as caught:
                    create_server(self.db, token=token)
                self.assertEqual(
                    str(caught.exception),
                    "a bearer token is required (use --token-file, ROWSERVE_TOKEN "
                    "or --no-auth on loopback)",
                )

    def test_token_too_short(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, token="x" * (MIN_TOKEN_LENGTH - 1))
        self.assertEqual(
            str(caught.exception),
            "bearer token must be at least 16 characters",
        )

    def test_token_whitespace_rejected(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, token="valid-token-12345 with space")
        self.assertEqual(str(caught.exception), "bearer token must not contain whitespace")

    def test_host_and_port_validation(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, host="", token=TOKEN)
        self.assertEqual(str(caught.exception), "host must not be empty")
        for port in (-1, 65536, True, "80"):
            with self.subTest(port=port):
                with self.assertRaises(InputError) as caught:
                    create_server(self.db, port=port, token=TOKEN)
                self.assertEqual(
                    str(caught.exception), "port must be an integer between 0 and 65535"
                )

    def test_rate_validation_errors(self):
        with self.assertRaises(InputError) as caught:
            create_server(self.db, token=TOKEN, rate_limit=-1)
        self.assertEqual(str(caught.exception), "rate limit must be a non-negative integer")
        with self.assertRaises(InputError) as caught:
            create_server(self.db, token=TOKEN, rate_window=0)
        self.assertEqual(str(caught.exception), "rate window must be a positive integer")

    def test_missing_database(self):
        with self.assertRaises(StoreError) as caught:
            create_server(self.tmp / "missing.db", token=TOKEN)
        self.assertIn("database not found", str(caught.exception))

    def test_port_in_use_is_server_error(self):
        first = create_server(self.db, host="127.0.0.1", port=0, token=TOKEN)
        self.addCleanup(first.server_close)
        port = first.server_address[1]
        second_db = init_db(self.tmp / "second.db")
        with self.assertRaises(ServerError) as caught:
            create_server(second_db, host="127.0.0.1", port=port, token=TOKEN)
        self.assertTrue(
            str(caught.exception).startswith("cannot listen on 127.0.0.1:{}: ".format(port))
        )

    def test_no_auth_on_localhost_works(self):
        server = create_server(self.db, host="localhost", port=0, no_auth=True)
        try:
            self.assertIsNone(server.token_sha256)
            self.assertTrue(server.no_auth)
            self.assertGreater(server.server_address[1], 0)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
