import json
from dataclasses import dataclass
from typing import cast

from subako_function_sdk import Occurred, Polled, event, tool
from subako_function_sdk._server import Server, ServerInfo

META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}
SERVER_META = {"io.modelcontextprotocol/serverInfo": {"name": "package", "version": "0.0.0"}}


@dataclass
class Issue:
    number: int


@event(name="issue.opened")
class IssueOpened:
    """A new issue is opened."""

    @staticmethod
    def start(repo: str) -> str:
        if repo == "acme/gone":
            raise LookupError("no such repository")
        return "10"

    @staticmethod
    def poll(repo: str, cursor: str) -> Polled[Issue]:
        number = int(cursor) + 1
        return Polled([Occurred(f"issue-{number}", Issue(number), at="2026-01-01T00:00:00Z")], str(number))


@tool
def ping() -> str:
    """Answers pong."""
    return "pong"


SERVER = Server([ping], ServerInfo(name="package", version="0.0.0"), [IssueOpened])


def ask(method: str, params: dict[str, object] | None = None, server: Server = SERVER) -> dict[str, object]:
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": {**(params or {}), "_meta": META}})
    answer = server.handle(line)
    assert answer is not None
    return json.loads(answer)


def result(method: str, params: dict[str, object] | None = None, server: Server = SERVER) -> dict[str, object]:
    return cast("dict[str, object]", ask(method, params, server)["result"])


def error(params: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", ask("events/poll", params)["error"])


def test_a_server_with_events_declares_the_extension_and_one_without_does_not() -> None:
    assert ask("server/discover")["result"] == {
        "supportedVersions": ["2026-07-28"],
        "capabilities": {"tools": {}, "extensions": {"io.modelcontextprotocol/events": {}}},
        "resultType": "complete",
        "_meta": SERVER_META,
    }
    plain = Server([ping], ServerInfo(name="package"))
    assert result("server/discover", server=plain)["capabilities"] == {"tools": {}}


def test_lists_every_event_on_the_first_page() -> None:
    assert ask("events/list")["result"] == {
        "events": [
            {
                "name": "issue.opened",
                "description": "A new issue is opened.",
                "inputSchema": {"type": "object", "properties": {"repo": {"type": "string"}}, "required": ["repo"]},
                "delivery": ["poll"],
            }
        ],
        "resultType": "complete",
        "_meta": SERVER_META,
    }
    assert ask("events/list", {"cursor": "2"})["error"] == {"code": -32602, "message": "no such cursor"}


def test_starts_a_subscription_with_no_cursor_then_reports_from_the_cursor_it_answered() -> None:
    subscription: dict[str, object] = {"name": "issue.opened", "arguments": {"repo": "acme/site"}}
    started = ask("events/poll", subscription)["result"]
    assert started == {
        "events": [],
        "cursor": "subako.cursor.v1;quiet=0:10",
        "hasMore": False,
        "truncated": False,
        "resultType": "complete",
        "_meta": SERVER_META,
    }
    polled = ask("events/poll", {**subscription, "cursor": "subako.cursor.v1;quiet=0:10"})["result"]
    assert polled == {
        "events": [
            {
                "eventId": "issue-11",
                "name": "issue.opened",
                "timestamp": "2026-01-01T00:00:00Z",
                "data": {"number": 11},
            }
        ],
        "cursor": "subako.cursor.v1;quiet=0:11",
        "hasMore": False,
        "truncated": False,
        "resultType": "complete",
        "_meta": SERVER_META,
    }


def test_answers_in_the_extension_s_codes() -> None:
    assert error({"name": "issue.closed"}) == {
        "code": -32023,
        "message": "unknown event: issue.closed",
    }
    assert error({"name": "issue.opened", "arguments": {}})["code"] == -32602
    assert error({"name": "issue.opened", "arguments": {"repo": "acme/gone"}}) == {
        "code": -32603,
        "message": "LookupError: no such repository",
    }
    assert error({"arguments": {}})["code"] == -32602
    assert error({"name": "issue.opened", "cursor": 3})["code"] == -32602


def test_a_package_may_offer_only_events() -> None:
    assert result("tools/list", server=Server([], ServerInfo(name="package"), [IssueOpened]))["tools"] == []
