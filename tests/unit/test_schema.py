import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal

import pytest
from inline_snapshot import snapshot

from subako_function_sdk._schema import InvalidValueError, Param, describe


def test_scalar_parameters_are_required_properties() -> None:
    def greet(name: str, times: int) -> None: ...

    assert describe(greet).input_schema == snapshot(
        {
            "type": "object",
            "properties": {"name": {"type": "string"}, "times": {"type": "integer"}},
            "required": ["name", "times"],
        }
    )


def test_defaults_are_optional_and_none_unions_are_nullable() -> None:
    def search(query: str | None, limit: int = 10, cursor: str | None = None) -> None: ...

    assert describe(search).input_schema == snapshot(
        {
            "type": "object",
            "properties": {
                "query": {"type": ["string", "null"]},
                "limit": {"type": "integer", "default": 10},
                "cursor": {"type": ["string", "null"], "default": None},
            },
            "required": ["query"],
        }
    )


def test_param_describes_and_lists_hold_items() -> None:
    def tag(names: Annotated[list[str], Param("Labels to add")]) -> None: ...

    assert describe(tag).input_schema == snapshot(
        {
            "type": "object",
            "properties": {"names": {"type": "array", "items": {"type": "string"}, "description": "Labels to add"}},
            "required": ["names"],
        }
    )


class Color(StrEnum):
    RED = "red"
    BLUE = "blue"


def test_literals_and_str_enums_are_enums() -> None:
    def paint(color: Color, finish: Literal["matte", "gloss"]) -> None: ...

    assert describe(paint).input_schema == snapshot(
        {
            "type": "object",
            "properties": {
                "color": {"type": "string", "enum": ["red", "blue"]},
                "finish": {"type": "string", "enum": ["matte", "gloss"]},
            },
            "required": ["color", "finish"],
        }
    )


@dataclass
class Address:
    city: Annotated[str, Param("City name")]
    zip_code: str | None = None


def test_dataclasses_are_objects() -> None:
    def ship(to: Address) -> None: ...

    assert describe(ship).input_schema == snapshot(
        {
            "type": "object",
            "properties": {
                "to": {
                    "type": "object",
                    "properties": {
                        "city": {"type": "string", "description": "City name"},
                        "zip_code": {"type": ["string", "null"], "default": None},
                    },
                    "required": ["city"],
                }
            },
            "required": ["to"],
        }
    )


def test_arguments_parse_into_keyword_arguments() -> None:
    def ship(to: Address, color: Color, count: int = 1) -> None: ...

    kwargs = describe(ship).parse_arguments({"to": {"city": "Tokyo"}, "color": "red", "extra": True})

    assert kwargs == {"to": Address(city="Tokyo"), "color": Color.RED, "count": 1}
    assert isinstance(kwargs["color"], Color)


def test_integral_floats_are_integers() -> None:
    def take(count: int) -> None: ...

    assert describe(take).parse_arguments({"count": 3.0}) == {"count": 3}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"count": True, "to": {"city": "Tokyo"}}, "count: expected integer"),
        ({"count": 1.5, "to": {"city": "Tokyo"}}, "count: expected integer"),
        ({"count": 1, "to": {"city": 3}}, "to.city: expected string"),
        ({"count": 1}, "to: required"),
        ({"count": 1, "to": {"city": "Tokyo"}, "tags": ["a", 2]}, "tags[1]: expected string"),
        ([], "expected object"),
    ],
)
def test_refusals_name_where_the_value_is_wrong(arguments: object, message: str) -> None:
    def take(count: int, to: Address, tags: list[str] | None = None) -> None: ...

    with pytest.raises(InvalidValueError, match=f"^{re.escape(message)}$"):
        describe(take).parse_arguments(arguments)


@dataclass
class Stars:
    stars: int
    color: Color


def test_dataclass_returns_have_an_output_schema_and_dump_to_json() -> None:
    def count() -> Stars: ...

    description = describe(count)

    assert description.output_schema == snapshot(
        {
            "type": "object",
            "properties": {"stars": {"type": "integer"}, "color": {"type": "string", "enum": ["red", "blue"]}},
            "required": ["stars", "color"],
            "additionalProperties": False,
        }
    )
    assert description.dump_output(Stars(stars=3, color=Color.RED)) == {"stars": 3, "color": "red"}
