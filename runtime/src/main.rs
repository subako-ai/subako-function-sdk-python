//! The module every Python function package shares: CPython 3.15 with the
//! built-in module `_subako`. It imports the package's `main` from
//! `/package/app` as `__main__`, whose `serve()` from subako_function_sdk then
//! answers each stdin line on fd 1.
//!
//! `module.wasm --compile` instead compiles every `.py` under `/package` to
//! unchecked-hash bytecode, since `/package` is read-only at run time and
//! Python can never cache what it compiles there.
//!
//! The SDK reaches the worker only through `_subako`; everything else it needs
//! is the standard library in `/package/lib.zip`, so this module changes only
//! when those primitives do.

use std::ffi::{CStr, CString, c_char, c_int};
use std::io::{self, BufRead};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

/// The worker passes no environment, so the runtime sets Python's own.
const ENVIRONMENT: [(&str, &str); 4] = [
    ("PYTHONHOME", "/package"),
    (
        "PYTHONPATH",
        "/package/lib.zip:/package/site-packages:/package/app",
    ),
    ("PYTHONDONTWRITEBYTECODE", "1"),
    ("TMPDIR", "/volume/tmp"),
];

/// Runs `main` as a module, not a script, so its bytecode is used. fd 1 is
/// the SDK's alone: `print` and anything else writing to `sys.stdout` goes to
/// stderr.
const RUN: &CStr = cr#"
import runpy, sys
sys.stdout = sys.__stdout__ = sys.stderr
runpy.run_module("main", run_name="__main__", alter_sys=True)
"#;

const COMPILE: &CStr = cr#"
import compileall, py_compile, sys
compiled = compileall.compile_dir(
    "/package", quiet=1, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH
)
sys.exit(0 if compiled else 1)
"#;

/// Whether the SDK's `serve()` started, through `_subako.mark_served()`.
static SERVED: AtomicBool = AtomicBool::new(false);

fn main() {
    let compile = std::env::args().nth(1).as_deref() == Some("--compile");
    for (key, value) in ENVIRONMENT {
        // SAFETY: nothing else runs yet, let alone reads the environment.
        unsafe { std::env::set_var(key, value) };
    }
    let code = run(if compile { COMPILE } else { RUN });
    if code == 0 && !compile && !SERVED.load(Ordering::Relaxed) {
        fail("main.py finished without calling serve() from subako_function_sdk");
    }
    std::process::exit(code)
}

/// Runs `source` like `python -S -P -c`, with `_subako` built in: no `site`,
/// whose work a package has no use for, and nothing prepended to `sys.path`.
/// An uncaught exception prints its traceback and exits 1, `SystemExit` exits
/// with its code.
fn run(source: &CStr) -> c_int {
    // SAFETY: each call gets the live config and NUL-terminated strings that
    // outlive it; Python copies what it keeps.
    unsafe {
        let config = python::PyInitConfig_Create();
        if config.is_null() {
            fail("configure Python: out of memory");
        }
        // The config starts isolated; the runtime's own environment holds
        // PYTHONHOME, PYTHONPATH and PYTHONDONTWRITEBYTECODE.
        let configured = python::PyInitConfig_SetInt(config, c"isolated".as_ptr(), 0) == 0
            && python::PyInitConfig_SetInt(config, c"use_environment".as_ptr(), 1) == 0
            && python::PyInitConfig_SetInt(config, c"site_import".as_ptr(), 0) == 0
            && python::PyInitConfig_SetInt(config, c"safe_path".as_ptr(), 1) == 0
            // The package has no lib/python3.15 for getpath to find; the
            // standard library is lib.zip, on PYTHONPATH.
            && python::PyInitConfig_SetInt(config, c"pathconfig_warnings".as_ptr(), 0) == 0
            && python::PyInitConfig_SetStr(config, c"run_command".as_ptr(), source.as_ptr()) == 0
            && python::PyInitConfig_AddModule(config, c"_subako".as_ptr(), subako::init) == 0;
        if !configured || python::Py_InitializeFromInitConfig(config) != 0 {
            let mut code = 0;
            if python::PyInitConfig_GetExitCode(config, &mut code) != 0 {
                std::process::exit(code);
            }
            let mut message = std::ptr::null();
            python::PyInitConfig_GetError(config, &mut message);
            let message = match message.is_null() {
                true => "unknown error".into(),
                false => CStr::from_ptr(message).to_string_lossy(),
            };
            fail(&format!("start Python: {message}"));
        }
        python::PyInitConfig_Free(config);
        python::Py_RunMain()
    }
}

fn fail(message: &str) -> ! {
    eprintln!("{message}");
    std::process::exit(2)
}

/// The built-in module `_subako`.
mod subako {
    use super::*;
    use python::{PyMethodDef, PyModuleDef, PyObject};

