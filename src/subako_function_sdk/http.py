"""HTTP through Subako's worker: https only, to hosts the agent's grant allows, credentials attached on the way out."""

import math
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from subako_function_sdk import _wire
from subako_function_sdk._host import current_host

REQUEST_MAX_BYTES = 8 * 1024 * 1024
"""The worker refuses a larger request; send a big body as a `VolumeFile`."""


class Method(StrEnum):
    GET = "GET"
    HEAD = "HEAD"
    POST = "POST"
    PUT = "PUT"
    PATCH = "PATCH"
    DELETE = "DELETE"
    OPTIONS = "OPTIONS"


@dataclass(frozen=True)
class JsonBody:
    """A body serialized as JSON."""

    value: object


@dataclass(frozen=True)
class VolumeFile:
    """A body streamed from a file under `/volume`, for anything large or binary."""

    path: str


@dataclass(frozen=True)
class InlineBody:
    text: str


@dataclass(frozen=True)
class FileBody:
    """A body the worker saved to `path` because the request named `save_to`."""

    path: str
    size: int


class HttpErrorKind(StrEnum):
    INVALID_REQUEST = "invalid_request"
    HOST_NOT_ALLOWED = "host_not_allowed"
    FORBIDDEN_DESTINATION = "forbidden_destination"
    CREDENTIAL_HEADER = "credential_header"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    TIMEOUT = "timeout"
    TOO_LARGE = "too_large"
    NOT_TEXT = "not_text"
    WRITE_BUDGET = "write_budget"
    BAD_PATH = "bad_path"
    CONNECTION = "connection"
    ABI = "abi"
    UNKNOWN = "unknown"


class HttpError(Exception):
    """Why a request produced no response, in a message written for the model."""

    def __init__(self, kind: HttpErrorKind, message: str, raw_kind: str | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.raw_kind = raw_kind or kind.value


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    """Lowercase names; repeated headers joined with ", "."""
    body: InlineBody | FileBody

    @property
    def text(self) -> str:
        """Return the body; raise `ValueError` when it was saved to a file."""
        if not isinstance(self.body, InlineBody):
            raise TypeError(f"the body was saved to {self.body.path}, so read that file")
        return self.body.text

    def json(self) -> object:
        return _wire.decode(self.text)


def request(
    url: str,
    *,
    method: Method = Method.GET,
    headers: dict[str, str] | None = None,
    body: str | JsonBody | VolumeFile | None = None,
    save_to: str | None = None,
    follow_redirects: bool | None = None,
    timeout: float | None = None,
) -> Response:
    """Send a request through the worker; raise `HttpError` when it produces no response."""
    wire: dict[str, object] = {"method": method.value, "url": url, "headers": headers or {}}
    if body is not None:
        wire["body"] = _body_wire(body)
    wire["output"] = {"type": "inline"} if save_to is None else {"type": "file", "path": save_to}
    if follow_redirects is not None:
        wire["follow_redirects"] = follow_redirects
    if timeout is not None:
        wire["timeout_ms"] = max(1, math.ceil(timeout * 1000))
    encoded = _wire.encode(wire)
    if len(encoded.encode()) > REQUEST_MAX_BYTES:
        raise HttpError(
            HttpErrorKind.TOO_LARGE, f"the request is over {REQUEST_MAX_BYTES} bytes; send the body as a VolumeFile"
        )
    host = current_host.get(None)
    if host is None:
        raise HttpError(HttpErrorKind.ABI, "http works only inside a tool that serve() is running")
    try:
        answer = _wire.decode(host.http_request(encoded))
    except (OSError, ValueError) as error:
        raise HttpError(HttpErrorKind.ABI, str(error)) from error
    return _read_answer(answer)


def get(url: str, headers: dict[str, str] | None = None) -> Response:
    """Fetch `url`, its body inline as text."""
    return request(url, headers=headers)


def _body_wire(body: str | JsonBody | VolumeFile) -> dict[str, object]:
    match body:
        case str():
            return {"type": "text", "text": body}
        case JsonBody(value=value):
            return {"type": "json", "json": value}
        case VolumeFile(path=path):
            return {"type": "file", "path": path}


def _read_answer(answer: object) -> Response:
    fields = _object(answer, "answer")
    if "error" in fields:
        error = _object(fields["error"], "error")
        raw_kind, message = _string(error, "kind"), _string(error, "message")
        kind = HttpErrorKind(raw_kind) if raw_kind in HttpErrorKind else HttpErrorKind.UNKNOWN
        raise HttpError(kind, message, raw_kind)
    ok = _object(fields.get("ok"), "ok")
    headers = _object(ok.get("headers"), "headers")
    if not all(isinstance(value, str) for value in headers.values()):
        raise _abi("headers holds a value that is not a string")
    received = _object(ok.get("body"), "body")
    match received.get("type"):
        case "inline":
            body: InlineBody | FileBody = InlineBody(_string(received, "text"))
        case "file":
            body = FileBody(_string(received, "path"), _integer(received, "bytes"))
        case other:
            raise _abi(f"body has type {other!r}")
    return Response(status=_integer(ok, "status"), headers=cast("dict[str, str]", headers), body=body)


def _object(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _abi(f"{name} is not an object")
    return cast("dict[str, object]", value)


def _string(fields: dict[str, object], key: str) -> str:
    value = fields.get(key)
    if not isinstance(value, str):
        raise _abi(f"{key} is not a string")
    return value


def _integer(fields: dict[str, object], key: str) -> int:
    value = fields.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise _abi(f"{key} is not an integer")
    return value


def _abi(problem: str) -> HttpError:
    return HttpError(HttpErrorKind.ABI, f"the worker's answer is not what this SDK reads: {problem}")
