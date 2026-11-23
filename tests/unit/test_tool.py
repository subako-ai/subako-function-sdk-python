import base64
import json
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import pytest

from subako_function_sdk import Answer, answer, tool
from subako_function_sdk._answer import volume_uri

if TYPE_CHECKING:
    from collections.abc import Callable


def _named(name: str, doc: str | None) -> Callable[[], None]:
    def fn() -> None: ...

    fn.__name__ = fn.__qualname__ = name
    fn.__doc__ = doc
    return fn


@pytest.mark.parametrize(
    ("name", "doc", "message"),
    [
        ("getRepo", "Looks a repository up.", "1 to 64 of a-z"),
        ("x" * 65, "Too long a name.", "1 to 64 of a-z"),
        ("undocumented", None, "needs one"),
        ("wordy", "d" * 1025, "over 1024 characters"),
    ],
)
def test_tool_refuses_what_core_would(name: str, doc: str | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        tool(_named(name, doc))


def test_the_description_is_the_cleaned_docstring() -> None:
    def indented() -> None:
        """First line.

        More detail.
        """

    assert tool(indented).description == "First line.\n\nMore detail."


def test_none_is_no_content() -> None:
    def nothing() -> None:
        """Returns nothing."""

    assert tool(nothing).call({}) == {"content": []}


def test_a_list_goes_as_json_text_without_structured_content() -> None:
    def numbers() -> list[int]:
        """Returns numbers."""
        return [1, 2]

    assert tool(numbers).call(None) == {"content": [{"type": "text", "text": "[1,2]"}]}


def test_answer_adds_text_and_images_after_the_value_in_order() -> None:
    def shown() -> object:
        """Shows a picture."""
        return answer("see below").with_text("caption").with_image(b"\x89PNG", "image/png")

    assert tool(shown).call({}) == {
        "content": [
            {"type": "text", "text": "see below"},
            {"type": "text", "text": "caption"},
            {"type": "image", "data": base64.b64encode(b"\x89PNG").decode(), "mimeType": "image/png"},
        ]
    }


@pytest.mark.parametrize(
    ("path", "uri"),
    [
        ("/volume/tmp/a b/ü.png", "volume:///tmp/a%20b/%C3%BC.png"),
        ("/package/logo.png", "file:///package/logo.png"),
    ],
)
def test_volume_uri_percent_encodes_each_segment(path: str, uri: str) -> None:
    assert volume_uri(path) == uri


def test_results_are_json_the_worker_can_read() -> None:
    def text() -> str:
        """Returns text."""
        return "日本語"

    json.loads(json.dumps(tool(text).call({})))


def test_a_sync_tool_never_imports_asyncio() -> None:
    source = (
        "import sys\n"
        "from subako_function_sdk import tool\n"
        "def text() -> str:\n"
        "    '''Returns text.'''\n"
        "    return 'x'\n"
        "tool(text).call({})\n"
        "print('asyncio' in sys.modules)\n"
    )
    run = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True, check=True)
    assert run.stdout.strip() == "False"


@dataclass
class Point:
    x: int
    y: int


def test_an_answer_of_a_dataclass_keeps_its_output_schema_and_checks_it() -> None:
    def pictured() -> Answer[Point]:
        """Returns a point with a picture."""
        return answer(Point(x=1, y=cast("int", "two"))).with_image(b"\x89PNG", "image/png")

    described = tool(pictured)
    assert "outputSchema" in described.listing()
    assert described.call({}) == {
        "content": [{"type": "text", "text": "The tool's output does not match its schema: y: expected integer"}],
        "isError": True,
    }


def test_a_list_of_dataclasses_goes_as_json_text() -> None:
    def points() -> list[Point]:
        """Returns points."""
        return [Point(x=1, y=2)]

    assert tool(points).call({}) == {"content": [{"type": "text", "text": '[{"x":1,"y":2}]'}]}
