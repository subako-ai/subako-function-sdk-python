"""Builds lib.zip: the release's standard library, pruned, compiled by module.wasm, zipped reproducibly.

usage: python lib_zip.py MODULE_WASM STDLIB_DIR OUT_ZIP
"""

import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING

from subako_function_sdk_build._wasm import run_module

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


def compile_package(module_wasm: Path, package: Path) -> None:
    """Run `module.wasm --compile` the way the build compiles a package, with `package` writable."""
    with tempfile.TemporaryDirectory() as volume_tmp:
        run = run_module(module_wasm, package, args=["--compile"], writable=True, volume_tmp=Path(volume_tmp))
    if run.exit_code != 0:
        sys.stderr.buffer.write(run.stderr)
        sys.exit(f"module.wasm --compile exited {run.exit_code}")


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
