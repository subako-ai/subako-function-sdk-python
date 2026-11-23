import dataclasses
import inspect
import types
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, Union, cast, get_args, get_origin, get_type_hints

if TYPE_CHECKING:
    from collections.abc import Callable

type JsonSchema = dict[str, object]


@dataclass(frozen=True)
class Param:
    """Describes a parameter or field to the model: `Annotated[str, Param("GitHub owner")]`."""

    description: str


class InvalidValueError(ValueError):
    """A value that does not match its type, with where it is (`to.city`, `names[2]`)."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path}: {message}" if path else message)


class _Shape(Protocol):
    @property
    def schema(self) -> JsonSchema: ...

    def parse(self, value: object, path: str) -> object: ...

    def dump(self, value: object, path: str) -> object: ...


@dataclass(frozen=True)
class _Scalar:
    kind: type[str | int | float | bool]

    @property
    def schema(self) -> JsonSchema:
        names: dict[type, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}
        return {"type": names[self.kind]}

    def parse(self, value: object, path: str) -> object:
        if isinstance(value, bool):
            if self.kind is bool:
                return value
        elif isinstance(value, str):
            if self.kind is str:
                return value
        elif isinstance(value, int):
            if self.kind in (int, float):
                return self.kind(value)
        elif isinstance(value, float) and (self.kind is float or (self.kind is int and value.is_integer())):
            return self.kind(value)
        raise InvalidValueError(path, f"expected {self.schema['type']}")

    def dump(self, value: object, path: str) -> object:
        return self.parse(value, path)


@dataclass(frozen=True)
class _List:
    item: _Shape

    @property
    def schema(self) -> JsonSchema:
        return {"type": "array", "items": self.item.schema}

    def parse(self, value: object, path: str) -> object:
        if not isinstance(value, list):
            raise InvalidValueError(path, "expected array")
        items = cast("list[object]", value)
        return [self.item.parse(item, f"{path}[{index}]") for index, item in enumerate(items)]

    def dump(self, value: object, path: str) -> object:
        if not isinstance(value, list):
            raise InvalidValueError(path, "expected array")
        items = cast("list[object]", value)
        return [self.item.dump(item, f"{path}[{index}]") for index, item in enumerate(items)]


@dataclass(frozen=True)
class _Enum:
    values: tuple[str, ...]
    convert: Callable[[str], object]

    @property
    def schema(self) -> JsonSchema:
        return {"type": "string", "enum": list(self.values)}

    def parse(self, value: object, path: str) -> object:
        if not isinstance(value, str) or value not in self.values:
            raise InvalidValueError(path, f"expected one of {', '.join(self.values)}")
        return self.convert(value)

    def dump(self, value: object, path: str) -> object:
        self.parse(value, path)
        return str(value)


@dataclass(frozen=True)
class _Nullable:
    inner: _Shape

    @property
    def schema(self) -> JsonSchema:
        inner = self.inner.schema
        if isinstance(inner.get("type"), str):
            return {**inner, "type": [inner["type"], "null"]}
        return {"anyOf": [inner, {"type": "null"}]}

    def parse(self, value: object, path: str) -> object:
        return None if value is None else self.inner.parse(value, path)

    def dump(self, value: object, path: str) -> object:
        return None if value is None else self.inner.dump(value, path)


@dataclass(frozen=True)
class _Described:
    inner: _Shape
    description: str

    @property
    def schema(self) -> JsonSchema:
        return {**self.inner.schema, "description": self.description}

    def parse(self, value: object, path: str) -> object:
        return self.inner.parse(value, path)

    def dump(self, value: object, path: str) -> object:
        return self.inner.dump(value, path)


class _Default(StrEnum):
    """A field with no default value of its own."""

    REQUIRED = "required"
    FACTORY = "factory"


@dataclass(frozen=True)
class _Field:
    name: str
    shape: _Shape
    default: object


@dataclass(frozen=True)
class _Object:
    fields: list[_Field]
    build: type | None

    @property
    def schema(self) -> JsonSchema:
        properties: dict[str, JsonSchema] = {}
        required: list[str] = []
        for field in self.fields:
            schema = field.shape.schema
            if field.default is _Default.REQUIRED:
                required.append(field.name)
            elif field.default is not _Default.FACTORY:
                schema = {**schema, "default": field.default}
            properties[field.name] = schema
        return {"type": "object", "properties": properties, "required": required}

    def parse(self, value: object, path: str) -> object:
        fields = self.parse_fields(value, path)
        return fields if self.build is None else self.build(**fields)

    def dump(self, value: object, path: str) -> object:
        if self.build is None or not isinstance(value, self.build):
            raise InvalidValueError(path, "expected " + ("object" if self.build is None else self.build.__name__))
        return {
            field.name: field.shape.dump(getattr(value, field.name), f"{path}.{field.name}" if path else field.name)
            for field in self.fields
        }

    def parse_fields(self, value: object, path: str) -> dict[str, object]:
        if not isinstance(value, dict):
            raise InvalidValueError(path, "expected object")
        given = cast("dict[str, object]", value)
        parsed: dict[str, object] = {}
        for field in self.fields:
            field_path = f"{path}.{field.name}" if path else field.name
            if field.name in given:
                parsed[field.name] = field.shape.parse(given[field.name], field_path)
            elif field.default is _Default.REQUIRED:
                raise InvalidValueError(field_path, "required")
            elif field.default is not _Default.FACTORY:
                parsed[field.name] = field.default
        return parsed


@dataclass(frozen=True)
class Description:
    """What `tools/list` says about a function's arguments, and how to read them."""

    input_schema: JsonSchema
    output_schema: JsonSchema | None
    arguments: _Object
    output: _Object | None

    def parse_arguments(self, arguments: object) -> dict[str, object]:
        """Return the keyword arguments to call the function with; raise `InvalidValueError` on a mismatch."""
        return self.arguments.parse_fields(arguments, "")

    def dump_output(self, value: object) -> object:
        """Return `value` as JSON, checked against the output schema when there is one."""
        return value if self.output is None else self.output.dump(value, "")


