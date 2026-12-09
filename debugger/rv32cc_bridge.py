"""
rv32cc_bridge.py - Python ctypes bridge to the self-contained RV32I C compiler DLL (`rv32cc.dll`).

Provides fast in-memory C-to-RV32I-assembly compilation with zero external toolchain
dependencies, falling back cleanly if the native shared library is unavailable.
"""

import ctypes
import os
from typing import Iterable, Optional


class _RV32CCResult(ctypes.Structure):
    _fields_ = [
        ("ok", ctypes.c_int),
        ("assembly", ctypes.c_void_p),
        ("error_message", ctypes.c_void_p),
        ("error_line", ctypes.c_int),
    ]


_LIB_CACHE: Optional[ctypes.CDLL] = None
_LIB_PATH_CACHE: Optional[str] = None


def _dll_filename() -> str:
    if os.name == "nt":
        return "rv32cc.dll"
    if os.uname().sysname == "Darwin":
        return "librv32cc.dylib"
    return "librv32cc.so"


def find_rv32cc_dll() -> Optional[str]:
    """Locates the bundled `rv32cc` shared library."""
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.abspath(os.path.join(here, os.pardir))
    dll_name = _dll_filename()
    candidates = [
        os.path.join(here, "bin", dll_name),
        os.path.join(here, dll_name),
        os.path.join(root, "tools", dll_name),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return None


def _load_library() -> ctypes.CDLL:
    global _LIB_CACHE, _LIB_PATH_CACHE
    path = find_rv32cc_dll()
    if not path:
        raise RuntimeError(f"Bundled {_dll_filename()} not found under debugger/bin/.")
    if _LIB_CACHE is not None and _LIB_PATH_CACHE == path:
        return _LIB_CACHE

    lib = ctypes.CDLL(path)
    lib.rv32cc_version.argtypes = []
    lib.rv32cc_version.restype = ctypes.c_char_p

    lib.rv32cc_compile.argtypes = [
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    lib.rv32cc_compile.restype = ctypes.POINTER(_RV32CCResult)

    lib.rv32cc_free_result.argtypes = [ctypes.POINTER(_RV32CCResult)]
    lib.rv32cc_free_result.restype = None

    _LIB_CACHE = lib
    _LIB_PATH_CACHE = path
    return lib


def is_rv32cc_available() -> bool:
    """Returns True if the bundled `rv32cc` shared library can be loaded."""
    try:
        _load_library()
        return True
    except Exception:
        return False


def get_rv32cc_version() -> Optional[str]:
    """Returns the compiler version string or None if unavailable."""
    try:
        lib = _load_library()
        raw = lib.rv32cc_version()
        return raw.decode("utf-8", errors="replace") if raw else None
    except Exception:
        return None


def _ptr_to_str(ptr: Optional[int]) -> str:
    if not ptr:
        return ""
    raw = ctypes.c_char_p(ptr).value
    return raw.decode("utf-8", errors="replace") if raw else ""


def compile_c_to_rv32i_asm(
    source_text: str,
    source_filename: Optional[str] = None,
    include_dirs: Optional[Iterable[str]] = None,
    defines: Optional[Iterable[str]] = None,
    emit_debug_info: bool = True,
) -> str:
    """Compiles C source text to RV32I assembly via `rv32cc.dll`.

    Raises `RuntimeError` with line/diagnostic details on compilation failure.
    """
    lib = _load_library()
    inc_str = ";".join(d for d in (include_dirs or []) if d)
    def_str = ";".join(d for d in (defines or []) if d)
    fname = source_filename or "user_prog.c"

    res_ptr = lib.rv32cc_compile(
        source_text.encode("utf-8"),
        fname.encode("utf-8"),
        inc_str.encode("utf-8") if inc_str else None,
        def_str.encode("utf-8") if def_str else None,
        1 if emit_debug_info else 0,
    )
    if not res_ptr:
        raise RuntimeError("rv32cc_compile returned NULL (out of memory).")

    try:
        res = res_ptr.contents
        if res.ok:
            return _ptr_to_str(res.assembly)
        err_msg = _ptr_to_str(res.error_message) or "C compilation failed"
        if res.error_line > 0 and f"Line {res.error_line}" not in err_msg:
            raise RuntimeError(f"Line {res.error_line}: {err_msg}")
        raise RuntimeError(err_msg)
    finally:
        lib.rv32cc_free_result(res_ptr)