    static mut METHODS: [PyMethodDef; 4] = [
        PyMethodDef {
            ml_name: c"http_request".as_ptr(),
            ml_meth: Some(http_request),
            ml_flags: python::METH_VARARGS,
            ml_doc: c"http_request(request: str, /) -> str\n--\n\nSends a JSON request to subako_http and returns its JSON answer.".as_ptr(),
        },
        PyMethodDef {
            ml_name: c"read_line".as_ptr(),
            ml_meth: Some(read_line),
            ml_flags: python::METH_NOARGS,
            ml_doc: c"read_line() -> bytes | None\n--\n\nThe next stdin line without its line ending, waiting for it; None once stdin has ended.".as_ptr(),
        },
        PyMethodDef {
            ml_name: c"mark_served".as_ptr(),
            ml_meth: Some(mark_served),
            ml_flags: python::METH_NOARGS,
            ml_doc: c"mark_served() -> None\n--\n\nRecords that serve() started, so main.py may return.".as_ptr(),
        },
        PyMethodDef::SENTINEL,
    ];

    static mut MODULE: PyModuleDef = PyModuleDef {
        m_base: python::PyModuleDef_HEAD_INIT,
        m_name: c"_subako".as_ptr(),
        m_doc: c"The worker's primitives for subako_function_sdk.".as_ptr(),
        m_size: 0,
        m_methods: &raw mut METHODS as *mut PyMethodDef,
        m_slots: std::ptr::null_mut(),
        m_traverse: std::ptr::null_mut(),
        m_clear: std::ptr::null_mut(),
        m_free: std::ptr::null_mut(),
    };

    pub unsafe extern "C" fn init() -> *mut PyObject {
        // SAFETY: Python calls this with the GIL held, and `MODULE` is
        // touched by nothing else.
        unsafe { python::PyModuleDef_Init(&raw mut MODULE) }
    }

    unsafe extern "C" fn http_request(_: *mut PyObject, args: *mut PyObject) -> *mut PyObject {
        let mut request: *const c_char = std::ptr::null();
        // SAFETY: `s` writes a pointer to the str's NUL-terminated UTF-8, or
        // raises TypeError for anything but one str (ValueError for a NUL,
        // which JSON text never holds).
        let parsed =
            unsafe { python::PyArg_ParseTuple(args, c"s:http_request".as_ptr(), &mut request) };
        if parsed == 0 {
            return std::ptr::null_mut();
        }
        // SAFETY: Python keeps the UTF-8 alive with `args`.
        let request = unsafe { CStr::from_ptr(request) };
        match http::call(request.to_bytes()) {
            // SAFETY: `answer` is valid UTF-8 for its length.
            Ok(answer) => unsafe {
                python::PyUnicode_FromStringAndSize(answer.as_ptr().cast(), answer.len() as isize)
            },
            Err(message) => raise_os_error(&message),
        }
    }

    unsafe extern "C" fn read_line(_: *mut PyObject, _: *mut PyObject) -> *mut PyObject {
        let mut line = Vec::new();
        match read_stdin_line(&mut line) {
            // SAFETY: returns a new reference to None.
            Ok(()) if line.is_empty() => unsafe {
                python::Py_GetConstant(python::Py_CONSTANT_NONE)
            },
            Ok(()) => {
                let end = line
                    .iter()
                    .rposition(|byte| !matches!(byte, b'\r' | b'\n'))
                    .map_or(0, |at| at + 1);
                // SAFETY: `line` holds at least `end` bytes.
                unsafe { python::PyBytes_FromStringAndSize(line.as_ptr().cast(), end as isize) }
            }
            Err(error) => raise_os_error(&format!("read stdin: {error}")),
        }
    }

    unsafe extern "C" fn mark_served(_: *mut PyObject, _: *mut PyObject) -> *mut PyObject {
        SERVED.store(true, Ordering::Relaxed);
        // SAFETY: returns a new reference to None.
        unsafe { python::Py_GetConstant(python::Py_CONSTANT_NONE) }
    }

    /// Appends one line, its newline included, or what is left before stdin
    /// ends, to `line`. Retried while stdin has nothing yet: a host that makes
    /// stdin non-blocking answers a read with `WouldBlock` rather than
    /// waiting, and what was read before that stays in `line`.
    fn read_stdin_line(line: &mut Vec<u8>) -> io::Result<()> {
        let mut stdin = io::stdin().lock();
        loop {
            match stdin.read_until(b'\n', line) {
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(1))
                }
                result => return result.map(|_| ()),
            }
        }
    }

    fn raise_os_error(message: &str) -> *mut PyObject {
        let message = CString::new(message.replace('\0', "")).unwrap_or_default();
        // SAFETY: `PyExc_OSError` is set once Python runs; the message is
        // copied.
        unsafe { python::PyErr_SetString(python::PyExc_OSError, message.as_ptr()) };
        std::ptr::null_mut()
    }
}

/// The worker's `subako_http` import: a JSON request in, a JSON answer out,
/// `{"ok": response}` or `{"error": {"kind", "message"}}`.
mod http {
    #[link(wasm_import_module = "subako_http")]
    unsafe extern "C" {
        fn request(ptr: *const u8, len: usize) -> i32;
        fn read_response(ptr: *mut u8, len: usize) -> i32;
    }

