import json
from dataclasses import dataclass, field


@dataclass
class FakeHost:
    """A host that records what the SDK sends and answers HTTP from `http_answers`, in order."""

    lines: list[bytes] = field(default_factory=list[bytes])
    written: list[str] = field(default_factory=list[str])
    http_sent: list[dict[str, object]] = field(default_factory=list[dict[str, object]])
    http_answers: list[str | OSError] = field(default_factory=list[str | OSError])
    served: bool = False

    def read_line(self) -> bytes | None:
        return self.lines.pop(0) if self.lines else None

    def write_line(self, line: str) -> None:
        self.written.append(line)

    def http_request(self, request: str) -> str:
        self.http_sent.append(json.loads(request))
        answer = self.http_answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer

    def package_name(self) -> str:
        return "test-package"

    def mark_served(self) -> None:
        self.served = True


def ok(text: str, status: int = 200, headers: dict[str, str] | None = None) -> str:
    """Return the worker's answer for a response whose body came back inline."""
    return json.dumps({"ok": {"status": status, "headers": headers or {}, "body": {"type": "inline", "text": text}}})
