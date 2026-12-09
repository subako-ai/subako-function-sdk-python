import dataclasses
import json

MAX_DEPTH = 512
"""Deeper JSON exhausts the wasm stack and traps the instance instead of raising."""


class TooDeepError(ValueError):
    pass


def encode(value: object) -> str:
    """Write `value` as one compact JSON line, as the Rust and TypeScript SDKs do, a dataclass as its fields.

    Raise `ValueError` for what JSON or UTF-8 cannot carry (NaN, a lone surrogate).
    """
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=_dataclass_fields)
    text.encode()
    return text


def _dataclass_fields(value: object) -> object:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def decode(text: str) -> object:
    """Read JSON, refusing `NaN`/`Infinity` and nesting deeper than `MAX_DEPTH`."""
    _check_depth(text)
    return json.loads(text, parse_constant=_refuse_constant)


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


def _check_depth(text: str) -> None:
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise TooDeepError(f"nested deeper than {MAX_DEPTH} levels")
        elif char in "]}":
            depth -= 1
