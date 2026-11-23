# runtime

`module.wasm` is the WebAssembly module every Python function package shares:
CPython 3.15 for wasm32-wasip1 (from
[brettcannon/cpython-wasi-build](https://github.com/brettcannon/cpython-wasi-build),
wasi-sdk 33), statically linked into a small Rust program that adds the
built-in module `_subako`. `lib.zip` is the standard library it runs with.
Neither is committed; `SHA256SUMS` pins both.

## Package layout

At run time the package's assets are mounted read-only at `/package`:

```
/package/lib.zip         standard library: .py with unchecked-hash .pyc beside each, stored uncompressed
/package/site-packages/  the SDK and pure-Python dependencies, with __pycache__/*.pyc
/package/app/main.py     the entry point, with __pycache__/main.cpython-315.pyc
```

The worker passes no environment, so the runtime sets
`PYTHONHOME=/package`, `PYTHONPATH=/package/lib.zip:/package/site-packages:/package/app`,
`PYTHONDONTWRITEBYTECODE=1` and `TMPDIR=/volume/tmp` itself. Python starts
without `site` and with nothing prepended to `sys.path`.

## What it runs

- `module.wasm`: points `sys.stdout` and `sys.__stdout__` at `sys.stderr`, then
  runs `main` as a module named `__main__` (`runpy.run_module`), so its
  bytecode is used. fd 1 belongs to the SDK alone, which writes each protocol
  line there with `os.write(1, ...)`. Exit codes: an uncaught exception prints
  its traceback and exits 1; `SystemExit` exits with its code; if `main`
  returns without the SDK having called `_subako.mark_served()`, it exits 2.
- `module.wasm --compile`: compiles every `.py` under `/package` with
  `compileall`, `invalidation_mode=UNCHECKED_HASH`, quietly; exits 1 if any
  file fails. The build runs it once with `/package` writable.

## `_subako`

The SDK's only way to the worker. Import it lazily, inside the default host, so
the SDK still imports under a regular CPython.

- `http_request(request: str, /) -> str`: passes the JSON request to the
  worker's `subako_http` import as is and returns its JSON answer as is
  (`{"ok": ...}` or `{"error": {"kind", "message"}}`). Raises `OSError` when
  the import itself fails (a negative return code, or an answer that is not
  UTF-8); the SDK maps that to its ABI error. `TypeError` for anything but a
  str.
- `read_line() -> bytes | None`: the next stdin line without its trailing
  `\r`/`\n`, or `None` once stdin has ended (a last line without a newline is
  still returned). It blocks until a line arrives; a `WouldBlock` from a
  non-blocking stdin is retried every millisecond, as the TypeScript runtime
  does. Raises `OSError` on any other read error. Use it instead of reading
  fd 0 yourself.
- `mark_served() -> None`: records that `serve()` started. Call it before
  reading the first line.

## Building

```
./build.sh          # fetch CPython if needed, build dist/module.wasm and dist/lib.zip, update SHA256SUMS
./build.sh --check  # the same, but fail unless both match SHA256SUMS
```

`fetch-cpython.sh` downloads the CPython build, its standard library and the
wasi-sdk sysroot into `cpython/`, checking each against a pinned SHA-256.
`lib_zip.py` drops `test`, `idlelib`, `tkinter`, `turtledemo`, `ensurepip`,
`profiling`, `_pyrepl`, `pydoc_data` and `unittest`, compiles the rest with the
freshly built `module.wasm --compile` (under wasmtime-py, from the SDK's own
project), and writes a reproducible zip: sorted entries, 1980-01-01 times, mode
0644, no compression (the runtime has no zlib). The standard library is
compiled while mounted at `/package/lib.zip`, so tracebacks name the paths it
has at run time.

Needs cargo with the `wasm32-wasip1` target (`rust-toolchain.toml`), curl and
uv. After changing anything here, run `./build.sh` and commit the new
`SHA256SUMS`.
