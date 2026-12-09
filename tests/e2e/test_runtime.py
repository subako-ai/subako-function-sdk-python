"""The runtime's contract with the SDK and the worker (runtime/README.md), on the built module.wasm."""

import json
import shutil
from typing import TYPE_CHECKING

import pytest

from subako_function_sdk_build._build import build
from subako_function_sdk_build._wasm import RUNTIME_DIR, Run, run_module

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not (RUNTIME_DIR / "module.wasm").exists(), reason="needs the runtime: run runtime/build.sh"),
]

META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}
TOOLS = """
import asyncio

from subako_function_sdk import serve, tool


@tool
def chatty() -> str:
    \"\"\"Prints far more than the worker keeps.\"\"\"
    for _ in range(2000):
        print("x" * 100)
    return "done"


@tool
async def stuck() -> str:
    \"\"\"Waits on a future nothing settles.\"\"\"
    await asyncio.get_running_loop().create_future()
    return "never"


serve([chatty, stuck])
"""


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project = tmp_path_factory.mktemp("project")
    (project / "subako-package.json").write_text(json.dumps({"abi": 1, "name": "runtime", "description": "r"}))
    (project / "main.py").write_text(TOOLS)
    build(project, project / "dist")
    return project / "dist"


def with_main(dist: Path, tmp_path: Path, source: str) -> Path:
    """Return a copy of the built package whose main.py is `source`, compiled at run time."""
    package = tmp_path / "package"
    shutil.copytree(dist / "assets", package)
    (package / "app" / "main.py").write_text(source)
    shutil.rmtree(package / "app" / "__pycache__")
    return package


def run(dist: Path, package: Path, stdin: bytes = b"") -> Run:
    return run_module(dist / "module.wasm", package, stdin=stdin)


def call(dist: Path, tmp_path: Path, name: str) -> Run:
    line = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "_meta": META}}
    return run_module(
        dist / "module.wasm", dist / "assets", stdin=(json.dumps(line) + "\n").encode(), volume_tmp=tmp_path
    )


def test_an_exception_in_main_exits_1_with_its_traceback(dist: Path, tmp_path: Path) -> None:
    result = run(dist, with_main(dist, tmp_path, "raise RuntimeError('broken at import')\n"))
    assert result.exit_code == 1
    assert b"RuntimeError: broken at import" in result.stderr


def test_sys_exit_keeps_its_code(dist: Path, tmp_path: Path) -> None:
    assert run(dist, with_main(dist, tmp_path, "import sys\nsys.exit(5)\n")).exit_code == 5


def test_main_that_never_serves_exits_1_saying_so(dist: Path, tmp_path: Path) -> None:
    result = run(dist, with_main(dist, tmp_path, "x = 1\n"))
    assert result.exit_code == 1
    assert b"serve" in result.stderr


def test_read_line_strips_crlf_and_keeps_a_last_line_without_newline(dist: Path, tmp_path: Path) -> None:
    source = (
        "import _subako\n"
        "from subako_function_sdk._server import serving\n"
        "serving.started = True\n"
        "while (line := _subako.read_line()) is not None:\n"
        "    print(repr(line))\n"
    )
    result = run(dist, with_main(dist, tmp_path, source), stdin=b"first\r\nlast")
    assert result.exit_code == 0
    assert result.stderr.decode().split() == ["b'first'", "b'last'"]


def test_stderr_stops_at_the_worker_limit_with_one_marker(dist: Path, tmp_path: Path) -> None:
    result = call(dist, tmp_path, "chatty")
    assert result.exit_code == 0
    assert len(result.stderr) <= 64 * 1024
    assert result.stderr.endswith(b"[stderr truncated]\n")
    assert json.loads(result.stdout)["result"]["content"] == [{"type": "text", "text": "done"}]


def test_a_coroutine_nothing_settles_is_a_tool_error(dist: Path, tmp_path: Path) -> None:
    result = call(dist, tmp_path, "stuck")
    assert result.exit_code == 0, result.stderr.decode()
    assert json.loads(result.stdout)["result"]["isError"] is True
