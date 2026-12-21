"""The built module.wasm under the worker's conditions: no environment, /package read-only, its limits."""

import json
import time
from typing import TYPE_CHECKING, cast

import pytest
import wasmtime

from subako_function_sdk_build._build import build
from subako_function_sdk_build._wasm import RUNTIME_DIR, Run, WorkerLimits, run_module

if TYPE_CHECKING:
    from pathlib import Path

    from subako_function_sdk_build._wasm import HttpHandler

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not (RUNTIME_DIR / "module.wasm").exists(), reason="needs the runtime: run runtime/build.sh"),
]

# The worker's allow-list: function-worker-domain/src/module.rs in the Subako repository.
WASI_P1_FUNCTIONS = frozenset(
    {
        "args_get",
        "args_sizes_get",
        "environ_get",
        "environ_sizes_get",
        "clock_res_get",
        "clock_time_get",
        "fd_advise",
        "fd_allocate",
        "fd_close",
        "fd_datasync",
        "fd_fdstat_get",
        "fd_fdstat_set_flags",
        "fd_fdstat_set_rights",
        "fd_filestat_get",
        "fd_filestat_set_size",
        "fd_filestat_set_times",
        "fd_pread",
        "fd_prestat_get",
        "fd_prestat_dir_name",
        "fd_pwrite",
        "fd_read",
        "fd_readdir",
        "fd_renumber",
        "fd_seek",
        "fd_sync",
        "fd_tell",
        "fd_write",
        "path_create_directory",
        "path_filestat_get",
        "path_filestat_set_times",
        "path_link",
        "path_open",
        "path_readlink",
        "path_remove_directory",
        "path_rename",
        "path_symlink",
        "path_unlink_file",
        "poll_oneoff",
        "proc_exit",
        "proc_raise",
        "sched_yield",
        "random_get",
        "sock_accept",
        "sock_recv",
        "sock_send",
        "sock_shutdown",
    }
)
HTTP_FUNCTIONS = frozenset({"request", "read_response"})

META: dict[str, object] = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {},
}

MAIN = '''
import asyncio

from subako_function_sdk import Occurred, Polled, event, http, serve, tool


@tool
def fetch(url: str) -> str:
    """Fetches a URL."""
    return http.get(url).text


@tool
async def later() -> str:
    """Waits on the event loop."""
    await asyncio.sleep(0.01)
    return "later"


@event(name="page.changed")
class PageChanged:
    """A page's text changes."""

    @staticmethod
    def start(url: str) -> str:
        return http.get(url).text

    @staticmethod
    async def poll(url: str, cursor: str) -> Polled[str]:
        await asyncio.sleep(0.01)
        text = http.get(url).text
        return Polled([Occurred(f"{url}@{text}", text)] if text != cursor else [], text)


serve([fetch, later], events=[PageChanged])
'''


@pytest.fixture(scope="module")
def dist(tmp_path_factory: pytest.TempPathFactory) -> Path:
    project = tmp_path_factory.mktemp("project")
    (project / "subako-package.json").write_text(json.dumps({"abi": 1, "name": "e2e", "description": "e2e"}))
    (project / "main.py").write_text(MAIN)
    out = project / "dist"
    build(project, out)
    return out


def request(method: str, params: dict[str, object] | None = None, id_: int = 1) -> bytes:
    line = {"jsonrpc": "2.0", "id": id_, "method": method, "params": {**(params or {}), "_meta": META}}
    return (json.dumps(line) + "\n").encode()


def call(
    dist: Path,
    volume_tmp: Path,
    name: str,
    arguments: object = None,
    *,
    http: HttpHandler | None = None,
    limits: WorkerLimits | None = None,
) -> Run:
    params: dict[str, object] = {"name": name} | ({} if arguments is None else {"arguments": arguments})
    stdin = request("tools/call", params)
    return run_module(
        dist / "module.wasm", dist / "assets", stdin=stdin, volume_tmp=volume_tmp, http=http, limits=limits
    )


def result(run: Run) -> dict[str, object]:
    assert run.exit_code == 0, run.stderr.decode()
    (answer,) = run.lines()
    return cast("dict[str, object]", answer["result"])


def text(run: Run) -> str:
    content = cast("list[dict[str, str]]", result(run)["content"])
    return content[0]["text"]


