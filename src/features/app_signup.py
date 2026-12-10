"""
features/app_signup.py
Roblox app mode, for the Account Creator and for Add Account: creates accounts in the
Roblox app itself (RobloxPlayerBeta.exe --app) instead of a browser, or opens the app
signed out so the user can sign in to an account there (sign_in).

One account at a time, because every copy of the app shares one sign-in file
(%LOCALAPPDATA%\\Roblox\\LocalStorage\\RobloxCookies.dat):
1. Multi Roblox's locks on that file and on appStorage.json are let go, both files are
   kept in memory, and the sign-in file is emptied, so the app opens signed out.
2. The app is started and filled in with real mouse and keyboard input: Create Account,
   birthday (an adult year), username and password. Keys only go out while the app is
   the foreground window, so nothing is typed into another program.
3. Create Account is pressed. Any human check Roblox shows is left to the user.
4. Once the app has signed the new account in, its .ROBLOSECURITY is read back from the
   sign-in file (Windows DPAPI, the current user's key), checked against Roblox, and saved.
5. The app is closed, both files get their old contents back, and the locks are retaken.

Screens are read from PrintWindow pictures by colour runs down a few columns (the app's
own look: dark input boxes, a blue Create Account button, a white primary button), so no
picture templates are needed.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import secrets
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

import win32gui
import win32process

from classes.operation_result import OperationResult

ACCOUNT_TIMEOUT_SECONDS = 600       # time the user has for a human check, per account
_WINDOW_TIMEOUT = 60
_SCREEN_TIMEOUT = 90
_CLIENT_SIZE = (800, 630)           # the app's own default; every coordinate below assumes it
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002
_VK_CONTROL, _VK_A, _VK_BACK = 0x11, 0x41, 0x08

_COOKIE_PATTERNS = (
    re.compile(r"_\|WARNING:-DO-NOT-SHARE-THIS\.[^\s;\"']+"),
    re.compile(r"\.ROBLOSECURITY[\t =]+([^\s;\"']+)"),
)

_U32 = ctypes.WinDLL("user32", use_last_error=True)
_U32.WindowFromPoint.argtypes = [wintypes.POINT]
_U32.WindowFromPoint.restype = wintypes.HWND
_U32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_U32.GetAncestor.restype = wintypes.HWND
_U32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.UINT,
]
_U32.SetWindowPos.restype = wintypes.BOOL

_run_lock = threading.Lock()
_cancel = threading.Event()
_progress_state: dict = {"callback": None, "index": 0, "total": 0}


def cancel() -> None:
    """Stops a running app signup after the current step."""
    _cancel.set()


def _emit(stage: str, **info) -> None:
    """One progress event for the UI: {"stage", "index", "total", ...}. Stages: open, fill,
    check (the user's turn), saved, failed, done."""
    callback = _progress_state.get("callback")
    if not callback:
        return
    event = {"stage": stage, "index": _progress_state["index"], "total": _progress_state["total"]}
    event.update(info)
    try:
        callback(event)
    except Exception as exc:
        print(f"[Account Creator] Progress callback failed: {exc}")


def is_running() -> bool:
    return _run_lock.locked()


# Files

def _local_storage() -> Path:
    return Path(os.getenv("LOCALAPPDATA", "")) / "Roblox" / "LocalStorage"


def cookie_file() -> Path:
    return _local_storage() / "RobloxCookies.dat"


def app_storage_file() -> Path:
    return _local_storage() / "appStorage.json"


def find_player_exe(settings: dict | None = None) -> str:
    """RobloxPlayerBeta.exe to open the app with: the custom launcher when it is the player
    itself, else the newest version folder of Roblox or a known bootstrapper."""
    settings = settings or {}
    custom = str(settings.get("custom_roblox_launcher_path", "") or "")
    if (
        settings.get("roblox_launcher") == "custom"
        and custom.lower().endswith("robloxplayerbeta.exe")
        and os.path.isfile(custom)
    ):
        return custom
    local = Path(os.getenv("LOCALAPPDATA", ""))
    roots = [local / "Roblox" / "Versions"] + [
        local / name / "Versions"
        for name in ("Bloxstrap", "Fishstrap", "Froststrap", "Voidstrap")
    ]
    found: list[tuple[float, str]] = []
    for root in roots:
        try:
            for folder in root.iterdir():
                exe = folder / "RobloxPlayerBeta.exe"
                if exe.is_file():
                    found.append((exe.stat().st_mtime, str(exe)))
        except OSError:
            continue
    if found:
        return max(found)[1]
    if custom.lower().endswith("robloxplayerbeta.exe") and os.path.isfile(custom):
        return custom
    return ""


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_decrypt(blob: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buffer = ctypes.create_string_buffer(blob, len(blob))
    source = _DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(target)
    ):
        raise OSError(ctypes.GetLastError(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def parse_cookie_text(text: str) -> str:
    for pattern in _COOKIE_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(match.lastindex or 0)
    return ""


def read_app_cookie(path: Path | None = None) -> str:
    """The .ROBLOSECURITY the Roblox app has saved, or "" (signed out, unreadable)."""
    try:
        raw = (path or cookie_file()).read_bytes()
    except OSError:
        return ""
    return cookie_from_bytes(raw)


def cookie_from_bytes(raw: bytes | None) -> str:
    """The .ROBLOSECURITY in the contents of a RobloxCookies.dat, or ""."""
    if not raw or not raw.strip():
        return ""
    try:
        blob = base64.b64decode(json.loads(raw.decode("utf-8")).get("CookiesData") or "")
    except (ValueError, AttributeError, UnicodeDecodeError):
        blob = raw
    if not blob:
        return ""
    try:
        plain = _dpapi_decrypt(blob)
    except OSError:
        return ""
    return parse_cookie_text(plain.decode("utf-8", "replace"))


_RESTORE_FILE = "app_signup_restore.json"


def _restore_path() -> Path:
    from utils.app_paths import get_data_dir

    return Path(get_data_dir()) / _RESTORE_FILE


def _storage_files() -> dict[str, Path]:
    return {"RobloxCookies.dat": cookie_file(), "appStorage.json": app_storage_file()}


def _write_restore_copy(saved: dict[Path, bytes | None]) -> None:
    """Keeps the user's files on disk too while a signup runs, so a crash or a killed
    Night Manager can't leave their Roblox signed out: recover_interrupted_signup() puts
    them back at the next start. RobloxCookies.dat is already DPAPI-encrypted."""
    by_path = {path: name for name, path in _storage_files().items()}
    payload = {
        by_path[path]: (base64.b64encode(data).decode("ascii") if data is not None else None)
        for path, data in saved.items()
    }
    target = _restore_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(temp, target)


def recover_interrupted_signup() -> bool:
    """At startup: puts back the files a signup that never finished left behind.
    True when a copy was found and every file was restored."""
    path = _restore_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        print(f"[Account Creator] Restore copy unreadable, left in place: {exc}")
        return False
    files = _storage_files()
    restored = True
    for name, encoded in payload.items():
        target = files.get(name)
        if target is None:
            continue
        data = base64.b64decode(encoded) if encoded is not None else None
        restored = _write_bytes(target, data) and restored
    if restored:
        try:
            path.unlink()
        except OSError:
            pass
        print("[Account Creator] Put back the Roblox files an unfinished signup left behind.")
    else:
        print("[Account Creator] Could not put back every Roblox file; will try again next start.")
    return restored


def shutdown(timeout: float = 15.0) -> None:
    """On exit: stops a running signup and waits for it to close the app and put the user's
    files back (the worker is a daemon thread, so exiting would cut that short)."""
    if not is_running():
        return
    cancel()
    if _run_lock.acquire(timeout=timeout):
        _run_lock.release()


def _write_bytes(path: Path, data: bytes | None) -> bool:
    for _ in range(20):
        try:
            if data is None:
                if path.exists():
                    path.unlink()
            else:
                with open(path, "r+b" if path.exists() else "wb") as handle:
                    handle.seek(0)
                    handle.write(data)
                    handle.truncate()
            return True
        except OSError:
            time.sleep(0.25)
    return False


class _SignedOutStorage:
    """Opens the app signed out and puts the user's own files back afterwards."""

    def __init__(self):
        self._saved: dict[Path, bytes | None] = {}
        self._resume = False

    def saved_cookie(self) -> bytes | None:
        """What RobloxCookies.dat held before it was emptied (the user's own sign-in)."""
        return self._saved.get(cookie_file())

    def __enter__(self):
        from features import account_actions

        # A copy left by a run that never finished holds the user's real files: put those
        # back first, never write over that copy with what is on disk now.
        if _restore_path().exists() and not recover_interrupted_signup():
            raise OSError("Roblox files from an earlier signup could not be put back.")
        self._resume = account_actions.suspend_shared_file_locks()
        try:
            saved: dict[Path, bytes | None] = {}
            for path in (cookie_file(), app_storage_file()):
                try:
                    saved[path] = path.read_bytes()
                except FileNotFoundError:
                    saved[path] = None
            # Only files that were read are put back, so a failed read never wipes one.
            self._saved = saved
            _write_restore_copy(saved)
            if saved[cookie_file()] and not _write_bytes(cookie_file(), b""):
                raise OSError("RobloxCookies.dat could not be emptied.")
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        from features import account_actions

        restored = True
        for path, data in self._saved.items():
            if not _write_bytes(path, data):
                restored = False
                print(f"[Account Creator] Could not restore {path.name}.")
        if self._saved and restored:
            try:
                _restore_path().unlink()
            except OSError:
                pass
        self._saved = {}
        if self._resume:
            account_actions.resume_shared_file_locks()
            self._resume = False
        return False


# Screen reading

def column_runs(width: int, height: int, bgra: bytes, x: int, tolerance: int = 6):
    """[(top, bottom, (r, g, b))] of runs of near-equal colour down column x."""
    runs: list[list] = []
    x = max(0, min(width - 1, x))
    for y in range(height):
        i = (y * width + x) * 4
        rgb = (bgra[i + 2], bgra[i + 1], bgra[i])
        if runs and all(abs(a - b) <= tolerance for a, b in zip(runs[-1][2], rgb)):
            runs[-1][1] = y
        else:
            runs.append([y, y, rgb])
    return [(top, bottom, rgb) for top, bottom, rgb in runs]


def _height(run) -> int:
    return run[1] - run[0] + 1


def _mid(run) -> int:
    return (run[0] + run[1]) // 2


def _is_white(rgb) -> bool:
    return min(rgb) >= 235


def _is_modal(rgb) -> bool:
    return all(abs(a - b) <= 4 for a, b in zip(rgb, (39, 41, 48)))


def _is_input(rgb) -> bool:
    return max(rgb) <= 32 and min(rgb) >= 12


def _is_blue(rgb) -> bool:
    return rgb[2] >= 120 and rgb[2] - rgb[0] >= 60


def read_screen(width: int, height: int, bgra: bytes) -> dict:
    """{"kind": "landing" | "picker" | "form" | "other", ...} for one app picture.

    landing: the white Create Account button ("button": y).
    picker:  the birthday wheel's white Confirm Birthday button ("confirm": y).
    form:    the signup form: input boxes top to bottom ("inputs": [y...]), the Create
             Account button ("button": y) and whether it can be pressed ("enabled")."""
    cx = width // 2
    side = column_runs(width, height, bgra, cx - 150)
    right = column_runs(width, height, bgra, cx + 190)
    white = [r for r in side if _is_white(r[2]) and 30 <= _height(r) <= 60]
    blue = [r for r in right if _is_blue(r[2]) and 24 <= _height(r) <= 44]
    inputs = [r for r in right if _is_input(r[2]) and 26 <= _height(r) <= 42 and r[0] > 120]
    if blue and len(inputs) >= 2:
        button = blue[-1]
        inputs = [r for r in inputs if r[1] < button[0]]
        if len(inputs) >= 2:
            return {
                "kind": "form",
                "inputs": [_mid(r) for r in inputs],
                "button": _mid(button),
                "enabled": button[2][2] >= 220,
            }
    if white:
        button = white[-1]
        modal_above = any(
            _is_modal(r[2]) and _height(r) >= 40 and r[1] < button[0] for r in right
        )
        if modal_above:
            return {"kind": "picker", "confirm": _mid(button)}
        return {"kind": "landing", "button": _mid(button)}
    return {"kind": "other"}


# Input

def _user32():
    return ctypes.windll.user32


def _foreground_is(hwnd: int) -> bool:
    return _user32().GetForegroundWindow() == hwnd


def _key(scan: int = 0, vk: int = 0, up: bool = False, unicode: bool = False) -> bool:
    from features import account_actions as aa

    if unicode:
        event = aa._AfkInput(
            input_type=aa._AFK_INPUT_KEYBOARD,
            keyboard=aa._AfkKeyboardInput(
                virtual_key=0,
                scan_code=scan,
                flags=_KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if up else 0),
                time=0,
                extra_info=0,
            ),
        )
    else:
        event = aa._afk_keyboard_input(vk, up, False)
    return aa._send_afk_input(event)


class _App:
    """One Roblox app window, driven with real input."""

    def __init__(self, hwnd: int, retry: "_DialogRetry | None" = None):
        self.hwnd = hwnd
        self.retry = retry

    def alive(self) -> bool:
        return bool(win32gui.IsWindow(self.hwnd))

    def look(self) -> dict:
        from features import screen_input as screen

        picture = screen.capture_rgb(self.hwnd)
        if not picture:
            return {"kind": "other"}
        return read_screen(*picture)

    def wait_for(self, kinds: tuple[str, ...], timeout: float = _SCREEN_TIMEOUT) -> dict | None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if _cancel.is_set() or not self.alive():
                return None
            if self.retry and self.retry.handle():
                # Roblox is retrying its settings download: that time doesn't count.
                deadline += 0.5
                time.sleep(0.5)
                continue
            seen = self.look()
            if seen["kind"] in kinds:
                return seen
            time.sleep(0.5)
        return None

    def _point(self, x: int, y: int) -> wintypes.POINT:
        point = wintypes.POINT(int(x), int(y))
        _user32().ClientToScreen(wintypes.HWND(self.hwnd), ctypes.byref(point))
        return point

    def _owns(self, point: wintypes.POINT) -> bool:
        """True when a click at this screen point lands on the app, not on a window above it
        (an Always-on-Top NIGHT MANAGER, a popup)."""
        hit = _U32.WindowFromPoint(point)
        return bool(hit) and _U32.GetAncestor(hit, 2) == self.hwnd     # GA_ROOT

    def _front(self) -> bool:
        from features import account_actions as aa

        if not self.alive():
            return False
        _keep_on_top(self.hwnd)
        if not _foreground_is(self.hwnd) and not aa._focus_afk_window(self.hwnd):
            return False
        time.sleep(0.3)
        return _foreground_is(self.hwnd)

    def _press(self, point: wintypes.POINT) -> bool:
        from features import account_actions as aa
        from features import screen_input as screen

        if _cancel.is_set() or not _foreground_is(self.hwnd) or not self._owns(point):
            return False
        screen._move_to(point.x, point.y)
        time.sleep(0.08)
        # A one-pixel nudge so Roblox registers the hover before the press.
        aa._send_afk_input(screen._move_input(1, 0, False))
        time.sleep(0.04)
        aa._send_afk_input(screen._move_input(-1, 0, False))
        time.sleep(0.06)
        aa._send_afk_input(aa._afk_mouse_input(0x0002))
        time.sleep(0.05)
        aa._send_afk_input(aa._afk_mouse_input(0x0004))
        return True

    def click(self, x: int, y: int) -> bool:
        return self.click_many(x, y, 1)

    def click_many(self, x: int, y: int, count: int) -> bool:
        """`count` real clicks on one client point (the birthday wheel steps one row a click).
        Each press is skipped unless the app is in front and owns that point."""
        from features import screen_input as screen

        if count <= 0:
            return True
        point = self._point(x, y)
        with screen.exclusive():
            if not self._front():
                return False
            for index in range(count):
                if not self._press(point):
                    return False
                if index < count - 1:
                    time.sleep(0.25)
        return True

    def type_into(self, x: int, y: int, text: str, clear: bool = False) -> bool:
        """Clicks a box and types `text`. Stops if another window takes the foreground, so a
        password never lands in the wrong program."""
        from features import screen_input as screen

        with screen.exclusive():
            if not self.click(x, y):
                return False
            time.sleep(0.35)
            if clear:
                if not _foreground_is(self.hwnd):
                    return False
                _key(vk=_VK_CONTROL)
                _key(vk=_VK_A)
                _key(vk=_VK_A, up=True)
                _key(vk=_VK_CONTROL, up=True)
                time.sleep(0.05)
                _key(vk=_VK_BACK)
                _key(vk=_VK_BACK, up=True)
                time.sleep(0.1)
            # One key per UTF-16 unit, so characters outside the BMP go out as surrogate pairs.
            data = text.encode("utf-16-le")
            for offset in range(0, len(data), 2):
                if _cancel.is_set() or not _foreground_is(self.hwnd):
                    return False
                unit = int.from_bytes(data[offset:offset + 2], "little")
                _key(scan=unit, unicode=True)
                time.sleep(0.015)
                _key(scan=unit, unicode=True, up=True)
                time.sleep(0.03)
        return True

    def press_until(self, x: int, y: int, kinds: tuple[str, ...], tries: int = 4,
                    wait: float = 6.0) -> dict | None:
        """Clicks until the app shows one of `kinds`: the app drops presses while it is
        still starting up or animating."""
        for _ in range(tries):
            if not self.click(x, y):
                time.sleep(1.0)
            seen = self.wait_for(kinds, wait)
            if seen:
                return seen
            if _cancel.is_set() or not self.alive():
                return None
        return None


# Process

class _DialogRetry:
    """Roblox's "Failed to download or apply critical settings" box (class #32770, Retry and
    Cancel) blocks the app until a button is pressed. Retry is pressed every time it shows,
    without limit (WM_COMMAND IDRETRY: no focus or mouse); Stop on the card ends the wait."""

    GAP = 2.5

    def __init__(self, pid: int, log=print):
        self.pid = pid
        self.log = log
        self.count = 0
        self._last = 0.0

    def handle(self) -> bool:
        """True while such a box is up (Retry pressed when the gap has passed)."""
        from features.screen_input import press_dialog_retry, roblox_error_dialog

        text = roblox_error_dialog(self.pid)
        if not text:
            return False
        now = time.monotonic()
        if now - self._last >= self.GAP and press_dialog_retry(self.pid):
            self._last = now
            self.count += 1
            self.log(f"Roblox: {text[:90]} Pressed Retry ({self.count}).")
            _emit("open", retrying=self.count)
        return True


def _window_for(pid: int) -> int:
    """The app's main window (class WINDOWSCLIENT), never one of its message boxes."""
    found: list[tuple[int, int]] = []

    def _each(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetClassName(hwnd) == "WINDOWSCLIENT":
                _, owner = win32process.GetWindowThreadProcessId(hwnd)
                if owner == pid:
                    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                    found.append(((right - left) * (bottom - top), hwnd))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(_each, None)
    return max(found)[1] if found else 0


def _keep_on_top(hwnd: int) -> None:
    # HWND_TOPMOST, no move/size/activate: stays above an Always-on-Top NIGHT MANAGER.
    _U32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)


def _place(hwnd: int, width: int, height: int) -> None:
    """Client area `width` x `height`, centred on the primary work area, on top."""
    user32 = _user32()
    if user32.IsZoomed(wintypes.HWND(hwnd)) or user32.IsIconic(wintypes.HWND(hwnd)):
        user32.ShowWindow(wintypes.HWND(hwnd), 9)     # SW_RESTORE
        time.sleep(0.4)
    outer, inner, area = wintypes.RECT(), wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(outer))
    user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(inner))
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)    # SPI_GETWORKAREA
    full_w = width + (outer.right - outer.left) - inner.right
    full_h = height + (outer.bottom - outer.top) - inner.bottom
    left = area.left + max(0, (area.right - area.left - full_w) // 2)
    top = area.top + max(0, (area.bottom - area.top - full_h) // 2)
    _U32.SetWindowPos(hwnd, -1, left, top, full_w, full_h, 0x0010)    # TOPMOST, NOACTIVATE


def _end(process: subprocess.Popen | None) -> None:
    if not process:
        return
    try:
        process.kill()
        process.wait(timeout=10)
    except Exception:
        pass


# One account

def _birthday(app: _App, picker: dict, width: int) -> bool:
    """Wheels start on a recent year; clicking the row above or below steps one row."""
    cx = width // 2
    row = picker["confirm"] - 150
    year_steps = 20 + secrets.randbelow(13)      # 20 to 32 years back: always an adult
    if not app.click_many(cx + 159, row - 50, year_steps):
        return False
    if not app.click_many(cx - 135, row + 50, secrets.randbelow(12)):
        return False
    if not app.click_many(cx + 25, row + 50, secrets.randbelow(28)):
        return False
    time.sleep(0.4)
    return app.click(cx, picker["confirm"])


def _why(app: _App) -> str:
    """Why a step on the app just failed, for the log: window gone, Stop pressed, another
    window in front (named, since that is the usual cause), or what the app shows now."""
    if _cancel.is_set():
        return "Stop was pressed"
    if not app.alive():
        return "the Roblox app window closed"
    front = _user32().GetForegroundWindow()
    if front != app.hwnd:
        return f"another window took the front ({_program_of(front)})"
    try:
        kind = app.look()["kind"]
    except Exception:
        kind = "unknown"
    return f"the app shows the '{kind}' screen"


def _program_of(hwnd) -> str:
    """The exe name behind a window (never its title, which can hold private text)."""
    try:
        import psutil

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        return psutil.Process(pid).name()
    except Exception:
        return "unknown program"


def _fill_form(app: _App, profile: dict, width: int, log) -> str:
    """Fills the form and presses Create Account. Returns the username typed, or "".
    Every way out without a username logs which step failed and why."""
    cx = width // 2

    def failed(step: str) -> str:
        log(f"Form step failed: {step}; {_why(app)}.")
        return ""

    form = app.wait_for(("form",), 20)
    if not form:
        return failed("the signup form did not show within 20 s")
    log(f"Form found with {len(form['inputs'])} box(es).")
    if len(form["inputs"]) >= 3:
        picker = app.press_until(cx, form["inputs"][-3], ("picker",), tries=3)
        if not picker:
            return failed("the birthday picker did not open after 3 presses")
        if not _birthday(app, picker, width):
            return failed("setting the birthday wheels")
        form = app.wait_for(("form",), 10)
        if not form:
            return failed("the form did not come back after Confirm Birthday")

    usernames = list(profile["usernames"])
    username = usernames.pop(0)
    if not app.type_into(cx, form["inputs"][-2], username):
        return failed("typing the username")
    time.sleep(1.5)
    form = app.wait_for(("form",), 10)
    if not form:
        return failed("the form went away after typing the username")
    if not app.type_into(cx, form["inputs"][-1], profile["password"]):
        return failed("typing the password")

    for _ in range(4):
        time.sleep(2.0)
        form = app.wait_for(("form",), 10)
        if not form:
            return failed("the form went away before Create Account")
        if form["enabled"]:
            log(f"Pressing Create Account for {username}.")
            if app.click(cx, form["button"]):
                return username
            return failed("pressing Create Account")
        if not usernames:
            return failed("Create Account stayed greyed out and no usernames are left")
        # The name is taken or not allowed: the username box is the one above the password.
        username = usernames.pop(0)
        log(f"Username refused, trying {username}.")
        if not app.type_into(cx, form["inputs"][-2], username, clear=True):
            return failed("typing the next username")
    return failed("Create Account stayed greyed out after 4 usernames")


def _create_one(manager, exe: str, profile: dict, log) -> OperationResult:
    import features.presence as presence_mod

    started: list[subprocess.Popen] = []
    try:
        with _SignedOutStorage():
            try:
                return _drive(manager, exe, profile, log, started)
            finally:
                # Closed before the user's files go back, so it can't write over them.
                for process in started:
                    _end(process)
    except Exception as exc:
        print(f"[Account Creator] App signup error: {exc}")
        return OperationResult.failure(
            "APP_SIGNUP_ERROR", "Roblox App Signup Failed", str(exc), retryable=True,
        )
    finally:
        for process in started:
            presence_mod.include_pid(process.pid)


def _open_app(exe: str, log, started: list):
    """Starts the app and waits for its window: (process, hwnd, dialog retry). hwnd is 0
    when no window showed up."""
    import features.presence as presence_mod

    hwnd = 0
    retry = None
    process = None
    for launch in range(3):          # the app can quit by itself before its window shows
        if _cancel.is_set():
            break
        if launch:
            log("The Roblox app closed before it opened, starting it again.")
        process = subprocess.Popen([exe, "--app"], close_fds=True)
        started.append(process)
        presence_mod.exclude_pid(process.pid)
        retry = _DialogRetry(process.pid, log)
        deadline = time.monotonic() + _WINDOW_TIMEOUT
        while not hwnd and process.poll() is None and not _cancel.is_set():
            if retry.handle():
                deadline = time.monotonic() + _WINDOW_TIMEOUT
            elif time.monotonic() >= deadline:
                break
            time.sleep(0.5)
            hwnd = _window_for(process.pid)
        if hwnd or process.poll() is None:
            break
    return process, hwnd, retry


def _drive(manager, exe: str, profile: dict, log, started: list) -> OperationResult:
    process, hwnd, retry = _open_app(exe, log, started)
    if not hwnd:
        return OperationResult.failure(
            "APP_WINDOW_MISSING", "Roblox App Did Not Open",
            "The Roblox app window did not appear.", retryable=True,
        )
    _place(hwnd, *_CLIENT_SIZE)
    width = _CLIENT_SIZE[0]
    app = _App(hwnd, retry)

    landing = app.wait_for(("landing", "form"))
    if not landing:
        if read_app_cookie():
            return OperationResult.failure(
                "APP_SIGNED_IN", "Roblox App Is Signed In",
                "The Roblox app opened signed in, so no new account was made.",
            )
        return OperationResult.failure(
            "APP_SCREEN_UNKNOWN", "Signup Screen Not Found",
            "The Roblox app did not show its Create Account screen.",
            retryable=True,
        )
    _emit("fill")
    if landing["kind"] == "landing":
        time.sleep(3.0)      # presses are dropped while the app is still starting up
        if not app.press_until(width // 2, landing["button"], ("form",)):
            return OperationResult.failure(
                "APP_FORM_FAILED", "Signup Form Not Opened",
                "The Roblox app did not open its Create Account form.",
                retryable=True,
            )

    username = _fill_form(app, profile, width, log)
    if not username:
        return OperationResult.failure(
            "APP_FORM_FAILED", "Signup Form Not Filled",
            "The signup form in the Roblox app could not be filled in. "
            "Keep the app window in front while it types.",
            retryable=True,
        )

    log("Waiting for the account. Complete any check Roblox shows in the app.")
    _emit("check", username=username)
    deadline = time.monotonic() + ACCOUNT_TIMEOUT_SECONDS
    found = None
    rejected: set[str] = set()
    while not found and time.monotonic() < deadline and not _cancel.is_set():
        exited = process.poll() is not None
        found = _new_account_cookie(username, rejected, log)
        if exited:
            break
        time.sleep(1.0)
    found = found or _new_account_cookie(username, rejected, log)   # signed in just now
    if not found:
        return OperationResult.failure(
            "APP_SIGNUP_UNFINISHED", "Account Not Created",
            "The Roblox app did not sign a new account in "
            "(closed, cancelled, or the check was not completed in time).",
            retryable=True,
        )

    cookie, name, user_id = found
    with manager._accounts_lock:
        if name in manager.accounts:
            # Never write over a saved account (its password and note would be lost).
            return OperationResult.failure(
                "APP_SIGNUP_DUPLICATE", "Account Already Saved",
                f"{name} is already in your list, so it was left as it is.",
            )
        manager.accounts[name] = {
            "username": name,
            "cookie": cookie,
            "user_id": user_id or 0,
            "password": profile["password"],
            "added_date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": "",
            "avatar_url": "",
            "cookie_valid": True,
        }
        manager.save_accounts()
    log(f"Saved {name}.")
    _emit("saved", username=name)
    # Let the app finish its own sign-in calls before it is closed.
    time.sleep(2.0)
    return OperationResult.success(f"Created {name}.", data={"username": name})


def _new_account_cookie(username: str, rejected: set[str], log) -> tuple[str, str, int] | None:
    """(cookie, name, user id) once the sign-in file holds the account just made.

    Multi Roblox's lock on that file is let go during a signup, so a Roblox client that is
    already running can write its own account's sign-in there. A cookie whose account is
    not the one typed is skipped (and remembered, so it is looked up only once)."""
    from classes.roblox_api import RobloxAPI

    cookie = read_app_cookie()
    if not cookie or cookie in rejected:
        return None
    try:
        name, user_id = RobloxAPI.get_user_info_from_api(cookie)
    except Exception:
        name, user_id = "", 0
    if not name or name == "Unknown":     # the lookup failed: keep the name that was typed
        return cookie, username, 0
    if name.lower() != username.lower():
        rejected.add(cookie)
        log("Skipped a sign-in written by another Roblox client; still waiting for the new account.")
        return None
    return cookie, name, user_id or 0


def create_accounts(
    manager,
    profiles: list[dict],
    settings: dict,
    log=print,
    progress=None,
) -> tuple[list[str], list[OperationResult]]:
    """Creates one account per profile in the Roblox app, one after another.
    `progress(event)` gets each step (see _emit), from this worker thread."""
    exe = find_player_exe(settings)
    if not exe:
        return [], [OperationResult.failure(
            "ROBLOX_NOT_INSTALLED", "Roblox Player Not Found",
            "RobloxPlayerBeta.exe was not found. Install Roblox or set a custom launcher "
            "that points at RobloxPlayerBeta.exe.",
        )]
    if not _run_lock.acquire(blocking=False):
        return [], [OperationResult.failure(
            "APP_SIGNUP_BUSY", "Already Creating Accounts",
            "The Roblox app is already creating an account.",
        )]
    _cancel.clear()
    _progress_state.update(callback=progress, index=0, total=len(profiles))
    created: list[str] = []
    failures: list[OperationResult] = []
    failed_at: list[int] = []        # 1-based account numbers, for the card's summary
    try:
        for index, profile in enumerate(profiles):
            if _cancel.is_set():
                break
            _progress_state["index"] = index
            log(f"Account {index + 1}/{len(profiles)} in the Roblox app.")
            _emit("open")
            result = _create_one(manager, exe, profile, log)
            if result:
                created.append(result.data.get("username", ""))
                continue
            if _cancel.is_set():
                failures.append(OperationResult.failure(
                    "APP_SIGNUP_STOPPED", "Stopped", "Account creation was stopped.",
                ))
                break
            failures.append(result)
            failed_at.append(index + 1)
            log(f"Account {index + 1}: {result.code}: {result.message}")
            _emit("failed", message=result.message)
            if result.code in ("APP_SIGNUP_UNFINISHED", "APP_SIGNED_IN", "APP_WINDOW_MISSING"):
                break
    finally:
        _emit("done", created=len(created), stopped=_cancel.is_set(), failed=failed_at)
        _progress_state.update(callback=None)
        _run_lock.release()
    return created, failures


# Add Account: sign in to an existing account in the app

SIGN_IN_TIMEOUT_SECONDS = 600


def sign_in(manager, settings: dict, log=print) -> OperationResult:
    """Opens the Roblox app signed out; the user signs in there (password, Quick Login, a
    passkey, whatever Roblox offers), and the account the app signs in is saved. The app is
    closed and the user's own app sign-in is put back afterwards.

    A sign-in that is not new is skipped and waited past: the user's own app sign-in, and
    the sign-ins of saved accounts, which a running client can write into the shared file."""
    exe = find_player_exe(settings)
    if not exe:
        return OperationResult.failure(
            "ROBLOX_NOT_INSTALLED", "Roblox Player Not Found",
            "RobloxPlayerBeta.exe was not found. Install Roblox or set a custom launcher "
            "that points at RobloxPlayerBeta.exe.",
        )
    if not _run_lock.acquire(blocking=False):
        return OperationResult.failure(
            "APP_SIGNUP_BUSY", "Roblox App Is Busy",
            "The Roblox app is already being used to add or create an account.",
        )
    import features.presence as presence_mod

    _cancel.clear()
    started: list[subprocess.Popen] = []
    cookie, why = "", ""
    try:
        known = {
            str(data.get("cookie") or "") for data in list(manager.accounts.values())
            if isinstance(data, dict)
        }
        with _SignedOutStorage() as storage:
            skip = (known | {cookie_from_bytes(storage.saved_cookie())}) - {""}
            try:
                cookie, why = _wait_for_sign_in(exe, skip, log, started)
            finally:
                for process in started:     # closed before the user's files go back
                    _end(process)
    except Exception as exc:
        print(f"[Add Account] Roblox app sign-in error: {exc}")
        return OperationResult.failure(
            "APP_SIGNIN_ERROR", "Roblox App Sign-In Failed", str(exc), retryable=True,
        )
    finally:
        for process in started:
            presence_mod.include_pid(process.pid)
        _run_lock.release()
    if not cookie:
        return OperationResult.failure("APP_SIGNIN_UNFINISHED", "No Account Signed In", why, retryable=True)
    return manager.import_cookie_account_result(cookie)


def _wait_for_sign_in(exe: str, skip: set[str], log, started: list) -> tuple[str, str]:
    """(cookie, "") once the app signs a new account in, else ("", why not)."""
    process, hwnd, retry = _open_app(exe, log, started)
    if not hwnd:
        return "", "The Roblox app window did not appear."
    _place(hwnd, *_CLIENT_SIZE)
    # Centred and in front, but not kept on top: the user may need a password manager.
    _U32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002)      # HWND_NOTOPMOST
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    log("Sign in to the account in the Roblox app window.")
    deadline = time.monotonic() + SIGN_IN_TIMEOUT_SECONDS
    while time.monotonic() < deadline and not _cancel.is_set():
        if retry is not None:
            retry.handle()
        cookie = read_app_cookie()
        if cookie and cookie not in skip:
            time.sleep(2.0)          # let the app finish its own sign-in calls
            return cookie, ""
        if process is not None and process.poll() is not None:
            cookie = read_app_cookie()
            if cookie and cookie not in skip:
                return cookie, ""
            return "", "The Roblox app was closed before an account was signed in."
        time.sleep(1.0)
    if _cancel.is_set():
        return "", "Sign-in was stopped."
    return "", f"No account was signed in within {SIGN_IN_TIMEOUT_SECONDS // 60} minutes."