def describe(fn: Callable[..., object]) -> Description:
    """Describe `fn`'s parameters and, for a dataclass return, its result as JSON Schema."""
    arguments = _Object(_parameters_of(fn), build=None)
    returned = get_type_hints(fn, include_extras=True).get("return")
    output = _shape_of(returned) if isinstance(returned, type) and dataclasses.is_dataclass(returned) else None
    return Description(
        input_schema=arguments.schema,
        output_schema=None if output is None else _closed(output.schema),
        arguments=arguments,
        output=cast("_Object | None", output),
    )


def _closed(schema: JsonSchema) -> JsonSchema:
    """Close every object in `schema` to properties it does not name, as zod's output schemas do."""
    closed: JsonSchema = {}
    for key, value in schema.items():
        if key == "properties" and isinstance(value, dict):
            properties = cast("dict[str, JsonSchema]", value)
            closed[key] = {name: _closed(property_schema) for name, property_schema in properties.items()}
        elif key in ("items",) and isinstance(value, dict):
            closed[key] = _closed(cast("JsonSchema", value))
        elif key == "anyOf" and isinstance(value, list):
            closed[key] = [_closed(member) for member in cast("list[JsonSchema]", value)]
        else:
            closed[key] = value
    kind = schema.get("type")
    if kind == "object" or (isinstance(kind, list) and "object" in kind):
        closed["additionalProperties"] = False
    return closed


def _parameters_of(fn: Callable[..., object]) -> list[_Field]:
    hints = get_type_hints(fn, include_extras=True)
    fields: list[_Field] = []
    for name, parameter in inspect.signature(fn).parameters.items():
        if parameter.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise TypeError(f"{name}: a tool takes named arguments, not *args or **kwargs")
        if name not in hints:
            raise TypeError(f"{name} has no type hint, which a tool's arguments need")
        default = _Default.REQUIRED if parameter.default is inspect.Parameter.empty else parameter.default
        fields.append(_Field(name, _shape_of(hints[name]), default))
    return fields


def _fields_of(cls: type) -> list[_Field]:
    hints = get_type_hints(cls, include_extras=True)
    return [_Field(field.name, _shape_of(hints[field.name]), _default_of(field)) for field in dataclasses.fields(cls)]


def _default_of(field: dataclasses.Field[object]) -> object:
    if field.default is not dataclasses.MISSING:
        return field.default
    if field.default_factory is not dataclasses.MISSING:
        return _Default.FACTORY
    return _Default.REQUIRED


def _shape_of(annotation: object) -> _Shape:
    if isinstance(annotation, type):
        return _class_shape_of(annotation)
    origin = get_origin(annotation)
    if origin is Literal:
        return _literal_shape_of(annotation)
    if origin is Annotated:
        return _annotated_shape_of(annotation)
    if origin is list:
        (item,) = get_args(annotation)
        return _List(_shape_of(item))
    if origin in (types.UnionType, Union):
        return _nullable_shape_of(annotation)
    raise TypeError(f"{annotation!r} is not a type a tool's arguments can have")


def _class_shape_of(cls: type) -> _Shape:
    for kind in (str, int, float, bool):
        if cls is kind:
            return _Scalar(kind)
    if dataclasses.is_dataclass(cls):
        return _Object(_fields_of(cls), build=cls)
    if issubclass(cls, StrEnum):
        return _Enum(tuple(member.value for member in cls), convert=cls)
    raise TypeError(f"{cls!r} is not a type a tool's arguments can have")


def _literal_shape_of(literal: object) -> _Shape:
    values = get_args(literal)
    if not all(isinstance(value, str) for value in values):
        raise TypeError(f"{literal!r}: only string literals are supported")
    return _Enum(values, convert=str)


def _annotated_shape_of(annotated: object) -> _Shape:
    inner, *extras = get_args(annotated)
    shape = _shape_of(inner)
    for extra in extras:
        if isinstance(extra, Param):
            shape = _Described(shape, extra.description)
    return shape


def _nullable_shape_of(union: object) -> _Shape:
    members = [member for member in get_args(union) if member is not types.NoneType]
    if len(members) != 1 or len(get_args(union)) != len(members) + 1:
        raise TypeError(f"{union!r}: only `X | None` unions are supported")
    return _Nullable(_shape_of(members[0]))
