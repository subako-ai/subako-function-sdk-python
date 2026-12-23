import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import subako_function_sdk
from subako_function_sdk._server import CLIENT_CAPABILITIES_KEY, PROTOCOL_VERSION_KEY, REVISION
from subako_function_sdk._tool import DESCRIPTION_MAX_CHARS
from subako_function_sdk_build._wasm import RUNTIME_DIR, run_module

# What Core refuses at upload.
PACKAGE_NAME = re.compile(r"[a-z0-9-]{1,32}")
MANIFEST_MAX_BYTES = 256 * 1024
BUNDLE_MAX_BYTES = 64 * 1024 * 1024
ASSETS_MAX_FILES = 10_000
ASSET_PATH_MAX_BYTES = 1024

MANIFEST = "subako-package.json"
RUNTIME_LICENSES = "runtime-licenses"
RESERVED_ASSETS = frozenset({"app", "site-packages", "lib.zip", RUNTIME_LICENSES, MANIFEST})
# The notices of what module.wasm and lib.zip hold besides this SDK; a package that carries them carries these too.
_LICENSES_DIR = Path(__file__).parent / "_licenses"
SDK_PACKAGE = "subako_function_sdk"
_NATIVE_SUFFIXES = (".so", ".pyd", ".dylib")
_PURE_WHEEL_TAGS = frozenset({"py2-none-any", "py3-none-any", "py2.py3-none-any"})
_LIST_TOOLS = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"_meta": {PROTOCOL_VERSION_KEY: REVISION, CLIENT_CAPABILITIES_KEY: {}}},
    }
)


class BuildError(Exception):
    """Why a project cannot become a package, in words for its author."""


@dataclass(frozen=True)
class Manifest:
    name: str
    description: str


@dataclass(frozen=True)
class BuildReport:
    tools: list[str]
    app: list[str]
    """The project's `.py` files the package carries, every one beside `main.py`, imported or not."""
    files: int
    bytes: int


def build(project: Path, out: Path) -> BuildReport:
    """Build `project` (a `main.py` beside `subako-package.json`) into `out`, ready to `pack`."""
    manifest = read_manifest(project / MANIFEST)
    if not (project / "main.py").is_file():
        raise BuildError(f"{project / 'main.py'} is missing: it is the entry that calls serve()")
    if secrets := sorted(path.name for path in project.iterdir() if path.name.startswith(".env")):
        raise BuildError(f"{', '.join(secrets)} would ship in the package; move it out of {project}")
    _prepare_out(out)
    try:
        return _build_into(project, out, manifest)
    except BaseException:
        # A half-built out is not a previous build, so the next build would refuse to replace it.
        shutil.rmtree(out)
        raise


def _build_into(project: Path, out: Path, manifest: Manifest) -> BuildReport:
    assets = out / "assets"
    _copy_user_assets(project / "assets", assets)
    app = _copy_app(project, assets / "app")
    site_packages = assets / "site-packages"
    site_packages.mkdir()
    if (project / "uv.lock").is_file():
        _install_dependencies(project, site_packages)
    _check_no_shadowing(site_packages)
    shutil.copytree(Path(subako_function_sdk.__file__).parent, site_packages / SDK_PACKAGE, ignore=_no_cache)
    shutil.copy2(RUNTIME_DIR / "module.wasm", out / "module.wasm")
    shutil.copy2(RUNTIME_DIR / "lib.zip", assets / "lib.zip")
    shutil.copytree(_LICENSES_DIR, assets / RUNTIME_LICENSES)
    manifest_json = json.dumps({"abi": 1, "name": manifest.name, "description": manifest.description}, indent=2)
    (out / MANIFEST).write_text(manifest_json + "\n")
    (assets / MANIFEST).write_text(manifest_json + "\n")
    _compile(out)
    tools = _list_tools(out)
    return _check_bundle(out, tools, app)


def read_manifest(path: Path) -> Manifest:
    """Read and check `subako-package.json`."""
    try:
        text = path.read_text()
        manifest: object = json.loads(text)
    except FileNotFoundError as error:
        raise BuildError(f'{path} is missing: write {{"abi": 1, "name": ..., "description": ...}}') from error
    except json.JSONDecodeError as error:
        raise BuildError(f"{path} is not JSON: {error}") from error
    fields = cast("dict[str, object]", manifest) if isinstance(manifest, dict) else {}
    if fields.get("abi") != 1:
        raise BuildError(f"{path}: abi must be 1")
    name, description = fields.get("name"), fields.get("description")
    if not isinstance(name, str) or not isinstance(description, str):
        raise BuildError(f"{path}: name and description must be strings")
    if not PACKAGE_NAME.fullmatch(name):
        raise BuildError(f"{path}: name is 1 to 32 lowercase letters, digits and -")
    if len(description) > DESCRIPTION_MAX_CHARS:
        raise BuildError(f"{path}: description is over {DESCRIPTION_MAX_CHARS} characters")
    if len(text.encode()) > MANIFEST_MAX_BYTES:
        raise BuildError(f"{path} is over {MANIFEST_MAX_BYTES} bytes")
    return Manifest(name=name, description=description)


def _prepare_out(out: Path) -> None:
    if out.exists():
        if any(out.iterdir()) and not (out / "module.wasm").exists():
            raise BuildError(f"{out} is not empty and not a previous build; choose another --out")
        shutil.rmtree(out)
    out.mkdir(parents=True)


