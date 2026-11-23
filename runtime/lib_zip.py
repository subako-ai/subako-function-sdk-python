"""Builds lib.zip: the release's standard library, pruned, compiled by module.wasm, zipped reproducibly.

usage: python lib_zip.py MODULE_WASM STDLIB_DIR OUT_ZIP
"""

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

import wasmtime

if TYPE_CHECKING:
    from collections.abc import Callable

PRUNED = frozenset(
    {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "profiling", "_pyrepl", "pydoc_data", "unittest"}
)
# The name the zip is mounted under at run time. zipimport keeps the file name
# a .pyc was compiled with, so the stdlib is compiled at this very path.
MOUNTED_AS = "lib.zip"
FIXED_TIME = (1980, 1, 1, 0, 0, 0)
FILE_MODE = 0o100644


def refuse(_ptr: int, _len: int) -> int:
    return -1


def compile_package(module_wasm: Path, package: Path) -> None:
    """Run `module.wasm --compile` as the worker would: no env, /package and /volume/tmp only."""
    engine = wasmtime.Engine()
    store = wasmtime.Store(engine)
    linker = wasmtime.Linker(engine)
    linker.define_wasi()
    always_fails = wasmtime.FuncType([wasmtime.ValType.i32(), wasmtime.ValType.i32()], [wasmtime.ValType.i32()])
    linker.define_func("subako_http", "request", always_fails, refuse)
    linker.define_func("subako_http", "read_response", always_fails, refuse)
    with tempfile.TemporaryDirectory() as volume_tmp:
        wasi = wasmtime.WasiConfig()
        wasi.argv = ["module", "--compile"]
        wasi.preopen_dir(str(package), "/package")
        wasi.preopen_dir(volume_tmp, "/volume/tmp")
        wasi.inherit_stdout()
        wasi.inherit_stderr()
        store.set_wasi(wasi)
        instance = linker.instantiate(store, wasmtime.Module(engine, module_wasm.read_bytes()))
        start = instance.exports(store)["_start"]
        if not isinstance(start, wasmtime.Func):
            sys.exit("module.wasm exports no _start function")
        try:
            start(store)
        except wasmtime.ExitTrap as exit_trap:
            if exit_trap.code != 0:
                sys.exit(f"module.wasm --compile exited {exit_trap.code}")


def move_bytecode_beside_source(stdlib: Path) -> None:
    """Move each `__pycache__/x.cpython-315.pyc` to `x.pyc`, the only place zipimport looks."""
    for cache in sorted(stdlib.rglob("__pycache__")):
        for pyc in cache.iterdir():
            module = pyc.name.split(".", 1)[0]
            pyc.rename(cache.parent / f"{module}.pyc")
        cache.rmdir()


def write_zip(stdlib: Path, out: Path) -> None:
    """Write a stored zip (the runtime has no zlib) with sorted entries and fixed times and modes."""
    files = sorted(path for path in stdlib.rglob("*") if path.is_file())
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as archive:
        for path in files:
            info = zipfile.ZipInfo(path.relative_to(stdlib).as_posix(), date_time=FIXED_TIME)
            info.external_attr = FILE_MODE << 16
            info.create_system = 3
            archive.writestr(info, path.read_bytes())


def pruned_in(stdlib: Path) -> Callable[[str, list[str]], set[str]]:
    """Make the `copytree` filter that drops PRUNED at the top of `stdlib` and every `__pycache__`."""
    top = stdlib.resolve()

    def pruned(directory: str, names: list[str]) -> set[str]:
        at_top = Path(directory).resolve() == top
        return {name for name in names if name == "__pycache__" or (at_top and name in PRUNED)}

    return pruned


def main() -> None:
    module_wasm, stdlib_source, out = (Path(arg) for arg in sys.argv[1:4])
    with tempfile.TemporaryDirectory() as work:
        package = Path(work)
        stdlib = package / MOUNTED_AS
        shutil.copytree(stdlib_source, stdlib, ignore=pruned_in(stdlib_source))
        compile_package(module_wasm, package)
        move_bytecode_beside_source(stdlib)
        write_zip(stdlib, out)


if __name__ == "__main__":
    main()
