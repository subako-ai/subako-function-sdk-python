import base64
from dataclasses import dataclass, replace
from urllib.parse import quote


@dataclass(frozen=True)
class TextBlock:
    text: str


@dataclass(frozen=True)
class ImageBlock:
    data: str
    mime_type: str


@dataclass(frozen=True)
class ResourceLink:
    uri: str
    name: str


type ContentBlock = TextBlock | ImageBlock | ResourceLink


def content_json(block: ContentBlock) -> dict[str, object]:
    """Return `block` as MCP's content block."""
    match block:
        case TextBlock(text=text):
            return {"type": "text", "text": text}
        case ImageBlock(data=data, mime_type=mime_type):
            return {"type": "image", "data": data, "mimeType": mime_type}
        case ResourceLink(uri=uri, name=name):
            return {"type": "resource_link", "uri": uri, "name": name}


@dataclass(frozen=True)
class Answer[T]:
    """A tool's value with more for the model to read after it, in the order added."""

    value: T
    content: tuple[ContentBlock, ...] = ()

    def with_text(self, text: str) -> Answer[T]:
        return replace(self, content=(*self.content, TextBlock(text)))

    def with_image_file(self, path: str) -> Answer[T]:
        """Show the model the image at `path` under `/volume`; it must still be there when the call returns."""
        return replace(self, content=(*self.content, image_file(path)))

    def with_image(self, data: bytes, mime_type: str) -> Answer[T]:
        """Show the model an image's bytes; a large one goes better as a file."""
        return replace(self, content=(*self.content, ImageBlock(base64.b64encode(data).decode(), mime_type)))


def answer[T](value: T) -> Answer[T]:
    """Start an `Answer` for `value`."""
    return Answer(value)


def image_file(path: str) -> ResourceLink:
    """Return the `resource_link` Core shows the model as the image at `path`."""
    return ResourceLink(uri=volume_uri(path), name=path.rsplit("/", 1)[-1])


def volume_uri(path: str) -> str:
    """Return `volume:///` and the path under `/volume`, each segment percent-encoded as the Rust SDK does."""
    prefix = "/volume/"
    if path.startswith(prefix):
        return f"volume:///{_encode(path[len(prefix) :])}"
    return f"file://{_encode(path)}"


def _encode(path: str) -> str:
    return "/".join(quote(segment, safe="-._~") for segment in path.split("/"))
