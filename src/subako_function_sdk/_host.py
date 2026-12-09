import importlib
import io
import json
import os
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Buffer

STDERR_MAX_BYTES = 64 * 1024
"""The worker fails every write past this much stderr."""

_TRUNCATED = b"\n[stderr truncated]\n"
_MANIFEST = Path("/package/subako-package.json")


class Host(Protocol):
    """What the SDK needs from Subako's function worker."""

    def read_line(self) -> bytes | None:
        """Return the next request line, or `None` once the worker has closed stdin."""
        ...

    def write_line(self, line: str) -> None:
        """Write one answer line to the worker."""
        ...

    def http_request(self, request: str) -> str:
        """Send an HTTP request as `subako_http` JSON and return its JSON answer; raise `OSError` on failure."""
        ...

    def package_name(self) -> str: ...


current_host: ContextVar[Host] = ContextVar("current_host")


class _SubakoModule(Protocol):
    def read_line(self) -> bytes | None: ...
    def http_request(self, request: str, /) -> str: ...


class WasmHost:
    """The host inside Subako's runtime, through its builtin `_subako` module."""

    def __init__(self) -> None:
        self._subako = cast("_SubakoModule", importlib.import_module("_subako"))

    def read_line(self) -> bytes | None:
        return self._subako.read_line()

    def write_line(self, line: str) -> None:
        _write_all(1, (line + "\n").encode())

    def http_request(self, request: str) -> str:
        return self._subako.http_request(request)

    def package_name(self) -> str:
        manifest: object = json.loads(_MANIFEST.read_text())
        name = cast("dict[str, object]", manifest).get("name") if isinstance(manifest, dict) else None
        if not isinstance(name, str):
            raise TypeError(f"{_MANIFEST} has no name")
        return name


class BoundedWriter(io.RawIOBase):
    """Writes to `fd` until `limit` bytes, then one marker, instead of failing every later write.

    The worker's own limit counts what anything else wrote to fd 2 too (a `logging` handler holding the
    original stderr), so a failed write also means the limit is reached.
    """

    def __init__(self, fd: int, limit: int = STDERR_MAX_BYTES) -> None:
        super().__init__()
        self._fd = fd
        self._left = limit - len(_TRUNCATED)

    def writable(self) -> bool:
        return True

    def write(self, b: Buffer, /) -> int:
        data = bytes(b)
        if self._left < 0:
            return len(data)
        try:
            if len(data) <= self._left:
                _write_all(self._fd, data)
                self._left -= len(data)
            else:
                _write_all(self._fd, data[: self._left] + _TRUNCATED)
                self._left = -1
        except OSError:
            self._left = -1
        return len(data)


def install_bounded_stderr() -> None:
    """Point `sys.stderr` and `sys.stdout` (which carry logs, not answers) at one bounded stream on fd 2."""
    stream = io.TextIOWrapper(
        io.BufferedWriter(BoundedWriter(2)), encoding="utf-8", errors="replace", line_buffering=True
    )
    sys.stderr = stream
    sys.stdout = stream


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]
