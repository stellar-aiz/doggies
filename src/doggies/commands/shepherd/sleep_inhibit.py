"""Keep Windows awake while Shepherd is capturing a meeting."""

import ctypes
import sys
from ctypes import wintypes
from typing import Any


class _DetailedReason(ctypes.Structure):
    _fields_ = [
        ("resource_file", wintypes.HMODULE),
        ("resource_id", wintypes.ULONG),
        ("string_count", wintypes.ULONG),
        ("strings", ctypes.POINTER(wintypes.LPWSTR)),
    ]


class _Reason(ctypes.Union):
    _fields_ = [("simple", wintypes.LPWSTR), ("detailed", _DetailedReason)]


class _ReasonContext(ctypes.Structure):
    _fields_ = [("version", wintypes.ULONG), ("flags", wintypes.DWORD), ("reason", _Reason)]


class SleepInhibitor:
    """Each recording owns a separate OS request; closing one cannot clear another."""

    def __init__(self, runlog):
        self._runlog = runlog
        self._handle = None
        self._kernel: Any = None

    def start(self):
        if sys.platform != "win32":
            return
        try:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.PowerCreateRequest.argtypes = [ctypes.POINTER(_ReasonContext)]
            kernel.PowerCreateRequest.restype = wintypes.HANDLE
            kernel.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            kernel.PowerSetRequest.restype = wintypes.BOOL
            kernel.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
            kernel.PowerClearRequest.restype = wintypes.BOOL
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.restype = wintypes.BOOL
            reason = _ReasonContext(0, 1, _Reason(simple="Shepherd meeting recording"))
            handle = kernel.PowerCreateRequest(ctypes.byref(reason))
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel.PowerSetRequest(handle, 1):
                error = ctypes.get_last_error()
                kernel.CloseHandle(handle)
                raise ctypes.WinError(error)
            self._kernel, self._handle = kernel, handle
            self._runlog.event_sync("sleep_inhibit_acquired", stage="listen")
        except OSError as exc:
            self._runlog.event_sync("sleep_inhibit_failed", stage="listen", level="warning", error=str(exc))

    def close(self):
        if sys.platform != "win32" or self._handle is None:
            return
        handle, self._handle = self._handle, None
        try:
            if not self._kernel.PowerClearRequest(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            self._runlog.event_sync("sleep_inhibit_released", stage="listen")
        except OSError as exc:
            self._runlog.event_sync("sleep_inhibit_release_failed", stage="listen", level="warning", error=str(exc))
        finally:
            self._kernel.CloseHandle(handle)
