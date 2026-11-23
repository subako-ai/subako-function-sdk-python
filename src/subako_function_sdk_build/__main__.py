import argparse
import sys
from pathlib import Path

from subako_function_sdk_build._build import BuildError, build
from subako_function_sdk_build._pack import pack


def main() -> None:
    """Run `subako-function-sdk build` or `pack`."""
    parser = argparse.ArgumentParser(prog="subako-function-sdk")
    commands = parser.add_subparsers(dest="command", required=True)
    build_command = commands.add_parser("build", help="build the package beside subako-package.json into dist/")
    build_command.add_argument("project", nargs="?", type=Path, default=Path())
    build_command.add_argument("--out", type=Path, default=Path("dist"))
    pack_command = commands.add_parser("pack", help="pack dist/ into <name>.tar.gz")
    pack_command.add_argument("dist", nargs="?", type=Path, default=Path("dist"))
    pack_command.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "build":
            report = build(args.project, args.out)
            sys.stderr.write(
                f"built {args.out}: {len(report.tools)} tools ({', '.join(report.tools)}), "
                f"app {', '.join(report.app)}, {report.files} asset files, {report.bytes / 1024 / 1024:.1f} MiB\n"
            )
        else:
            sys.stderr.write(f"packed {pack(args.dist, args.out)}\n")
    except BuildError as error:
        sys.stderr.write(f"error: {error}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
