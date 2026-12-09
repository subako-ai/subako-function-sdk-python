# Third-party licenses

`module.wasm` and `lib.zip` hold more than this SDK: CPython, the libraries CPython builds in, the WebAssembly C library, and Rust's standard library. The wheel ships these notices, and `subako-function-sdk build` copies them into every package beside the runtime, at `assets/runtime-licenses/`.

| Component | Where it is | License | File | Source |
|---|---|---|---|---|
| CPython 3.15.0 and its standard library | `module.wasm`, `lib.zip` | Python-2.0.1 | `CPython.txt` | The release's `LICENSE`, as `runtime/fetch-cpython.sh` downloads it; `runtime/build.sh` fails if they differ |
| expat 2.8.5 | `module.wasm` (`pyexpat`) | MIT | `expat.txt` | `Modules/expat/COPYING` in CPython v3.15.0 |
| HACL* | `module.wasm` (`hashlib`) | MIT | `HACL-star.txt` | The notice heading `Modules/_hacl/*.c` in CPython v3.15.0 |
| mimalloc | `module.wasm` (CPython's allocator) | MIT | `mimalloc.txt` | The mimalloc section of `Doc/license.rst` in CPython v3.15.0 |
| wasi-libc | `module.wasm` (C library, WASI emulation libraries) | Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT | `wasi-libc/LICENSE*` | wasi-libc at 161b3195fc2558d2b1ba3eb9ffae3b2b47407623, the commit wasi-sdk 33 builds |
| musl, part of wasi-libc | `module.wasm` | MIT | `wasi-libc/musl-COPYRIGHT` | `libc-top-half/musl/COPYRIGHT` in that commit |
| cloudlibc, part of wasi-libc | `module.wasm` | BSD-2-Clause | `wasi-libc/cloudlibc-LICENSE` | `libc-bottom-half/cloudlibc/LICENSE` in that commit |
| musl-fts, part of wasi-libc | `module.wasm` | BSD-3-Clause | `wasi-libc/fts-COPYING` | `fts/musl-fts/COPYING` in that commit |
| dlmalloc, part of wasi-libc | `module.wasm` | CC0-1.0 | `wasi-libc/dlmalloc-NOTICE` | The notice heading `dlmalloc/src/malloc.c` in that commit |
| Rust standard library 1.100.0 | `module.wasm` (`runtime/src/main.rs`) | MIT OR Apache-2.0 | `rust/LICENSE-*` | rust-lang/rust at tag 1.100.0 |

When `runtime/fetch-cpython.sh` or `runtime/rust-toolchain.toml` moves to another release, update these files from that release.
