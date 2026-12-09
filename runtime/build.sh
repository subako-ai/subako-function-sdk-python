#!/usr/bin/env bash
# Builds dist/module.wasm and dist/lib.zip, then records their hashes in
# SHA256SUMS. `build.sh --check` builds them and fails unless they match the
# recorded hashes instead.
set -euo pipefail
cd "$(dirname "$0")"

check=false
case "${1:-}" in
"") ;;
--check) check=true ;;
*)
    echo "usage: $0 [--check]" >&2
    exit 2
    ;;
esac

./fetch-cpython.sh
# Every package ships _licenses beside this runtime, so it must name this CPython.
cmp cpython/LICENSE ../src/subako_function_sdk_build/_licenses/CPython.txt
cargo build --release --locked
mkdir -p dist
cp target/wasm32-wasip1/release/module.wasm dist/module.wasm
# lib_zip.py runs module.wasm the way the build does, through the SDK's own
# subako_function_sdk_build.
uv run --frozen --project .. python -I lib_zip.py dist/module.wasm cpython/lib/python3.15 dist/lib.zip

if command -v sha256sum >/dev/null; then
    sha256=(sha256sum)
else
    sha256=(shasum -a 256)
fi
if $check; then
    "${sha256[@]}" -c SHA256SUMS
else
    "${sha256[@]}" dist/module.wasm dist/lib.zip >SHA256SUMS
fi
ls -l dist/module.wasm dist/lib.zip

# The CLI ships these in the wheel and copies them into every package.
mkdir -p ../src/subako_function_sdk_build/_runtime
cp dist/module.wasm dist/lib.zip ../src/subako_function_sdk_build/_runtime/
