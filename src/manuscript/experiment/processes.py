"""Is a process still alive? Used to tell a run cut off by a shutdown from one that is still running.

No extra dependency: psutil if installed, otherwise the Windows API through ctypes, otherwise signal 0 (POSIX).
"""

from __future__ import annotations

import os
import sys

try:
    import psutil  # type: ignore
except ImportError:  # pragma: no cover - depends on the environment
    psutil = None

_STILL_ACTIVE = 259
_QUERY_LIMITED_INFORMATION = 0x1000


def process_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if psutil is not None:
        return psutil.pid_exists(pid)
    if sys.platform == "win32":
        return _windows_alive(pid)
    try:
        os.kill(pid, 0)  # POSIX: signal 0 only checks; on Windows it would terminate the process
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _windows_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)
