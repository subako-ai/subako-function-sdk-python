import dataclasses
import inspect
import re
import sys
import traceback
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from subako_function_sdk import _wire
from subako_function_sdk._answer import Answer, ContentBlock, TextBlock, content_json
from subako_function_sdk._schema import Description, InvalidValueError, describe

if TYPE_CHECKING:
    from collections.abc import Callable

NAME_PATTERN = re.compile(r"[a-z0-9_-]{1,64}")
DESCRIPTION_MAX_CHARS = 1024

type CallToolResult = dict[str, object]


@dataclass(frozen=True)
class Tool:
    """A function as `tools/list` names it and `tools/call` runs it."""

    name: str
    description: str
    fn: Callable[..., object]
    described: Description

    def listing(self) -> dict[str, object]:
        """Return the entry `tools/list` carries."""
        entry: dict[str, object] = {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.described.input_schema,
        }
        if self.described.output_schema is not None:
            entry["outputSchema"] = self.described.output_schema
        return entry

    def call(self, arguments: object) -> CallToolResult:
        """Return MCP's `CallToolResult` for a call with `arguments`; a failure becomes an `isError` result."""
        try:
            kwargs = self.described.parse_arguments({} if arguments is None else arguments)
        except InvalidValueError as error:
            return failure(f"Invalid arguments: {error}")
        try:
            returned = _settle(self.fn(**kwargs))
            value, extra = _split(returned)
            try:
                sent = self.described.dump_output(value)
            except InvalidValueError as error:
                return failure(f"The tool's output does not match its schema: {error}")
            result = _reading(sent, extra)
            _wire.encode(result)
        except (Exception, SystemExit) as error:
            traceback.print_exception(error, file=sys.stderr)
            return failure(f"{type(error).__name__}: {error}")
        return result


def tool(fn: Callable[..., object]) -> Tool:
    """Make `fn` a tool: its name is the tool's name, its docstring the description the model reads."""
    name = fn.__name__
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError(f"tool {name!r}: a tool's name is 1 to 64 of a-z, 0-9, _ and -")
    description = inspect.getdoc(fn)
    if not description:
        raise ValueError(f"tool {name!r}: its docstring is the description the model reads, so it needs one")
    if len(description) > DESCRIPTION_MAX_CHARS:
        raise ValueError(f"tool {name!r}: its description is over {DESCRIPTION_MAX_CHARS} characters")
    return Tool(name=name, description=description, fn=fn, described=describe(fn))


def _settle(returned: object) -> object:
    """Return `returned`, first running it to its end when it is a coroutine."""
    if not inspect.iscoroutine(returned):
        return returned
    # Importing asyncio costs every call of a fresh instance tens of milliseconds, so only async tools pay it.
    from subako_function_sdk._loop import run

    return run(returned)


def failure(message: str) -> CallToolResult:
    """Return a result the model reads as the tool having failed."""
    return {"content": [content_json(TextBlock(message))], "isError": True}


def _split(returned: object) -> tuple[object, tuple[ContentBlock, ...]]:
    if isinstance(returned, Answer):
        answered = cast("Answer[object]", returned)
        return answered.value, answered.content
    return returned, ()


def _reading(value: object, extra: tuple[ContentBlock, ...]) -> CallToolResult:
    """How the model reads `value`: a string as it is, anything else as JSON, an object also as structured content."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)
    content = [content_json(block) for block in extra]
    if value is None:
        return {"content": content}
    if isinstance(value, str):
        return {"content": [content_json(TextBlock(value)), *content]}
    result: CallToolResult = {"content": [content_json(TextBlock(_wire.encode(value))), *content]}
    if isinstance(value, dict):
        result["structuredContent"] = value
    return result
