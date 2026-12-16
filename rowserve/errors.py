"""Error types shared by rowserve's store, server and CLI."""

from __future__ import annotations


class RowServeError(Exception):
    """Base class for expected rowserve failures."""

    exit_code = 2


class InputError(RowServeError):
    """Invalid user input, JSON or request data."""


class StoreError(RowServeError):
    """Database or filesystem failure."""


class ServerError(RowServeError):
    """HTTP server configuration or startup failure."""
