"""
features/screen_input.py
Looking at a Roblox window and pressing in it, the way a person would: a picture of the
window's client area (PrintWindow, works while the window is covered, not while minimized),
real mouse input (Roblox ignores SetCursorPos for hover and presses), and the Roblox message
boxes (class #32770) a client can put up.

Nothing here reads or writes a client's memory.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

_PW_RENDERFULLCONTENT = 0x2
_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_CLICK_LOCK = threading.RLock()


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def client_size(hwnd: int) -> tuple[int, int]:
    rect = wintypes.RECT()
    _user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return rect.right - rect.left, rect.bottom - rect.top


def capture_rgb(hwnd: int) -> tuple[int, int, bytes] | None:
    """BGRA picture of the client area, or None (minimized or closed)."""
    width, height = client_size(hwnd)
    if width <= 0 or height <= 0 or _user32.IsIconic(wintypes.HWND(hwnd)):
        return None
    window_dc = _user32.GetWindowDC(wintypes.HWND(hwnd))
    mem_dc = _gdi32.CreateCompatibleDC(window_dc)
    # PrintWindow draws the whole window (frame included); the client area sits at an offset.
    wrect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
    _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(wrect))
    _user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin))
    full_w, full_h = wrect.right - wrect.left, wrect.bottom - wrect.top
    off_x, off_y = origin.x - wrect.left, origin.y - wrect.top
    bitmap = _gdi32.CreateCompatibleBitmap(window_dc, full_w, full_h)
    old = _gdi32.SelectObject(mem_dc, bitmap)
    try:
        if not _user32.PrintWindow(wintypes.HWND(hwnd), mem_dc, _PW_RENDERFULLCONTENT):
            return None
        info = _BITMAPINFOHEADER()
        info.biSize = ctypes.sizeof(info)
        info.biWidth, info.biHeight = full_w, -full_h
        info.biPlanes, info.biBitCount = 1, 32
        buffer = ctypes.create_string_buffer(full_w * full_h * 4)
        if not _gdi32.GetDIBits(mem_dc, bitmap, 0, full_h, buffer, ctypes.byref(info), 0):
            return None
        raw = buffer.raw
    finally:
        _gdi32.SelectObject(mem_dc, old)
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(wintypes.HWND(hwnd), window_dc)
    rows = [raw[((y * full_w) + off_x) * 4:((y * full_w) + off_x + width) * 4]
            for y in range(off_y, off_y + height)]
    return width, height, b"".join(rows)


def _move_input(dx: int, dy: int, absolute: bool):
    from features import account_actions as aa

    flags = 0x0001 | ((0x8000 | 0x4000) if absolute else 0)     # MOVE (| ABSOLUTE | VIRTUALDESK)
    return aa._AfkInput(input_type=aa._AFK_INPUT_MOUSE, mouse=aa._AfkMouseInput(
        dx=dx, dy=dy, mouse_data=0, flags=flags, time=0, extra_info=0))


def _move_to(sx: int, sy: int) -> None:
    """Moves the cursor with real mouse input: Roblox ignores SetCursorPos for hover/press."""
    from features import account_actions as aa

    left, top = _user32.GetSystemMetrics(76), _user32.GetSystemMetrics(77)
    width, height = _user32.GetSystemMetrics(78), _user32.GetSystemMetrics(79)
    nx = int(round((sx - left) * 65535 / max(1, width - 1)))
    ny = int(round((sy - top) * 65535 / max(1, height - 1)))
    aa._send_afk_input(_move_input(nx, ny, True))


def click(hwnd: int, x: int, y: int) -> bool:
    """A real left click at client point (x, y). One window at a time; the cursor and the
    window that had focus are put back afterwards."""
    from features import account_actions

    with _CLICK_LOCK:
        previous = _user32.GetForegroundWindow()
        cursor = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(cursor))
        point = wintypes.POINT(int(x), int(y))
        _user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(point))
        try:
            if not account_actions._focus_afk_window(hwnd):
                return False
            # Roblox drops a press that lands while it is still taking focus.
            time.sleep(0.3)
            _move_to(point.x, point.y)
            time.sleep(0.1)
            # A one-pixel nudge so Roblox registers the hover before the press.
            account_actions._send_afk_input(_move_input(1, 0, False))
            time.sleep(0.05)
            account_actions._send_afk_input(_move_input(-1, 0, False))
            time.sleep(0.08)
            down = account_actions._send_afk_input(account_actions._afk_mouse_input(0x0002))
            time.sleep(0.05)
            up = account_actions._send_afk_input(account_actions._afk_mouse_input(0x0004))
            time.sleep(0.05)
            return bool(down and up)
        finally:
            _user32.SetCursorPos(cursor.x, cursor.y)
            if previous and previous != hwnd:
                account_actions._focus_afk_window(previous)


def exclusive():
    """Holds every other click, for a step that needs the mouse to itself."""
    return _CLICK_LOCK


# Roblox message boxes

def roblox_error_dialog(pid: int) -> str:
    """Text of a Roblox message box (class #32770, e.g. "Failed to download or apply critical
    settings") owned by `pid`, or ""."""
    import win32gui
    import win32process

    found: list[str] = []

    def _child(hwnd, texts):
        if win32gui.GetClassName(hwnd) == "Static":
            text = win32gui.GetWindowText(hwnd).strip()
            if text:
                texts.append(text)
        return True

    def _top(hwnd, _):
        try:
            if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "#32770"
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
                texts: list[str] = []
                win32gui.EnumChildWindows(hwnd, _child, texts)
                found.append(" ".join(texts) or win32gui.GetWindowText(hwnd) or "error dialog")
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_top, None)
    except Exception:
        return ""
    return found[0] if found else ""


def press_dialog_retry(pid: int) -> bool:
    """Presses Retry on a Roblox message box owned by `pid` (WM_COMMAND IDRETRY, no focus or
    mouse needed). False when there is no such box or it has no Retry button."""
    import win32con
    import win32gui
    import win32process

    IDRETRY = 4
    boxes: list[int] = []

    def _top(hwnd, _):
        try:
            if (win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "#32770"
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
                boxes.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_top, None)
        for box in boxes:
            try:
                button = win32gui.GetDlgItem(box, IDRETRY)
            except Exception:
                button = 0
            if button:
                win32gui.PostMessage(box, win32con.WM_COMMAND, IDRETRY, button)
                return True
    except Exception:
        return False
    return False
