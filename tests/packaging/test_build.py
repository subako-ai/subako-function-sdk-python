import hashlib
import json
import shutil
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from subako_function_sdk_build import _build as build_module
from subako_function_sdk_build._build import BuildError, _check_no_shadowing, _check_pure, build, read_manifest
from subako_function_sdk_build._pack import pack
from subako_function_sdk_build._wasm import RUNTIME_DIR

if TYPE_CHECKING:
    from collections.abc import Callable

EXAMPLE = Path(__file__).parents[2] / "examples" / "github"

pytestmark = pytest.mark.skipif(
    not (RUNTIME_DIR / "module.wasm").exists(), reason="needs the runtime: run runtime/build.sh"
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    copied = tmp_path / "project"
    shutil.copytree(EXAMPLE, copied)
    return copied


def test_build_lays_out_the_package_with_bytecode_for_every_module(project: Path, tmp_path: Path) -> None:
    report = build(project, tmp_path / "dist")

    dist = tmp_path / "dist"
    assert report.tools == ["repo"]
    assert report.app == ["main.py"]
    assert sorted(path.name for path in dist.iterdir()) == ["assets", "module.wasm", "subako-package.json"]
    assert (dist / "module.wasm").read_bytes() == (RUNTIME_DIR / "module.wasm").read_bytes()
    assert json.loads((dist / "assets" / "subako-package.json").read_text())["name"] == "github-python"
    sources = list((dist / "assets").rglob("*.py"))
    assert sources
    for source in sources:
        assert list((source.parent / "__pycache__").glob(f"{source.stem}.cpython-315.pyc")), source


def test_build_carries_the_runtime_s_third_party_licenses(project: Path, tmp_path: Path) -> None:
    build(project, tmp_path / "dist")

    shipped = tmp_path / "dist" / "assets" / "runtime-licenses"
    expected = Path(build_module.__file__).parent / "_licenses"
    names = sorted(str(path.relative_to(expected)) for path in expected.rglob("*") if path.is_file())
    assert "CPython.txt" in names
    assert sorted(str(path.relative_to(shipped)) for path in shipped.rglob("*") if path.is_file()) == names
    for name in names:
        assert (shipped / name).read_bytes() == (expected / name).read_bytes(), name


def test_a_failed_build_leaves_nothing_the_next_build_refuses(project: Path, tmp_path: Path) -> None:
    main = (project / "main.py").read_text()
    (project / "main.py").write_text(main.replace("serve([repo])", ""))
    with pytest.raises(BuildError, match="did not answer tools/list"):
        build(project, tmp_path / "dist")
    assert not (tmp_path / "dist").exists()

    (project / "main.py").write_text(main)
    assert build(project, tmp_path / "dist").tools == ["repo"]


def test_pack_writes_the_same_bytes_for_the_same_build(project: Path, tmp_path: Path) -> None:
    build(project, tmp_path / "dist")
    first = pack(tmp_path / "dist", tmp_path / "a.tar.gz")
    second = pack(tmp_path / "dist", tmp_path / "b.tar.gz")

    assert hashlib.sha256(first.read_bytes()).digest() == hashlib.sha256(second.read_bytes()).digest()
    with tarfile.open(first) as tar:
        members = tar.getmembers()
    assert [member.name for member in members] == sorted(member.name for member in members)
    assert {(member.mode, member.mtime, member.uid, member.gid) for member in members} == {(0o644, 0, 0, 0)}
    assert "subako-package.json" in [member.name for member in members]


def test_pack_refuses_to_write_inside_what_it_packs(project: Path, tmp_path: Path) -> None:
    build(project, tmp_path / "dist")
    with pytest.raises(BuildError, match="inside"):
        pack(tmp_path / "dist", tmp_path / "dist" / "x.tar.gz")


def _add_env(project: Path) -> None:
    (project / ".env").write_text("TOKEN=x")


def _drop_main(project: Path) -> None:
    (project / "main.py").unlink()


def _break_manifest(project: Path) -> None:
    (project / "subako-package.json").write_text('{"abi": 2}')


def _claim_reserved_asset(project: Path) -> None:
    (project / "assets" / "app").mkdir(parents=True)


def _break_syntax(project: Path) -> None:
    (project / "main.py").write_text("def f(:\n    pass\n")


def _never_serve(project: Path) -> None:
    (project / "main.py").write_text("print('no serve')\n")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_add_env, r"\.env would ship"),
        (_drop_main, "main.py is missing"),
        (_break_manifest, "abi must be 1"),
        (_claim_reserved_asset, "assets/ may not hold app"),
        (_break_syntax, r"(?s)/package/app/main\.py.*SyntaxError"),
        (_never_serve, "did not answer tools/list"),
    ],
)
def test_build_refuses_what_cannot_ship(
    project: Path, tmp_path: Path, change: Callable[[Path], None], message: str
) -> None:
    change(project)
    with pytest.raises(BuildError, match=message):
        build(project, tmp_path / "dist")


def test_build_will_not_clear_a_directory_it_did_not_build(project: Path, tmp_path: Path) -> None:
    out = tmp_path / "mine"
    out.mkdir()
    (out / "notes.txt").write_text("keep me")
    with pytest.raises(BuildError, match="not a previous build"):
        build(project, out)
    assert (out / "notes.txt").read_text() == "keep me"


def test_compiled_wheels_are_refused(tmp_path: Path) -> None:
    info = tmp_path / "fast-1.0.dist-info"
    info.mkdir()
    (info / "WHEEL").write_text("Wheel-Version: 1.0\nTag: cp315-cp315-macosx_11_0_arm64\n")
    with pytest.raises(BuildError, match="only pure-Python packages"):
        _check_pure(tmp_path)


def test_a_wheel_for_python_2_and_3_is_pure(tmp_path: Path) -> None:
    info = tmp_path / "tzdata-2026.6.dist-info"
    info.mkdir()
    (info / "WHEEL").write_text("Wheel-Version: 1.0\nTag: py2-none-any\nTag: py3-none-any\n")
    _check_pure(tmp_path)


def test_a_dependency_cannot_replace_the_standard_library_or_the_sdk(tmp_path: Path) -> None:
    (tmp_path / "json").mkdir()
    (tmp_path / "subako_function_sdk.py").write_text("")
    with pytest.raises(BuildError, match="json, subako_function_sdk"):
        _check_no_shadowing(tmp_path)


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"abi": 1, "name": "Bad_Name", "description": "x"}, "lowercase letters, digits and -"),
        ({"abi": 1, "name": "a" * 33, "description": "x"}, "1 to 32"),
        ({"abi": 1, "name": "ok", "description": "d" * 1025}, "1024 characters"),
    ],
)
def test_the_manifest_follows_cores_rules(tmp_path: Path, manifest: dict[str, object], message: str) -> None:
    path = tmp_path / "subako-package.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(BuildError, match=message):
        read_manifest(path)
