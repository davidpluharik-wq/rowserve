"""Small UTF-8 file helpers with stable error messages."""

from __future__ import annotations

import errno
from pathlib import Path

from rowserve.errors import InputError, StoreError


def describe_os_error(exc: OSError) -> str:
    if exc.errno == errno.ENOENT:
        return "file not found"
    if exc.errno == errno.EISDIR:
        return "is a directory"
    if exc.errno == errno.EACCES:
        return "permission denied"
    return exc.strerror or str(exc)


def read_text_file(path: str) -> str:
    target = Path(path)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        raise InputError("cannot read {}: file not found".format(path)) from None
    except IsADirectoryError:
        raise InputError("cannot read {}: is a directory".format(path)) from None
    except PermissionError:
        raise InputError("cannot read {}: permission denied".format(path)) from None
    except OSError as exc:
        raise InputError("cannot read {}: {}".format(path, describe_os_error(exc))) from None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("{} is not valid UTF-8".format(path)) from None


def read_token_file(path: str) -> str:
    text = read_text_file(path)
    token = text.strip()
    if not token:
        raise StoreError("token file {} is empty".format(path))
    return token