def test_the_module_imports_only_what_the_worker_defines(dist: Path) -> None:
    module = wasmtime.Module(wasmtime.Engine(), (dist / "module.wasm").read_bytes())
    imports = {(item.module, item.name) for item in module.imports}
    assert {name for module_name, name in imports if module_name == "wasi_snapshot_preview1"} <= WASI_P1_FUNCTIONS
    assert {name for module_name, name in imports if module_name == "subako_http"} == HTTP_FUNCTIONS
    assert {module_name for module_name, _ in imports} == {"wasi_snapshot_preview1", "subako_http"}


def test_lists_tools_within_the_startup_budget(dist: Path) -> None:
    run_module(dist / "module.wasm", dist / "assets", stdin=request("tools/list"))
    started = time.perf_counter()
    run = run_module(dist / "module.wasm", dist / "assets", stdin=request("tools/list"))
    elapsed = time.perf_counter() - started
    tools = cast("list[dict[str, object]]", result(run)["tools"])
    assert [tool["name"] for tool in tools] == ["fetch", "later"]
    assert elapsed < 0.5


def test_answers_each_request_in_turn(dist: Path) -> None:
    stdin = request("server/discover", id_=1) + request("tools/list", id_=2)
    run = run_module(dist / "module.wasm", dist / "assets", stdin=stdin)
    assert [line["id"] for line in run.lines()] == [1, 2]


def test_http_goes_through_subako_http(dist: Path, tmp_path: Path) -> None:
    sent: list[dict[str, object]] = []

    def worker(request: dict[str, object]) -> dict[str, object]:
        sent.append(request)
        return {"ok": {"status": 200, "headers": {}, "body": {"type": "inline", "text": "pong"}}}

    run = call(dist, tmp_path, "fetch", {"url": "https://example.com/ping"}, http=worker)
    assert text(run) == "pong"
    assert sent == [{"method": "GET", "url": "https://example.com/ping", "headers": {}, "output": {"type": "inline"}}]


def test_a_failed_host_call_is_a_tool_error(dist: Path, tmp_path: Path) -> None:
    run = call(dist, tmp_path, "fetch", {"url": "https://example.com"})
    assert result(run)["isError"] is True
    assert text(run).startswith("HttpError: ")


def test_deeply_nested_arguments_are_refused_not_a_trap(dist: Path, tmp_path: Path) -> None:
    nested: object = "leaf"
    for _ in range(2000):
        nested = [nested]
    run = call(dist, tmp_path, "fetch", {"url": nested})
    assert run.exit_code == 0, run.stderr.decode()
    assert cast("dict[str, object]", run.lines()[0]["error"])["code"] == -32700


def test_an_event_is_started_and_polled_through_subako_http(dist: Path, tmp_path: Path) -> None:
    pages = iter(["v1", "v2"])

    def worker(request: dict[str, object]) -> dict[str, object]:
        return {"ok": {"status": 200, "headers": {}, "body": {"type": "inline", "text": next(pages)}}}

    def poll(cursor: str | None) -> Run:
        params: dict[str, object] = {"name": "page.changed", "arguments": {"url": "https://example.com/page"}}
        stdin = request("events/poll", params if cursor is None else {**params, "cursor": cursor})
        return run_module(dist / "module.wasm", dist / "assets", stdin=stdin, volume_tmp=tmp_path, http=worker)

    started = result(poll(None))
    assert started == {
        "events": [],
        "cursor": "subako.cursor.v1;quiet=0:v1",
        "hasMore": False,
        "truncated": False,
        "resultType": "complete",
        "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "e2e", "version": "0.0.0"}},
    }
    polled = result(poll(cast("str", started["cursor"])))
    (occurred,) = cast("list[dict[str, object]]", polled["events"])
    assert (occurred["eventId"], occurred["name"], occurred["data"]) == (
        "https://example.com/page@v2",
        "page.changed",
        "v2",
    )
    assert polled["cursor"] == "subako.cursor.v1;quiet=0:v2"


def test_a_call_past_its_time_is_interrupted(dist: Path, tmp_path: Path) -> None:
    run = call(dist, tmp_path, "later", limits=WorkerLimits(seconds=0.001))
    assert run.timed_out
