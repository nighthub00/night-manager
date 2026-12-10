"""
features/windows_check.py
Windows settings that slow many Roblox clients down (after RoALT 1.7's system check, MIT):
the page file, the power plan and Windows 11 power mode, Game Bar capture, Game Mode,
hardware GPU scheduling, battery power and free disk space.

`run()` only reads; each finding says what to change and, where Windows has a page for it,
which settings page opens. `set_high_performance()` is the one change made here, and only
from a button.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import uuid
import winreg
from dataclasses import dataclass

import psutil

OK, WARN, INFO = "ok", "warn", "info"

POWER_SAVER = uuid.UUID("a1841308-3541-4fab-bc81-f71556f20b4a")
BALANCED = uuid.UUID("381b4222-f694-41f0-9685-ff5bb260df2e")
HIGH_PERFORMANCE = uuid.UUID("8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c")
ULTIMATE = uuid.UUID("e9a42b02-d5df-448d-aa00-03f14749eb61")
OVERLAY_BEST_EFFICIENCY = uuid.UUID("961cc777-2547-4f9d-8174-7d86181b8a7a")
OVERLAY_BEST_PERFORMANCE = uuid.UUID("ded574b5-45a0-4f42-8737-46345c09c238")

PLAN_NAMES = {
    POWER_SAVER: "Power saver", BALANCED: "Balanced",
    HIGH_PERFORMANCE: "High performance", ULTIMATE: "Ultimate Performance",
}


@dataclass
class Finding:
    key: str
    title: str
    status: str            # ok / warn / info
    detail: str
    fix: str = ""          # what to do, when status is warn
    open_target: str = ""  # ms-settings: URI or program to open


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    def to_uuid(self) -> uuid.UUID:
        return uuid.UUID(bytes_le=bytes(self))


def _reg(root, path: str, name: str, default=None):
    try:
        with winreg.OpenKey(root, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return default


def active_plan() -> tuple[uuid.UUID | None, str]:
    powrprof = ctypes.WinDLL("powrprof")
    pointer = ctypes.POINTER(_GUID)()
    if powrprof.PowerGetActiveScheme(None, ctypes.byref(pointer)) != 0 or not pointer:
        return None, ""
    try:
        scheme = pointer.contents.to_uuid()
    finally:
        ctypes.windll.kernel32.LocalFree(pointer)
    name = PLAN_NAMES.get(scheme, "")
    if not name:
        size = ctypes.c_ulong(0)
        guid = _GUID.from_buffer_copy(scheme.bytes_le)
        powrprof.PowerReadFriendlyName(None, ctypes.byref(guid), None, None, None, ctypes.byref(size))
        if size.value:
            buffer = ctypes.create_string_buffer(size.value)
            if powrprof.PowerReadFriendlyName(None, ctypes.byref(guid), None, None, buffer,
                                              ctypes.byref(size)) == 0:
                name = buffer.raw.decode("utf-16-le", "ignore").rstrip("\x00")
    return scheme, name or str(scheme)


def power_mode() -> uuid.UUID | None:
    """Windows 11's power mode slider (None when the PC has none)."""
    try:
        powrprof = ctypes.WinDLL("powrprof")
        guid = _GUID()
        if powrprof.PowerGetEffectiveOverlayScheme(ctypes.byref(guid)) != 0:
            return None
        return guid.to_uuid()
    except (OSError, AttributeError):
        return None


