import asyncio
import json
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from inline_snapshot import snapshot

from subako_function_sdk import answer, serve, tool
from subako_function_sdk._server import Server, ServerInfo, serving
from support.fake_host import FakeHost

if TYPE_CHECKING:
    import pytest

META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}


@dataclass
class Count:
    n: int


@tool
def count(n: int = 10) -> Count:
    """Counts."""
    return Count(n=n)


@tool
def greet(name: str) -> str:
    """Greets."""
    return f"hello {name}"


@tool
def boom() -> None:
    """Throws."""
    raise RuntimeError("GitHub is down")


@tool
def leave() -> None:
    """Exits."""
    sys.exit(3)


@tool
def wrong() -> Count:
    """Breaks its own output schema."""
    return Count(n=cast("int", "one"))


@tool
def nan() -> float:
    """Returns NaN, which JSON cannot carry."""
    return float("nan")


@tool
def chart() -> object:
    """Shows an image."""
    return answer({"path": "/volume/tmp/chart 1.png"}).with_image_file("/volume/tmp/chart 1.png")


@tool
async def slow() -> str:
    """Waits on the event loop."""
    await asyncio.sleep(0.01)
    return "waited"


SERVER = Server([count, greet, boom, leave, wrong, nan, chart, slow], ServerInfo(name="package"))


def call(name: str, arguments: object = None) -> dict[str, object]:
    params = {"name": name, "_meta": META} | ({} if arguments is None else {"arguments": arguments})
    line = SERVER.handle(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}))
    assert line is not None
    result = json.loads(line)["result"]
    del result["resultType"], result["_meta"]
    return result


def test_a_dataclass_goes_as_json_text_and_structured_content() -> None:
    assert call("count", {"n": 2}) == snapshot(
        {"content": [{"type": "text", "text": '{"n":2}'}], "structuredContent": {"n": 2}}
    )


def test_missing_arguments_are_no_arguments() -> None:
    assert call("count")["structuredContent"] == {"n": 10}


def test_a_string_goes_as_it_is() -> None:
    assert call("greet", {"name": "Ada"}) == {"content": [{"type": "text", "text": "hello Ada"}]}


def test_arguments_the_schema_refuses_are_a_tool_error() -> None:
    assert call("count", {"n": "two"}) == snapshot(
        {"content": [{"type": "text", "text": "Invalid arguments: n: expected integer"}], "isError": True}
    )


def test_an_exception_or_exit_is_a_tool_error_naming_its_type() -> None:
    assert call("boom")["content"] == [{"type": "text", "text": "RuntimeError: GitHub is down"}]
    assert call("leave") == {"content": [{"type": "text", "text": "SystemExit: 3"}], "isError": True}


def test_an_output_that_breaks_its_schema_or_json_is_a_tool_error() -> None:
    assert call("wrong")["content"] == [
        {"type": "text", "text": "The tool's output does not match its schema: n: expected integer"}
    ]
    assert call("nan")["isError"] is True


def test_an_answer_adds_an_image_file_after_the_value() -> None:
    assert call("chart") == snapshot(
        {
            "content": [
                {"type": "text", "text": '{"path":"/volume/tmp/chart 1.png"}'},
                {"type": "resource_link", "uri": "volume:///tmp/chart%201.png", "name": "chart 1.png"},
            ],
            "structuredContent": {"path": "/volume/tmp/chart 1.png"},
        }
    )


def test_an_async_tool_runs_to_its_end() -> None:
    assert call("slow") == {"content": [{"type": "text", "text": "waited"}]}


def test_an_unknown_tool_is_a_tool_error_not_a_protocol_error() -> None:
    assert call("nope") == {"content": [{"type": "text", "text": "unknown tool: nope"}], "isError": True}


def test_serve_answers_each_line_until_stdin_closes_and_marks_itself_started(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(serving, "started", False)
    request = {"jsonrpc": "2.0", "id": 7, "method": "server/discover", "params": {"_meta": META}}
    host = FakeHost(lines=[json.dumps(request).encode(), b'{"jsonrpc":"2.0","method":"x"}'])

    serve([greet], host=host)

    assert serving.started
    assert [json.loads(line)["id"] for line in host.written] == [7]
    assert (
        json.loads(host.written[0])["result"]["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "test-package"
    )


def test_text_that_is_not_utf8_is_a_tool_error_not_a_broken_answer() -> None:
    @tool
    def surrogate() -> str:
        """Returns a lone surrogate, which UTF-8 cannot carry."""
        return "\ud800"

    line = Server([surrogate], ServerInfo(name="package")).handle(
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "surrogate", "_meta": META}})
    )
    assert line is not None
    line.encode()
    assert json.loads(line)["result"]["isError"] is True
