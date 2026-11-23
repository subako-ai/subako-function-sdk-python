#!/usr/bin/env bash
# Downloads the CPython build the runtime embeds into cpython/: libpython and
# the static libraries it links against, the WASI emulation libraries from the
# matching wasi-sdk sysroot, and the release's standard library, from which
# build.sh makes lib.zip. Every download is checked against the hashes pinned
# here before anything is unpacked.
set -euo pipefail
cd "$(dirname "$0")"

# CPython for wasm32-wasip1, built by one of its core developers with the WASI
# SDK release named here. The sysroot comes from that same release, for the
# libraries libpython links against: its stub libdl and the emulation of
# signals, getpid and process clocks.
python_version=3.15.0
wasi_sdk=33
python_release="https://github.com/brettcannon/cpython-wasi-build/releases/download/v$python_version"
sysroot="https://github.com/WebAssembly/wasi-sdk/releases/download/wasi-sdk-$wasi_sdk/wasi-sysroot-$wasi_sdk.0%2Bm.tar.gz"
build_sha256=f8aa92c30247c15dec36f90349148a092ea3daf80cf4eb4859e2a7a69effadb0
python_sha256=00b791b3729230f97a625087f534d71978433fb1e068e13a9cac8cd3f2541742
sysroot_sha256=063bc1b56582b9923e08ac9b89e58789618d851763f01530b3ff20b9e5df0ca3

stamp="$python_version $wasi_sdk $build_sha256 $python_sha256 $sysroot_sha256"
if [ "$(cat cpython/.fetched 2>/dev/null)" = "$stamp" ]; then
    exit 0
fi

sha256_check() {
    if command -v sha256sum >/dev/null; then
        echo "$1  $2" | sha256sum -c -
    else
        echo "$1  $2" | shasum -a 256 -c -
    fi
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

curl -fsSL -o "$work/build.zip" "$python_release/_build-python-$python_version-wasi_sdk-$wasi_sdk.zip"
curl -fsSL -o "$work/python.zip" "$python_release/python-$python_version-wasi_sdk-$wasi_sdk.zip"
curl -fsSL -o "$work/sysroot.tar.gz" "$sysroot"
sha256_check "$build_sha256" "$work/build.zip"
sha256_check "$python_sha256" "$work/python.zip"
sha256_check "$sysroot_sha256" "$work/sysroot.tar.gz"

rm -rf cpython
mkdir -p cpython
unzip -q "$work/build.zip" -d "$work/build"
find "$work/build" -name '*.a' -exec cp {} cpython/ \;
tar -xzf "$work/sysroot.tar.gz" -C "$work"
for lib in dl wasi-emulated-signal wasi-emulated-getpid wasi-emulated-process-clocks; do
    cp "$work"/wasi-sysroot-*/lib/wasm32-wasip1/lib$lib.a cpython/
done
unzip -q "$work/python.zip" 'lib/*' LICENSE -d "$work/python"
cp -R "$work/python/lib" cpython/lib
cp "$work/python/LICENSE" cpython/LICENSE
echo "$stamp" >cpython/.fetched
echo "CPython $python_version in cpython/"