def _check_page_file() -> Finding:
    ram = psutil.virtual_memory().total
    swap = psutil.swap_memory().total
    managed = _reg(winreg.HKEY_LOCAL_MACHINE,
                   r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management", "PagingFiles", [])
    text = " ".join(managed) if isinstance(managed, list) else str(managed or "")
    automatic = "?:\\pagefile.sys" in text
    gb = swap / 1024 ** 3
    if swap <= 0:
        return Finding("pagefile", "Page file", WARN, "There is no page file.",
                       "Turn on \"Automatically manage paging file size\". Without one, Roblox "
                       "clients crash as soon as memory runs out.", "SystemPropertiesPerformance.exe")
    if not automatic and swap < min(ram, 16 * 1024 ** 3) // 2:
        return Finding("pagefile", "Page file", WARN, f"Fixed size, {gb:.1f} GB.",
                       "Let Windows manage the page file size, or make it at least as big as "
                       "half your RAM, so many clients don't run out of memory.", "SystemPropertiesPerformance.exe")
    return Finding("pagefile", "Page file", OK,
                   ("Managed by Windows" if automatic else "Fixed size") + f", {gb:.1f} GB now.")


def _check_power() -> list[Finding]:
    findings = []
    scheme, name = active_plan()
    if scheme == POWER_SAVER:
        findings.append(Finding("plan", "Power plan", WARN, f"{name}.",
                                "Power saver slows the CPU down. Use Balanced or High performance.",
                                "powercfg.cpl"))
    elif scheme is not None:
        findings.append(Finding("plan", "Power plan", OK, f"{name}."))
    overlay = power_mode()
    if overlay == OVERLAY_BEST_EFFICIENCY:
        findings.append(Finding("mode", "Power mode", WARN, "Best power efficiency.",
                                "Set Power mode to Balanced or Best performance.", "ms-settings:powersleep"))
    elif overlay == OVERLAY_BEST_PERFORMANCE:
        findings.append(Finding("mode", "Power mode", OK, "Best performance."))
    elif overlay is not None:
        findings.append(Finding("mode", "Power mode", INFO, "Balanced.",
                                "Best performance gives clients a little more CPU at the cost of heat and power.",
                                "ms-settings:powersleep"))
    battery = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    if battery is not None and not battery.power_plugged:
        findings.append(Finding("battery", "Power", WARN, f"On battery ({battery.percent:.0f}%).",
                                "Plug the PC in: on battery Windows slows the CPU and GPU down."))
    return findings


def _check_game_bar() -> list[Finding]:
    findings = []
    capture = _reg(winreg.HKEY_CURRENT_USER, r"System\GameConfigStore", "GameDVR_Enabled", 1)
    app_capture = _reg(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\GameDVR",
                       "AppCaptureEnabled", None)
    background = _reg(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\GameDVR",
                      "HistoricalCaptureEnabled", 0)
    if background:
        findings.append(Finding("record", "Background recording", WARN, "Records the last minutes of play all the time.",
                                "Turn off \"Record what happened\": it encodes video of every game in the background.",
                                "ms-settings:gaming-gamedvr"))
    elif capture and app_capture != 0:
        findings.append(Finding("record", "Game Bar capture", INFO, "On (not recording in the background).",
                                "Fine as it is. Turning captures off saves a little memory per client.",
                                "ms-settings:gaming-gamedvr"))
    else:
        findings.append(Finding("record", "Game Bar capture", OK, "Off."))
    game_mode = _reg(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\GameBar", "AutoGameModeEnabled", 1)
    findings.append(Finding("gamemode", "Game Mode", OK if game_mode else INFO,
                            "On." if game_mode else "Off.",
                            "" if game_mode else "Game Mode gives the game in front priority; turn it on.",
                            "" if game_mode else "ms-settings:gaming-gamemode"))
    return findings


def _check_gpu_scheduling() -> Finding:
    mode = _reg(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers", "HwSchMode", None)
    if mode == 2:
        return Finding("hags", "Hardware GPU scheduling", OK, "On.")
    if mode == 1:
        return Finding("hags", "Hardware GPU scheduling", INFO, "Off.",
                       "Turning it on can smooth frame pacing with many clients (needs a restart).",
                       "ms-settings:display-advancedgraphics")
    return Finding("hags", "Hardware GPU scheduling", INFO, "Not offered by this GPU or driver.")


def _check_disk() -> Finding:
    drive = os.environ.get("SystemDrive", "C:") + "\\"
    try:
        usage = shutil.disk_usage(drive)
    except OSError:
        return Finding("disk", "Free disk space", INFO, "Could not read.")
    free_gb = usage.free / 1024 ** 3
    if free_gb < 10:
        return Finding("disk", "Free disk space", WARN, f"{free_gb:.1f} GB free on {drive[:2]}.",
                       "Free some space: Windows needs room for the page file and Roblox for its cache.",
                       "ms-settings:storagesense")
    return Finding("disk", "Free disk space", OK, f"{free_gb:.0f} GB free on {drive[:2]}.")


def _check_memory() -> Finding:
    total_gb = psutil.virtual_memory().total / 1024 ** 3
    clients = max(1, int((total_gb - 4) / 1.1))
    return Finding("ram", "Memory", INFO, f"{total_gb:.0f} GB: room for about {clients} clients at low graphics.")


def run() -> list[Finding]:
    findings: list[Finding] = []
    for check in (_check_page_file, _check_power, _check_game_bar, _check_gpu_scheduling, _check_disk, _check_memory):
        try:
            result = check()
            findings.extend(result if isinstance(result, list) else [result])
        except Exception as exc:
            findings.append(Finding(check.__name__, check.__name__.replace("_check_", "").title(), INFO,
                                    f"Could not check: {type(exc).__name__}"))
    return findings


def warnings_count(findings: list[Finding]) -> int:
    return sum(1 for f in findings if f.status == WARN)


def open_target(target: str) -> None:
    if not target:
        return
    if target.startswith("ms-settings:"):
        os.startfile(target)
    else:
        subprocess.Popen([target], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def set_high_performance() -> bool:
    """Makes High performance the active power plan (adds it first if Windows hid it)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if subprocess.run(["powercfg", "/setactive", str(HIGH_PERFORMANCE)], capture_output=True,
                          timeout=10, creationflags=flags).returncode == 0:
            return True
        subprocess.run(["powercfg", "/duplicatescheme", str(HIGH_PERFORMANCE), str(HIGH_PERFORMANCE)],
                       capture_output=True, timeout=10, creationflags=flags)
        return subprocess.run(["powercfg", "/setactive", str(HIGH_PERFORMANCE)], capture_output=True,
                              timeout=10, creationflags=flags).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
