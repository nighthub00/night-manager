"""
features/taskbar.py
Progress on NIGHT MANAGER's taskbar button (ITaskbarList3, called through its COM vtable):
green while a batch of clients is getting into the game, yellow while Auto-Rejoin waits
(for room or for an outage to pass), red during a Roblox outage.

Call from the UI thread (COM there is already initialised by Qt).
"""

from __future__ import annotations

import ctypes
import uuid
from ctypes import wintypes

NONE, INDETERMINATE, NORMAL, ERROR, PAUSED = 0, 0x1, 0x2, 0x4, 0x8

_CLSID_TASKBARLIST = uuid.UUID("56FDF344-FD6D-11d0-958A-006097C9A090")
_IID_ITASKBARLIST3 = uuid.UUID("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF")
_CLSCTX_INPROC_SERVER = 0x1

_HRINIT, _SET_PROGRESS_VALUE, _SET_PROGRESS_STATE = 3, 9, 10


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, value: uuid.UUID) -> "_GUID":
        return cls.from_buffer_copy(value.bytes_le)


class Taskbar:
    def __init__(self, hwnd: int):
        self.hwnd = int(hwnd)
        self._ptr = ctypes.c_void_p()
        self._state = None
        self._value = None
        ole32 = ctypes.WinDLL("ole32")
        ole32.CoCreateInstance.argtypes = [ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        ole32.CoCreateInstance.restype = ctypes.c_long
        clsid, iid = _GUID.of(_CLSID_TASKBARLIST), _GUID.of(_IID_ITASKBARLIST3)
        if ole32.CoCreateInstance(ctypes.byref(clsid), None, _CLSCTX_INPROC_SERVER,
                                  ctypes.byref(iid), ctypes.byref(self._ptr)) != 0:
            self._ptr = ctypes.c_void_p()
            return
        if self._call(_HRINIT, ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)) != 0:
            self._ptr = ctypes.c_void_p()

    @property
    def ok(self) -> bool:
        return bool(self._ptr)

    def _call(self, index: int, prototype, *args):
        vtable = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return prototype(vtable[index])(self._ptr, *args)

    def set(self, state: int, done: int = 0, total: int = 0) -> None:
        """Shows `state`; NORMAL/PAUSED/ERROR with a total also fill the bar to done/total."""
        if not self.ok:
            return
        try:
            if state != self._state:
                self._call(_SET_PROGRESS_STATE,
                           ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND, ctypes.c_int),
                           self.hwnd, state)
                self._state = state
                self._value = None
            if state in (NORMAL, PAUSED, ERROR) and total > 0 and (done, total) != self._value:
                self._call(_SET_PROGRESS_VALUE,
                           ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND,
                                              ctypes.c_ulonglong, ctypes.c_ulonglong),
                           self.hwnd, max(0, min(done, total)), total)
                self._value = (done, total)
        except OSError:
            pass

    def clear(self) -> None:
        self.set(NONE)
