import sys
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from subako_function_sdk import _wire
from subako_function_sdk._host import Host, WasmHost, current_host, install_bounded_stderr
from subako_function_sdk._tool import failure

if TYPE_CHECKING:
    from collections.abc import Sequence

    from subako_function_sdk._tool import Tool

# The revision, keys and codes the Rust function SDK answers with.
REVISION = "2026-07-28"
PROTOCOL_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
CLIENT_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
UNSUPPORTED_PROTOCOL_VERSION = -32022
TOOLS_TTL_MS = 24 * 60 * 60 * 1000

# What Core refuses at upload.
MAX_TOOLS = 64
SCHEMA_MAX_BYTES = 64 * 1024
FUNCTIONS_MAX_BYTES = 256 * 1024

type Id = str | int | float
type Message = dict[str, object]


@dataclass
class _Serving:
    started: bool = False


serving = _Serving()
"""Whether `serve()` started; the runtime fails a `main.py` that returns without it."""


@dataclass(frozen=True)
class ServerInfo:
    name: str
    version: str = "0.0.0"


class Server:
    """Answers the worker's MCP request lines with `tools`."""

    def __init__(self, tools: Sequence[Tool], info: ServerInfo) -> None:
        _check_upload_limits(tools)
        self._tools = {tool.name: tool for tool in tools}
        self._listing = [tool.listing() for tool in tools]
        self._info = info

    def handle(self, line: str) -> str | None:
        """Return the answer line for one request line, or `None` for a notification or a response."""
        try:
            message = _wire.decode(line)
        except ValueError as error:
            return self._refuse(None, PARSE_ERROR, f"not JSON: {error}")
        if not isinstance(message, dict):
            return self._refuse(None, INVALID_REQUEST, "not a message")
        return self._handle_message(cast("Message", message))

    def _handle_message(self, message: Message) -> str | None:
        raw_id = message.get("id")
        id_ = raw_id if isinstance(raw_id, str | int | float) and not isinstance(raw_id, bool) else None
        if message.get("jsonrpc") != "2.0":
            return self._refuse(id_, INVALID_REQUEST, f"unknown JSON-RPC version: {message.get('jsonrpc')}")
        method = message.get("method")
        if not isinstance(method, str):
            if id_ is not None and ("result" in message or "error" in message):
                return None
            return self._refuse(id_, INVALID_REQUEST, "neither a request, a notification, nor a response")
        if id_ is None:
            return None
        params = _object(message.get("params"))
        try:
            return self._dispatch(id_, method, params)
        except Exception as error:
            # The last resort: every request gets an answer line, or the worker reports the call as broken.
            traceback.print_exception(error, file=sys.stderr)
            return self._respond(id_, failure(f"{type(error).__name__}: {error}"))

    def _dispatch(self, id_: Id, method: str, params: Message) -> str:
        if (refusal := self._check_meta(id_, _object(params.get("_meta")))) is not None:
            return refusal
        match method:
            case "server/discover":
                return self._respond(id_, {"supportedVersions": [REVISION], "capabilities": {"tools": {}}})
            case "tools/list":
                # Every tool is on the first page, so no cursor names another.
                if "cursor" in params:
                    return self._refuse(id_, INVALID_PARAMS, "no such cursor")
                return self._respond(id_, {"tools": self._listing, "ttlMs": TOOLS_TTL_MS, "cacheScope": "public"})
            case "tools/call":
                return self._call(id_, params)
            case _:
                return self._refuse(id_, METHOD_NOT_FOUND, f"unknown method: {method}")

    def _check_meta(self, id_: Id, meta: Message) -> str | None:
        version = meta.get(PROTOCOL_VERSION_KEY)
        if not isinstance(version, str):
            return self._refuse(
                id_, INVALID_PARAMS, f"missing _meta {PROTOCOL_VERSION_KEY}; this server speaks MCP {REVISION}"
            )
        if version != REVISION:
            return self._refuse(
                id_,
                UNSUPPORTED_PROTOCOL_VERSION,
                "Unsupported protocol version",
                {"supported": [REVISION], "requested": version},
            )
        if not isinstance(meta.get(CLIENT_CAPABILITIES_KEY), dict):
            return self._refuse(
                id_, INVALID_PARAMS, f"missing _meta {CLIENT_CAPABILITIES_KEY}; this server speaks MCP {REVISION}"
            )
        return None

    def _call(self, id_: Id, params: Message) -> str:
        name = params.get("name")
        if not isinstance(name, str):
            return self._refuse(id_, INVALID_PARAMS, "invalid tools/call params: name is not a string")
        tool = self._tools.get(name)
        if tool is None:
            return self._respond(id_, failure(f"unknown tool: {name}"))
        return self._respond(id_, tool.call(params.get("arguments")))

    def _respond(self, id_: Id, fields: dict[str, object]) -> str:
        result = {
            **fields,
            "resultType": "complete",
            "_meta": {SERVER_INFO_KEY: {"name": self._info.name, "version": self._info.version}},
        }
        return _wire.encode({"jsonrpc": "2.0", "id": id_, "result": result})

    def _refuse(self, id_: Id | None, code: int, message: str, data: object = None) -> str:
        error: dict[str, object] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return _wire.encode({"jsonrpc": "2.0", "id": id_, "error": error})


def serve(tools: Sequence[Tool], info: ServerInfo | None = None, host: Host | None = None) -> None:
    """Answer the worker's requests with `tools` until it closes stdin. Call it once, from `main.py`."""
    host = host or WasmHost()
    server = Server(tools, info or ServerInfo(name=host.package_name()))
    serving.started = True
    if isinstance(host, WasmHost):
        install_bounded_stderr()
    token = current_host.set(host)
    try:
        while (line := host.read_line()) is not None:
            if (answer := server.handle(line.decode(errors="replace"))) is not None:
                host.write_line(answer)
    finally:
        current_host.reset(token)


def _object(value: object) -> Message:
    return cast("Message", value) if isinstance(value, dict) else {}


def _check_upload_limits(tools: Sequence[Tool]) -> None:
    if not 1 <= len(tools) <= MAX_TOOLS:
        raise ValueError(f"a package serves 1 to {MAX_TOOLS} tools, not {len(tools)}")
    if duplicates := sorted({tool.name for tool in tools if [t.name for t in tools].count(tool.name) > 1}):
        raise ValueError(f"two tools are named {', '.join(duplicates)}")
    functions: list[dict[str, object]] = []
    for tool in tools:
        listing = tool.listing()
        for key in ("inputSchema", "outputSchema"):
            if key in listing and len(_wire.encode(listing[key]).encode()) > SCHEMA_MAX_BYTES:
                raise ValueError(f"tool {tool.name}: its {key} is over {SCHEMA_MAX_BYTES} bytes")
        functions.append(
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": listing["inputSchema"],
                "output_schema": listing.get("outputSchema", {}),
            }
        )
    # Core measures the function list as it stores it, names and descriptions included.
    if (size := len(_wire.encode(functions).encode())) > FUNCTIONS_MAX_BYTES:
        raise ValueError(f"the tools hold {size} bytes serialized, over {FUNCTIONS_MAX_BYTES} bytes")
