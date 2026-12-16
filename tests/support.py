"""Shared helpers for rowserve tests: clocks, CLI runners and HTTP servers."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rowserve.server import create_server
from rowserve.store import init_db

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "rowserve-test-token-0123456789"


class FixedClock:
    """A manually advanced integer-second clock."""

    def __init__(self, start: float = 1768478400.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def set(self, moment: float) -> None:
        self.now = float(moment)


def run_tool(*args: str, timeout: float = 25.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return run_tool("-m", "rowserve", *args)


def invoke_cli(*args: str) -> Tuple[int, str, str]:
    from rowserve.cli import main

    stdout = io.StringIO()
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(list(args))
    except SystemExit as exc:
        code = int(exc.code or 0)
    return code, stdout.getvalue(), stderr.getvalue()


class TempDirTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="rowserve-test-")
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name)

    def make_db(self, name: str = "test.db") -> Path:
        return init_db(self.tmp / name)


@dataclass
class Response:
    status: int
    headers: Dict[str, str]
    raw: bytes
    json: Any


class RunningServer:
    def __init__(
        self,
        db_path: Path,
        token: Optional[str] = TOKEN,
        no_auth: bool = False,
        rate_limit: int = 0,
        rate_window: int = 60,
        clock: Optional[FixedClock] = None,
        verbose: bool = False,
    ) -> None:
        self.clock = clock if clock is not None else FixedClock()
        self.server = create_server(
            db_path,
            host="127.0.0.1",
            port=0,
            token=None if no_auth else token,
            no_auth=no_auth,
            rate_limit=rate_limit,
            rate_window=rate_window,
            clock=self.clock,
            verbose=verbose,
        )
        self.port = int(self.server.server_address[1])
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: Optional[Dict[str, str]] = None,
        token: Optional[str] = None,
        content_type: Optional[str] = "application/json",
    ) -> Response:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers: Dict[str, str] = dict(headers or {})
        if token is not None:
            request_headers["Authorization"] = "Bearer " + token
        data: Optional[bytes] = None
        if body is not None:
            if isinstance(body, bytes):
                data = body
            elif isinstance(body, str):
                data = body.encode("utf-8")
            else:
                data = json.dumps(body).encode("utf-8")
            if content_type is not None:
                request_headers.setdefault("Content-Type", content_type)
        try:
            connection.request(method, path, body=data, headers=request_headers)
            response = connection.getresponse()
            raw = response.read()
            parsed = None
            if raw:
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except ValueError:
                    parsed = None
            return Response(response.status, dict(response.getheaders()), raw, parsed)
        finally:
            connection.close()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def list_requests(host: str, port: int, request_text: str) -> Tuple[int, str]:
    """Send a raw HTTP/1.1 request and return the status line and full response."""
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.connect()
        connection.sock.sendall(request_text.encode("utf-8"))
        chunks: List[bytes] = []
        while True:
            data = connection.sock.recv(65536)
            if not data:
                break
            chunks.append(data)
        raw = b"".join(chunks).decode("utf-8", "replace")
        status_line = raw.splitlines()[0] if raw else ""
        status = int(status_line.split()[1]) if len(status_line.split()) > 1 else 0
        return status, raw
    finally:
        connection.close()
