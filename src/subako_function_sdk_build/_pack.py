import gzip
import tarfile
from pathlib import Path

from subako_function_sdk_build._build import BuildError, read_manifest


def pack(dist: Path, out: Path | None = None) -> Path:
    """Pack a built `dist` into `<name>.tar.gz`, the same bytes for the same files."""
    manifest = read_manifest(dist / "subako-package.json")
    target = (out or Path(f"{manifest.name}.tar.gz")).resolve()
    if target.is_relative_to(dist.resolve()):
        raise BuildError(f"{target} is inside {dist}, which it packs")
    files = sorted(path for path in dist.rglob("*") if path.is_file() or path.is_symlink())
    if links := [str(path) for path in files if path.is_symlink()]:
        raise BuildError(f"{', '.join(links)} is a symbolic link, which a package cannot hold")
    with (
        target.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w", format=tarfile.GNU_FORMAT) as tar,
    ):
        for path in files:
            info = tarfile.TarInfo(path.relative_to(dist).as_posix())
            info.size = path.stat().st_size
            info.mode = 0o644
            with path.open("rb") as content:
                tar.addfile(info, content)
    return target