def _copy_user_assets(source: Path, assets: Path) -> None:
    if not source.is_dir():
        assets.mkdir()
        return
    if reserved := sorted(path.name for path in source.iterdir() if path.name in RESERVED_ASSETS):
        raise BuildError(f"assets/ may not hold {', '.join(reserved)}: the build writes those")
    for path in source.rglob("*"):
        if path.is_symlink():
            raise BuildError(f"{path} is a symbolic link, which a package cannot hold")
    shutil.copytree(source, assets, ignore=_no_cache)


def _copy_app(project: Path, app: Path) -> list[str]:
    app.mkdir()
    sources = sorted(project.glob("*.py"))
    for path in sources:
        if path.is_symlink():
            raise BuildError(f"{path} is a symbolic link, which a package cannot hold")
        shutil.copy2(path, app / path.name)
    return [path.name for path in sources]


def _install_dependencies(project: Path, site_packages: Path) -> None:
    # Installed from the project's own uv settings (indexes, find-links); uv checks every hash the lock records.
    with tempfile.TemporaryDirectory() as scratch:
        requirements = Path(scratch) / "requirements.txt"
        _uv(
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--no-header",
            "--no-emit-package",
            "subako-function-sdk",
            "--format",
            "requirements-txt",
            "--output-file",
            str(requirements),
            cwd=project,
        )
        if not requirements.read_text().strip():
            return
        _uv(
            "pip",
            "install",
            "--target",
            str(site_packages),
            "--only-binary",
            ":all:",
            "--no-deps",
            "--python-version",
            "3.15",
            "-r",
            str(requirements),
            cwd=project,
        )
    _check_pure(site_packages)


def _uv(*args: str, cwd: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        raise BuildError("uv is not on PATH; the build installs dependencies with it")
    result = subprocess.run([uv, *args], cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise BuildError(f"uv {args[0]} failed:\n{result.stderr.strip()}")


def _check_pure(site_packages: Path) -> None:
    for wheel in site_packages.glob("*.dist-info/WHEEL"):
        tags = {
            line.removeprefix("Tag: ").strip() for line in wheel.read_text().splitlines() if line.startswith("Tag: ")
        }
        if not tags <= _PURE_WHEEL_TAGS:
            raise BuildError(
                f"{wheel.parent.name} is built for {', '.join(sorted(tags))}; only pure-Python packages run in Subako"
            )
    if native := sorted(
        str(path.relative_to(site_packages)) for path in site_packages.rglob("*") if path.suffix in _NATIVE_SUFFIXES
    ):
        raise BuildError(f"{', '.join(native)} is compiled code, which cannot run in Subako")


def _check_no_shadowing(site_packages: Path) -> None:
    with zipfile.ZipFile(RUNTIME_DIR / "lib.zip") as stdlib:
        stdlib_names = {name.split("/", 1)[0].removesuffix(".py") for name in stdlib.namelist()}
    installed = {
        path.name.removesuffix(".py") for path in site_packages.iterdir() if not path.name.endswith(".dist-info")
    }
    if clashes := sorted(installed & (stdlib_names | {SDK_PACKAGE})):
        raise BuildError(
            f"a dependency ships {', '.join(clashes)}, which would replace the standard library or the SDK"
        )


def _compile(out: Path) -> None:
    run = run_module(out / "module.wasm", out / "assets", args=["--compile"], writable=True)
    if run.exit_code != 0:
        # compileall reports a file it cannot compile on stdout.
        raise BuildError(f"compiling to bytecode failed:\n{(run.stdout + run.stderr).decode(errors='replace')}")


def _list_tools(out: Path) -> list[str]:
    run = run_module(out / "module.wasm", out / "assets", stdin=(_LIST_TOOLS + "\n").encode())
    try:
        (answer,) = run.lines()
        result = cast("dict[str, object]", answer["result"])
        return [cast("str", cast("dict[str, object]", tool)["name"]) for tool in cast("list[object]", result["tools"])]
    except (ValueError, KeyError) as error:
        raise BuildError(
            f"main.py did not answer tools/list (exit {run.exit_code}):\n{run.stderr.decode(errors='replace')}"
        ) from error


def _check_bundle(out: Path, tools: list[str], app: list[str]) -> BuildReport:
    assets = [path for path in (out / "assets").rglob("*") if path.is_file()]
    if len(assets) > ASSETS_MAX_FILES:
        raise BuildError(f"assets/ holds {len(assets)} files; Core takes at most {ASSETS_MAX_FILES}")
    for path in assets:
        if len(str(path.relative_to(out / "assets")).encode()) > ASSET_PATH_MAX_BYTES:
            raise BuildError(f"{path} has a path over {ASSET_PATH_MAX_BYTES} bytes")
    total = sum(path.stat().st_size for path in out.rglob("*") if path.is_file())
    if total > BUNDLE_MAX_BYTES:
        raise BuildError(f"the package is {total} bytes; Core takes at most {BUNDLE_MAX_BYTES}")
    return BuildReport(tools=tools, app=app, files=len(assets), bytes=total)


def _no_cache(_directory: str, names: list[str]) -> list[str]:
    return [name for name in names if name == "__pycache__"]
