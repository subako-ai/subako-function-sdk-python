## Coding guidelines

- All comments and documents are in English, concise, and describe the code as it stands; history belongs in git.
- `src/subako_function_sdk/_server.py` answers as the Rust function SDK (`subako-function-sdk` in the Subako repository) does, as the TypeScript SDK's `server.ts` also does; keep them in step.
- `src/subako_function_sdk/` ships inside every package and runs on CPython 3.15 for wasm32-wasip1: standard library only, and nothing the WASI build lacks (threads, sockets, ssl, zlib).
- `runtime/dist/module.wasm` and `lib.zip` are not committed (tens of MB); `runtime/SHA256SUMS` is. After changing anything under `runtime/`, run `runtime/build.sh` and commit the new `SHA256SUMS`; `runtime/build.sh --check` verifies a rebuild matches.
- `src/subako_function_sdk_build/_licenses/` holds the notices of everything the runtime bundles. When `runtime/fetch-cpython.sh` or `runtime/rust-toolchain.toml` moves to another release, update them from that release; `runtime/build.sh` fails when `CPython.txt` differs from the fetched `LICENSE`.
- Tests stay under `tests/`, not beside the source, because `src/subako_function_sdk/` is copied into packages as it is.