    pub fn call(body: &[u8]) -> Result<String, String> {
        let failed = |code: i32| format!("subako_http returned {code}");
        // SAFETY: the host reads `body.len()` bytes from `body`'s start.
        let len = unsafe { request(body.as_ptr(), body.len()) };
        let len = usize::try_from(len).map_err(|_| failed(len))?;
        let mut answer = vec![0u8; len];
        // SAFETY: the host writes exactly `len` bytes into `answer`.
        match unsafe { read_response(answer.as_mut_ptr(), len) } {
            0 => String::from_utf8(answer)
                .map_err(|_| "subako_http answered with no text".to_string()),
            code => Err(failed(code)),
        }
    }
}

/// The few CPython 3.15 C API items the runtime uses, laid out for
/// wasm32-wasip1, a 32-bit build with the GIL.
#[allow(non_camel_case_types, non_snake_case, non_upper_case_globals)]
mod python {
    use std::ffi::{c_char, c_int, c_void};

    pub type PyObject = c_void;
    pub type PyInitConfig = c_void;
    type PyCFunction = unsafe extern "C" fn(*mut PyObject, *mut PyObject) -> *mut PyObject;

    pub const METH_VARARGS: c_int = 0x0001;
    pub const METH_NOARGS: c_int = 0x0004;
    pub const Py_CONSTANT_NONE: u32 = 0;

    /// `PyObject_HEAD`: on 32 bits, a plain reference count and the type.
    #[repr(C)]
    pub struct PyObjectHead {
        ob_refcnt: isize,
        ob_type: *mut c_void,
    }

    #[repr(C)]
    pub struct PyModuleDef_Base {
        ob_base: PyObjectHead,
        m_init: Option<unsafe extern "C" fn() -> *mut PyObject>,
        m_index: isize,
        m_copy: *mut PyObject,
    }

    pub const PyModuleDef_HEAD_INIT: PyModuleDef_Base = PyModuleDef_Base {
        ob_base: PyObjectHead {
            // _Py_STATIC_IMMORTAL_INITIAL_REFCNT on 32 bits.
            ob_refcnt: 7 << 28,
            ob_type: std::ptr::null_mut(),
        },
        m_init: None,
        m_index: 0,
        m_copy: std::ptr::null_mut(),
    };

    #[repr(C)]
    pub struct PyModuleDef {
        pub m_base: PyModuleDef_Base,
        pub m_name: *const c_char,
        pub m_doc: *const c_char,
        pub m_size: isize,
        pub m_methods: *mut PyMethodDef,
        pub m_slots: *mut c_void,
        pub m_traverse: *mut c_void,
        pub m_clear: *mut c_void,
        pub m_free: *mut c_void,
    }

    #[repr(C)]
    pub struct PyMethodDef {
        pub ml_name: *const c_char,
        pub ml_meth: Option<PyCFunction>,
        pub ml_flags: c_int,
        pub ml_doc: *const c_char,
    }

    impl PyMethodDef {
        pub const SENTINEL: PyMethodDef = PyMethodDef {
            ml_name: std::ptr::null(),
            ml_meth: None,
            ml_flags: 0,
            ml_doc: std::ptr::null(),
        };
    }

    unsafe extern "C" {
        pub static mut PyExc_OSError: *mut PyObject;

        pub fn PyInitConfig_Create() -> *mut PyInitConfig;
        pub fn PyInitConfig_Free(config: *mut PyInitConfig);
        pub fn PyInitConfig_SetInt(
            config: *mut PyInitConfig,
            name: *const c_char,
            value: i64,
        ) -> c_int;
        pub fn PyInitConfig_SetStr(
            config: *mut PyInitConfig,
            name: *const c_char,
            value: *const c_char,
        ) -> c_int;
        pub fn PyInitConfig_AddModule(
            config: *mut PyInitConfig,
            name: *const c_char,
            init: unsafe extern "C" fn() -> *mut PyObject,
        ) -> c_int;
        pub fn PyInitConfig_GetError(
            config: *mut PyInitConfig,
            message: *mut *const c_char,
        ) -> c_int;
        pub fn PyInitConfig_GetExitCode(config: *mut PyInitConfig, code: *mut c_int) -> c_int;
        pub fn Py_InitializeFromInitConfig(config: *mut PyInitConfig) -> c_int;
        pub fn Py_RunMain() -> c_int;
        pub fn PyArg_ParseTuple(args: *mut PyObject, format: *const c_char, ...) -> c_int;
        pub fn PyModuleDef_Init(def: *mut PyModuleDef) -> *mut PyObject;
        pub fn PyUnicode_FromStringAndSize(bytes: *const c_char, size: isize) -> *mut PyObject;
        pub fn PyBytes_FromStringAndSize(bytes: *const c_char, size: isize) -> *mut PyObject;
        pub fn PyErr_SetString(exception: *mut PyObject, message: *const c_char);
        pub fn Py_GetConstant(constant: u32) -> *mut PyObject;
    }

    const _: () = assert!(size_of::<PyModuleDef>() == 52);
}
