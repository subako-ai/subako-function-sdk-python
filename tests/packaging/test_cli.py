import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from subako_function_sdk_build._build import build
from subako_function_sdk_build._pack import pack
from subako_function_sdk_build._wasm import RUNTIME_DIR

EXAMPLE = Path(__file__).parents[2] / "examples" / "github"
UV = shutil.which("uv")

pytestmark = pytest.mark.skipif(
    not (RUNTIME_DIR / "module.wasm").exists(), reason="needs the runtime: run runtime/build.sh"
)


def cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "subako_function_sdk_build", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_build_then_pack_from_the_project_directory(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project)

    built = cli("build", cwd=project)
    packed = cli("pack", cwd=project)

    assert built.returncode == 0, built.stderr
    assert built.stderr.startswith("built dist: 1 tools (repo), app main.py")
    assert packed.returncode == 0, packed.stderr
    assert (project / "github-python.tar.gz").is_file()


def test_a_build_error_exits_1_with_its_reason(tmp_path: Path) -> None:
    result = cli("build", cwd=tmp_path)
    assert result.returncode == 1
    assert result.stderr.startswith("error: ")
    assert "subako-package.json is missing" in result.stderr


def test_two_builds_pack_to_the_same_bytes(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project)
    build(project, tmp_path / "one")
    build(project, tmp_path / "two")
    assert (
        pack(tmp_path / "one", tmp_path / "1.tar.gz").read_bytes()
        == pack(tmp_path / "two", tmp_path / "2.tar.gz").read_bytes()
    )


def test_a_symbolic_link_cannot_ship(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project)
    (project / "assets").mkdir()
    (project / "assets" / "link").symlink_to(project / "main.py")
    result = cli("build", cwd=project)
    assert result.returncode == 1
    assert "symbolic link" in result.stderr


@pytest.mark.skipif(UV is None, reason="needs uv")
def test_locked_pure_dependencies_ship_and_dev_dependencies_do_not(tmp_path: Path) -> None:
    wheels = tmp_path / "wheels"
    dependency = tmp_path / "greeting"
    (dependency / "src" / "subako_test_greeting").mkdir(parents=True)
    (dependency / "src" / "subako_test_greeting" / "__init__.py").write_text("WORD = 'hello'\n")
    (dependency / "pyproject.toml").write_text(
        textwrap.dedent("""
            [project]
            name = "subako-test-greeting"
            version = "1.0.0"
            [build-system]
            requires = ["uv_build>=0.10,<0.13"]
            build-backend = "uv_build"
        """)
    )
    assert UV is not None
    subprocess.run([UV, "build", "-q", "--wheel", "-o", str(wheels)], cwd=dependency, check=True)
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(
        textwrap.dedent(f"""
            [project]
            name = "uses-greeting"
            version = "0"
            requires-python = ">=3.14"
            dependencies = ["subako-test-greeting"]
            [dependency-groups]
            dev = ["subako-test-greeting"]
            [tool.uv]
            package = false
            no-index = true
            find-links = ["{wheels}"]
        """)
    )
    subprocess.run([UV, "lock", "-q"], cwd=project, check=True)
    (project / "subako-package.json").write_text(json.dumps({"abi": 1, "name": "greeting", "description": "g"}))
    (project / "main.py").write_text(
        textwrap.dedent('''
            from subako_test_greeting import WORD
            from subako_function_sdk import serve, tool


            @tool
            def greet() -> str:
                """Greets."""
                return WORD


            serve([greet])
        ''')
    )

    report = build(project, project / "dist")

    site_packages = project / "dist" / "assets" / "site-packages"
    assert report.tools == ["greet"]
    assert (site_packages / "subako_test_greeting" / "__init__.py").is_file()
    assert sorted(path.name for path in site_packages.iterdir() if path.name.endswith(".dist-info")) == [
        "subako_test_greeting-1.0.0.dist-info"
    ]
