import functools
import json
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

import wasmtime

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

RUNTIME_DIR = Path(__file__).parent / "_runtime"
"""Where the wheel carries `module.wasm` and `lib.zip`; `runtime/build.sh` puts them there."""


@dataclass(frozen=True)
class WorkerLimits:
    """The function worker's limits for one call."""

    memory_bytes: int = 512 * 1024 * 1024
    stdout_bytes: int = 1024 * 1024
    stderr_bytes: int = 64 * 1024
    seconds: float = 60.0


@dataclass(frozen=True)
class Run:
    exit_code: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False

    def lines(self) -> list[dict[str, object]]:
        """Return each stdout line as the JSON object the worker reads."""
        return [cast("dict[str, object]", json.loads(line)) for line in self.stdout.splitlines() if line]


type HttpHandler = Callable[[dict[str, object]], dict[str, object] | None]
"""Answers a `subako_http` request; `None` makes the host call fail as the build's stub does."""


def run_module(
    module: Path,
    package: Path,
    *,
    args: Sequence[str] = (),
    stdin: bytes = b"",
    writable: bool = False,
    volume_tmp: Path | None = None,
    http: HttpHandler | None = None,
    limits: WorkerLimits | None = None,
) -> Run:
    """Run `module` as the worker does: `package` at /package, no environment, its wasm features and limits."""
    limits = limits or WorkerLimits()
    engine, compiled = _load(str(module))
    store = wasmtime.Store(engine)
    store.set_limits(memory_size=limits.memory_bytes)
    store.set_epoch_deadline(1)
    linker = wasmtime.Linker(engine)
    linker.define_wasi()
    _define_http(linker, http)
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        (work / "stdin").write_bytes(stdin)
        wasi = wasmtime.WasiConfig()
        wasi.argv = ["module", *args]
        wasi.preopen_dir(str(package), "/package", fs_mutable=writable)
        if volume_tmp is not None:
            wasi.preopen_dir(str(volume_tmp), "/volume/tmp")
        wasi.stdin_file = str(work / "stdin")
        wasi.stdout_file = str(work / "stdout")
        wasi.stderr_file = str(work / "stderr")
        store.set_wasi(wasi)
        timer = threading.Timer(limits.seconds, engine.increment_epoch)
        timer.start()
        exit_code, timed_out = 0, False
        try:
            start = linker.instantiate(store, compiled).exports(store)["_start"]
            cast("wasmtime.Func", start)(store)
        except wasmtime.ExitTrap as exited:
            exit_code = exited.code
        except wasmtime.Trap as trapped:
            exit_code, timed_out = -1, trapped.trap_code == wasmtime.TrapCode.INTERRUPT
        finally:
            timer.cancel()
        stdout, stderr = (work / "stdout").read_bytes(), (work / "stderr").read_bytes()
    # The worker fails a call once stdout reaches its limit, not only past it.
    if len(stdout) >= limits.stdout_bytes:
        stdout, exit_code = stdout[: limits.stdout_bytes], -1
    if len(stderr) > limits.stderr_bytes:
        exit_code = -1
    return Run(exit_code=exit_code, stdout=stdout, stderr=stderr, timed_out=timed_out)


@functools.cache
def _load(module: str) -> tuple[wasmtime.Engine, wasmtime.Module]:
    config = wasmtime.Config()
    config.epoch_interruption = True
    # The worker accepts WASM 2.0 without GC: nothing newer.
    config.wasm_threads = False
    config.wasm_tail_call = False
    config.wasm_exceptions = False
    config.wasm_gc = False
    config.wasm_function_references = False
    config.wasm_memory64 = False
    config.wasm_multi_memory = False
    config.wasm_relaxed_simd = False
    config.wasm_component_model = False
    engine = wasmtime.Engine(config)
    return engine, wasmtime.Module(engine, Path(module).read_bytes())


def _define_http(linker: wasmtime.Linker, http: HttpHandler | None) -> None:
    i32 = wasmtime.ValType.i32()
    signature = wasmtime.FuncType([i32, i32], [i32])
    held: list[bytes] = []

    def request(caller: wasmtime.Caller, pointer: int, length: int) -> int:
        sent = cast("dict[str, object]", json.loads(_memory(caller).read(caller, pointer, pointer + length)))
        answer = None if http is None else http(sent)
        if answer is None:
            return -1
        held.append(json.dumps(answer).encode())
        return len(held[-1])

    def read_response(caller: wasmtime.Caller, pointer: int, length: int) -> int:
        answer = held.pop()
        if len(answer) != length:
            return -1
        _memory(caller).write(caller, answer, pointer)
        return 0

    linker.define_func("subako_http", "request", signature, request, access_caller=True)
    linker.define_func("subako_http", "read_response", signature, read_response, access_caller=True)


def _memory(caller: wasmtime.Caller) -> wasmtime.Memory:
    memory = caller["memory"]
    if not isinstance(memory, wasmtime.Memory):
        raise TypeError("the module exports no memory")
    return memory
