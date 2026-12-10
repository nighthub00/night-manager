"""
features/desktop_shortcuts.py
Desktop shortcuts that run a NIGHT MANAGER command (see features/cli.py), such as joining a
favourite with chosen accounts.
"""

from __future__ import annotations

import os
import re
import sys

from classes.operation_result import OperationResult
from utils.app_paths import get_resource_path


def desktop_folder() -> str:
    try:
        from win32com.shell import shell, shellcon

        return shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Desktop")


def _target() -> tuple[str, str, str]:
    """(program, argument prefix, icon) that start this NIGHT MANAGER."""
    if getattr(sys, "frozen", False):
        exe = os.path.abspath(sys.executable)
        return exe, "", exe
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    program = pythonw if os.path.exists(pythonw) else sys.executable
    main = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "main.py"))
    icon = get_resource_path("assets", "icon.ico")
    return program, f'"{main}" ', icon if os.path.exists(icon) else program


def safe_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(".")
    return cleaned[:80] or "NIGHT MANAGER"


def create(name: str, arguments: str, description: str = "") -> OperationResult:
    """Writes Desktop\\<name>.lnk running NIGHT MANAGER with `arguments`."""
    path = os.path.join(desktop_folder(), safe_name(name) + ".lnk")
    program, prefix, icon = _target()
    try:
        import win32com.client

        link = win32com.client.Dispatch("WScript.Shell").CreateShortcut(path)
        link.TargetPath = program
        link.Arguments = prefix + arguments
        link.WorkingDirectory = os.path.dirname(program)
        link.IconLocation = f"{icon},0"
        link.Description = description[:250]
        link.Save()
    except Exception as exc:
        return OperationResult.failure(
            "SHORTCUT_FAILED", "Shortcut Not Created",
            f"Windows didn't create the shortcut: {type(exc).__name__}: {exc}",
        )
    return OperationResult.success(f"Created {os.path.basename(path)} on the desktop.", data=path)
