import json
from dataclasses import dataclass
from typing import Annotated

import pytest
from inline_snapshot import snapshot

from subako_function_sdk import Param, tool
from subako_function_sdk._server import Server, ServerInfo

META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "subako", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


@dataclass
class Repo:
    owner: str
    limit: int


@tool
def repo(owner: Annotated[str, Param("GitHub owner")], limit: int = 10) -> Repo:
    """A repository."""
    return Repo(owner=owner, limit=limit)


SERVER = Server([repo], ServerInfo(name="package", version="0.0.0"))


def ask(method: str, params: dict[str, object] | None = None, meta: dict[str, object] = META) -> dict[str, object]:
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": meta}})
    answer = SERVER.handle(line)
    assert answer is not None
    assert "\n" not in answer
    return json.loads(answer)


def test_discovers_the_revision_and_tools() -> None:
    assert ask("server/discover") == snapshot(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "supportedVersions": ["2026-07-28"],
                "capabilities": {"tools": {}},
                "resultType": "complete",
                "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "package", "version": "0.0.0"}},
            },
        }
    )


def test_lists_every_tool_with_its_schemas() -> None:
    assert ask("tools/list")["result"] == snapshot(
        {
            "tools": [
                {
                    "name": "repo",
                    "description": "A repository.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "owner": {"type": "string", "description": "GitHub owner"},
                            "limit": {"type": "integer", "default": 10},
                        },
                        "required": ["owner"],
                    },
                    "outputSchema": {
                        "type": "object",
                        "properties": {"owner": {"type": "string"}, "limit": {"type": "integer"}},
                        "required": ["owner", "limit"],
                        "additionalProperties": False,
                    },
                }
            ],
            "ttlMs": 86400000,
            "cacheScope": "public",
            "resultType": "complete",
            "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "package", "version": "0.0.0"}},
        }
    )


def test_refuses_a_cursor_since_every_tool_is_on_the_first_page() -> None:
    assert ask("tools/list", {"cursor": "2"})["error"] == {"code": -32602, "message": "no such cursor"}


def test_refuses_another_revision_naming_the_one_it_speaks() -> None:
    meta = {**META, "io.modelcontextprotocol/protocolVersion": "2025-11-25"}
    assert ask("server/discover", meta=meta)["error"] == snapshot(
        {
            "code": -32022,
            "message": "Unsupported protocol version",
            "data": {"supported": ["2026-07-28"], "requested": "2025-11-25"},
        }
    )


def test_refuses_a_request_without_client_capabilities() -> None:
    meta = {key: value for key, value in META.items() if key != "io.modelcontextprotocol/clientCapabilities"}
    assert ask("server/discover", meta=meta)["error"] == snapshot(
        {
            "code": -32602,
            "message": "missing _meta io.modelcontextprotocol/clientCapabilities; this server speaks MCP 2026-07-28",
        }
    )


def test_refuses_an_unknown_method() -> None:
    assert ask("resources/list")["error"] == {"code": -32601, "message": "unknown method: resources/list"}


@pytest.mark.parametrize(
    ("line", "answer"),
    [
        ("{nope", {"id": None, "code": -32700}),
        ('{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{"x":NaN}}', {"id": None, "code": -32700}),
        ("[]", {"id": None, "code": -32600}),
        ('{"jsonrpc":"1.0","id":3,"method":"tools/list"}', {"id": 3, "code": -32600}),
        ('{"jsonrpc":"2.0","id":4,"method":"tools/list","params":[]}', {"id": 4, "code": -32602}),
        ("[" * 600 + "]" * 600, {"id": None, "code": -32700}),
    ],
)
def test_refuses_lines_that_are_not_requests(line: str, answer: dict[str, object]) -> None:
    answered = SERVER.handle(line)
    assert answered is not None
    message = json.loads(answered)
    assert {"id": message["id"], "code": message["error"]["code"]} == answer


def test_ignores_notifications_and_responses() -> None:
    assert SERVER.handle('{"jsonrpc":"2.0","method":"notifications/cancelled","params":{}}') is None
    assert SERVER.handle('{"jsonrpc":"2.0","id":9,"result":{}}') is None


def test_a_boolean_id_is_no_id_so_the_request_is_a_notification() -> None:
    assert SERVER.handle('{"jsonrpc":"2.0","id":true,"method":"tools/list"}') is None


def test_refuses_a_line_that_is_neither_a_request_nor_a_response() -> None:
    answered = SERVER.handle('{"jsonrpc":"2.0","id":5}')
    assert answered is not None
    assert json.loads(answered)["error"] == {
        "code": -32600,
        "message": "neither a request, a notification, nor a response",
    }


def test_refuses_a_call_whose_name_is_not_a_string() -> None:
    assert ask("tools/call", {"name": 3})["error"] == {
        "code": -32602,
        "message": "invalid tools/call params: name is not a string",
    }


def test_echoes_string_and_float_ids() -> None:
    for id_ in ("call-1", 1.5):
        line = json.dumps({"jsonrpc": "2.0", "id": id_, "method": "server/discover", "params": {"_meta": META}})
        answered = SERVER.handle(line)
        assert answered is not None
        assert json.loads(answered)["id"] == id_
