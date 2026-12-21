"""What Core refuses at upload is refused before it: core-domain/src/function/manifest.rs in the Subako repository."""

from typing import TYPE_CHECKING, Literal

import pytest

from subako_function_sdk import tool
from subako_function_sdk._server import Server, ServerInfo

if TYPE_CHECKING:
    from subako_function_sdk._tool import Tool

INFO = ServerInfo(name="package")


def make_tool(name: str, annotation: object = str, description: str = "A tool.") -> Tool:
    def fn(value: str) -> None: ...

    fn.__name__ = fn.__qualname__ = name
    fn.__doc__ = description
    fn.__annotations__ = {"value": annotation, "return": None}
    return tool(fn)


def test_two_tools_may_not_share_a_name() -> None:
    with pytest.raises(ValueError, match="two tools are named same"):
        Server([make_tool("same"), make_tool("same")], INFO)


@pytest.mark.parametrize("count", [0, 65])
def test_a_package_serves_up_to_64_tools_and_something(count: int) -> None:
    with pytest.raises(ValueError, match="up to 64 tools, and at least one tool or event"):
        Server([make_tool(f"t{index}") for index in range(count)], INFO)


def test_one_schema_may_hold_at_most_64_kib() -> None:
    values = tuple(f"value-{index:06}" for index in range(5000))
    with pytest.raises(ValueError, match="inputSchema is over 65536 bytes"):
        Server([make_tool("big", Literal[values])], INFO)


def test_the_function_list_may_hold_at_most_256_kib_with_names_and_descriptions() -> None:
    values = tuple(f"value-{index:06}" for index in range(210))
    schemas_alone = [make_tool(f"t{index}", Literal[values]) for index in range(64)]
    Server(schemas_alone, INFO)
    described = [make_tool(f"t{index}", Literal[values], "d" * 1024) for index in range(64)]
    with pytest.raises(ValueError, match="over 262144 bytes"):
        Server(described, INFO)
