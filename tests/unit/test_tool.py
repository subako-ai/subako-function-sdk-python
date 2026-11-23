import base64
import json
from typing import TYPE_CHECKING

import pytest

from subako_function_sdk import answer, tool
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
