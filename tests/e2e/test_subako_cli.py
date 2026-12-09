"""Built packages run through Subako's own function runtime, by `subako function tools` and `subako function run`."""

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, ClassVar, cast

import pytest

from subako_function_sdk_build._build import build
from subako_function_sdk_build._wasm import RUNTIME_DIR

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SUBAKO = shutil.which("subako")

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not (RUNTIME_DIR / "module.wasm").exists(), reason="needs the runtime: run runtime/build.sh"),
    pytest.mark.skipif(SUBAKO is None, reason="needs the subako CLI on PATH"),
]

MAIN = '''
import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from subako_function_sdk import Param, http, serve, tool


@dataclass
class Sum:
    total: int


@tool
def add(a: Annotated[int, Param("The first addend")], b: int) -> Sum:
    """Adds two integers."""
    return Sum(total=a + b)


@tool
def fetch(url: str) -> str:
    """Fetches a URL."""
    return http.get(url, headers={"user-agent": "e2e"}).text


@tool
def noisy() -> str:
    """Prints before it answers."""
    print("a log line, not an answer")
    return "quiet"


@tool
def scratch(text: str) -> str:
    """Writes to the volume's tmp and reads it back."""
    path = Path(tempfile.mkdtemp()) / "note.txt"
    path.write_text(text)
    return f"{path.parent.parent}:{path.read_text()}"


@tool
def keep(name: str, text: str) -> str:
    """Writes a file to the volume's data."""
    Path("/volume/data", name).write_text(text)
    return "kept"


@tool
async def later() -> str:
    """Waits on the event loop."""
    await asyncio.sleep(0.01)
    return "later"


@tool
def broken() -> str:
    """Raises."""
    raise RuntimeError("broken on purpose")


@tool
def huge() -> str:
    """Answers with more than the worker's stdout takes."""
    return "x" * (2 * 1024 * 1024)


@tool
def hungry() -> int:
    """Allocates past the worker's memory."""
    chunks = []
    while True:
        chunks.append(bytearray(16 * 1024 * 1024))


serve([add, fetch, noisy, scratch, keep, later, broken, huge, hungry])
'''


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project = tmp_path_factory.mktemp("project")
    (project / "subako-package.json").write_text(json.dumps({"abi": 1, "name": "e2e", "description": "e2e"}))
    (project / "main.py").write_text(MAIN)
    out = project / "dist"
    build(project, out)
    return out


class _Recorder(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict[str, str]]] = []

    def do_GET(self) -> None:
        self.seen.append({"path": self.path, "user-agent": self.headers.get("user-agent", "")})
        body = b"pong"
        self.send_response(200)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, str]]]]:
    _Recorder.seen = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", _Recorder.seen
    finally:
        httpd.shutdown()
        thread.join()


def subako(*args: str) -> subprocess.CompletedProcess[str]:
    assert SUBAKO is not None
    return subprocess.run([SUBAKO, "function", *args], capture_output=True, text=True, timeout=120, check=False)


def run(
    dist: Path, tool: str, arguments: object = None, *, volume: Path | None = None
) -> subprocess.CompletedProcess[str]:
    flags = [] if volume is None else ["--volume", str(volume)]
    return subako("run", str(dist), tool, json.dumps({} if arguments is None else arguments), *flags)


def answer(ran: subprocess.CompletedProcess[str]) -> str:
    assert ran.returncode == 0, ran.stderr
    return ran.stdout.removesuffix("\n")


def test_tools_lists_every_tool_with_its_schemas(dist: Path) -> None:
    listed = subako("tools", str(dist), "--json")
    assert listed.returncode == 0, listed.stderr
    tools = {entry["name"]: entry for entry in cast("list[dict[str, object]]", json.loads(listed.stdout))}
    assert list(tools) == ["add", "fetch", "noisy", "scratch", "keep", "later", "broken", "huge", "hungry"]
    add = tools["add"]
    assert add["description"] == "Adds two integers."
    schema = cast("dict[str, dict[str, object]]", add["inputSchema"])
    assert schema["properties"]["a"] == {"type": "integer", "description": "The first addend"}
    assert schema["required"] == ["a", "b"]
    assert cast("dict[str, object]", add["outputSchema"])["required"] == ["total"]


def test_a_dataclass_answer_is_structured_output(dist: Path) -> None:
    assert json.loads(answer(run(dist, "add", {"a": 2, "b": 3}))) == {"total": 5}


def test_arguments_off_the_schema_are_a_tool_error(dist: Path) -> None:
    ran = run(dist, "add", {"a": "two", "b": 3})
    assert ran.returncode == 1
    assert ran.stdout.startswith("Invalid arguments: ")


def test_http_reaches_the_network_through_subako_http(dist: Path, server: tuple[str, list[dict[str, str]]]) -> None:
    origin, seen = server
    assert answer(run(dist, "fetch", {"url": f"{origin}/ping"})) == "pong"
    assert seen == [{"path": "/ping", "user-agent": "e2e"}]


def test_print_goes_to_stderr_and_stdout_stays_the_answer(dist: Path) -> None:
    ran = run(dist, "noisy")
    assert answer(ran) == "quiet"
    assert "a log line, not an answer" in ran.stderr


def test_temporary_files_go_to_the_volume(dist: Path, tmp_path: Path) -> None:
    assert answer(run(dist, "scratch", {"text": "kept"}, volume=tmp_path)) == "/volume/tmp:kept"
    assert [path.read_text() for path in (tmp_path / "tmp").rglob("note.txt")] == ["kept"]


def test_files_written_to_data_stay_in_the_volume(dist: Path, tmp_path: Path) -> None:
    assert answer(run(dist, "keep", {"name": "out.txt", "text": "saved"}, volume=tmp_path)) == "kept"
    assert (tmp_path / "data" / "out.txt").read_text() == "saved"


def test_an_async_tool_runs(dist: Path) -> None:
    assert answer(run(dist, "later")) == "later"


def test_an_exception_is_a_tool_error_with_its_traceback(dist: Path) -> None:
    ran = run(dist, "broken")
    assert ran.returncode == 1
    assert ran.stdout == "RuntimeError: broken on purpose\n"
    assert "Traceback" in ran.stderr


def test_an_answer_past_the_stdout_limit_crashes_the_call(dist: Path) -> None:
    ran = run(dist, "huge")
    assert ran.returncode == 1
    assert "it wrote more on stdout than a call may" in ran.stderr


def test_running_out_of_memory_crashes_the_call(dist: Path) -> None:
    ran = run(dist, "hungry")
    assert ran.returncode == 1
    assert "it ran out of memory" in ran.stderr
