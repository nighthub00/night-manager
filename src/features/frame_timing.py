"""
features/frame_timing.py
Real frame rate and 1% low per Roblox client, from the DXGI Present events Windows already
emits (the events PresentMon reads; after RoALT 1.7's frame timing, MIT).

A real-time ETW session listens to Microsoft-Windows-DXGI and counts Present calls per
process. Nothing touches the clients: ETW is Windows' own event tracing. Starting a
session needs administrator rights or membership in the "Performance Log Users" group
(`allow()` adds the current user after a UAC prompt; it applies after signing out and in).

Roblox draws with Direct3D 11 by default. A client switched to Vulkan or OpenGL doesn't go
through DXGI, so it shows no frame rate.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import uuid
from collections import deque
from ctypes import wintypes

_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

SESSION_NAME = "NIGHT MANAGER Frame Timing"
DXGI_PROVIDER = uuid.UUID("CA11C036-0102-4A2D-A6AD-F03CFED5D3C9")
PRESENT_START = 42
WINDOW_SECONDS = 5.0       # frames kept per client for the numbers
STALE_SECONDS = 2.0        # a client with no Present for this long shows no frame rate

ERROR_SUCCESS = 0
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183
ERROR_WMI_INSTANCE_NOT_FOUND = 4201
INVALID_TRACEHANDLE = 0xFFFFFFFFFFFFFFFF

WNODE_FLAG_TRACED_GUID = 0x00020000
EVENT_TRACE_REAL_TIME_MODE = 0x00000100
EVENT_TRACE_CONTROL_STOP = 1
EVENT_CONTROL_CODE_ENABLE_PROVIDER = 1
PROCESS_TRACE_MODE_REAL_TIME = 0x00000100
PROCESS_TRACE_MODE_EVENT_RECORD = 0x10000000
TRACE_LEVEL_INFORMATION = 4

TRACEHANDLE = ctypes.c_uint64


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_uuid(cls, value: uuid.UUID) -> "GUID":
        return cls.from_buffer_copy(value.bytes_le)


class WNODE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", wintypes.ULONG), ("ProviderId", wintypes.ULONG),
        ("HistoricalContext", ctypes.c_uint64), ("TimeStamp", ctypes.c_int64),
        ("Guid", GUID), ("ClientContext", wintypes.ULONG), ("Flags", wintypes.ULONG),
    ]


class EVENT_TRACE_PROPERTIES(ctypes.Structure):
    _fields_ = [
        ("Wnode", WNODE_HEADER),
        ("BufferSize", wintypes.ULONG), ("MinimumBuffers", wintypes.ULONG),
        ("MaximumBuffers", wintypes.ULONG), ("MaximumFileSize", wintypes.ULONG),
        ("LogFileMode", wintypes.ULONG), ("FlushTimer", wintypes.ULONG),
        ("EnableFlags", wintypes.ULONG), ("AgeLimit", wintypes.LONG),
        ("NumberOfBuffers", wintypes.ULONG), ("FreeBuffers", wintypes.ULONG),
        ("EventsLost", wintypes.ULONG), ("BuffersWritten", wintypes.ULONG),
        ("LogBuffersLost", wintypes.ULONG), ("RealTimeBuffersLost", wintypes.ULONG),
        ("LoggerThreadId", wintypes.HANDLE),
        ("LogFileNameOffset", wintypes.ULONG), ("LoggerNameOffset", wintypes.ULONG),
    ]


class EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("Id", wintypes.USHORT), ("Version", ctypes.c_ubyte), ("Channel", ctypes.c_ubyte),
        ("Level", ctypes.c_ubyte), ("Opcode", ctypes.c_ubyte), ("Task", wintypes.USHORT),
        ("Keyword", ctypes.c_uint64),
    ]


class EVENT_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.USHORT), ("HeaderType", wintypes.USHORT),
        ("Flags", wintypes.USHORT), ("EventProperty", wintypes.USHORT),
        ("ThreadId", wintypes.ULONG), ("ProcessId", wintypes.ULONG),
        ("TimeStamp", ctypes.c_int64), ("ProviderId", GUID),
        ("EventDescriptor", EVENT_DESCRIPTOR), ("ProcessorTime", ctypes.c_uint64),
        ("ActivityId", GUID),
    ]


class EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("EventHeader", EVENT_HEADER),
        ("BufferContext", wintypes.ULONG),
        ("ExtendedDataCount", wintypes.USHORT), ("UserDataLength", wintypes.USHORT),
        ("ExtendedData", ctypes.c_void_p), ("UserData", ctypes.c_void_p),
        ("UserContext", ctypes.c_void_p),
    ]


class EVENT_TRACE_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", wintypes.USHORT), ("FieldTypeFlags", wintypes.USHORT),
        ("Version", wintypes.ULONG), ("ThreadId", wintypes.ULONG), ("ProcessId", wintypes.ULONG),
        ("TimeStamp", ctypes.c_int64), ("Guid", GUID), ("ProcessorTime", ctypes.c_uint64),
    ]


class EVENT_TRACE(ctypes.Structure):
    _fields_ = [
        ("Header", EVENT_TRACE_HEADER), ("InstanceId", wintypes.ULONG),
        ("ParentInstanceId", wintypes.ULONG), ("ParentGuid", GUID),
        ("MofData", ctypes.c_void_p), ("MofLength", wintypes.ULONG),
        ("ClientContext", wintypes.ULONG),
    ]


class SYSTEMTIME(ctypes.Structure):
    _fields_ = [(name, wintypes.WORD) for name in (
        "wYear", "wMonth", "wDayOfWeek", "wDay", "wHour", "wMinute", "wSecond", "wMilliseconds",
    )]


class TIME_ZONE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Bias", wintypes.LONG), ("StandardName", wintypes.WCHAR * 32),
        ("StandardDate", SYSTEMTIME), ("StandardBias", wintypes.LONG),
        ("DaylightName", wintypes.WCHAR * 32), ("DaylightDate", SYSTEMTIME),
        ("DaylightBias", wintypes.LONG),
    ]


class TRACE_LOGFILE_HEADER(ctypes.Structure):
    _fields_ = [
        ("BufferSize", wintypes.ULONG), ("Version", wintypes.ULONG),
        ("ProviderVersion", wintypes.ULONG), ("NumberOfProcessors", wintypes.ULONG),
        ("EndTime", ctypes.c_int64), ("TimerResolution", wintypes.ULONG),
        ("MaximumFileSize", wintypes.ULONG), ("LogFileMode", wintypes.ULONG),
        ("BuffersWritten", wintypes.ULONG), ("LogInstanceGuid", GUID),
        ("LoggerName", ctypes.c_void_p), ("LogFileName", ctypes.c_void_p),
        ("TimeZone", TIME_ZONE_INFORMATION), ("BootTime", ctypes.c_int64),
        ("PerfFreq", ctypes.c_int64), ("StartTime", ctypes.c_int64),
        ("ReservedFlags", wintypes.ULONG), ("BuffersLost", wintypes.ULONG),
    ]


EVENT_RECORD_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.POINTER(EVENT_RECORD))
BUFFER_CALLBACK = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)


class EVENT_TRACE_LOGFILEW(ctypes.Structure):
    _fields_ = [
        ("LogFileName", wintypes.LPWSTR), ("LoggerName", wintypes.LPWSTR),
        ("CurrentTime", ctypes.c_int64), ("BuffersRead", wintypes.ULONG),
        ("ProcessTraceMode", wintypes.ULONG), ("CurrentEvent", EVENT_TRACE),
        ("LogfileHeader", TRACE_LOGFILE_HEADER), ("BufferCallback", BUFFER_CALLBACK),
        ("BufferSize", wintypes.ULONG), ("Filled", wintypes.ULONG),
        ("EventsLost", wintypes.ULONG), ("EventRecordCallback", EVENT_RECORD_CALLBACK),
        ("IsKernelTrace", wintypes.ULONG), ("Context", ctypes.c_void_p),
    ]


_advapi32.StartTraceW.argtypes = [ctypes.POINTER(TRACEHANDLE), wintypes.LPCWSTR, ctypes.c_void_p]
_advapi32.StartTraceW.restype = wintypes.ULONG
_advapi32.ControlTraceW.argtypes = [TRACEHANDLE, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.ULONG]
_advapi32.ControlTraceW.restype = wintypes.ULONG
_advapi32.EnableTraceEx2.argtypes = [
    TRACEHANDLE, ctypes.POINTER(GUID), wintypes.ULONG, ctypes.c_ubyte,
    ctypes.c_uint64, ctypes.c_uint64, wintypes.ULONG, ctypes.c_void_p,
]
_advapi32.EnableTraceEx2.restype = wintypes.ULONG
_advapi32.OpenTraceW.argtypes = [ctypes.POINTER(EVENT_TRACE_LOGFILEW)]
_advapi32.OpenTraceW.restype = TRACEHANDLE
_advapi32.ProcessTrace.argtypes = [ctypes.POINTER(TRACEHANDLE), wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p]
_advapi32.ProcessTrace.restype = wintypes.ULONG
_advapi32.CloseTrace.argtypes = [TRACEHANDLE]
_advapi32.CloseTrace.restype = wintypes.ULONG


def _properties() -> ctypes.Array:
    """An EVENT_TRACE_PROPERTIES with room for the session name after it."""
    name_bytes = (len(SESSION_NAME) + 1) * 2
    size = ctypes.sizeof(EVENT_TRACE_PROPERTIES) + name_bytes
    buffer = (ctypes.c_byte * size)()
    props = EVENT_TRACE_PROPERTIES.from_buffer(buffer)
    props.Wnode.BufferSize = size
    props.Wnode.Flags = WNODE_FLAG_TRACED_GUID
    props.Wnode.ClientContext = 1                 # QueryPerformanceCounter timestamps
    props.LogFileMode = EVENT_TRACE_REAL_TIME_MODE
    props.BufferSize = 64                          # KB
    props.MinimumBuffers = 4
    props.MaximumBuffers = 32
    props.FlushTimer = 1
    props.LoggerNameOffset = ctypes.sizeof(EVENT_TRACE_PROPERTIES)
    return buffer


def _stop_session() -> int:
    return _advapi32.ControlTraceW(0, SESSION_NAME, ctypes.byref(_properties()), EVENT_TRACE_CONTROL_STOP)


def _qpc_frequency() -> int:
    value = ctypes.c_int64()
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(value))
    return value.value or 10_000_000


class FrameCounter:
    """Present timestamps per process, turned into fps and 1% low."""

    def __init__(self, frequency: int):
        self.frequency = float(frequency)
        self.lock = threading.Lock()
        self.presents: dict[int, deque] = {}

    def add(self, pid: int, ticks: int) -> None:
        with self.lock:
            queue = self.presents.get(pid)
            if queue is None:
                queue = self.presents[pid] = deque(maxlen=4000)
            queue.append(ticks)

    def stats(self, pid: int, now_ticks: int) -> dict:
        with self.lock:
            queue = self.presents.get(pid)
            stamps = list(queue) if queue else []
        if len(stamps) < 3:
            return {}
        horizon = now_ticks - WINDOW_SECONDS * self.frequency
        stamps = [t for t in stamps if t >= horizon]
        if len(stamps) < 3 or (now_ticks - stamps[-1]) / self.frequency > STALE_SECONDS:
            return {}
        gaps = sorted((b - a) / self.frequency for a, b in zip(stamps, stamps[1:]) if b > a)
        if not gaps:
            return {}
        span = (stamps[-1] - stamps[0]) / self.frequency
        fps = (len(stamps) - 1) / span if span > 0 else 0.0
        worst = gaps[min(len(gaps) - 1, int(len(gaps) * 0.99))]
        return {"fps": round(fps, 1), "low": round(1.0 / worst, 1) if worst > 0 else 0.0,
                "frame_ms": round(1000.0 * sum(gaps) / len(gaps), 2)}

    def forget(self, live: set[int]) -> None:
        with self.lock:
            for pid in [p for p in self.presents if p not in live]:
                self.presents.pop(pid, None)


class FrameTiming:
    def __init__(self):
        self.counter = FrameCounter(_qpc_frequency())
        self.session = TRACEHANDLE(0)
        self.trace = TRACEHANDLE(INVALID_TRACEHANDLE)
        self.thread: threading.Thread | None = None
        self.error = ""
        self.running = False
        self.pids: set[int] = set()
        self._callback = EVENT_RECORD_CALLBACK(self._on_event)
        self._logfile: EVENT_TRACE_LOGFILEW | None = None

    def _on_event(self, record_ptr) -> None:
        try:
            header = record_ptr.contents.EventHeader
            if header.EventDescriptor.Id == PRESENT_START and header.ProcessId in self.pids:
                self.counter.add(header.ProcessId, header.TimeStamp)
        except Exception:
            pass

    def start(self) -> bool:
        if self.running:
            return True
        self.error = ""
        _stop_session()                     # a session left over from a crash
        props = _properties()
        status = _advapi32.StartTraceW(ctypes.byref(self.session), SESSION_NAME, ctypes.byref(props))
        if status == ERROR_ALREADY_EXISTS:
            _stop_session()
            status = _advapi32.StartTraceW(ctypes.byref(self.session), SESSION_NAME, ctypes.byref(props))
        if status != ERROR_SUCCESS:
            self.error = ("needs permission" if status == ERROR_ACCESS_DENIED
                          else f"Windows error {status} starting the trace")
            return False
        guid = GUID.from_uuid(DXGI_PROVIDER)
        status = _advapi32.EnableTraceEx2(
            self.session, ctypes.byref(guid), EVENT_CONTROL_CODE_ENABLE_PROVIDER,
            TRACE_LEVEL_INFORMATION, 0xFFFFFFFFFFFFFFFF, 0, 0, None,
        )
        if status != ERROR_SUCCESS:
            self.error = f"Windows error {status} enabling DXGI events"
            _stop_session()
            return False
        logfile = EVENT_TRACE_LOGFILEW()
        logfile.LoggerName = SESSION_NAME
        logfile.ProcessTraceMode = PROCESS_TRACE_MODE_REAL_TIME | PROCESS_TRACE_MODE_EVENT_RECORD
        logfile.EventRecordCallback = self._callback
        self._logfile = logfile
        self.trace = TRACEHANDLE(_advapi32.OpenTraceW(ctypes.byref(logfile)))
        if self.trace.value == INVALID_TRACEHANDLE:
            self.error = f"Windows error {ctypes.get_last_error()} opening the trace"
            _stop_session()
            return False
        self.running = True
        self.thread = threading.Thread(target=self._process, daemon=True, name="FrameTiming")
        self.thread.start()
        print("[INFO] Frame timing started (DXGI Present events)")
        return True

    def _process(self) -> None:
        handle = TRACEHANDLE(self.trace.value)
        status = _advapi32.ProcessTrace(ctypes.byref(handle), 1, None, None)
        if self.running and status not in (ERROR_SUCCESS, 1223):
            self.error = f"the trace stopped (Windows error {status})"
        self.running = False

    def stop(self) -> None:
        was = self.running
        self.running = False
        if self.trace.value != INVALID_TRACEHANDLE:
            _advapi32.CloseTrace(self.trace)
            self.trace = TRACEHANDLE(INVALID_TRACEHANDLE)
        _stop_session()
        if self.thread is not None:
            self.thread.join(timeout=3)
            self.thread = None
        if was:
            print("[INFO] Frame timing stopped")

    def set_pids(self, pids: set[int]) -> None:
        self.pids = set(pids)
        self.counter.forget(self.pids)

    def stats(self, pid: int) -> dict:
        if not self.running:
            return {}
        now = ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(now))
        return self.counter.stats(pid, now.value)


_instance: FrameTiming | None = None
_instance_lock = threading.Lock()


def get() -> FrameTiming:
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = FrameTiming()
        return _instance


def stats(pid: int) -> dict:
    """{"fps", "low", "frame_ms"} for a client, or {} when there's no reading."""
    return _instance.stats(pid) if _instance is not None else {}


def stop() -> None:
    if _instance is not None:
        _instance.stop()


PERF_LOG_USERS_SID = "S-1-5-32-559"


def allow() -> bool:
    """Adds this Windows user to Performance Log Users (UAC prompt). True if it started."""
    user = os.environ.get("USERNAME", "")
    if not user:
        return False
    domain = os.environ.get("USERDOMAIN", "")
    member = f"{domain}\\{user}" if domain else user
    script = (
        f"Add-LocalGroupMember -SID '{PERF_LOG_USERS_SID}' -Member '{member.replace(chr(39), chr(39) * 2)}'"
        " -ErrorAction SilentlyContinue"
    )
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", "powershell.exe",
            f'-NoProfile -WindowStyle Hidden -Command "{script}"', None, 0,
        )
    except Exception:
        return False
    return int(result) > 32


def in_perf_log_users() -> bool:
    """Whether this sign-in already carries the Performance Log Users group."""
    try:
        out = subprocess.run(
            ["whoami", "/groups"], capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return PERF_LOG_USERS_SID in out


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

