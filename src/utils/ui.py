"""
utils/ui.py
The v2.5.0 rewrite is finally complete.
"""

from __future__ import annotations

import collections
import copy
import ctypes
from ctypes import wintypes
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
import weakref

from utils.app_paths import get_app_dir, get_clean_child_env, get_data_dir, get_resource_path
from utils.version import APP_NAME, APP_VERSION

_ROOT_DIR = get_app_dir()
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import psutil
import requests
import win32con
import win32gui

from PySide6.QtCore import (
    QByteArray, QEasingCurve, QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, QTime, QTimer, QUrl,
    QModelIndex, QVariantAnimation, Signal,
)
from PySide6.QtGui import (
    QAction, QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter, QPainterPath,
    QImage, QImageReader, QKeySequence, QMovie, QPalette, QPixmap, QPolygon, QRegion, QShortcut,
    QStandardItem, QStandardItemModel, QTextCharFormat,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
    QColorDialog, QComboBox, QCompleter, QDialog, QFileDialog, QFrame, QGraphicsBlurEffect,
    QGraphicsDropShadowEffect, QGraphicsPixmapItem, QGraphicsScene,
    QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLayout, QLineEdit, QTimeEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu,
    QMessageBox, QPushButton, QRadioButton, QScrollArea,
    QSizePolicy, QDoubleSpinBox, QSlider, QSpinBox, QStackedWidget, QSystemTrayIcon,
    QSizeGrip, QTabWidget, QTextEdit, QTreeWidget, QTreeWidgetItem,
    QToolButton, QVBoxLayout, QWidget,
    QStyle, QStyleOptionButton, QStyledItemDelegate,
)
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtSvg import QSvgRenderer
from shiboken6 import isValid

from classes import (
    AccountDataError,
    AccountPasswordError,
    HardwareAccountDecryptionError,
    PasswordRequiredError,
    RobloxAccountManager,
)
from classes.account_manager import (
    VaultLockedError,
    cleanup_stale_login_profiles,
    recover_interrupted_encryption_switch,
)
from classes.encryption import EncryptionConfig, PasswordEncryption
from classes.operation_result import OperationResult, ensure_result
from classes.roblox_api import RobloxAPI

import features.account_actions as actions
import features.account_creator as account_creator_mod
import features.auto_rejoin as ar
import features.avatars as avatars
import features.backup as backup_mod
import features.bandwidth as bandwidth_mod
import features.charts as charts_mod
import features.client_history as client_history_mod
import features.client_limits as client_limits_mod
import features.client_tracker as client_tracker_mod
import features.cookie_validator as cookie_validator_mod
import features.chromium as chromium_mod
import features.diagnostics as diagnostics
import features.discord_alerts as discord_alerts_mod
import features.discord_rpc as discord_rpc_mod
import features.favorites as favorites_mod
import features.friends as friends_mod
import features.free_resize as free_resize_mod
import features.groups as groups
import features.headless_manager as headless_manager_mod
import features.launch_settings as launch_settings_mod
import features.launch_target as launch_target_mod
import features.perf_profiles as perf_profiles_mod
import features.presence as presence_mod
import features.private_servers as private_servers_mod
import features.roblox_downloader as roblox_downloader_mod
import features.roblox_logs as roblox_logs_mod
import features.roblox_settings as roblox_settings_mod
import features.roblox_update as roblox_update_mod
import features.updater as updater_mod
import features.webhook as webhook
import features.websocket_server as ws_mod
import features.client_layout as client_layout_mod
import features.window_grid as window_grid_mod
import features.window_operations as window_operations_mod
import features.window_renamer as window_renamer_mod
import features.windows_startup as windows_startup_mod
import features.account_standing as standing_mod
import features.activity_log as activity_log_mod
import features.keep_awake as keep_awake_mod
import features.outage as outage_mod
import features.roblox_leftovers as roblox_leftovers_mod
import features.sessions as sessions_mod
import features.cpu_topology as cpu_topology_mod
import features.frame_timing as frame_timing_mod
import features.tuner as tuner_mod
import features.windows_check as windows_check_mod
import features.cli as cli_mod
import features.desktop_shortcuts as shortcuts_mod
import features.memory_recycler as memory_recycler_mod
import features.taskbar as taskbar_mod
from utils.command_palette import CommandPalette, PaletteItem
from utils.command_palette import score as command_palette_score
from utils.home_page import HomeData, HomePage
from utils.home_page import greeting as home_greeting
from utils.home_page import summary_line as home_summary
from utils.servers_page import ServersPage
import utils.whats_new as whats_new_mod
import utils.client_view as client_view_mod
import features.vault_throttle as vault_throttle_mod
import features.themes as themes_mod


class _DragDropFilter(QObject):
    reorder_requested = Signal(int, int) # (from_row, insert_before_row)
    HOLD_MS = 800 # hold duration before drag starts (ms)
    CANCEL_PX = 8 # pixel slop before hold is cancelled

    def __init__(self, list_widget: "QListWidget", get_avatar=None, parent=None):
        super().__init__(parent)
        self._list = list_widget
        self._get_avatar = get_avatar # Callable[[str], QPixmap|None] | None

        self._press_pos = QPoint()
        self._press_row = -1
        self._username = ""

        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._on_hold_confirmed)

        self._dragging = False
        self._drag_row = -1
        self._drop_row = -1 # insert-before index (0 = top)

        self._float_win: QFrame | None = None # floating window with username + avatar
        self._viewport = list_widget.viewport() # avoid calling viewport() on a deleted C++ object at teardown

        self._indicator = QFrame(self._viewport) # a 2px bar: horizontal in a list, vertical in a grid
        self._indicator.setStyleSheet(f"background: {FG_ACCENT}; border: none;")
        self._indicator.hide()
        self.enabled = True

    def eventFilter(self, obj, event):
        if obj is not self._viewport:
            return False
        t = event.type()
        if t == QEvent.Type.MouseButtonPress:
            return self._on_press(event)
        if t == QEvent.Type.MouseMove:
            return self._on_move(event)
        if t == QEvent.Type.MouseButtonRelease:
            return self._on_release(event)
        return False

    def _on_press(self, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton or not self.enabled:
            return False
        local_pos = event.position().toPoint()
        item = self._list.itemAt(local_pos)
        if item is None:
            return False
        username = item.data(Qt.ItemDataRole.UserRole)
        if not username:
            return False
        self._press_pos = event.globalPosition().toPoint()
        self._press_row = self._list.row(item)
        self._username = username
        self._hold_timer.start(self.HOLD_MS)
        return False

    def _on_hold_confirmed(self):
        self._dragging = True
        self._drag_row = self._press_row
        self._drop_row = self._press_row

        cursor_pos = QCursor.pos()
        self._create_float(self._username, cursor_pos)

        if self._get_avatar:
            pix = self._get_avatar(self._username)
            if pix and not pix.isNull():
                self.update_float_avatar(pix)

        self._list.setCursor(Qt.CursorShape.ClosedHandCursor)

    def _on_move(self, event) -> bool:
        gpos = event.globalPosition().toPoint()

        if not self._dragging:
            if self._hold_timer.isActive() and not self._press_pos.isNull():
                if (gpos - self._press_pos).manhattanLength() > self.CANCEL_PX:
                    self._hold_timer.stop()
            return False

        if self._float_win: # Move floating window
            self._float_win.move(gpos.x() + 4, gpos.y() + 4)

        self._drop_row = self._compute_drop_row(event.position().toPoint()) # compute drop-before row from local pos
        self._show_indicator(self._drop_row)
        return True # consume during drag

    def _on_release(self, event) -> bool:
        self._hold_timer.stop()

        if not self._dragging:
            return False

        self._dragging = False
        self._list.unsetCursor()

        if self._float_win:
            self._float_win.hide()
        self._indicator.hide()

        from_row = self._drag_row
        to_row = self._drop_row

        self._drag_row = -1
        self._drop_row = -1

        if to_row >= 0 and from_row >= 0 and from_row != to_row:
            self.reorder_requested.emit(from_row, to_row)

        return True

    def _create_float(self, username: str, initial_pos: "QPoint | None" = None):
        if self._float_win:
            self._float_win.hide()
            self._float_win.deleteLater()

        win = QFrame(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        win.setStyleSheet("""
            QFrame {
                background: #16171C;
                border: 1px solid #2E3038;
                border-radius: 6px;
            }
            QLabel { background: transparent; color: #ECE6D8; }
        """)

        h = QHBoxLayout(win)
        h.setContentsMargins(8, 6, 12, 6)
        h.setSpacing(8)

        # Avatar slot
        av_lbl = QLabel()
        av_lbl.setFixedSize(22, 22)
        av_lbl.setAlignment(
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter
        )
        av_lbl.setStyleSheet(
            "background: #1E2027; border-radius: 11px;"
        )
        h.addWidget(av_lbl)
        self._float_av = av_lbl

        name = QLabel(username)
        name.setStyleSheet("font-size: 12px; font-weight: 600;")
        h.addWidget(name)

        win.adjustSize()
        if initial_pos is not None:
            win.move(initial_pos.x() + 4, initial_pos.y() + 4)
        self._float_win = win
        win.show()

    def update_float_avatar(self, pixmap: "QPixmap"):
        if self._float_win and self._float_av:
            scaled = pixmap.scaled(
                22, 22,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._float_av.setPixmap(scaled)
            self._float_av.setStyleSheet("background: transparent;")

    def _compute_drop_row(self, local_pos) -> int:
        count = self._list.count()
        if count == 0:
            return 0

        grid = self._list.isWrapping()
        for row in range(count):
            item = self._list.item(row)
            if item is None:
                continue
            rect = self._list.visualItemRect(item)
            if grid:
                # reading order: any earlier line, or the left half of a tile on this line
                if local_pos.y() < rect.top() or (local_pos.y() <= rect.bottom()
                                                  and local_pos.x() < rect.center().x()):
                    return row
                continue
            mid = rect.top() + rect.height() // 2
            if local_pos.y() < mid:
                return row

        return count # below last item

    def _show_indicator(self, insert_before: int):
        count = self._list.count()
        if count == 0:
            self._indicator.hide()
            return

        if self._list.isWrapping():
            if insert_before >= count:
                rect = self._list.visualItemRect(self._list.item(count - 1))
                x = rect.right() + 2
            else:
                rect = self._list.visualItemRect(self._list.item(max(0, insert_before)))
                x = rect.left() - 2
            self._indicator.setGeometry(x - 1, rect.top(), 2, rect.height())
            self._indicator.raise_()
            self._indicator.show()
            return

        if insert_before <= 0:
            rect = self._list.visualItemRect(self._list.item(0))
            y = rect.top()
        elif insert_before >= count:
            rect = self._list.visualItemRect(self._list.item(count - 1))
            y = rect.bottom()
        else:
            rect = self._list.visualItemRect(self._list.item(insert_before))
            y = rect.top()

        w = self._list.viewport().width()
        self._indicator.setGeometry(0, y - 1, w, 2)
        self._indicator.raise_()
        self._indicator.show()

    def abort(self):
        self._hold_timer.stop()
        self._dragging = False
        self._drag_row = -1
        self._drop_row = -1
        self._list.unsetCursor()
        if self._float_win:
            self._float_win.hide()
            self._float_win.deleteLater()
            self._float_win = None
        self._indicator.hide()

    def cleanup(self):
        self.abort()


class _ComboRightClickFilter(QObject):
    # Right-clicking a QComboBox popup normally closes it before a context
    # menu can show. Consuming the press here keeps the popup open underneath.
    right_clicked = Signal(QPoint)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.RightButton:
            self.right_clicked.emit(event.pos())
            return True
        return False


class _ActionComboBox(QComboBox):
    action_requested = Signal()

    def __init__(self, action_text, parent=None):
        super().__init__(parent)
        self._action_menu = QMenu(self)
        self._action_menu.addAction(action_text, self.action_requested.emit)
        self._action_menu.aboutToHide.connect(self._menu_hidden)
        self._menu_hidden_at = 0.0

    def _menu_hidden(self):
        self._menu_hidden_at = time.monotonic()

    def showPopup(self):
        if self._action_menu.isVisible():
            self._action_menu.hide()
            return
        if time.monotonic() - self._menu_hidden_at < 0.2:
            return
        menu_width = self._action_menu.sizeHint().width()
        menu_x = max(0, self.width() - menu_width)
        self._action_menu.popup(self.mapToGlobal(QPoint(menu_x, self.height())))


# Thread to Qt signal bridge
class _Bridge(QObject):
    account_added = Signal(object) # OperationResult from add-account worker
    account_creator_done = Signal(bool, str) # (success, summary) from account creator
    account_creator_progress = Signal(object) # progress event dict from the Roblox app creator
    game_name_ready = Signal(str) # display text for current-place label
    game_suggestions = Signal(str, object) # (query, games) for the Play box suggestions
    ui_call = Signal(object) # a function to run on the UI thread
    launch_done = Signal(object) # OperationResult from any join/launch worker
    avatar_ready = Signal(str, object) # (username, image_bytes) from avatar worker
    rejoin_status = Signal(str, str) # (account, status_str) from rejoin worker
    afk_tooltip = Signal(str, int, int) # (message, x, y) pass None to hide
    mr_download_done = Signal(bool) # (success) from download_handle64 worker
    chromium_progress = Signal(int, str) # (percent 0-100, label text) from chromium download
    chromium_done = Signal(object) # OperationResult from Chromium download
    chromium_status = Signal(object) # OperationResult from latest build check
    roblox_download_progress = Signal(int, str) # (percent 0-100, current operation)
    roblox_download_done = Signal(bool, str, str) # (success, result_type, message)
    presence_update = Signal(object) # set[str] of online usernames
    cookie_validated = Signal(str, str) # (username, status) from validator worker
    update_available = Signal(str) # (latest_version) from update check worker
    update_progress = Signal(int) # (pct 0-100) from auto download worker
    update_done = Signal(bool, str) # (success, error_msg) from auto download worker
    update_staged = Signal(object) # dict payload from the background update download
    join_place_resolved = Signal(object) # dict payload from Place ID resolution worker
    recent_game_saved = Signal() # a recent-game entry was written and needs a list refresh
    favorite_place_resolved = Signal(object) # dict payload from Save Current Game resolution
    headless_update = Signal(object) # list[dict] of running Roblox processes from Headless Manager scan
    headless_avatar_ready = Signal(int, object) # (pid, image_bytes) from Headless Manager avatar worker
    roblox_settings_loaded = Signal(object) # OperationResult from Roblox settings load
    roblox_settings_applied = Signal(object) # OperationResult from Roblox settings apply
    roblox_settings_auto_applied = Signal(object) # OperationResult from Roblox settings Auto Apply
    console_wakeup = Signal()
    charts_loaded = Signal(object) # dict payload from the Charts / game search worker
    chart_icon_ready = Signal(str, object) # (universe_id, png_bytes) from the game icon worker
    link_resolved = Signal(object) # dict payload from a pasted-link resolution worker
    clients_update = Signal(object) # list[dict] of tracked clients, every tracker tick
    client_event = Signal(str, object) # ("joined" | "ended", client snapshot)
    roblox_update_status = Signal(object) # dict from the Roblox version check / install


# "Ink and paper", taken from the logo: near-black ink surfaces, warm paper text, paper for
# the one main action on a screen, and the cobalt of the cat's eyes for state (checked,
# selected, focused). Greys are neutral-warm so the paper text never looks dirty on them.
BG = "#0B0C0F"
PANEL = "#0E0F13"
CARD = "#131419"
INPUT = "#0D0E12"  # fields sit below the surface they are on
RAISED = "#1B1D23"  # buttons sit above it
RAISED_HOVER = "#23252C"
TEXT = "#ECE6D8"
MUTED = "#8E8B84"
FAINT = "#5F5E5B"
LINE = "#202228"
LINE_STRONG = "#2E3038"
SELECT = "#1E2027"
HOVER = "#17191E"
NOTE = "#E2CFA6"
CREAM = "#EFE4CB"
PAPER = "#ECE3CE"
PAPER_HOVER = "#F6EFDD"
PAPER_PRESSED = "#D6CCB5"
INK = "#0B0C0F"  # text and icons on paper
FG_ACCENT = "#4F7FE0"
ACCENT_HOVER = "#6A93E8"
ACCENT_SOFT = "#18213A"
ACCENT_TEXT = "#93B2EE"
DANGER = "#E2665C"
DANGER_SOFT = "#2A1716"
SUCCESS = "#73C192"
WARN = "#E0A64E"
DISPLAY_FONT = "'Segoe UI Variable Display', 'Segoe UI'"

NIGHTHUB_DISCORD = "https://discord.gg/nighthubqx"
NIGHTHUB_SITE = "https://web.nightshub.app"
NIGHTHUB_LOADER = 'loadstring(game:HttpGet("https://keys.nightshub.app/raw-loader"))()'
UPSTREAM_REPOSITORY = "https://github.com/evanovar/RobloxAccountManager"
ROALT_REPOSITORY = "https://github.com/inspectsoftware/RoALT"
# The Automation hub: one sidebar tab, these pages as its sub-tabs (stack index, label).
AUTOMATION_TABS = ((1, "Auto-Rejoin"), (2, "Anti AFK"), (3, "Multi Roblox"))
AUTOMATION_PAGES = frozenset(index for index, _ in AUTOMATION_TABS)
# Settings categories in list order (their page is their position): name, icon, what's in it.
SETTINGS_CATEGORIES = (
    ("General", "settings", "The app window, startup and updates"),
    ("Launching", "play", "How clients start and where their windows go"),
    ("Memory & CPU", "cpu", "Keep many clients running smoothly"),
    ("Recovery", "rejoin", "What Auto-Rejoin does when a client drops"),
    ("Hotkeys & Timers", "keyboard", "Global hotkeys and the auto-shutdown"),
    ("Discord", "chat", "Alerts, daily report and rich presence"),
    ("Appearance", "palette", "Background and colors"),
    ("Data & Security", "shield", "Encryption, backups and sign-ins"),
    ("Advanced", "code", "Roblox tools, profiles and developer options"),
)

# Line icons (24px grid, stroked) for the sidebar and toolbars.
_ICON_PATHS = {
    "accounts": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
                '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>',
    "rejoin": '<path d="M21 12a9 9 0 1 1-2.64-6.36L21 8"/><path d="M21 3v5h-5"/>',
    "afk": '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
    "multi": '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M4 16V5a1 1 0 0 1 1-1h11"/>',
    "settings": '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
    "console": '<path d="m4 17 6-6-6-6"/><path d="M12 19h8"/>',
    "about": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',
    "setup": '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "power": '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "trash": '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>',
    "play": '<path d="M7 4.5v15l12-7.5Z"/>',
    "home": '<path d="M3 10.5 12 3l9 7.5V21h-6v-6H9v6H3Z"/>',
    "refresh": '<path d="M3 12a9 9 0 0 1 15-6.7L21 8M21 3v5h-5M21 12a9 9 0 0 1-15 6.7L3 16M3 21v-5h5"/>',
    "note": '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    "min": '<path d="M5 12h14"/>',
    "max": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "restore": '<rect x="4" y="8" width="12" height="12" rx="2"/><path d="M8 8V5a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-3"/>',
    "close": '<path d="M18 6 6 18M6 6l12 12"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z"/>',
    "external": '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "chevron": '<path d="m6 9 6 6 6-6"/>',
    "panel-close": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/><path d="m16 15-3-3 3-3"/>',
    "panel-open": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/><path d="m14 9 3 3-3 3"/>',
    "chart": '<path d="M3 3v18h18"/><path d="m7 15 4-4 3 3 6-6"/><path d="M15 8h5v5"/>',
    "star": '<path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9Z"/>',
    "copy": '<rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
    "clients": '<rect x="2" y="3" width="9" height="7" rx="1.5"/><rect x="13" y="3" width="9" height="7" rx="1.5"/>'
               '<rect x="2" y="14" width="9" height="7" rx="1.5"/><rect x="13" y="14" width="9" height="7" rx="1.5"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "bolt": '<path d="M13 2 4 14h7l-1 8 9-12h-7Z"/>',
    "calendar": '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>'
                '<path d="m9 16 2 2 4-4"/>',
    "cpu": '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6"/>'
           '<path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
    "keyboard": '<rect x="2" y="6" width="20" height="12" rx="2"/>'
                '<path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
    "chat": '<path d="M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-6.4A8 8 0 1 1 21 12Z"/>',
    "palette": '<path d="M12 3a9 9 0 1 0 0 18c1 0 1.6-.8 1.6-1.6 0-.5-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1'
               ' 0-.9.7-1.6 1.6-1.6H16a5 5 0 0 0 5-5c0-4.1-4-7.6-9-7.6Z"/>'
               '<circle cx="7.5" cy="11.5" r="1"/><circle cx="10.5" cy="7.5" r="1"/><circle cx="15" cy="8" r="1"/>',
    "code": '<path d="m16 18 6-6-6-6M8 6l-6 6 6 6"/>',
    "chevron-right": '<path d="m9 6 6 6-6 6"/>',
    "bell": '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
    "sparkle": '<path d="M12 3v4M12 17v4M3 12h4M17 12h4M6.3 6.3l2.5 2.5M15.2 15.2l2.5 2.5'
               'M6.3 17.7l2.5-2.5M15.2 8.8l2.5-2.5"/>',
}
_svg_cache: dict[tuple, QPixmap] = {}


def _top_aligned(widget: QWidget) -> QWidget:
    """Holds `widget` at the top of its page at its natural height."""
    holder = QWidget()
    holder.setStyleSheet(".QWidget { background: transparent; }")
    lay = QVBoxLayout(holder)
    lay.setContentsMargins(8, 0, 8, 8)
    lay.setSpacing(0)
    lay.addWidget(widget)
    lay.addStretch(1)
    return holder


def _hairline() -> QFrame:
    line = QFrame()
    line.setObjectName("hairline")
    line.setFixedHeight(1)
    return line


def _form_row(title: str, hint: str = "", *controls, stretch_control: bool = False) -> QWidget:
    """A settings row: what it is (and one line on why) on the left, its control on the right."""
    row = QWidget()
    lay = QHBoxLayout(row)
    lay.setContentsMargins(0, 10, 0, 10)
    lay.setSpacing(16)
    words = QVBoxLayout()
    words.setContentsMargins(0, 0, 0, 0)
    words.setSpacing(2)
    title_lbl = QLabel(title)
    title_lbl.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 600;")
    words.addWidget(title_lbl)
    if hint:
        hint_lbl = QLabel(hint)
        hint_lbl.setWordWrap(True)
        hint_lbl.setObjectName("hint")
        words.addWidget(hint_lbl)
    words.addStretch(1)
    lay.addLayout(words, 1)
    right = QHBoxLayout()
    right.setContentsMargins(0, 0, 0, 0)
    right.setSpacing(8)
    for control in controls:
        if isinstance(control, QLayout):
            right.addLayout(control)
        else:
            right.addWidget(control)
    lay.addLayout(right, 1 if stretch_control else 0)
    lay.setAlignment(right, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
    return row


class _BellButton(QPushButton):
    """The title bar's bell: opens What's New, with a red dot while there is something unread."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("titleButton")
        self.setIcon(_svg_icon("bell", MUTED))
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.unread = False

    def set_unread(self, unread: bool) -> None:
        self.unread = bool(unread)
        self.setToolTip("What's new: something new to read" if unread else "What's new")
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self.unread:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(BG))
        painter.setBrush(QColor(DANGER))
        center_x, center_y = self.width() / 2 + 6, self.height() / 2 - 6
        painter.drawEllipse(QRectF(center_x - 4, center_y - 4, 8, 8))
        painter.end()


class _WhatsNewDialog(QDialog):
    """A small floating card: what changed in this version, in a few plain lines."""

    def __init__(self, parent, version: str, notes: list[tuple[str, str]], open_settings=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 18, 18, 18)
        card = QFrame()
        card.setObjectName("whatsNew")
        card.setStyleSheet(
            f"QFrame#whatsNew {{ background: {CARD}; border: 1px solid {LINE_STRONG}; border-radius: 14px; }}"
        )
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 170))
        card.setGraphicsEffect(shadow)
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("What's new")
        title.setStyleSheet(f"color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 20px; font-weight: 600;")
        head.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        badge = QLabel(f"v{version}")
        badge.setStyleSheet(
            f"color: {ACCENT_TEXT}; background: {ACCENT_SOFT}; border-radius: 6px;"
            " padding: 2px 8px; font-size: 11px; font-weight: 600;"
        )
        head.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        close = QPushButton()
        close.setObjectName("titleButton")
        close.setIcon(_svg_icon("close", MUTED))
        close.setIconSize(QSize(13, 13))
        close.setToolTip("Close")
        close.clicked.connect(self.accept)
        head.addWidget(close, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)
        sub = QLabel("Here's what this update changes for you.")
        sub.setObjectName("hint")
        lay.addWidget(sub)
        lay.addSpacing(18)

        for number, (heading, text) in enumerate(notes):
            if number:
                lay.addSpacing(14)
            row = QHBoxLayout()
            row.setSpacing(12)
            dot = QLabel()
            dot.setPixmap(_svg_pixmap("check", FG_ACCENT, 15, 2.6))
            dot.setFixedWidth(18)
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            words = QVBoxLayout()
            words.setSpacing(3)
            heading_lbl = QLabel(heading)
            heading_lbl.setWordWrap(True)
            heading_lbl.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 600;")
            words.addWidget(heading_lbl)
            text_lbl = QLabel(text)
            text_lbl.setWordWrap(True)
            text_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
            words.addWidget(text_lbl)
            row.addLayout(words, 1)
            lay.addLayout(row)

        lay.addSpacing(22)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        if open_settings is not None:
            settings_btn = QPushButton("Memory Settings")
            settings_btn.clicked.connect(lambda: (self.accept(), open_settings()))
            buttons.addWidget(settings_btn)
        buttons.addStretch(1)
        ok = QPushButton("Got it")
        ok.setObjectName("primary")
        ok.setMinimumWidth(110)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        buttons.addWidget(ok)
        lay.addLayout(buttons)
        card.setFixedWidth(484)
        # Word-wrapped lines get exactly the height they need at this width, no gaps.
        outer.setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:
            self.adjustSize()
            frame = parent.frameGeometry()
            self.move(frame.center().x() - self.width() // 2,
                      frame.top() + max(40, (frame.height() - self.height()) // 2 - 30))


class _Switch(QCheckBox):
    """An on/off switch for a settings row: a checkbox (same signals and calls) drawn as a
    track and knob, with its words in the row instead of beside it."""

    WIDTH, HEIGHT = 34, 20

    def __init__(self, checked: bool = False, parent=None):
        super().__init__("", parent)
        self.setChecked(bool(checked))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.WIDTH, self.HEIGHT)

    def sizeHint(self) -> QSize:
        return QSize(self.WIDTH, self.HEIGHT)

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        on, enabled = self.isChecked(), self.isEnabled()
        track = QColor(FG_ACCENT if on else LINE_STRONG)
        knob = QColor(TEXT if on else MUTED)
        if not enabled:
            track.setAlpha(70)
            knob.setAlpha(110)
        painter.setPen(QColor(ACCENT_HOVER) if self.hasFocus() and enabled else Qt.PenStyle.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(0.5, 2.5, self.WIDTH - 1, self.HEIGHT - 5), 7.5, 7.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(knob)
        x = self.WIDTH - 15.0 if on else 4.0
        painter.drawEllipse(QRectF(x, 4.5, 11.0, 11.0))
        painter.end()


def _svg_pixmap(name: str, color: str, size: int = 16, stroke: float = 2.0) -> QPixmap:
    app = QApplication.instance()
    ratio = max(1.0, float(app.devicePixelRatio())) if app is not None else 1.0
    key = (name, color, size, stroke, ratio)
    cached = _svg_cache.get(key)
    if cached is not None:
        return cached
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" '
        f'stroke-linejoin="round">{_ICON_PATHS[name]}</svg>'
    )
    pix = QPixmap(round(size * ratio), round(size * ratio))
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
    painter.end()
    pix.setDevicePixelRatio(ratio)
    _svg_cache[key] = pix
    return pix


def _svg_icon(name: str, color: str = MUTED, checked_color: str | None = None,
              size: int = 16) -> QIcon:
    icon = QIcon()
    icon.addPixmap(_svg_pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_svg_pixmap(name, checked_color or color, size),
                   QIcon.Mode.Normal, QIcon.State.On)
    return icon


def _svg_file(name: str, color: str, size: int = 12, stroke: float = 3.0) -> str:
    path = os.path.join(
        tempfile.gettempdir(),
        f"nightmanager_{name}_{color.strip('#')}_{size}.png",
    )
    if not os.path.exists(path):
        _svg_pixmap(name, color, size, stroke).save(path, "PNG")
    return path.replace("\\", "/")


def _brand_pixmap(size: int) -> QPixmap:
    """The cat logo with rounded corners, sized for the current screen scale."""
    for candidate in (
        os.path.join(get_data_dir(), "logo.png"),
        get_resource_path("assets", "logo.png"),
    ):
        if os.path.exists(candidate):
            break
    else:
        return QPixmap()
    app = QApplication.instance()
    ratio = max(1.0, float(app.devicePixelRatio())) if app is not None else 1.0
    src = QPixmap(candidate)
    if src.isNull():
        return src
    px = round(size * ratio)
    src = src.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                     Qt.TransformationMode.SmoothTransformation)
    result = QPixmap(px, px)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, px, px), px * 0.24, px * 0.24)
    painter.setClipPath(clip)
    painter.drawPixmap(0, 0, src)
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def _primary_button_style(radius: int = 6) -> str:
    return (
        f"QPushButton {{ background: {PAPER}; color: {INK}; border: 0;"
        f" border-radius: {radius}px; font-weight: 600; padding: 4px 14px; text-align: center; }}"
        f"QPushButton:hover {{ background: {PAPER_HOVER}; }}"
        f"QPushButton:pressed {{ background: {PAPER_PRESSED}; }}"
        f"QPushButton:disabled {{ background: {SELECT}; color: {FAINT}; }}"
    )


_dropdown_arrow_cache: dict[str, str] = {}


def _dropdown_arrow_icon_path(color: str) -> str:
    cached = _dropdown_arrow_cache.get(color)
    if cached and os.path.exists(cached):
        return cached

    path = os.path.join(tempfile.gettempdir(), f"nightmanager_dropdown_arrow_{color.strip('#')}.png")
    if not os.path.exists(path):
        pix = QPixmap(10, 10)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygon([QPoint(1, 3), QPoint(9, 3), QPoint(5, 8)]))
        painter.end()
        pix.save(path, "PNG")

    _dropdown_arrow_cache[color] = path
    return path


WINDOW_EDGE = "#2A2C33"


def _round_window_corners(widget: QWidget) -> None:
    # Frameless windows get square corners on Windows 11 unless DWM is asked for the
    # standard 8px rounding. Windows 10 rejects the attribute and keeps square corners.
    if sys.platform != "win32":
        return
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        dwm = ctypes.windll.dwmapi
        preference = ctypes.c_int(2) # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(preference), ctypes.sizeof(preference))
        edge = QColor(WINDOW_EDGE)
        colorref = ctypes.c_uint(edge.red() | (edge.green() << 8) | (edge.blue() << 16))
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(colorref), ctypes.sizeof(colorref))
    except Exception:
        pass


def _rounded_pixmap(data: bytes, size: int, radius: float) -> QPixmap:
    src = QPixmap()
    src.loadFromData(data)
    if src.isNull():
        return QPixmap()
    app = QApplication.instance()
    ratio = max(1.0, float(app.devicePixelRatio())) if app is not None else 1.0
    pixels = round(size * ratio)
    src = src.scaled(
        pixels, pixels,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    result = QPixmap(pixels, pixels)
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, pixels, pixels), radius * ratio, radius * ratio)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, src)
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


class _ListColumns(QObject):
    # Wraps a QListWidget's rows into two columns once its viewport is wide enough for both.
    # Rows without UserRole data (empty / loading messages) keep the full width.
    GAP = 3 # QListView spacing: pads every side of every item, so columns end up 2*GAP apart

    def __init__(self, list_widget: "QListWidget", min_column_width: int, parent=None):
        super().__init__(parent)
        self._list = list_widget
        self._min_col = min_column_width
        self.columns = 1
        self._viewport = list_widget.viewport()
        self._viewport.installEventFilter(self)
        list_widget.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._col_w = self._full_w = 0
        # Rows are sized as they arrive, so a rebuilt list never paints a frame at width 0
        list_widget.model().rowsInserted.connect(lambda _parent, first, last: self._fit_rows(first, last))

    def eventFilter(self, obj, event):
        if obj is self._viewport and event.type() == QEvent.Type.Resize:
            self.refit()
        return False

    def _layout_width(self) -> int:
        # Mirrors QListViewPrivate::prepareItemsLayout: a LeftToRight flow wraps against
        # maximumViewportSize less the style's scrollbar extent, whether the bar shows or not
        lst = self._list
        width = lst.maximumViewportSize().width()
        style, vbar = lst.style(), lst.verticalScrollBar()
        if (lst.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAsNeeded
                and not style.pixelMetric(QStyle.PixelMetric.PM_ScrollView_ScrollBarOverlap, None, vbar)):
            width -= style.pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, vbar)
            if style.styleHint(QStyle.StyleHint.SH_ScrollView_FrameOnlyAroundContents, None, lst):
                width -= style.pixelMetric(QStyle.PixelMetric.PM_DefaultFrameWidth, None, lst) * 2
        return width

    def refit(self) -> None:
        lst = self._list
        width = self._layout_width()
        columns = 2 if width >= self._min_col * 2 + self.GAP * 4 else 1
        if columns != self.columns:
            self.columns = columns
            grid = columns > 1
            lst.setFlow(QListWidget.Flow.LeftToRight if grid else QListWidget.Flow.TopToBottom)
            lst.setWrapping(grid)
            lst.setSpacing(self.GAP if grid else 0)
        if columns == 1:
            self._col_w = self._full_w = 0 # single-column ListMode stretches rows to the viewport
        else:
            # one px of slack so rounding never pushes the second column onto its own line
            self._col_w = (width - self.GAP * 2 * columns) // columns - 1
            self._full_w = width - self.GAP * 2 - 1
        if self._fit_rows(0, lst.count() - 1):
            # a size-hint change alone never re-lays a ListMode view (or drops its uniform-size cache)
            lst.scheduleDelayedItemsLayout()

    def _fit_rows(self, first: int, last: int) -> bool:
        changed = False
        for row in range(first, last + 1):
            item = self._list.item(row)
            if item is None:
                continue
            target = self._col_w if item.data(Qt.ItemDataRole.UserRole) else self._full_w
            hint = item.sizeHint()
            if hint.width() != target:
                # a stored hint wins over the delegate, so never store a -1 height
                height = hint.height() if hint.height() > 0 else self._list.sizeHintForIndex(
                    self._list.indexFromItem(item)).height()
                item.setSizeHint(QSize(target, height))
                changed = True
        return changed


class _ChartGameDelegate(QStyledItemDelegate):
    # Paints one Charts row: rank, icon, name, then "playing · liked · genre".
    ROW_HEIGHT = 58
    ICON_SIZE = 42

    def __init__(self, icon_lookup, parent=None):
        super().__init__(parent)
        self._icon_lookup = icon_lookup

    def sizeHint(self, option, index):
        hint = index.data(Qt.ItemDataRole.SizeHintRole)
        width = hint.width() if isinstance(hint, QSize) and hint.width() > 0 else 0 # set by _ListColumns
        if isinstance(index.data(Qt.ItemDataRole.UserRole), dict):
            return QSize(width, self.ROW_HEIGHT)
        return QSize(width, 80)

    def paint(self, painter, option, index):
        game = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(game, dict):
            painter.save()
            painter.setPen(QColor(MUTED))
            painter.drawText(option.rect, Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, index.data())
            painter.restore()
            return

        rank = int(index.data(Qt.ItemDataRole.UserRole + 1) or 0)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = option.rect.adjusted(0, 1, -2, -1)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or hovered:
            bg = QPainterPath()
            bg.addRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
            painter.fillPath(bg, QColor(ACCENT_SOFT if selected else HOVER))
            if selected:
                painter.setPen(QColor("#34497A"))
                painter.drawPath(bg)

        x = rect.left() + 6
        rank_font = QFont(option.font)
        rank_font.setPixelSize(12)
        rank_font.setBold(True)
        painter.setFont(rank_font)
        if rank:
            painter.setPen(QColor(CREAM if rank <= 3 else MUTED))
            painter.drawText(
                QRect(x, rect.top(), 30, rect.height()),
                Qt.AlignmentFlag.AlignCenter, str(rank),
            )
            x += 34

        icon_rect = QRect(x, rect.top() + (rect.height() - self.ICON_SIZE) // 2, self.ICON_SIZE, self.ICON_SIZE)
        pix = self._icon_lookup(game["universe_id"])
        if pix is not None and not pix.isNull():
            painter.drawPixmap(icon_rect, pix)
        else:
            holder = QPainterPath()
            holder.addRoundedRect(QRectF(icon_rect), 8, 8)
            painter.fillPath(holder, QColor(SELECT))
        x = icon_rect.right() + 12

        text_width = max(0, rect.right() - x - 10)
        name_font = QFont(option.font)
        name_font.setPixelSize(13)
        name_font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(name_font)
        painter.setPen(QColor(TEXT))
        name = QFontMetrics(name_font).elidedText(game["name"], Qt.TextElideMode.ElideRight, text_width)
        painter.drawText(QRect(x, rect.top() + 9, text_width, 20), Qt.AlignmentFlag.AlignVCenter, name)

        meta_font = QFont(option.font)
        meta_font.setPixelSize(11)
        painter.setFont(meta_font)
        meta_top = rect.top() + 31
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(SUCCESS))
        painter.drawEllipse(QRectF(x, meta_top + 6.5, 6, 6))
        parts = [f"{charts_mod.format_count(game['playing'])} playing"]
        rating = charts_mod.rating_percent(game)
        if rating is not None:
            parts.append(f"{rating}% liked")
        if game.get("genre"):
            parts.append(game["genre"])
        meta = QFontMetrics(meta_font).elidedText(
            "   ·   ".join(parts), Qt.TextElideMode.ElideRight, max(0, text_width - 12)
        )
        painter.setPen(QColor(MUTED))
        painter.drawText(QRect(x + 12, meta_top, text_width - 12, 19), Qt.AlignmentFlag.AlignVCenter, meta)
        painter.restore()


class _FloatingTooltip(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.ToolTip |
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

        self._label = QLabel("", self)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._size_percent = 100
        self.set_size_percent(self._size_percent)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._label)

        self._update_timer = QTimer(self)
        self._update_timer.setInterval(150)
        self._update_timer.timeout.connect(self._follow_cursor)

        self.hide()

    def set_size_percent(self, size_percent: int):
        self._size_percent = max(50, min(200, int(size_percent)))
        scale = self._size_percent / 100
        font_size = max(8, round(11 * scale))
        vertical_padding = max(3, round(5 * scale))
        horizontal_padding = max(6, round(12 * scale))
        self._label.setStyleSheet(
            f"QLabel {{ color: {TEXT}; background-color: {PANEL};"
            f" border: 1px solid {LINE}; border-radius: 4px;"
            f" padding: {vertical_padding}px {horizontal_padding}px;"
            f" font-size: {font_size}px; font-weight: bold; }}"
        )
        self.adjustSize()

    def show_message(self, message: str, _x: int, _y: int):
        if not message:
            self._update_timer.stop()
            super().hide()
            return
        self._label.setText(message)
        self.adjustSize()
        cursor = QCursor.pos()
        self._place_at(cursor.x(), cursor.y())
        super().show()
        self._update_timer.start()

    def hide(self):
        self._update_timer.stop()
        super().hide()

    def _place_at(self, x: int, y: int):
        sx, sy = x + 5, y + 5
        screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            sx = min(sx, geo.right()  - self.width()  - 8)
            sy = min(sy, geo.bottom() - self.height() - 8)
            sx = max(sx, geo.left() + 8)
            sy = max(sy, geo.top()  + 8)
        self.move(sx, sy)

    def _follow_cursor(self):
        if not self.isVisible():
            self._update_timer.stop()
            return
        cursor = QCursor.pos()
        self._place_at(cursor.x(), cursor.y())

class _HotkeyCaptureButton(QPushButton):
    recording_started = Signal()
    recording_canceled = Signal()
    sequence_changed = Signal(str)

    _MODIFIER_KEYS = {
        Qt.Key.Key_Control,
        Qt.Key.Key_Shift,
        Qt.Key.Key_Alt,
        Qt.Key.Key_Meta,
    }

    def __init__(self, sequence: str, parent=None):
        super().__init__(parent)
        self._sequence = sequence or window_grid_mod.DEFAULT_HOTKEY
        self._recording = False
        self._pending_sequence = ""
        self._pending_key = 0
        self.setText(self._sequence)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self._begin_recording)

    def set_sequence(self, sequence: str) -> None:
        self._sequence = sequence or window_grid_mod.DEFAULT_HOTKEY
        if not self._recording:
            self.setText(self._sequence)

    def _begin_recording(self) -> None:
        if self._recording:
            return
        self._recording = True
        self._pending_sequence = ""
        self._pending_key = 0
        self.setText("Recording...")
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.grabKeyboard()
        self.recording_started.emit()

    def _finish_recording(self) -> None:
        sequence = self._pending_sequence
        self._recording = False
        self._pending_sequence = ""
        self._pending_key = 0
        self.releaseKeyboard()
        self._sequence = sequence
        self.setText(sequence)
        self.sequence_changed.emit(sequence)

    def _cancel_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        self._pending_sequence = ""
        self._pending_key = 0
        self.releaseKeyboard()
        self.setText(self._sequence)
        self.recording_canceled.emit()

    def event(self, event) -> bool:
        # While recording, claim every combo before window shortcuts (Ctrl+B) can take it
        if getattr(self, "_recording", False) and event.type() == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        if not self._recording:
            super().keyPressEvent(event)
            return
        if event.isAutoRepeat():
            event.accept()
            return

        key = event.key()
        if key == Qt.Key.Key_Escape:
            self._cancel_recording()
            event.accept()
            return
        if key in self._MODIFIER_KEYS:
            event.accept()
            return

        sequence = QKeySequence(event.keyCombination()).toString(
            QKeySequence.SequenceFormat.PortableText
        )
        if sequence:
            self._pending_sequence = sequence
            self._pending_key = key
            self.setText("Release to assign")
        event.accept()

    def keyReleaseEvent(self, event) -> None:
        if not self._recording:
            super().keyReleaseEvent(event)
            return
        if (
            self._pending_sequence
            and event.key() == self._pending_key
        ):
            self._finish_recording()
        event.accept()

    def focusOutEvent(self, event) -> None:
        if self._recording:
            self._cancel_recording()
        super().focusOutEvent(event)


class _BackgroundCanvas(QWidget):
    def __init__(self, controller, window):
        super().__init__(window)
        self.controller = controller
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(window.rect())
        self.lower()

    def paintEvent(self, event):
        frame = self.controller.display_frame
        if frame.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        source = QRectF(frame.rect())
        ratio = max(self.width() / source.width(), self.height() / source.height())
        source.setWidth(self.width() / ratio)
        source.setHeight(self.height() / ratio)
        source.moveCenter(QRectF(frame.rect()).center())
        painter.drawImage(QRectF(self.rect()), self.controller.sharp_frame, source)
        region = QRegion()
        for widget in self.parentWidget().findChildren(QWidget):
            if (widget.window() is not self.parentWidget() or not widget.isVisible()
                    or isinstance(widget, (QLabel, _BackgroundCanvas))):
                continue
            if widget.objectName() == 'navTab':
                continue
            if not isinstance(widget, (QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox,
                                       QPushButton, QToolButton, QAbstractItemView, QTextEdit,
                                       QCheckBox, QRadioButton)):
                if widget.objectName() not in ('navPanel', 'rightPanel', 'titleBar', 'settingsNavSurface',
                                               'card', 'sideCard'):
                    continue
            rect = widget.rect()
            if isinstance(widget, (QCheckBox, QRadioButton)):
                option = QStyleOptionButton()
                option.initFrom(widget)
                element = (QStyle.SubElement.SE_RadioButtonIndicator if isinstance(widget, QRadioButton)
                           else QStyle.SubElement.SE_CheckBoxIndicator)
                rect = widget.style().subElementRect(element, option, widget)
            rect.translate(widget.mapTo(self.parentWidget(), QPoint()))
            shape = QRegion(rect, QRegion.RegionType.Ellipse) if isinstance(widget, QRadioButton) else QRegion(rect)
            ancestor = widget.parentWidget()
            while ancestor is not None and ancestor is not self.parentWidget():
                rect = rect.intersected(ancestor.rect().translated(
                    ancestor.mapTo(self.parentWidget(), QPoint())))
                ancestor = ancestor.parentWidget()
            region |= shape.intersected(QRegion(rect))
        painter.setClipRegion(region)
        painter.drawImage(QRectF(self.rect()), frame, source)
        tint = QColor(self.controller.colors['tint'])
        tint.setAlpha(round(self.controller.amount * 1.6))
        painter.fillRect(self.rect(), tint)


class _BackgroundController(QObject):
    failed = Signal(str)

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.active = False
        self.amount = 50
        self.colors = themes_mod.load_background()
        self.frame = QImage()
        self.sharp_frame = QImage()
        self.display_frame = QImage()
        self.styles = weakref.WeakKeyDictionary()
        self.canvases = weakref.WeakKeyDictionary()
        self.busy = False
        self.movie = QMovie(self)
        self.movie.frameChanged.connect(self._movie_frame)
        self.movie.finished.connect(self._restart_movie)
        self.movie.error.connect(lambda error: self._fail(self.movie.lastErrorString()))
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.player.setLoops(QMediaPlayer.Loops.Infinite)
        self.player.errorOccurred.connect(lambda error, message: self._fail(message))
        self.sink.videoFrameChanged.connect(self._video_frame)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self._refresh)
        self.frame_timer = QTimer(self)
        self.frame_timer.setInterval(50)
        self.frame_timer.setSingleShot(True)
        self.frame_timer.timeout.connect(self._render_frame)
        self.scene = QGraphicsScene(self)
        self.blur_item = QGraphicsPixmapItem()
        self.blur_effect = QGraphicsBlurEffect()
        self.blur_item.setGraphicsEffect(self.blur_effect)
        self.scene.addItem(self.blur_item)
        QApplication.instance().installEventFilter(self)

    def configure(self, enabled, path, amount):
        self.stop()
        self.colors = themes_mod.load_background()
        self.amount = amount
        if not enabled:
            return
        self.active = True
        suffix = os.path.splitext(path)[1].lower()
        if suffix in themes_mod.VIDEO_EXTENSIONS:
            self.player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
            self.player.play()
        elif suffix == '.gif':
            self.movie.setFileName(path)
            size = QImageReader(path).size()
            if size.isValid():
                self.movie.setScaledSize(size.scaled(1280, 720, Qt.AspectRatioMode.KeepAspectRatio))
            if not self.movie.isValid():
                self._fail('The GIF could not be decoded.')
                return
            self.movie.start()
        else:
            reader = QImageReader(path)
            reader.setAutoTransform(True)
            size = reader.size()
            if size.width() > 1920 or size.height() > 1080:
                reader.setScaledSize(size.scaled(1920, 1080, Qt.AspectRatioMode.KeepAspectRatio))
            self.frame = reader.read()
            if self.frame.isNull():
                self._fail(reader.errorString())
                return
            self._render_frame()
        self.refresh_timer.start(0)

    def set_amount(self, amount):
        self.amount = amount
        if self.active:
            self._render_frame()
            self.refresh_timer.start(0)

    def _fail(self, message):
        if not self.active:
            return
        self.stop()
        self.failed.emit(message)

    def _movie_frame(self, number):
        if self.active:
            self.frame = self.movie.currentImage()
            if not self.frame_timer.isActive():
                self.frame_timer.start()

    def _restart_movie(self):
        if self.active:
            self.movie.start()

    def _video_frame(self, frame):
        if self.active and frame.isValid() and not self.frame_timer.isActive():
            self.frame = frame.toImage()
            self.frame_timer.start()

    def _render_frame(self):
        if not self.active or self.frame.isNull():
            return
        image = self.frame.scaled(1280, 720, Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
        self.sharp_frame = image
        if self.amount:
            self.blur_item.setPixmap(QPixmap.fromImage(image))
            self.blur_effect.setBlurRadius(self.amount * 0.3)
            self.scene.setSceneRect(QRectF(image.rect()))
            result = QImage(image.size(), QImage.Format.Format_ARGB32_Premultiplied)
            result.fill(Qt.GlobalColor.black)
            painter = QPainter(result)
            self.scene.render(painter, QRectF(result.rect()), QRectF(image.rect()))
            painter.end()
            self.display_frame = result
        else:
            self.display_frame = image
        for window, canvas in list(self.canvases.items()):
            if isValid(canvas):
                canvas.update()
            else:
                self.canvases.pop(window, None)

    def _themed_style(self, style):
        style = re.sub(
            r'(background(?:-color)?\s*:\s*)([^;{}]+)(;|(?=\}))',
            r'\1transparent\3', style,
            flags=re.IGNORECASE,
        )
        for old, key in ((TEXT, 'text'), (MUTED, 'muted'), (LINE, 'outline')):
            style = re.sub(re.escape(old), self.colors[key], style, flags=re.IGNORECASE)
        style = re.sub(r'(border(?:-(?:top|bottom|left|right|color))?\s*:[^;{}]*?)#[0-9a-fA-F]{6}',
                       lambda m: m.group(1) + self.colors['outline'], style)
        return style

    def _refresh(self):
        if not self.active or self.busy:
            return
        self.busy = True
        try:
            widgets = QApplication.instance().allWidgets()
            for widget in widgets:
                if isinstance(widget, _BackgroundCanvas):
                    continue
                window = widget.window()
                popup = isinstance(window, QMenu) or window.windowType() == Qt.WindowType.Popup
                if not isinstance(window, (QMainWindow, QDialog)) and not popup:
                    continue
                if not popup and window not in self.canvases:
                    canvas = _BackgroundCanvas(self, window)
                    self.canvases[window] = canvas
                    canvas.show()
                    canvas.lower()
                current = widget.styleSheet()
                saved = self.styles.get(widget)
                if saved is None or current != saved[1]:
                    original = current
                else:
                    original = saved[0]
                transformed = self._themed_style(original)
                if widget is window:
                    if transformed.strip() and '{' not in transformed:
                        transformed = f'{widget.metaObject().className()} {{ {transformed} }}'
                    base = (
                        f"QWidget {{ background: transparent; color: {self.colors['text']}; }}"
                        'QLineEdit, QAbstractSpinBox, QComboBox, QPushButton, QToolButton, '
                        'QAbstractItemView, QTextEdit, QHeaderView::section {'
                        f" background: transparent; border: 1px solid {self.colors['outline']}; border-radius: 0; }}"
                    )
                    transformed = base + transformed
                    # Top-level backgrounds must not cover the media layer.
                    transformed += (
                        'QMainWindow, QDialog { background: transparent; }'
                        'QCheckBox::indicator:checked, QRadioButton::indicator:checked {'
                        ' background: #4F7FE0; }'
                        f"QToolTip {{ background: {self.colors['tint']};"
                        f" color: {self.colors['text']};"
                        f" border: 1px solid {self.colors['outline']}; padding: 4px 6px; }}"
                    )
                    if isinstance(window, QMenu):
                        # QMenu paints action text itself. A child canvas covers that text.
                        transformed += (
                            f"QMenu {{ background: {self.colors['tint']}; color: {self.colors['text']};"
                            f" border: 1px solid {self.colors['outline']}; }}"
                            f"QMenu::item {{ background: transparent; color: {self.colors['text']}; }}"
                            f"QMenu::item:selected {{ background: {self.colors['outline']}; }}"
                            f"QMenu::item:disabled {{ color: {self.colors['muted']}; }}"
                        )
                # Local widget rules must win over styles inherited from parent frames.
                if not isinstance(widget, QMenu):
                    if transformed.strip() and '{' not in transformed:
                        transformed = f'{widget.metaObject().className()} {{ {transformed} }}'
                    transformed += f'{widget.metaObject().className()} {{ background: transparent; }}'
                if isinstance(widget, QLabel):
                    transformed += 'QLabel { border: none; background: transparent; }'
                if isinstance(widget, QLineEdit) and isinstance(widget.parentWidget(),
                                                               (QComboBox, QSpinBox, QDoubleSpinBox)):
                    # Composite controls own the border, padding, and height of their editor.
                    transformed += ('QLineEdit { border: 0; padding: 0; margin: 0;'
                                    ' min-height: 0; min-width: 0; background: transparent; }')
                if widget.objectName() == 'navTab':
                    transformed += (
                        'QPushButton#navTab { background: transparent; border: none;'
                        ' border-left: 2px solid transparent; }'
                        f"QPushButton#navTab:checked {{ border-left: 2px solid {self.colors['text']};"
                        f" color: {self.colors['text']}; font-weight: 700; }}"
                        f"QPushButton#navTab:hover {{ color: {self.colors['text']}; }}"
                    )
                if popup:
                    transformed += (
                        f"QWidget {{ background: {self.colors['tint']}; color: {self.colors['text']}; }}"
                        f"QAbstractItemView::item:selected, QMenu::item:selected {{ background: {self.colors['outline']}; }}"
                    )
                self.styles[widget] = (original, transformed)
                if current != transformed:
                    widget.setStyleSheet(transformed)
                if widget is window and window in self.canvases:
                    self.canvases[window].lower()
            visible = any(isValid(window) and window.isVisible() and not window.isMinimized()
                          for window in self.canvases)
            if self.movie.fileName():
                self.movie.setPaused(not visible)
            if not self.player.source().isEmpty():
                if visible:
                    self.player.play()
                else:
                    self.player.pause()
        finally:
            self.busy = False

    def eventFilter(self, obj, event):
        if not self.active or self.busy or isinstance(obj, _BackgroundCanvas):
            return False
        if isinstance(obj, QWidget):
            kind = event.type()
            if kind == QEvent.Type.Resize and obj in self.canvases:
                self.canvases[obj].setGeometry(obj.rect())
            elif kind in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.StyleChange,
                          QEvent.Type.Polish, QEvent.Type.WindowStateChange,
                          QEvent.Type.Move, QEvent.Type.Wheel):
                self.refresh_timer.start(0)
                for canvas in self.canvases.values():
                    if isValid(canvas):
                        canvas.update()
        return False

    def stop(self):
        self.active = False
        self.refresh_timer.stop()
        self.frame_timer.stop()
        self.movie.stop()
        self.movie.setFileName('')
        self.player.stop()
        self.player.setSource(QUrl())
        for widget, (original, transformed) in list(self.styles.items()):
            try:
                if widget.styleSheet() == transformed:
                    widget.setStyleSheet(original)
            except RuntimeError:
                pass
        self.styles.clear()
        for canvas in list(self.canvases.values()):
            try:
                canvas.hide()
                canvas.deleteLater()
            except RuntimeError:
                pass
        self.canvases.clear()
        self.frame = QImage()
        self.display_frame = QImage()


class _PrivateServerManagerDialog(QDialog):
    loaded = Signal(int, object)
    progress = Signal(int, object)
    link_ready = Signal(int, str, object)
    apply_server = Signal(str, str)

    def __init__(self, manager, selected, parent):
        super().__init__(parent)
        self.manager = manager
        self._cancel = None
        self._link_cancel = None
        self._pending_action = ''
        self._generation = 0
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle('Private Server Manager')
        self.setWindowIcon(parent.windowIcon())
        self.resize(680, 420)
        self.setMinimumSize(520, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        row = QHBoxLayout()
        row.addWidget(QLabel('Account'))
        self.account = QComboBox()
        self.account.addItems(list(manager.accounts))
        if selected:
            self.account.setCurrentText(selected)
        row.addWidget(self.account, 1)
        row.addWidget(QLabel('Place ID'))
        self.place = QLineEdit()
        self.place.setPlaceholderText('Optional')
        row.addWidget(self.place, 1)
        self.refresh = QPushButton('Refresh')
        self.refresh.clicked.connect(self._load)
        row.addWidget(self.refresh)
        layout.addLayout(row)
        self.list = QTreeWidget()
        self.list.setHeaderLabels(['Game', 'Server Name', 'Status'])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.list, 1)
        self.status = QLabel('')
        self.status.setStyleSheet(f'color: {MUTED}; background: transparent;')
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.copy = QPushButton('Copy Link')
        self.copy.clicked.connect(self._copy)
        self.apply = QPushButton('Apply to Field')
        self.apply.clicked.connect(self._apply)
        buttons.addWidget(self.copy)
        buttons.addWidget(self.apply)
        buttons.addStretch(1)
        close = QPushButton('Close')
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.loaded.connect(self._on_loaded)
        self.progress.connect(self._on_progress)
        self.link_ready.connect(self._on_link_ready)
        self.account.currentIndexChanged.connect(self._load)
        self.place.returnPressed.connect(self._load)
        self.place.textChanged.connect(self._invalidate)
        self._selection_changed()
        QTimer.singleShot(0, self._load)

    def _invalidate(self):
        self._generation += 1
        if self._cancel:
            self._cancel.set()
        if self._link_cancel:
            self._link_cancel.set()
            self._link_cancel = None
        self._pending_action = ''
        self.list.clear()
        self._row_ids = set()
        self.refresh.setEnabled(True)
        self.status.setText('Press Refresh to load servers.')
        self._selection_changed()

    def _load(self):
        self._invalidate()
        username = self.account.currentText()
        if not username:
            self.status.setText('No saved accounts.')
            return
        generation = self._generation
        self.refresh.setEnabled(False)
        self.status.setText('Loading private servers...')
        self._cancel = private_servers_mod.start_load(
            self.manager, username, self.place.text().strip(),
            lambda result: self.loaded.emit(generation, result),
            lambda rows: self.progress.emit(generation, rows),
        )

    def _on_progress(self, generation, rows):
        if generation != self._generation:
            return
        self._append_rows(rows)
        self.status.setText(f'{self.list.topLevelItemCount()} private server(s). Loading...')

    def _on_loaded(self, generation, result):
        if generation != self._generation:
            return
        self.refresh.setEnabled(True)
        if not result:
            self.status.setText('Could not load private servers.')
            self.parentWidget()._show_operation_error(result)
            return
        self._append_rows(result.data)
        self.status.setText(f'{len(result.data)} private server(s).' if result.data else 'No owned private servers found.')

    def _append_rows(self, rows):
        for row in rows:
            row_id = row.get('id') or row['link']
            if row_id in self._row_ids:
                continue
            self._row_ids.add(row_id)
            item = QTreeWidgetItem([row['game'], row['name'], row['status']])
            item.setData(0, Qt.ItemDataRole.UserRole, row['link'])
            item.setData(0, int(Qt.ItemDataRole.UserRole) + 1, dict(row))
            if not row['link']:
                item.setToolTip(0, 'Roblox did not provide a join link for this server.')
            self.list.addTopLevelItem(item)
        if not self.list.currentItem() and self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self._selection_changed()

    def _selected_link(self):
        item = self.list.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item else ''

    def _selected_row(self):
        item = self.list.currentItem()
        return item.data(0, int(Qt.ItemDataRole.UserRole) + 1) if item else None

    def _selection_changed(self):
        enabled = self.list.currentItem() is not None and not self._pending_action
        self.copy.setEnabled(enabled)
        self.apply.setEnabled(enabled)
        reason = ''
        if enabled and not self._selected_link():
            reason = 'This server needs a new join link.'
        self.copy.setToolTip(reason)
        self.apply.setToolTip(reason)

    def _copy(self):
        self._use_link('copy')

    def _apply(self):
        self._use_link('apply')

    def _use_link(self, action):
        link = self._selected_link()
        row = self._selected_row() or {}
        if link:
            self._finish_action(action, str(row.get('place_id', '')), link)
            return
        if not row or self._pending_action:
            return
        reply = QMessageBox.question(
            self,
            'Generate Private Server Link',
            'This server has no join link. Generate a new join code?\n\n'
            'This replaces the server\'s current join code on Roblox.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._pending_action = action
        self._selection_changed()
        self.status.setText('Generating private server link...')
        generation = self._generation
        server_id = str(row.get('id', ''))
        self._link_cancel = private_servers_mod.start_generate_link(
            self.manager,
            self.account.currentText(),
            server_id,
            str(row.get('place_id', '')),
            lambda result: self.link_ready.emit(generation, server_id, result),
        )

    def _on_link_ready(self, generation, server_id, result):
        if generation != self._generation:
            return
        action = self._pending_action
        self._pending_action = ''
        self._link_cancel = None
        if not result:
            self.status.setText('Could not generate private server link.')
            self._selection_changed()
            self.parentWidget()._show_operation_error(result)
            return
        link = str(result.data or '')
        place_id = ''
        for index in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(index)
            row = item.data(0, int(Qt.ItemDataRole.UserRole) + 1) or {}
            if str(row.get('id', '')) == server_id:
                place_id = str(row.get('place_id', ''))
                row['link'] = link
                item.setData(0, Qt.ItemDataRole.UserRole, link)
                item.setData(0, int(Qt.ItemDataRole.UserRole) + 1, row)
                break
        self._selection_changed()
        self._finish_action(action, place_id, link)

    def _finish_action(self, action, place_id, link):
        if action == 'copy':
            QApplication.clipboard().setText(link)
            self.status.setText('Link copied.')
        elif action == 'apply':
            self.apply_server.emit(place_id, link)
            self.accept()

    def done(self, result):
        self._generation += 1
        if self._cancel:
            self._cancel.set()
        if self._link_cancel:
            self._link_cancel.set()
        super().done(result)


_dwmapi = ctypes.WinDLL("dwmapi")


class _ThumbProps(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD), ("dest", wintypes.RECT), ("source", wintypes.RECT),
        ("opacity", ctypes.c_ubyte), ("visible", wintypes.BOOL), ("client_only", wintypes.BOOL),
    ]


_dwmapi.DwmRegisterThumbnail.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.POINTER(wintypes.HANDLE)]
_dwmapi.DwmUnregisterThumbnail.argtypes = [wintypes.HANDLE]
_dwmapi.DwmUpdateThumbnailProperties.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ThumbProps)]
_DWM_TNP_DEST, _DWM_TNP_OPACITY, _DWM_TNP_VISIBLE, _DWM_TNP_CLIENT_ONLY = 0x1, 0x4, 0x8, 0x10


class _DwmThumbnail:
    """A live picture of a client window, composited by Windows straight into ours (what the
    taskbar previews use): nothing is copied or read from the client. A minimized or hidden
    client has no picture."""

    def __init__(self):
        self.handle = None
        self.dest = 0
        self.source = 0

    def bind(self, dest: int, source: int) -> bool:
        if self.handle is not None and (dest, source) == (self.dest, self.source):
            return True
        self.release()
        handle = wintypes.HANDLE()
        if _dwmapi.DwmRegisterThumbnail(dest, source, ctypes.byref(handle)) != 0:
            return False
        self.handle, self.dest, self.source = handle, dest, source
        return True

    def show(self, left: int, top: int, width: int, height: int) -> None:
        if self.handle is None:
            return
        try:
            _, _, source_w, source_h = win32gui.GetClientRect(self.source)
        except Exception:
            source_w = source_h = 0
        if source_w <= 0 or source_h <= 0:
            self.hide()
            return
        scale = min(width / source_w, height / source_h)
        w, h = max(1, int(source_w * scale)), max(1, int(source_h * scale))
        x, y = left + (width - w) // 2, top + (height - h) // 2
        props = _ThumbProps(
            _DWM_TNP_DEST | _DWM_TNP_OPACITY | _DWM_TNP_VISIBLE | _DWM_TNP_CLIENT_ONLY,
            wintypes.RECT(x, y, x + w, y + h), wintypes.RECT(), 255, True, True,
        )
        _dwmapi.DwmUpdateThumbnailProperties(self.handle, ctypes.byref(props))

    def hide(self) -> None:
        if self.handle is not None:
            props = _ThumbProps(_DWM_TNP_VISIBLE, wintypes.RECT(), wintypes.RECT(), 255, False, True)
            _dwmapi.DwmUpdateThumbnailProperties(self.handle, ctypes.byref(props))

    def release(self) -> None:
        if self.handle is not None:
            _dwmapi.DwmUnregisterThumbnail(self.handle)
        self.handle = None
        self.dest = self.source = 0


_WM_WTSSESSION_CHANGE = 0x02B1
_WTS_SESSION_LOCK = 7
_WTS_SESSION_UNLOCK = 8


def _session_change(message) -> int:
    """The WTS_SESSION_* code of a WM_WTSSESSION_CHANGE message, else 0."""
    try:
        native = wintypes.MSG.from_address(int(message))
        return int(native.wParam) if native.message == _WM_WTSSESSION_CHANGE else 0
    except Exception:
        return 0


def _clock(seconds: float) -> str:
    """A countdown: 4:05, or 1:02:09 past an hour."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


def _short_duration(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"


class _ClientCard(QFrame):
    """One running client on the Clients page: its live picture and what it is doing.
    What it shows, and how big, comes from the Clients view (utils/client_view)."""

    menu_requested = Signal(object, QPoint)  # (client key, global position)
    focus_requested = Signal(object)
    selection_changed = Signal(object, bool)

    _STATE_COLORS = {"in game": SUCCESS, "joining": WARN, "starting": WARN, "teleporting": WARN,
                     "disconnected": DANGER}

    def __init__(self, key: tuple[int, float], size: str = "medium", parent=None):
        super().__init__(parent)
        self.key = key
        self.snapshot: dict = {}
        self.thumbnail = _DwmThumbnail()
        self.setObjectName("clientCard")
        self.setProperty("tone", "")
        self.setProperty("picked", False)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.menu_requested.emit(self.key, self.mapToGlobal(pos))
        )
        self._selecting = False
        self._hovered = False
        self._placeholder = None      # (reason, size, avatar key) last drawn
        self._avatar_big: QPixmap | None = None
        self._avatar_key = None
        self._state_color = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 10)
        lay.setSpacing(6)
        self.preview = QLabel("")
        self.preview.setObjectName("clientPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.preview)

        top = QHBoxLayout()
        top.setContentsMargins(2, 0, 0, 0)
        top.setSpacing(7)
        self.select_chk = QCheckBox()
        self.select_chk.setToolTip("Select for actions on several clients (or Ctrl+click the card)")
        self.select_chk.toggled.connect(self._on_checked)
        top.addWidget(self.select_chk)
        self.avatar_lbl = QLabel()
        self.avatar_lbl.setFixedSize(22, 22)
        top.addWidget(self.avatar_lbl)
        self.name_lbl = QLabel("")
        self.name_lbl.setObjectName("accountName")
        self.name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        top.addWidget(self.name_lbl, 1)
        self.menu_btn = QToolButton()
        self.menu_btn.setText("⋯")
        self.menu_btn.setAutoRaise(True)
        self.menu_btn.setToolTip("Actions")
        self.menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_btn.clicked.connect(
            lambda: self.menu_requested.emit(
                self.key, self.menu_btn.mapToGlobal(QPoint(0, self.menu_btn.height()))
            )
        )
        top.addWidget(self.menu_btn)
        lay.addLayout(top)

        line = QHBoxLayout()
        line.setContentsMargins(2, 0, 0, 0)
        line.setSpacing(8)
        self.state_lbl = QLabel("")
        self.state_lbl.setTextFormat(Qt.TextFormat.PlainText)
        line.addWidget(self.state_lbl)
        self.game_lbl = QLabel("")
        self.game_lbl.setObjectName("fieldLabel")
        self.game_lbl.setTextFormat(Qt.TextFormat.PlainText)
        line.addWidget(self.game_lbl, 1)
        lay.addLayout(line)

        pills_host = QWidget()
        pills_host.setStyleSheet(".QWidget { background: transparent; }")
        self._pills_lay = client_view_mod.FlowLayout(pills_host, spacing=4)
        self._pills: dict[str, QLabel] = {}
        for name in ("uptime", "fps", "cpu", "ram", "rejoins", "limits"):
            pill = QLabel("")
            pill.setObjectName("clientPill")
            pill.hide()
            self._pills_lay.addWidget(pill)
            self._pills[name] = pill
        lay.addWidget(pills_host)

        self.countdown_lbl = QLabel("")
        self.countdown_lbl.setStyleSheet(f"color: {ACCENT_TEXT}; font-size: 11px; padding-left: 2px;")
        self.countdown_lbl.setVisible(False)
        lay.addWidget(self.countdown_lbl)
        self.set_size(size)
        self._sync_check()

    # size and selection

    def set_size(self, size: str) -> None:
        width, height = client_view_mod.SIZES.get(size, client_view_mod.SIZES["medium"])
        if self.preview.width() == width and self.preview.height() == height:
            return
        self.preview.setFixedSize(width, height)
        self.setFixedWidth(width + 16)
        self._placeholder = None

    @property
    def card_width(self) -> int:
        return self.preview.width() + 16

    def set_selecting(self, on: bool) -> None:
        if on != self._selecting:
            self._selecting = on
            self._sync_check()

    def _on_checked(self, on: bool) -> None:
        self._restyle(picked=on)
        self._sync_check()
        self.selection_changed.emit(self.key, on)

    def _sync_check(self) -> None:
        # The tick box shows on hover, while several are being picked, or when ticked.
        self.select_chk.setVisible(self._hovered or self._selecting or self.select_chk.isChecked())

    def _restyle(self, tone: str | None = None, picked: bool | None = None) -> None:
        changed = False
        if tone is not None and tone != self.property("tone"):
            self.setProperty("tone", tone)
            changed = True
        if picked is not None and picked != self.property("picked"):
            self.setProperty("picked", picked)
            changed = True
        if changed:
            self.style().unpolish(self)
            self.style().polish(self)

    def enterEvent(self, event):
        self._hovered = True
        self._sync_check()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._sync_check()
        super().leaveEvent(event)

    def set_countdown(self, text: str) -> None:
        if text != self.countdown_lbl.text():
            self.countdown_lbl.setText(text)
        self.countdown_lbl.setVisible(bool(text) and self._show_countdown)

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.select_chk.toggle()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.focus_requested.emit(self.key)
        super().mouseDoubleClickEvent(event)

    # content

    _show_countdown = True

    def _pill(self, name: str, text: str, color: str = "") -> None:
        pill = self._pills[name]
        if text != pill.text():
            pill.setText(text)
        style = f"color: {color};" if color else ""
        if style != pill.styleSheet():
            pill.setStyleSheet(style)
        if pill.isHidden() == bool(text):
            pill.setVisible(bool(text))

    def update_from(self, snapshot: dict, game_name: str, limits: dict, view: dict,
                    avatar: QPixmap | None = None, avatar_big: QPixmap | None = None,
                    rejoins: int = 0) -> None:
        self.snapshot = snapshot
        show = view["show"]
        self.set_size(view["size"])
        name = snapshot.get("username") or f"PID {snapshot.get('pid')}"
        self.name_lbl.setText(name if show["account"] else f"PID {snapshot.get('pid')}")
        self.name_lbl.setToolTip(name)
        has_avatar = show["avatar"] and avatar is not None and not avatar.isNull()
        if has_avatar and avatar.cacheKey() != self._avatar_key:
            self._avatar_key = avatar.cacheKey()
            self.avatar_lbl.setPixmap(avatar)
        self.avatar_lbl.setVisible(has_avatar)
        self._avatar_big = avatar_big if show["avatar"] else None

        hung = bool(snapshot.get("hung"))
        state = "not responding" if hung else snapshot.get("state", "")
        color = DANGER if hung else self._STATE_COLORS.get(snapshot.get("state", ""), MUTED)
        self.state_lbl.setText(f"● {state}" if state else "")
        if color != self._state_color:
            self._state_color = color
            self.state_lbl.setStyleSheet(f"color: {color}; font-size: 11px;")
        reason = snapshot.get("reason_plain") or snapshot.get("reason") or ""
        self.state_lbl.setToolTip(reason)
        self._restyle(tone="bad" if client_view_mod.is_trouble(snapshot) else "")

        place = str(snapshot.get("place_id") or "")
        game = game_name or (f"Place {place}" if place else "Not in a game yet")
        if state == "disconnected" and snapshot.get("reason_plain"):
            game = snapshot["reason_plain"][:1].upper() + snapshot["reason_plain"][1:]
        width = self.preview.width() - self.state_lbl.fontMetrics().horizontalAdvance(self.state_lbl.text()) - 16
        self.game_lbl.setText(self.game_lbl.fontMetrics().elidedText(game, Qt.TextElideMode.ElideRight, width))
        self.game_lbl.setToolTip(game)
        self.game_lbl.setVisible(show["game"])

        self._pill("uptime", _short_duration(snapshot.get("uptime", 0)) if show["uptime"] else "")
        fps = snapshot.get("fps")
        fps_color = (DANGER if fps < 20 else WARN if fps < 40 else "") if fps else ""
        self._pill("fps", f"{fps:.0f} FPS" if fps and show["fps"] else "", fps_color)
        cpu = float(snapshot.get("cpu_percent", 0) or 0)
        self._pill("cpu", f"CPU {cpu:.0f}%" if show["cpu"] else "", WARN if cpu >= 50 else "")
        self._pill("ram", f"{snapshot.get('rss_mb', 0) / 1024:.1f} GB" if show["ram"] else "")
        self._pill("rejoins", f"↻ {rejoins}" if show["rejoins"] and rejoins else "")
        self._pills["rejoins"].setToolTip("Rejoins in the last 24 hours")
        tags = []
        if limits.get("placement") == "fast":
            tags.append("fast cores")
        elif limits.get("placement") == "background":
            tags.append("background cores")
        if limits.get("cpu_cap"):
            tags.append(f"cap {limits['cpu_cap']}%")
        if limits.get("efficiency"):
            tags.append("eco")
        self._pill("limits", " · ".join(tags) if show["limits"] else "", ACCENT_TEXT)
        if fps and show["fps"]:
            self._pills["fps"].setToolTip(f"1% low {snapshot.get('fps_low', 0):.0f} FPS")
        self._show_countdown = show["countdown"]
        self.countdown_lbl.setVisible(bool(self.countdown_lbl.text()) and self._show_countdown)

    def set_placeholder(self, reason: str) -> None:
        """What the preview shows without a live picture: the avatar and why."""
        big = self._avatar_big
        key = (reason, self.preview.width(), big.cacheKey() if big is not None else 0)
        if key == self._placeholder:
            return
        self._placeholder = key
        if not reason:
            self.preview.clear()
            return
        width, height = self.preview.width(), self.preview.height()
        ratio = self.devicePixelRatioF()
        canvas = QPixmap(int(width * ratio), int(height * ratio))
        canvas.setDevicePixelRatio(ratio)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        size = 44 if height >= 140 else 34
        top = height // 2 - size // 2 - 10
        if self._avatar_big is not None and not self._avatar_big.isNull():
            painter.setOpacity(0.55)
            painter.drawPixmap(QRect(width // 2 - size // 2, top, size, size), self._avatar_big)
            painter.setOpacity(1.0)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(SELECT))
            painter.drawEllipse(QRect(width // 2 - size // 2, top, size, size))
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(FAINT))
        painter.drawText(QRect(0, top + size + 8, width, 18), Qt.AlignmentFlag.AlignHCenter, reason)
        painter.end()
        self.preview.setPixmap(canvas)

    def preview_rect(self) -> tuple[int, int, int, int] | None:
        """Where the picture goes, in the top-level window's physical pixels."""
        window = self.preview.window()
        if window is None:
            return None
        origin = self.preview.mapTo(window, QPoint(0, 0))
        ratio = window.devicePixelRatioF()
        return (
            int(origin.x() * ratio), int(origin.y() * ratio),
            int(self.preview.width() * ratio), int(self.preview.height() * ratio),
        )


class _LayoutMap(QWidget):
    """The monitors in miniature, with three kinds of box on them:

    - running clients (solid): drag to move the real window, drag the corner to resize it;
    - planned spots (paper outline): where an account's client will open, even before it
      runs; drag and resize them the same way to plan a layout ahead of time;
    - previews (dashed, numbered, not draggable): where an automatic grid would put clients.

    Edges snap to the screen edges and to each other. Click a box to select it."""

    window_moved = Signal(int, str, tuple)  # hwnd, username, frame (x, y, width, height)
    slot_moved = Signal(str, tuple)  # account key, frame
    slot_removed = Signal(str)  # account key
    selection_changed = Signal(str)  # account key, or "" (also "#<hwnd>" for an unnamed client)

    HANDLE = 10  # map px around a box's bottom-right corner that resize instead of move
    SNAP = 7  # map px within which edges snap together
    MIN_W, MIN_H = 200, 150  # screen px; Roblox still lays out properly down to ~260x200

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(220)
        self.setMouseTracking(True)
        self._monitors: list[tuple[tuple, tuple]] = []  # (full, work), each (l, t, r, b)
        self._boxes: list[dict] = []  # kind, key, hwnd, name, rect, state
        self._ghosts: list[tuple] = []
        self._drag: dict | None = None
        self._selected = ""
        self._view = -1  # monitor index to fill the map with; -1: all of them
        self._scale = 1.0
        self._dx = self._dy = 0.0

    # ----- state -----

    def set_view(self, index: int) -> None:
        self._view = int(index)
        self.update()

    def set_state(self, monitors, windows, slots, names=None, ghosts=()) -> None:
        """windows: running clients (hwnd, name, rect, state); slots: key -> rect of planned
        spots; names: key -> how to show it; ghosts: preview rects."""
        names = names or {}
        self._monitors = list(monitors)
        boxes = []
        running_keys = set()
        for window in windows:
            key = str(window.get("key") or "")
            if key:
                running_keys.add(key)
            boxes.append({
                "kind": "window", "key": key or f"#{window['hwnd']}", "hwnd": int(window["hwnd"]),
                "name": window.get("name") or "?", "rect": tuple(window["rect"]),
                "state": window.get("state", "normal"),
            })
        for key, rect in (slots or {}).items():
            boxes.insert(0, {
                "kind": "slot", "key": key, "hwnd": 0, "name": names.get(key, key),
                "rect": tuple(rect), "state": "planned",
                "running": key in running_keys,
            })
        if self._drag is not None:
            dragged = self._drag["id"]
            live = [b for b in self._boxes if self._id(b) == dragged]
            boxes = [b for b in boxes if self._id(b) != dragged] + live
        self._boxes = boxes
        self._ghosts = list(ghosts or ())
        self.update()

    def selected(self) -> str:
        return self._selected

    def select(self, key: str) -> None:
        if key != self._selected:
            self._selected = key
            self.update()
            self.selection_changed.emit(key)

    def rect_of(self, key: str):
        """The rect shown for `key`: its planned spot if it has one, else its window."""
        best = None
        for box in self._boxes:
            if box["key"] == key:
                if box["kind"] == "slot":
                    return box["rect"]
                best = best or box["rect"]
        return best

    @staticmethod
    def _id(box) -> tuple:
        return (box["kind"], box["key"], box["hwnd"])

    # ----- geometry -----

    def _fit(self) -> None:
        if not self._monitors:
            return
        shown = self._monitors
        if 0 <= self._view < len(self._monitors):
            shown = [self._monitors[self._view]]
        left = min(m[0][0] for m in shown)
        top = min(m[0][1] for m in shown)
        right = max(m[0][2] for m in shown)
        bottom = max(m[0][3] for m in shown)
        width, height = max(1, right - left), max(1, bottom - top)
        # Room under each screen for its caption.
        avail_w, avail_h = max(1, self.width() - 24), max(1, self.height() - 40)
        self._scale = min(avail_w / width, avail_h / height)
        self._dx = 12 + (avail_w - width * self._scale) / 2 - left * self._scale
        self._dy = 12 + (avail_h - height * self._scale) / 2 - top * self._scale

    def _map_rect(self, x, y, w, h) -> QRectF:
        s = self._scale
        return QRectF(self._dx + x * s, self._dy + y * s, w * s, h * s)

    def _draggable(self, box) -> bool:
        if box["kind"] == "slot":
            # A running account's spot is moved through its window.
            return not box.get("running")
        return box.get("state") != "minimized"

    def _hit(self, pos) -> tuple[dict | None, str]:
        for box in reversed(self._boxes):
            if not self._draggable(box):
                continue
            mapped = self._map_rect(*box["rect"])
            if not mapped.adjusted(-2, -2, 2, 2).contains(pos):
                continue
            corner = mapped.bottomRight()
            near = abs(pos.x() - corner.x()) <= self.HANDLE and abs(pos.y() - corner.y()) <= self.HANDLE
            return box, ("size" if near else "move")
        return None, ""

    def _snap_edges(self, moving: tuple) -> tuple[list[int], list[int]]:
        xs, ys = [], []
        for _full, work in self._monitors:
            xs += [work[0], work[2]]
            ys += [work[1], work[3]]
        for box in self._boxes:
            if self._id(box) == moving or box.get("state") == "minimized":
                continue
            x, y, w, h = box["rect"]
            xs += [x, x + w]
            ys += [y, y + h]
        return xs, ys

    @staticmethod
    def _nearest(value: float, edges: list[int], limit: float) -> float | None:
        best = None
        for edge in edges:
            if abs(edge - value) <= limit and (best is None or abs(edge - value) < abs(best - value)):
                best = edge
        return best

    # ----- painting -----

    def paintEvent(self, _event) -> None:
        self._fit()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self._monitors:
            painter.setPen(QColor(MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No monitors found")
            return
        small = painter.font()
        small.setPointSizeF(7.5)
        for index, (full, work) in enumerate(self._monitors):
            if 0 <= self._view < len(self._monitors) and index != self._view:
                continue
            box = self._map_rect(full[0], full[1], full[2] - full[0], full[3] - full[1])
            painter.setPen(QColor(LINE_STRONG))
            painter.setBrush(QColor(BG))
            painter.drawRoundedRect(box, 5, 5)
            # The taskbar strip, so the work area reads at a glance.
            taskbar = QColor(HOVER)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(taskbar)
            if work[3] < full[3]:
                painter.drawRect(self._map_rect(full[0], work[3], full[2] - full[0], full[3] - work[3]))
            painter.setPen(QColor(FAINT))
            painter.setFont(small)
            painter.drawText(
                QRectF(box.left(), box.bottom() + 4, box.width(), 14),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                f"Screen {index + 1}  ·  {full[2] - full[0]}×{full[3] - full[1]}"
                + ("  ·  primary" if index == 0 else ""),
            )

        for number, rect in enumerate(self._ghosts, 1):
            pen = painter.pen()
            pen.setColor(QColor(FAINT))
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.setBrush(QColor(255, 255, 255, 8))
            mapped = self._map_rect(*rect)
            painter.drawRect(mapped)
            painter.setFont(small)
            painter.drawText(mapped, Qt.AlignmentFlag.AlignCenter, str(number))

        font = painter.font()
        font.setPointSizeF(8)
        font.setBold(True)
        metrics = QFontMetrics(font)
        paper = QColor(PAPER)
        cobalt = QColor(FG_ACCENT)
        for box in self._boxes:
            mapped = self._map_rect(*box["rect"])
            dragging = self._drag is not None and self._drag["id"] == self._id(box)
            chosen = box["key"] == self._selected and box["key"]
            pen = painter.pen()
            if box["kind"] == "slot":
                # Planned spot: paper outline. A running account's spot is only a faint
                # dashed reminder behind its window.
                fill = QColor(paper)
                fill.setAlpha(46 if dragging else (12 if box.get("running") else 26))
                line = QColor(paper)
                line.setAlpha(110 if box.get("running") else 210)
                pen.setStyle(Qt.PenStyle.DashLine if box.get("running") else Qt.PenStyle.SolidLine)
                pen.setColor(line)
                pen.setWidthF(1.6 if chosen or dragging else 1.0)
            else:
                minimized = box.get("state") == "minimized"
                fill = QColor(cobalt)
                fill.setAlpha(150 if dragging else (35 if minimized else 90))
                pen.setStyle(Qt.PenStyle.DotLine if minimized else Qt.PenStyle.SolidLine)
                pen.setColor(QColor(PAPER if chosen else (ACCENT_HOVER if dragging else FG_ACCENT)))
                pen.setWidthF(1.6 if chosen or dragging else 1.0)
            painter.setPen(pen)
            painter.setBrush(fill)
            painter.drawRoundedRect(mapped, 3, 3)
            if box["kind"] == "slot" and box.get("running"):
                continue
            if mapped.width() > 24 and mapped.height() > 12:
                painter.setFont(font)
                painter.setPen(QColor(TEXT))
                label = box.get("name") or "?"
                if dragging:
                    label = f"{box['rect'][2]}×{box['rect'][3]}"
                elif box["kind"] == "slot":
                    label = f"{label}"
                painter.drawText(
                    mapped.adjusted(4, 1, -4, -1),
                    Qt.AlignmentFlag.AlignCenter,
                    metrics.elidedText(label, Qt.TextElideMode.ElideRight, int(mapped.width() - 8)),
                )
                if box["kind"] == "slot" and mapped.height() > 34 and not dragging:
                    painter.setFont(small)
                    painter.setPen(QColor(MUTED))
                    painter.drawText(
                        mapped.adjusted(4, 0, -4, -3),
                        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                        "not running",
                    )
            if self._draggable(box):
                corner = mapped.bottomRight()
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(TEXT))
                painter.drawPolygon(QPolygon([
                    QPoint(int(corner.x() - 1), int(corner.y() - 6)),
                    QPoint(int(corner.x() - 1), int(corner.y() - 1)),
                    QPoint(int(corner.x() - 6), int(corner.y() - 1)),
                ]))

    # ----- mouse -----

    def mousePressEvent(self, event) -> None:
        box, mode = self._hit(event.position())
        if event.button() == Qt.MouseButton.RightButton:
            if box is not None:
                self.select(box["key"])
                self._context_menu(box, event.globalPosition().toPoint())
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if box is None:
            self.select("")
            return
        self.select(box["key"])
        self._drag = {
            "id": self._id(box),
            "kind": box["kind"],
            "key": box["key"],
            "hwnd": box["hwnd"],
            "name": box.get("name", ""),
            "mode": mode,
            "start": event.position(),
            "origin": tuple(box["rect"]),
        }
        self._boxes = [b for b in self._boxes if b is not box] + [box]
        self.update()

    def _context_menu(self, box, global_pos) -> None:
        has_spot = any(b["kind"] == "slot" and b["key"] == box["key"] for b in self._boxes)
        if not has_spot:
            return
        menu = QMenu(self)
        remove = menu.addAction("Remove This Spot")
        chosen = menu.exec(global_pos)
        menu.deleteLater()
        if chosen == remove:
            self.slot_removed.emit(box["key"])

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        if self._drag is None:
            box, mode = self._hit(pos)
            self.setCursor(
                Qt.CursorShape.SizeFDiagCursor if mode == "size"
                else Qt.CursorShape.OpenHandCursor if mode == "move"
                else Qt.CursorShape.ArrowCursor
            )
            if box is not None:
                x, y, w, h = box["rect"]
                kind = "planned spot" if box["kind"] == "slot" else "running client"
                self.setToolTip(f"{box.get('name')}  ·  {kind}\n{w}×{h} at {x}, {y}\nRight-click for options")
            else:
                self.setToolTip("")
            return
        drag = self._drag
        s = max(self._scale, 1e-6)
        dx = (pos.x() - drag["start"].x()) / s
        dy = (pos.y() - drag["start"].y()) / s
        x, y, w, h = drag["origin"]
        xs, ys = self._snap_edges(drag["id"])
        limit = self.SNAP / s
        if drag["mode"] == "move":
            x, y = x + dx, y + dy
            for edge_x in (x, x + w):
                snapped = self._nearest(edge_x, xs, limit)
                if snapped is not None:
                    x += snapped - edge_x
                    break
            for edge_y in (y, y + h):
                snapped = self._nearest(edge_y, ys, limit)
                if snapped is not None:
                    y += snapped - edge_y
                    break
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            w, h = max(self.MIN_W, w + dx), max(self.MIN_H, h + dy)
            snapped = self._nearest(x + w, xs, limit)
            if snapped is not None and snapped - x >= self.MIN_W:
                w = snapped - x
            snapped = self._nearest(y + h, ys, limit)
            if snapped is not None and snapped - y >= self.MIN_H:
                h = snapped - y
        rect = (int(round(x)), int(round(y)), int(round(w)), int(round(h)))
        for box in self._boxes:
            if self._id(box) == drag["id"]:
                box["rect"] = rect
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        drag, self._drag = self._drag, None
        if drag is None or event.button() != Qt.MouseButton.LeftButton:
            return
        rect = next((tuple(b["rect"]) for b in self._boxes if self._id(b) == drag["id"]), None)
        self.update()
        if not rect or rect == drag["origin"]:
            return
        if drag["kind"] == "slot":
            self.slot_moved.emit(drag["key"], rect)
        else:
            self.window_moved.emit(drag["hwnd"], drag["name"], rect)
        self.selection_changed.emit(self._selected)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self._selected:
            if any(b["kind"] == "slot" and b["key"] == self._selected for b in self._boxes):
                self.slot_removed.emit(self._selected)
                return
        super().keyPressEvent(event)


class _DetachablePageHost(QWidget):
    def __init__(self, page_index: int, page_name: str, parent=None):
        super().__init__(parent)
        self.page_index = page_index
        self.page_name = page_name
        self._page: QWidget | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(0)
        root.addWidget(self._content, 1)

        self._placeholder = QFrame()
        self._placeholder.setStyleSheet("background: transparent; border: 0;")
        placeholder_layout = QVBoxLayout(self._placeholder)
        placeholder_layout.setContentsMargins(24, 24, 24, 24)
        placeholder_layout.setSpacing(10)
        placeholder_layout.addStretch(1)

        message = QLabel(f"{page_name} is open in another window.")
        message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        message.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        placeholder_layout.addWidget(message)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.show_button = QPushButton("Show Window")
        self.show_button.setFixedHeight(26)
        self.show_button.setStyleSheet(
            f"QPushButton {{ background: {INPUT}; border: 1px solid {LINE};"
            f" color: {TEXT}; padding: 2px 10px; border-radius: 8px; }}"
            f"QPushButton:hover {{ background: {SELECT}; }}"
        )
        button_row.addWidget(self.show_button)
        self.reattach_button = QPushButton("Reattach")
        self.reattach_button.setFixedHeight(26)
        self.reattach_button.setStyleSheet(
            f"QPushButton {{ background: {INPUT}; border: 1px solid {LINE};"
            f" color: {TEXT}; padding: 2px 10px; border-radius: 8px; }}"
            f"QPushButton:hover {{ background: {SELECT}; }}"
        )
        button_row.addWidget(self.reattach_button)
        button_row.addStretch(1)
        placeholder_layout.addLayout(button_row)
        placeholder_layout.addStretch(1)
        self._content_layout.addWidget(self._placeholder)
        self._placeholder.hide()

    def set_page(self, page: QWidget) -> None:
        if self._page is page:
            return
        if self._page is not None:
            self._content_layout.removeWidget(self._page)
        self._page = page
        page.setParent(self._content)
        margins = (10, 4, 10, 10) if page.objectName() == "card" else (0, 0, 0, 0)
        self._content_layout.setContentsMargins(*margins)
        self._content_layout.addWidget(page)
        self._placeholder.hide()

    def take_page(self) -> QWidget | None:
        page = self._page
        if page is None:
            return None
        self._content_layout.removeWidget(page)
        page.setParent(None)
        self._page = None
        self._content_layout.addWidget(self._placeholder)
        self._placeholder.show()
        return page

    def restore_page(self, page: QWidget) -> None:
        self._content_layout.removeWidget(self._placeholder)
        self.set_page(page)


class _DetachedPageWindow(QMainWindow):
    reattach_requested = Signal(int)

    def __init__(
        self,
        page_index: int,
        page_name: str,
        page: QWidget,
        icon: QIcon,
        stylesheet: str,
        parent=None,
    ):
        super().__init__(parent)
        self.page_index = page_index
        self.page_name = page_name
        self._page = page
        self._allow_close = False
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self.setWindowTitle(f"{page_name} - {APP_NAME}")
        if not icon.isNull():
            self.setWindowIcon(icon)
        self.setStyleSheet(stylesheet)
        self.resize(640, 520)
        self.setMinimumSize(480, 360)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._page_container = QWidget()
        self._page_layout = QVBoxLayout(self._page_container)
        self._page_layout.setContentsMargins(10, 10, 10, 10)
        self._page_layout.setSpacing(0)
        page.setParent(self._page_container)
        self._page_layout.addWidget(page)
        root.addWidget(self._page_container, 1)

    def release_page(self) -> QWidget | None:
        page = self._page
        if page is None:
            return None
        self._page_layout.removeWidget(page)
        page.setParent(None)
        self._page = None
        return page

    def allow_close(self) -> None:
        self._allow_close = True

    def closeEvent(self, event) -> None:
        if self._allow_close:
            super().closeEvent(event)
            return
        event.ignore()
        self.hide()
        self.reattach_requested.emit(self.page_index)

class AccountManagerUIQt(QMainWindow): # Main Window
    def __init__(self, manager, icon_path: str | None = None):
        super().__init__()
        self.manager = manager
        self.manager.set_pre_launch_hook(
            roblox_settings_mod.apply_saved_customizations
        )
        self._last_operation_error = ("", 0.0)
        self._chromium_download_active = False
        self._chromium_status_result = None
        self._roblox_settings_records: dict[str, dict] = {}
        self._roblox_settings_pending: dict[str, str] = {}
        self._roblox_settings_editor_active = False
        self._roblox_settings_loading = False
        self._roblox_settings_applying = False
        self._roblox_settings_show_load_error = False
        self._roblox_settings_config: dict[str, object] = {}
        self._roblox_settings_auto_applying = False
        self._roblox_settings_startup_reload = True
        self._tray_icon: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_exit_requested = False
        self._tray_restore_maximized = False
        self._tray_detached_states: dict[int, str] = {}
        self._shutdown_cleanup_done = False
        self._page_hosts: dict[int, _DetachablePageHost] = {}
        self._detached_windows: dict[int, _DetachedPageWindow] = {}
        self._automation_last = int(actions.get_ui_setting("automation_last_page", 1) or 1)
        if self._automation_last not in AUTOMATION_PAGES:
            self._automation_last = 1
        self._page_names = {
            0: "Home",
            1: "Auto-Rejoin",
            2: "Anti AFK",
            3: "Multi Roblox",
            4: "Settings",
            5: "Console",
            6: "About",
            8: "Games",
            9: "Clients",
            10: "Home",
        }
        self._page_subtitles = {
            0: "Your accounts, games and what's running",
            1: "Put accounts back in their servers when they drop out",
            2: "Keep every client active while you are away",
            3: "Run several Roblox clients side by side",
            4: f"Tune {APP_NAME} and Roblox to your liking",
            5: "Live log output from every feature",
            6: f"{APP_NAME} by NightHub",
            7: "Secure your saved accounts before you start",
            9: "Every running client, live: what it is doing and what it uses",
        }
        self._window_grid_hotkey_registered = False
        self._window_grid_hotkey_hwnd = 0
        self._diagnostics_heartbeat = QTimer(self)
        self._diagnostics_heartbeat.setInterval(5000)
        self._diagnostics_heartbeat.timeout.connect(diagnostics.pulse_ui)
        self._diagnostics_heartbeat.start()

        for candidate in [
            os.path.join(get_data_dir(), "icon.ico"),
            icon_path,
            get_resource_path("assets", "icon.ico"),
        ]:
            if candidate and os.path.exists(candidate):
                self._icon_path = candidate
                break
        else:
            self._icon_path = None

        self._drag_pos = QPoint()
        self._game_name_timer = QTimer(self)
        self._game_name_timer.setSingleShot(True)
        self._game_name_timer.timeout.connect(self._do_fetch_game_name)

        self._console_queue = (
            sys.stdout._console_queue
            if isinstance(sys.stdout, webhook.WebhookStdoutInterceptor)
            else collections.deque(maxlen=2000)
        )

        # Thread to Qt signal bridge
        self._bridge = _Bridge()
        self._bridge.ui_call.connect(lambda function: function())
        self._bridge.account_added.connect(self._on_add_done_main)
        self._bridge.account_creator_done.connect(self._on_account_creator_done)
        self._bridge.launch_done.connect(self._on_launch_and_refresh)
        self._bridge.avatar_ready.connect(self._on_avatar_ready)
        self._bridge.rejoin_status.connect(self._on_rejoin_status)
        self._bridge.afk_tooltip.connect(self._on_afk_tooltip_signal)
        self._bridge.mr_download_done.connect(self._update_mr_h64_status)
        self._bridge.chromium_progress.connect(self._on_chromium_progress)
        self._bridge.chromium_done.connect(self._on_chromium_done)
        self._bridge.chromium_status.connect(self._on_chromium_status)
        self._bridge.roblox_download_progress.connect(self._on_roblox_download_progress)
        self._bridge.roblox_download_done.connect(self._on_roblox_download_done)
        self._bridge.presence_update.connect(self._on_presence_update)
        self._bridge.cookie_validated.connect(self._on_cookie_validated)
        self._bridge.console_wakeup.connect(self._drain_console_queue)
        if isinstance(sys.stdout, webhook.WebhookStdoutInterceptor):
            sys.stdout.set_console_wakeup(self._bridge.console_wakeup.emit)
        self._bridge.update_available.connect(self._on_update_available)
        self._bridge.update_staged.connect(self._on_update_staged)
        self._update_check_busy = False
        self._update_staging = False
        self._update_dialog_open = False
        self._staged_update: dict | None = None
        self._staged_update_installed = False
        self._bridge.join_place_resolved.connect(self._on_join_place_resolved)
        self._bridge.recent_game_saved.connect(self._refresh_recent_games)
        self._bridge.favorite_place_resolved.connect(self._on_favorite_place_resolved)
        self._bridge.headless_update.connect(self._on_headless_update)
        self._bridge.headless_avatar_ready.connect(self._on_headless_avatar_ready)
        self._bridge.roblox_settings_loaded.connect(self._on_roblox_settings_loaded)
        self._bridge.roblox_settings_applied.connect(self._on_roblox_settings_applied)
        self._bridge.roblox_settings_auto_applied.connect(
            self._on_roblox_settings_auto_applied
        )
        self._bridge.charts_loaded.connect(self._on_charts_loaded)
        self._bridge.chart_icon_ready.connect(self._on_chart_icon_ready)
        self._bridge.link_resolved.connect(self._on_link_resolved)

        # Charts tab
        self._charts_sorts: list[dict] = []
        self._charts_loaded_at = 0.0
        self._charts_request = 0
        self._charts_search_request = 0
        self._charts_loading_sorts = False
        self._charts_game: dict | None = None
        self._chart_icons: dict[str, tuple[QPixmap, QPixmap]] = {}

        # Account Activity Monitor
        self._presence_mod = presence_mod
        self._presence_scanner = None
        self._presence_dots: dict[str, QLabel] = {}
        self._online_usernames: set[str] = set()
        self._activity_snapshot: dict[str, dict] = {}
        self._activity_widgets: dict[str, QWidget] = {}
        self._activity_labels: dict[str, tuple[QLabel, QLabel]] = {}

        # Roblox Window Renamer
        self._window_renamer: window_renamer_mod.RobloxWindowRenamer | None = None

        # Cookie Validator
        self._cv_mod = cookie_validator_mod
        self._cv_validator = None
        self._invalid_badges: dict[str, QLabel] = {}
        self._standing_tags: dict[str, QLabel] = {}
        self._away_since: float | None = None
        self._session_notify_hwnd = 0
        self._selected_client_keys: set = set()
        self._taskbar = None
        self._shown_at = time.monotonic()
        self._launch_batch: tuple[set, float] | None = None
        self._client_hotkeys_hwnd = 0
        self._pending_cli: dict | None = None
        self._last_signin_check = time.time()
        self._account_avatar_containers: dict[str, QWidget] = {}
        self._account_name_labels: dict[str, QLabel] = {}
        self._account_live_labels: dict[str, QLabel] = {}
        self._avatar_cache: dict[tuple[str, int], QPixmap] = {}
        self._account_rows: dict[str, QWidget] = {}
        self._placeholder_pixmaps: dict[int, QPixmap] = {}

        self._avatar_labels: dict[str, QLabel] = {}
        self._current_group: str | None = None
        self._group_bar_lay: QHBoxLayout | None = None

        self._ar_configs: dict = ar.load_configs() # {username: config_dict}
        self._ar_workers: dict[str, ar.AutoRejoinWorker] = {} # {username: worker}
        self._ar_list: QListWidget | None = None
        self._headless_manager: headless_manager_mod.HeadlessManager | None = None
        self._headless_latest_rows: list[dict] = []
        self._headless_avatar_labels: dict[int, QLabel] = {}
        self._headless_status_labels: dict[int, QLabel] = {}

        # WebSocket server
        self._ws_server: ws_mod.WebSocketServer | None = ws_mod.WebSocketServer(
            manager=self.manager,
            ar_workers=self._ar_workers,
            ar_configs=self._ar_configs,
            get_settings=actions.load_ui_settings,
            rejoin_status_callback=self._bridge.rejoin_status.emit,
            refresh_ui_callback=lambda: self._bridge.account_added.emit(
                OperationResult.success()
            ),
        )

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(940, 620)
        self.resize(1080, 700)
        if self._icon_path:
            try:
                self.setWindowIcon(QIcon(self._icon_path))
            except Exception:
                pass

        self._apply_stylesheet()
        self._build_ui()
        self._setup_system_tray()

        _data_folder = get_data_dir()
        _enc_cfg = EncryptionConfig(os.path.join(_data_folder, "encryption_config.json"))
        self._setup_needed = not _enc_cfg.is_setup_complete()
        if self._setup_needed:
            for b in self._normal_nav_btns + self._nav_section_lbls:
                b.hide()
            self._setup_nav_btn.show()
            self._setup_nav_btn.setChecked(True)
            self._page_stack.setCurrentIndex(7)
            self._set_page_header(7)
        else:
            QTimer.singleShot(0, lambda: self._show_page(0))

        self._bridge.game_name_ready.connect(self._game_name_label.setText)

        self._refresh_account_list()
        self._refresh_recent_games()
        self._update_encryption_badge()
        self._start_client_features()
        # Apply persisted settings that affect widgets built in _build_ui
        S = actions.load_ui_settings()
        discord_settings = S.get("discord_webhook", {})
        if (
            discord_settings.get("enabled", False)
            and discord_settings.get("screenshot_enabled", False)
        ):
            webhook.start_screenshot_loop(actions.get_discord_config)
        self._place_id_edit.setCurrentText(S.get("last_place_id", ""))
        self._private_server_edit.setCurrentText(S.get("last_private_server", ""))

        if S.get("last_place_id"):
            self._schedule_game_name_fetch()
            
        if S.get("enable_multi_select", False):
            self._account_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        if S.get("enable_topmost", False):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.show()

        if S.get("rename_roblox_windows", False):
            self._start_rename_windows()

        if S.get("presence_indicator", False):
            self._start_presence_scanner()

        if S.get("roblox_installer_fix", False):
            try:
                RobloxAPI.quarantine_installers()
            except Exception as e:
                print(f"[ERROR] Failed to quarantine installers: {e}")

        if S.get("websocket_enabled") and S.get("developer_mode"):
            self._ws_server.start()

        if S.get("headless_manager_enabled", False):
            self._start_headless_manager()

        if S.get("window_grid_enabled", False):
            QTimer.singleShot(
                0,
                lambda: self._apply_window_grid_hotkey(show_error=False),
            )

        if roblox_settings_mod.has_startup_customizations():
            QTimer.singleShot(0, self._start_roblox_auto_apply)

        QTimer.singleShot(2500, self._start_cookie_validator)
        QTimer.singleShot(500, self._start_update_check)
        # People leave the manager open for days, so keep looking for releases
        self._update_check_timer = QTimer(self)
        self._update_check_timer.setInterval(6 * 60 * 60 * 1000)
        self._update_check_timer.timeout.connect(self._start_update_check)
        self._update_check_timer.start()
        if S.get("browser_type", "chrome") == "chromium":
            QTimer.singleShot(1500, self._start_chromium_status_check)
        self._background = _BackgroundController(self)
        self._background.failed.connect(self._on_background_failed)
        QTimer.singleShot(0, self._restore_background)
        print("[INFO] UI ready")

    def _restore_background(self):
        config = themes_mod.load_background()
        if config['enabled']:
            self._apply_background(config['enabled'], config['path'], config['blur'])

    def _on_background_failed(self, detail):
        if hasattr(self, '_theme_enabled'):
            self._theme_enabled.blockSignals(True)
            self._theme_enabled.setChecked(False)
            self._theme_enabled.blockSignals(False)
        config = themes_mod.load_background()
        themes_mod.save_background(False, config['path'], config['blur'])
        self._show_operation_error(OperationResult.failure(
            'BACKGROUND_DECODE_FAILED', 'Background Could Not Open',
            'The image or video could not be played. Choose another file.',
            detail=detail,
        ))

    def _apply_background(self, enabled, path, blur):
        if enabled:
            result = themes_mod.validate_background(path)
            if not result:
                if hasattr(self, '_theme_enabled'):
                    self._theme_enabled.blockSignals(True)
                    self._theme_enabled.setChecked(False)
                    self._theme_enabled.blockSignals(False)
                self._background.stop()
                themes_mod.save_background(False, path, blur)
                self._show_operation_error(result)
                return
        themes_mod.save_background(enabled, path, blur)
        self._background.configure(enabled, path, blur)

    def _on_background_changed(self):
        self._apply_background(
            self._theme_enabled.isChecked(), self._theme_path.text().strip(),
            self._theme_blur.value(),
        )

    def _browse_background(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Choose Background', self._theme_path.text(),
            'Backgrounds (*.png *.jpg *.jpeg *.bmp *.webp *.gif *.mp4 *.webm *.mkv *.mov *.avi)',
        )
        if path:
            self._theme_path.setText(path)
            self._on_background_changed()

    def _on_background_blur(self, value):
        self._theme_blur_label.setText(f'{value}%')
        self._background.set_amount(value)
        self._theme_save_timer.start(250)

    def _save_background_blur(self):
        config = themes_mod.load_background()
        themes_mod.save_background(config['enabled'], config['path'], self._theme_blur.value())

    def _choose_theme_color(self, key):
        config = themes_mod.load_background()
        color = QColorDialog.getColor(QColor(config[key]), self, 'Choose Color')
        if not color.isValid():
            return
        themes_mod.save_color(key, color.name())
        self._theme_color_buttons[key].setText(color.name().upper())
        self._background.colors = themes_mod.load_background()
        if self._background.active:
            self._background._refresh()
            self._background._render_frame()

    def _reset_theme(self):
        self._theme_save_timer.stop()
        config = themes_mod.reset_background()
        self._background.stop()
        self._background.colors = config
        for widget in (self._theme_enabled, self._theme_path, self._theme_blur):
            widget.blockSignals(True)
        self._theme_enabled.setChecked(False)
        self._theme_path.clear()
        self._theme_blur.setValue(config['blur'])
        self._theme_blur_label.setText(f"{config['blur']}%")
        for key, button in self._theme_color_buttons.items():
            button.setText(config[key].upper())
        for widget in (self._theme_enabled, self._theme_path, self._theme_blur):
            widget.blockSignals(False)

    def _apply_stylesheet(self):
        check = _svg_file("check", "#FFFFFF")
        arrow = _dropdown_arrow_icon_path(MUTED).replace("\\", "/")
        self.setStyleSheet(f"""
            QMainWindow {{ background: {BG}; }}
            QWidget {{ color: {TEXT}; font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 12px; }}

            /* Shell */
            QFrame#navPanel {{ background: {PANEL}; border: 0; border-right: 1px solid {LINE}; }}
            QFrame#centerPanel {{ background: transparent; border: 0; }}
            QFrame#titleBar {{ background: transparent; border: 0; }}
            QFrame#navStats {{ background: transparent; border: 0; border-top: 1px solid {LINE}; }}

            /* Surfaces: one level of box, never a box in a box */
            QFrame#card, QFrame#rightPanel, QFrame#sideCard {{
                background: {CARD}; border: 1px solid {LINE}; border-radius: 10px;
            }}
            QFrame#clientCard {{
                background: {CARD}; border: 1px solid {LINE}; border-radius: 10px;
            }}
            QFrame#clientCard:hover {{ border-color: {LINE_STRONG}; }}
            QFrame#clientCard[tone="bad"] {{ border-color: #5A2C29; background: #16120F; }}
            QFrame#clientCard[picked="true"] {{ border-color: {FG_ACCENT}; background: {ACCENT_SOFT}; }}
            QLabel#clientPreview {{
                background: {BG}; border-radius: 7px; color: {FAINT}; font-size: 11px;
            }}
            QLabel#clientPill {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 5px;
                color: {MUTED}; font-size: 11px; padding: 1px 6px;
            }}
            QFrame#hairline {{ background: {LINE}; border: 0; max-height: 1px; min-height: 1px; }}

            /* Type */
            QLabel#brandName {{
                color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 15px; font-weight: 600;
            }}
            QLabel#brandSub {{ color: {FAINT}; font-size: 11px; }}
            QLabel#navSection {{
                color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;
                padding: 14px 10px 4px 10px;
            }}
            QLabel#pageTitle {{
                font-family: {DISPLAY_FONT}; font-size: 20px; font-weight: 600; color: {TEXT};
            }}
            QLabel#pageSubtitle {{ font-size: 12px; color: {MUTED}; }}
            QLabel#sectionTitle {{
                font-family: {DISPLAY_FONT}; font-size: 14px; font-weight: 600; color: {TEXT};
            }}
            QLabel#fieldLabel {{ color: {MUTED}; font-size: 11px; font-weight: 600; }}
            QLabel#gameName {{ color: {CREAM}; font-size: 12px; font-weight: 600; }}
            QLabel#statValue {{
                color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 18px; font-weight: 600;
            }}
            QLabel#statLabel {{ color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 0.5px; }}
            QLabel#versionText {{ color: {FAINT}; font-size: 10px; }}
            QLabel#countChip {{
                background: transparent; color: {FAINT}; padding: 0 0 0 2px;
                font-family: {DISPLAY_FONT}; font-size: 14px; font-weight: 600;
            }}
            QLabel#titleText {{ font-size: 12px; font-weight: 600; color: {TEXT}; }}
            QLabel#hint {{ color: {MUTED}; font-size: 11px; }}

            /* Window buttons */
            QPushButton#titleButton, QPushButton#closeButton {{
                background: transparent; border: 0; border-radius: 6px;
                min-height: 30px; max-height: 30px; min-width: 38px; max-width: 38px; padding: 0;
            }}
            QPushButton#titleButton:hover {{ background: {HOVER}; }}
            QPushButton#searchPill {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
                min-height: 30px; max-height: 30px; padding: 0;
            }}
            QPushButton#searchPill:hover {{ background: {HOVER}; border-color: {LINE_STRONG}; }}
            QLabel#searchPillText {{ color: {FAINT}; font-size: 12px; background: transparent; }}
            QPushButton#searchPill:hover QLabel#searchPillText {{ color: {MUTED}; }}
            QLabel#keycap {{
                color: {MUTED}; background: {RAISED}; border: 1px solid {LINE_STRONG}; border-radius: 4px;
                font-size: 10px; font-weight: 600; padding: 0 5px; min-height: 18px; max-height: 18px;
            }}
            QPushButton#addMethod {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 10px;
                min-height: 74px; padding: 0; text-align: left;
            }}
            QPushButton#addMethod:hover {{ border-color: {LINE_STRONG}; }}
            QPushButton#addMethod:checked {{ background: {ACCENT_SOFT}; border-color: {FG_ACCENT}; }}
            QLabel#addMethodTitle {{ color: {TEXT}; font-size: 13px; font-weight: 600; background: transparent; }}
            QLabel#addMethodText {{ color: {MUTED}; font-size: 11px; background: transparent; }}
            QPushButton#closeButton:hover {{ background: {DANGER}; }}

            /* Sidebar */
            QPushButton#navTab {{
                background: transparent; border: 0; border-radius: 7px;
                text-align: left; min-height: 34px; padding: 0 12px;
                color: {MUTED}; font-size: 13px; font-weight: 500;
            }}
            QPushButton#navTab:hover {{ background: {HOVER}; color: {TEXT}; }}
            QPushButton#navTab:checked {{ background: {SELECT}; color: {TEXT}; font-weight: 600; }}
            QPushButton#foldHead {{
                background: transparent; border: 0; border-radius: 0; padding: 0;
                min-height: 22px; text-align: left;
                color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;
            }}
            QPushButton#foldHead:hover {{ color: {MUTED}; background: transparent; }}

            /* Buttons: raised neutral by default, paper for the one main action */
            QPushButton {{
                background: {RAISED}; border: 1px solid {LINE}; border-radius: 6px;
                min-height: 30px; padding: 2px 12px;
                font-size: 12px; color: {TEXT}; text-align: center;
            }}
            QPushButton:hover {{ background: {RAISED_HOVER}; border-color: {LINE_STRONG}; }}
            QPushButton:pressed {{ background: {SELECT}; }}
            QPushButton:checked {{ background: {SELECT}; border-color: {LINE_STRONG}; }}
            QPushButton:disabled {{ color: {FAINT}; background: {HOVER}; }}
            QPushButton#primary {{
                background: {PAPER}; color: {INK}; border: 0; font-weight: 600;
            }}
            QPushButton#primary:hover {{ background: {PAPER_HOVER}; }}
            QPushButton#primary:pressed {{ background: {PAPER_PRESSED}; }}
            QPushButton#primary:disabled {{ background: {SELECT}; color: {FAINT}; }}
            QPushButton#danger {{
                background: transparent; color: {DANGER}; border: 1px solid {LINE};
            }}
            QPushButton#danger:hover {{ background: {DANGER_SOFT}; border-color: #4A2522; }}
            QPushButton#ghost {{ background: transparent; border: 1px solid {LINE}; }}
            QPushButton#ghost:hover {{ background: {HOVER}; border-color: {LINE_STRONG}; }}
            QPushButton#ghost:checked {{ background: {SELECT}; border-color: {LINE_STRONG}; }}
            QPushButton#linkButton {{
                background: transparent; border: 0; color: {ACCENT_TEXT};
                min-height: 20px; padding: 0; text-align: left;
            }}
            QPushButton#linkButton:hover {{ color: {TEXT}; }}

            QToolButton#splitArrow {{
                background: {PAPER}; border: 0; border-radius: 6px;
                min-width: 34px; max-width: 34px; min-height: 36px; padding: 0; color: {INK};
            }}
            QToolButton#splitArrow:hover {{ background: {PAPER_HOVER}; }}
            QToolButton#splitArrow:pressed {{ background: {PAPER_PRESSED}; }}
            QToolButton#splitArrow::menu-indicator {{ image: none; }}

            /* Fields: inset below the surface */
            QLineEdit, QAbstractSpinBox {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 6px;
                padding: 5px 10px; min-height: 22px; color: {TEXT};
                selection-background-color: {FG_ACCENT};
            }}
            QLineEdit:hover, QAbstractSpinBox:hover {{ border-color: {LINE_STRONG}; }}
            QLineEdit:focus, QAbstractSpinBox:focus {{ border-color: {FG_ACCENT}; }}
            QLineEdit:disabled, QAbstractSpinBox:disabled {{ color: {FAINT}; }}
            QLineEdit#searchField {{ padding-left: 6px; }}
            QComboBox {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 6px;
                padding: 5px 10px; min-height: 22px; color: {TEXT};
            }}
            QComboBox:hover {{ border-color: {LINE_STRONG}; }}
            QComboBox:focus {{ border-color: {FG_ACCENT}; }}
            QComboBox::drop-down {{ border: 0; width: 26px; }}
            QComboBox::down-arrow {{ image: url({arrow}); width: 10px; height: 10px; }}
            QComboBox QAbstractItemView {{
                background: {PANEL}; border: 1px solid {LINE_STRONG}; border-radius: 8px;
                selection-background-color: {SELECT}; outline: none; padding: 4px;
            }}

            /* Lists */
            QListWidget, QTreeWidget, QTableWidget {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
                outline: none; padding: 4px; font-size: 12px;
            }}
            QFrame#card QListWidget, QFrame#rightPanel QListWidget, QFrame#sideCard QListWidget {{
                background: transparent; border: 0; padding: 0;
            }}
            QListWidget::item {{ min-height: 26px; padding-left: 6px; border-radius: 6px; }}
            QListWidget::item:hover {{ background: {HOVER}; }}
            QListWidget::item:selected {{ background: {SELECT}; color: {TEXT}; }}
            QListWidget#accountList {{ background: transparent; border: 0; padding: 0; }}
            QListWidget#accountList::item {{ margin: 1px 0; border-radius: 7px; }}
            QListWidget#accountList::item:selected {{
                background: {ACCENT_SOFT}; border: 1px solid #34497A;
            }}
            QListWidget::indicator {{
                width: 15px; height: 15px; border-radius: 4px;
                border: 1px solid #3A3D46; background: {INPUT};
            }}
            QListWidget::indicator:checked {{
                background: {FG_ACCENT}; border: 1px solid {FG_ACCENT}; image: url({check});
            }}
            QListWidget#chartList {{ background: transparent; border: 0; padding: 0; }}
            QLabel#chartIcon {{ background: {SELECT}; border-radius: 10px; }}
            QHeaderView::section {{
                background: transparent; color: {FAINT}; border: 0;
                border-bottom: 1px solid {LINE}; padding: 6px 8px; font-weight: 600; font-size: 11px;
            }}
            QTreeWidget::item {{ min-height: 24px; }}
            QTreeWidget::item:selected {{ background: {SELECT}; color: {TEXT}; }}

            QLabel#accountName {{ color: {TEXT}; font-size: 13px; font-weight: 600; }}
            QLabel#noteSep {{ color: #3A3C44; font-size: 11px; }}
            QLabel#noteText {{ color: {NOTE}; font-size: 11px; font-weight: 500; }}
            QLabel#performanceSep {{ color: #3A3C44; font-size: 11px; }}
            QLabel#ramUsage {{ color: {MUTED}; font-size: 11px; }}
            QLabel#cpuUsage {{ color: {MUTED}; font-size: 11px; }}

            QScrollArea {{ background: transparent; border: 0; }}
            QScrollBar:vertical {{ background: transparent; width: 8px; margin: 4px 1px; }}
            QScrollBar::handle:vertical {{ background: #2A2D35; border-radius: 3px; min-height: 32px; }}
            QScrollBar::handle:vertical:hover {{ background: #3A3D46; }}
            QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 1px 4px; }}
            QScrollBar::handle:horizontal {{ background: #2A2D35; border-radius: 3px; min-width: 32px; }}
            QScrollBar::handle:horizontal:hover {{ background: #3A3D46; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

            QMenu {{
                background: {PANEL}; border: 1px solid {LINE_STRONG}; border-radius: 8px;
                color: {TEXT}; font-size: 12px; padding: 5px;
            }}
            QMenu::item {{ padding: 6px 24px 6px 10px; border-radius: 5px; }}
            QMenu::item:selected {{ background: {SELECT}; }}
            QMenu::item:disabled {{ color: {FAINT}; }}
            QMenu::separator {{ height: 1px; background: {LINE}; margin: 4px 6px; }}

            QToolTip {{
                background: {RAISED}; border: 1px solid {LINE_STRONG}; border-radius: 6px;
                color: {TEXT}; padding: 5px 8px;
            }}

            /* Account groups: plain text tabs */
            QScrollArea#groupScroll {{ background: transparent; border: 0; max-height: 34px; }}
            QScrollArea#groupScroll > QWidget > QWidget {{ background: transparent; }}
            QPushButton#groupTab {{
                background: transparent; border: 0; border-radius: 6px;
                min-height: 26px; max-height: 26px; padding: 0 10px;
                font-size: 12px; font-weight: 500; color: {MUTED};
            }}
            QPushButton#groupTab:hover {{ background: {HOVER}; color: {TEXT}; }}
            QPushButton#groupTab:checked {{ background: {SELECT}; color: {TEXT}; font-weight: 600; }}

            QDialog {{ background: {BG}; }}
            QTextEdit, QPlainTextEdit {{
                background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
                color: {TEXT}; font-size: 12px; padding: 4px;
            }}

            QCheckBox {{ color: {TEXT}; font-size: 12px; spacing: 8px; }}
            QCheckBox::indicator {{
                width: 15px; height: 15px; border-radius: 4px;
                border: 1px solid #3A3D46; background: {INPUT};
            }}
            QCheckBox::indicator:hover {{ border-color: {MUTED}; }}
            QCheckBox::indicator:checked {{
                background: {FG_ACCENT}; border: 1px solid {FG_ACCENT}; image: url({check});
            }}
            QCheckBox::indicator:disabled {{ background: {HOVER}; border: 1px solid {LINE}; }}
            QCheckBox:disabled {{ color: {FAINT}; }}

            QRadioButton {{ color: {TEXT}; font-size: 12px; spacing: 8px; }}
            QRadioButton::indicator {{
                width: 15px; height: 15px; border-radius: 8px;
                border: 1px solid #3A3D46; background: {INPUT};
            }}
            QRadioButton::indicator:checked {{
                background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
                    stop:0 #FFFFFF, stop:0.32 #FFFFFF, stop:0.42 {FG_ACCENT}, stop:1 {FG_ACCENT});
                border: 1px solid {FG_ACCENT};
            }}
            QRadioButton:disabled {{ color: {FAINT}; }}

            QSlider::groove:horizontal {{ height: 3px; background: {LINE_STRONG}; border-radius: 1px; }}
            QSlider::sub-page:horizontal {{ background: {FG_ACCENT}; border-radius: 1px; }}
            QSlider::handle:horizontal {{
                background: {TEXT}; border: 0;
                width: 13px; height: 13px; margin: -5px 0; border-radius: 6px;
            }}

            QTabWidget::pane {{ border: 1px solid {LINE}; border-radius: 8px; top: -1px; }}
            QTabBar::tab {{
                background: transparent; color: {MUTED}; padding: 6px 12px;
                border: 0; border-bottom: 2px solid transparent; font-weight: 500;
            }}
            QTabBar::tab:hover {{ color: {TEXT}; }}
            QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {PAPER}; font-weight: 600; }}

            /* Segmented choices read as underlined tabs */
            QFrame#segmented {{ background: transparent; border: 0; }}
            QPushButton#segment {{
                background: transparent; color: {MUTED}; border: 0; border-radius: 0;
                border-bottom: 2px solid transparent;
                padding: 5px 10px 4px 10px; font-size: 12px; font-weight: 500; min-height: 0;
            }}
            QPushButton#segment:hover {{ color: {TEXT}; background: transparent; }}
            QPushButton#segment:checked {{
                color: {TEXT}; background: transparent; border-bottom: 2px solid {PAPER}; font-weight: 600;
            }}
            QPushButton#segment:disabled {{ color: {FAINT}; background: transparent; }}

            QGroupBox {{
                border: 0; border-top: 1px solid {LINE}; border-radius: 0;
                margin-top: 14px; padding-top: 8px;
                font-size: 10px; font-weight: 600; color: {FAINT};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin; subcontrol-position: top left;
                padding: 0 6px 0 0; left: 0;
            }}
            QSizeGrip {{ background: transparent; width: 14px; height: 14px; }}
        """)

    def _build_ui(self): # build the main window UI structure
        central = QWidget(self)
        self.setCentralWidget(central)

        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._page_stack = QStackedWidget()
        self._built_pages = {0, 1, 2, 3, 7}
        self._lazy_page_builders = {
            4: self._build_settings_panel,
            5: self._build_console_panel,
            6: self._build_donations_panel,
            9: self._build_clients_panel,
        }

        for index, page_name in self._page_names.items():
            host = _DetachablePageHost(index, page_name)
            host.show_button.clicked.connect(
                lambda _=False, idx=index: self._show_detached_page(idx)
            )
            host.reattach_button.clicked.connect(
                lambda _=False, idx=index: self._reattach_page(idx)
            )
            self._page_hosts[index] = host
            self._page_stack.addWidget(host)

        self._page_hosts[0].set_page(self._build_home_panel())
        self._page_hosts[1].set_page(self._build_auto_rejoin_panel())
        # Short settings cards: sized to their content instead of filling the page.
        self._page_hosts[2].set_page(_top_aligned(self._build_anti_afk_panel()))
        self._page_hosts[3].set_page(_top_aligned(self._build_multi_roblox_panel()))
        _setup_wrap = QWidget()
        _setup_lay = QVBoxLayout(_setup_wrap)
        _setup_lay.setContentsMargins(10, 4, 10, 10)
        _setup_lay.addWidget(self._build_setup_panel())
        # Page keys are stack positions, so Setup slots in at 7 ahead of the Charts host at 8
        self._page_stack.insertWidget(7, _setup_wrap)

        outer.addWidget(self._build_nav_panel())
        column = QVBoxLayout()
        column.setContentsMargins(8, 0, 8, 8)
        column.setSpacing(0)
        column.addWidget(self._build_title_bar())
        column.addWidget(self._page_stack, 1)
        outer.addLayout(column, 1)

        self._size_grip = QSizeGrip(central)
        self._size_grip.setFixedSize(14, 14)
        self._size_grip.setToolTip("Resize")
        self._set_page_header(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        grip = getattr(self, "_size_grip", None)
        if grip is not None:
            grip.move(self.width() - grip.width() - 2, self.height() - grip.height() - 2)
            grip.raise_()
            grip.setVisible(not self.isMaximized())

    def showEvent(self, event):
        super().showEvent(event)
        # Re-applied on every show: toggling Always on Top recreates the native window.
        _round_window_corners(self)
        self._register_session_notifications()

    def _register_session_notifications(self) -> None:
        """Windows tells this window when the session locks and unlocks (While you were away)."""
        try:
            hwnd = int(self.winId())
            if hwnd and hwnd != self._session_notify_hwnd:
                if ctypes.windll.wtsapi32.WTSRegisterSessionNotification(wintypes.HWND(hwnd), 0):
                    self._session_notify_hwnd = hwnd
        except Exception as exc:
            print(f"[WARNING] Session notifications unavailable: {exc}")

    def _mark_away(self) -> None:
        if self._away_since is None:
            self._away_since = time.time()

    def _show_away_summary(self) -> None:
        """After 2 hours or more away (Windows locked, or the app in the tray), sum up what
        happened to each account meanwhile."""
        since = self._away_since
        self._away_since = None
        if since is None or time.time() - since < 2 * 3600:
            return
        text = activity_log_mod.summary_text(since)
        if not text:
            return
        away = _short_duration(time.time() - since)
        box = QMessageBox(self)
        box.setWindowTitle("While You Were Away")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"Away for {away}. What happened meanwhile:")
        box.setInformativeText(text)
        activity = box.addButton("Open Activity", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.setModal(False)
        box.buttonClicked.connect(lambda button: self._show_activity_log() if button is activity else None)
        box.show()

    def _night_report_mark_today(self) -> None:
        """Turning the report on (or moving its time) after today's time has passed waits for
        tomorrow instead of posting at once."""
        if self._night_report_due(actions.load_ui_settings(), ignore_last=True):
            actions.save_ui_setting("night_report_last", time.strftime("%Y-%m-%d"))

    @staticmethod
    def _night_report_due(settings: dict, ignore_last: bool = False) -> bool:
        text = str(settings.get("night_report_time", "08:00") or "08:00")
        try:
            hour, minute = (int(part) for part in text.split(":", 1))
        except ValueError:
            hour, minute = 8, 0
        now = time.localtime()
        if (now.tm_hour, now.tm_min) < (hour, minute):
            return False
        return ignore_last or settings.get("night_report_last") != time.strftime("%Y-%m-%d")

    def _night_report_tick(self, settings: dict) -> None:
        if not settings.get("night_report_enabled", False) or not self._night_report_due(settings):
            return
        actions.save_ui_setting("night_report_last", time.strftime("%Y-%m-%d"))
        text = activity_log_mod.summary_text(time.time() - 24 * 3600) or "A quiet day: nothing dropped."
        discord_alerts_mod.notify("report", "", "Last 24 hours:\n" + text)
        print("[INFO] Night report posted to Discord")

    def _show_activity_log(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Activity")
        dialog.resize(820, 480)
        lay = QVBoxLayout(dialog)
        filters = QHBoxLayout()
        account_box = QComboBox()
        account_box.addItem("All accounts", "")
        for name in sorted(self.manager.accounts, key=str.lower):
            account_box.addItem(name, name)
        filters.addWidget(account_box)
        kind_box = QComboBox()
        kind_box.addItem("Everything", "")
        for key, label in activity_log_mod.KINDS.items():
            kind_box.addItem(label, key)
        filters.addWidget(kind_box)
        filters.addStretch(1)
        count_lbl = QLabel("")
        count_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        filters.addWidget(count_lbl)
        lay.addLayout(filters)
        tree = QTreeWidget()
        tree.setHeaderLabels(["When", "What", "Account", "Detail"])
        tree.setRootIsDecorated(False)
        for column, width in enumerate((120, 150, 150)):
            tree.setColumnWidth(column, width)
        lay.addWidget(tree, 1)
        shown: list[dict] = []

        def _fill():
            kind = kind_box.currentData()
            rows = activity_log_mod.entries(
                account=account_box.currentData() or "", kinds={kind} if kind else None,
            )
            shown[:] = rows
            tree.clear()
            for row in rows[:3000]:
                tree.addTopLevelItem(QTreeWidgetItem([
                    time.strftime("%d %b %H:%M:%S", time.localtime(float(row.get("at", 0) or 0))),
                    activity_log_mod.KINDS.get(row.get("kind", ""), row.get("kind", "")),
                    row.get("account", ""),
                    row.get("detail", ""),
                ]))
            count_lbl.setText(f"{len(rows)} line{'s' if len(rows) != 1 else ''}, last 14 days")

        account_box.currentIndexChanged.connect(lambda _i: _fill())
        kind_box.currentIndexChanged.connect(lambda _i: _fill())
        _fill()

        def _export():
            path, _ = QFileDialog.getSaveFileName(
                dialog, "Export Activity", f"activity-{time.strftime('%Y%m%d')}.csv", "CSV (*.csv)",
            )
            if not path:
                return
            try:
                count = activity_log_mod.export_csv(path, shown)
            except OSError as exc:
                _show_error(dialog, "Export Failed", str(exc))
                return
            _show_info(dialog, "Exported", f"Saved {count} line(s) to\n{path}")

        def _clear():
            if QMessageBox.question(
                dialog, "Clear Activity", "Delete every activity line?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            ) == QMessageBox.StandardButton.Yes:
                activity_log_mod.clear()
                _fill()

        buttons = QHBoxLayout()
        export_btn = QPushButton("Export CSV...")
        export_btn.clicked.connect(_export)
        buttons.addWidget(export_btn)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(_clear)
        buttons.addWidget(clear_btn)
        buttons.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.accept)
        buttons.addWidget(close_btn)
        lay.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_max_btn"):
            self._max_btn.setIcon(_svg_icon("restore" if self.isMaximized() else "max", MUTED))
            self._max_btn.setToolTip("Restore" if self.isMaximized() else "Maximize")

    def _toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def _set_page_header(self, index: int) -> None:
        if not hasattr(self, "_page_title_lbl"):
            return
        title = "Setup" if index == 7 else self._page_names.get(index, "")
        in_hub = index in AUTOMATION_PAGES
        if in_hub:
            title = "Automation"
            if index != self._automation_last:
                self._automation_last = index
                actions.save_ui_setting("automation_last_page", index)
            self._automation_btns[index].setChecked(True)
        self._automation_strip.setVisible(in_hub)
        self._search_pill.setVisible(index not in (4, 7))
        self._bell_btn.setVisible(index != 7)
        self._page_title_lbl.setText(title)
        self._page_subtitle_lbl.setText(self._page_subtitles.get(index, ""))

    def _show_page(self, index: int) -> None:
        if index in self._MERGED_PAGES:
            pane = self._MERGED_PAGES[index]
            self._show_page(0)
            if pane in ("discover", "servers"):
                self._show_games_tab(pane)
            return
        self._ensure_page_built(index)
        self._page_stack.setCurrentIndex(index)
        self._set_page_header(index)
        nav_btn = getattr(self, "_nav_btn_by_page", {}).get(index)
        if nav_btn is not None and not nav_btn.isChecked():
            nav_btn.setChecked(True)
        if index in self._detached_windows:
            self._show_detached_page(index)
        # Pictures are drawn over the window by Windows: hide them with the page.
        QTimer.singleShot(0, self._refresh_client_thumbnails)

    def _ensure_page_built(self, index: int) -> None:
        if index not in self._built_pages:
            builder = self._lazy_page_builders.get(index)
            if builder is not None:
                page = builder()
                self._page_hosts[index].set_page(page)
                self._built_pages.add(index)
                if index == 4:
                    if hasattr(self, "_headless_list"):
                        self._refresh_headless_list(self._headless_latest_rows)
                    self._start_chromium_status_check()
                elif index == 5:
                    self._drain_console_queue()

    def _show_page_context_menu(self, index: int, global_pos: QPoint) -> None:
        menu = QMenu(self)
        if index in self._detached_windows:
            show_action = menu.addAction("Show Window")
            reattach_action = menu.addAction("Reattach to Main Window")
            selected = menu.exec(global_pos)
            if selected == show_action:
                self._show_detached_page(index)
            elif selected == reattach_action:
                self._reattach_page(index)
            return

        open_action = menu.addAction("Open in New Window")
        if menu.exec(global_pos) == open_action:
            self._detach_page(index)

    def _detach_page(self, index: int) -> None:
        if index not in self._page_hosts:
            return
        if index in self._detached_windows:
            self._show_detached_page(index)
            return

        self._ensure_page_built(index)
        host = self._page_hosts[index]
        page = host.take_page()
        if page is None:
            return

        detached = _DetachedPageWindow(
            index,
            self._page_names[index],
            page,
            self.windowIcon(),
            self._background.styles.get(self, (self.styleSheet(),))[0]
            if hasattr(self, '_background') else self.styleSheet(),
        )
        detached.reattach_requested.connect(self._reattach_page)
        if self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint:
            detached.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        detached.resize(max(640, self.width()), max(520, self.height()))
        self._detached_windows[index] = detached
        detached.show()
        detached.raise_()
        detached.activateWindow()
        print(f"[INFO] Opened {self._page_names[index]} in a separate window")

    def _show_detached_page(self, index: int) -> None:
        detached = self._detached_windows.get(index)
        if detached is None:
            return
        if detached.isMinimized():
            detached.showNormal()
        else:
            detached.show()
        detached.raise_()
        detached.activateWindow()

    def _reattach_page(self, index: int) -> None:
        detached = self._detached_windows.pop(index, None)
        host = self._page_hosts.get(index)
        if detached is None or host is None:
            return

        page = detached.release_page()
        if page is not None:
            host.restore_page(page)
        detached.allow_close()
        detached.hide()
        QTimer.singleShot(0, detached.close)
        self._tray_detached_states.pop(index, None)
        print(f"[INFO] Reattached {self._page_names[index]} to the main window")

    def _hide_detached_pages_for_tray(self) -> None:
        self._tray_detached_states = {}
        for index, detached in self._detached_windows.items():
            if not detached.isVisible():
                continue
            if detached.isMaximized():
                state = "maximized"
            elif detached.isMinimized():
                state = "minimized"
            else:
                state = "normal"
            self._tray_detached_states[index] = state
            detached.hide()

    def _restore_detached_pages_from_tray(self) -> None:
        states = dict(self._tray_detached_states)
        self._tray_detached_states.clear()
        for index, state in states.items():
            detached = self._detached_windows.get(index)
            if detached is None:
                continue
            if state == "maximized":
                detached.showMaximized()
            elif state == "minimized":
                detached.showMinimized()
            else:
                detached.showNormal()

    def _close_detached_pages(self) -> None:
        detached_windows = list(self._detached_windows.values())
        self._detached_windows.clear()
        self._tray_detached_states.clear()
        for detached in detached_windows:
            detached.allow_close()
            detached.close()

    # Title bar
    def _build_title_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("titleBar")
        bar.setFixedHeight(64)
        self._title_bar = bar

        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 0, 0, 0)
        lay.setSpacing(0)

        heading = QVBoxLayout()
        heading.setContentsMargins(0, 11, 0, 8)
        heading.setSpacing(0)
        self._page_title_lbl = QLabel("")
        self._page_title_lbl.setObjectName("pageTitle")
        self._page_subtitle_lbl = QLabel("")
        self._page_subtitle_lbl.setObjectName("pageSubtitle")
        heading.addWidget(self._page_title_lbl)
        heading.addWidget(self._page_subtitle_lbl)
        heading.addStretch(1)
        lay.addLayout(heading)
        lay.addStretch(1)

        # Automation sub-tabs: shown only while an automation page is open.
        self._automation_strip = QFrame()
        self._automation_strip.setObjectName("segmented")
        strip_lay = QHBoxLayout(self._automation_strip)
        strip_lay.setContentsMargins(3, 3, 3, 3)
        strip_lay.setSpacing(2)
        self._automation_group = QButtonGroup(self._automation_strip)
        self._automation_group.setExclusive(True)
        self._automation_btns: dict[int, QPushButton] = {}
        for index, label in AUTOMATION_TABS:
            seg = QPushButton(label)
            seg.setObjectName("segment")
            seg.setCheckable(True)
            seg.setCursor(Qt.CursorShape.PointingHandCursor)
            seg.clicked.connect(lambda _=False, idx=index: self._show_page(idx))
            self._automation_group.addButton(seg)
            strip_lay.addWidget(seg)
            self._automation_btns[index] = seg
        self._automation_strip.hide()
        # Right-aligned, so it stays put while the subtitle changes from tab to tab.
        lay.addWidget(self._automation_strip, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(14)

        self._search_pill = _SearchPill()
        self._search_pill.clicked.connect(self._show_command_palette)
        pill_box = QVBoxLayout()
        pill_box.setContentsMargins(0, 5, 0, 0)
        pill_box.addWidget(self._search_pill)
        pill_box.addStretch(1)
        lay.addLayout(pill_box)
        lay.addSpacing(6)

        self._bell_btn = _BellButton()
        self._bell_btn.clicked.connect(self._show_whats_new)
        self._bell_btn.set_unread(
            whats_new_mod.unread(APP_VERSION, str(actions.get_ui_setting("whats_new_seen", "") or ""))
        )
        bell_box = QVBoxLayout()
        bell_box.setContentsMargins(0, 6, 0, 0)
        bell_box.addWidget(self._bell_btn)
        bell_box.addStretch(1)
        lay.addLayout(bell_box)
        lay.addSpacing(8)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 6, 0, 0)
        buttons.setSpacing(2)
        for name, tip, slot, object_name in (
            ("min", "Minimize", self.showMinimized, "titleButton"),
            ("max", "Maximize", self._toggle_maximized, "titleButton"),
            ("close", "Close", self.close, "closeButton"),
        ):
            btn = QPushButton()
            btn.setObjectName(object_name)
            btn.setIcon(_svg_icon(name, MUTED))
            btn.setIconSize(QSize(14, 14))
            btn.setToolTip(tip)
            btn.clicked.connect(slot)
            buttons.addWidget(btn, 0, Qt.AlignmentFlag.AlignTop)
            if name == "max":
                self._max_btn = btn
        lay.addLayout(buttons)
        lay.setAlignment(buttons, Qt.AlignmentFlag.AlignTop)

        return bar

    # Drag window from the header or the sidebar brand
    def _in_drag_area(self, global_pos: QPoint) -> bool:
        for area in (getattr(self, "_title_bar", None), getattr(self, "_brand_area", None)):
            if area is None or not area.isVisible():
                continue
            local = area.mapFromGlobal(global_pos)
            if area.rect().contains(local):
                child = area.childAt(local)
                return not isinstance(child, (QPushButton, QToolButton, QLineEdit))
        return False

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self._in_drag_area(event.globalPosition().toPoint())):
            handle = self.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and self._in_drag_area(event.globalPosition().toPoint())):
            self._toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton and not self._drag_pos.isNull():
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = QPoint()
        super().mouseReleaseEvent(event)

    # Left nav panel
    _NAV_WIDE = 232
    # Stack slots of the old Games and Home pages: both open Home now (Games on Discover)
    _MERGED_PAGES = {8: "discover", 10: ""}
    _NAV_NARROW = 72 # 14px margins + a 44px column that fits the 40px logo and nav icons

    def _build_nav_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("navPanel")
        panel.setFixedWidth(self._NAV_WIDE)
        self._nav_panel = panel

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(14, 16, 14, 14)
        lay.setSpacing(2)

        brand = QWidget()
        self._brand_area = brand
        brand_lay = QHBoxLayout(brand)
        brand_lay.setContentsMargins(4, 0, 0, 0)
        brand_lay.setSpacing(12)
        logo = QLabel()
        logo.setFixedSize(40, 40)
        logo.setPixmap(_brand_pixmap(40))
        brand_lay.addWidget(logo)
        words = QVBoxLayout()
        words.setSpacing(0)
        words.setContentsMargins(0, 2, 0, 2)
        name_lbl = QLabel("Night Manager")
        name_lbl.setObjectName("brandName")
        sub_lbl = QLabel("Roblox accounts")
        sub_lbl.setObjectName("brandSub")
        words.addWidget(name_lbl)
        words.addWidget(sub_lbl)
        self._brand_word_lbls = (name_lbl, sub_lbl)
        brand_lay.addLayout(words)
        brand_lay.addStretch(1)
        lay.addWidget(brand)
        lay.addSpacing(18)

        _NAV = [
            ("MANAGE", None, None),
            ("Home", "home", 0),
            ("Clients", "clients", 9),
            ("Automation", "bolt", 1),
            ("SYSTEM", None, None),
            ("Settings", "settings", 4),
            ("Console", "console", 5),
            ("About", "about", 6),
        ]

        self._normal_nav_btns: list[QPushButton] = []
        self._nav_btn_by_page: dict[int, QPushButton] = {}
        self._nav_section_lbls: list[QLabel] = []

        for label, icon_name, page_idx in _NAV:
            if page_idx is None:
                section = QLabel(label)
                section.setObjectName("navSection")
                section.setProperty("navLabel", label)
                lay.addWidget(section)
                self._nav_section_lbls.append(section)
                continue
            btn = QPushButton(f"  {label}")
            btn.setObjectName("navTab")
            btn.setProperty("navLabel", label)
            btn.setIcon(_svg_icon(icon_name, MUTED, TEXT, 18))
            btn.setIconSize(QSize(18, 18))
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setChecked(page_idx == 0)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if page_idx in AUTOMATION_PAGES:
                # One tab for the hub: it opens (and detaches) the sub-page used last.
                btn.clicked.connect(lambda _=False: self._show_page(self._automation_last))
                btn.customContextMenuRequested.connect(
                    lambda pos, button=btn:
                    self._show_page_context_menu(self._automation_last, button.mapToGlobal(pos))
                )
            else:
                btn.clicked.connect(
                    lambda _=False, idx=page_idx: self._show_page(idx)
                )
                btn.customContextMenuRequested.connect(
                    lambda pos, button=btn, idx=page_idx:
                    self._show_page_context_menu(idx, button.mapToGlobal(pos))
                )
            btn.setToolTip("Right-click for window options")
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lay.addWidget(btn)
            self._normal_nav_btns.append(btn)
            for key in (AUTOMATION_PAGES if page_idx in AUTOMATION_PAGES else (page_idx,)):
                self._nav_btn_by_page[key] = btn

        # Setup nav button
        self._setup_nav_btn = QPushButton("  Setup")
        self._setup_nav_btn.setObjectName("navTab")
        self._setup_nav_btn.setProperty("navLabel", "Setup")
        self._setup_nav_btn.setIcon(_svg_icon("setup", MUTED, TEXT, 18))
        self._setup_nav_btn.setIconSize(QSize(18, 18))
        self._setup_nav_btn.setCheckable(True)
        self._setup_nav_btn.setAutoExclusive(True)
        self._setup_nav_btn.setChecked(False)
        self._setup_nav_btn.clicked.connect(lambda: self._show_page(7))
        self._setup_nav_btn.hide() # shown when setup needed (hidden by default)
        lay.addWidget(self._setup_nav_btn)

        lay.addStretch(1)

        stats = QFrame()
        stats.setObjectName("navStats")
        stats_lay = QHBoxLayout(stats)
        stats_lay.setContentsMargins(10, 12, 10, 4)
        stats_lay.setSpacing(0)
        for attr, caption in (("_stat_accounts_lbl", "ACCOUNTS"), ("_stat_clients_lbl", "RUNNING")):
            cell = QVBoxLayout()
            cell.setSpacing(0)
            value = QLabel("0")
            value.setObjectName("statValue")
            label = QLabel(caption)
            label.setObjectName("statLabel")
            cell.addWidget(value)
            cell.addWidget(label)
            stats_lay.addLayout(cell, 1)
            setattr(self, attr, value)
        lay.addWidget(stats)
        self._nav_stats_card = stats
        self._nav_stats_gap = QWidget()
        self._nav_stats_gap.setFixedHeight(8)
        lay.addWidget(self._nav_stats_gap)

        kill_roblox_button = QPushButton("  Kill All Roblox")
        self._nav_kill_btn = kill_roblox_button
        kill_roblox_button.setObjectName("danger")
        kill_roblox_button.setIcon(_svg_icon("power", DANGER, size=15))
        kill_roblox_button.setIconSize(QSize(15, 15))
        kill_roblox_button.setMinimumHeight(36)
        kill_roblox_button.setCursor(Qt.CursorShape.PointingHandCursor)
        kill_roblox_button.setToolTip("Close every running Roblox process")
        kill_roblox_button.clicked.connect(self._on_kill_all_roblox)
        lay.addWidget(kill_roblox_button)
        lay.addSpacing(6)

        # Collapse toggle shares a row with the version; collapsed, only the toggle stays
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(4)
        self._nav_toggle_btn = QPushButton()
        self._nav_toggle_btn.setObjectName("navTab")
        self._nav_toggle_btn.setIconSize(QSize(18, 18))
        self._nav_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._nav_toggle_btn.clicked.connect(self._toggle_nav_collapsed)
        foot.addWidget(self._nav_toggle_btn, 1)
        ver_lbl = QLabel(f"v{APP_VERSION}")
        ver_lbl.setObjectName("versionText")
        ver_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        foot.addWidget(ver_lbl)
        self._nav_version_lbl = ver_lbl
        lay.addLayout(foot)

        self._nav_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        self._nav_shortcut.activated.connect(self._toggle_nav_collapsed)
        self._palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._palette_shortcut.activated.connect(self._show_command_palette)
        # Text boxes take Ctrl+V first; this one only fires outside them.
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self._paste_shortcut.activated.connect(self._on_paste_anywhere)
        self._nav_collapsed = False
        self._nav_anim = None
        self._set_nav_collapsed(bool(actions.get_ui_setting("sidebar_collapsed", True)), animate=False)
        return panel

    def _on_client_count(self, count: int) -> None:
        if hasattr(self, "_stat_clients_lbl"):
            self._stat_clients_lbl.setText(str(count))

    def _toggle_nav_collapsed(self) -> None:
        self._set_nav_collapsed(not self._nav_collapsed)
        actions.save_ui_setting("sidebar_collapsed", self._nav_collapsed)

    def _set_nav_collapsed(self, collapsed: bool, animate: bool = True) -> None:
        panel = self._nav_panel
        self._nav_collapsed = collapsed
        if self._nav_anim is not None:
            self._nav_anim.stop() # stop() skips finished, so a cut-short expand never restores labels
        self._nav_toggle_btn.setIcon(_svg_icon("panel-open" if collapsed else "panel-close", MUTED, size=18))
        self._nav_toggle_btn.setToolTip(("Expand" if collapsed else "Collapse") + " sidebar (Ctrl+B)")
        # Labels go before narrowing and come back after widening, so text never clips mid-slide
        if collapsed:
            self._apply_nav_labels(True)
        start = panel.maximumWidth()
        target = self._NAV_NARROW if collapsed else self._NAV_WIDE
        if not animate or start == target or not self.isVisible():
            panel.setFixedWidth(target)
            if not collapsed:
                self._apply_nav_labels(False)
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setDuration(170)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda value: panel.setFixedWidth(int(value)))
        if not collapsed:
            anim.finished.connect(lambda: self._apply_nav_labels(False))
        self._nav_anim = anim
        anim.start()

    def _apply_nav_labels(self, collapsed: bool) -> None:
        for btn in self._normal_nav_btns + [self._setup_nav_btn]:
            label = btn.property("navLabel")
            btn.setText("" if collapsed else f"  {label}")
            if btn is not self._setup_nav_btn:
                btn.setToolTip(f"{label}  ·  right-click for window options" if collapsed
                               else "Right-click for window options")
            elif collapsed:
                btn.setToolTip(label)
            else:
                btn.setToolTip("")
        # A no-break space keeps each section header's height, so the icons don't jump
        for section in self._nav_section_lbls:
            section.setText(" " if collapsed else section.property("navLabel"))
        for word in self._brand_word_lbls:
            word.setVisible(not collapsed)
        self._nav_stats_card.setVisible(not collapsed)
        self._nav_stats_gap.setVisible(not collapsed)
        self._nav_kill_btn.setText("" if collapsed else "  Kill All Roblox")
        self._nav_kill_btn.setToolTip("Kill All Roblox: close every running Roblox process" if collapsed
                                      else "Close every running Roblox process")
        self._nav_version_lbl.setVisible(not collapsed)
        self._nav_toggle_btn.setText("" if collapsed else "  Collapse")

    def _build_setup_panel(self) -> QWidget: # Encryption setup panel
        panel = QWidget()
        panel.setObjectName("card")
        root = QVBoxLayout(panel)
        root.setContentsMargins(28, 22, 28, 20)
        root.setSpacing(14)

        hdr = QLabel("Choose your encryption method")
        hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        sub = QLabel(
            "Your account cookies will be stored locally. "
            "Choose how they are protected."
        )
        sub.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        sub.setWordWrap(True)
        root.addWidget(hdr)
        root.addWidget(sub)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {LINE};")
        root.addWidget(sep)

        self._setup_stack = QStackedWidget()
        root.addWidget(self._setup_stack, 1)

        choice_w = QWidget()
        choice_lay = QVBoxLayout(choice_w)
        choice_lay.setContentsMargins(0, 0, 0, 0)
        choice_lay.setSpacing(10)

        _btn_style = (
            f"QPushButton {{ background: {INPUT}; color: {TEXT};"
            f"  border: 1px solid {LINE}; border-radius: 8px;"
            f"  padding: 10px 16px; font-size: 12px; text-align: left; }}"
            f"QPushButton:hover {{ background: {SELECT}; border-color: #2E3038; }}"
            f"QPushButton:checked {{ background: #18213A; border-color: #4F7FE0; color: {TEXT}; }}"
        )

        btn_group = QButtonGroup(self)
        btn_group.setExclusive(True)

        self._setup_hw_btn = QPushButton(
            "Hardware Encryption\n"
            "   Tied to this PC. No password needed. Not portable."
        )
        self._setup_hw_btn.setCheckable(True)
        self._setup_hw_btn.setStyleSheet(_btn_style)

        self._setup_pw_btn = QPushButton(
            "Password Encryption\n"
            "   Portable across PCs. No recovery if password is lost."
        )
        self._setup_pw_btn.setCheckable(True)
        self._setup_pw_btn.setChecked(True)
        self._setup_pw_btn.setStyleSheet(_btn_style)

        self._setup_none_btn = QPushButton(
            "No Encryption\n"
            "   Cookies stored in plain text. Not secure."
        )
        self._setup_none_btn.setCheckable(True)
        self._setup_none_btn.setStyleSheet(_btn_style)

        for b in (self._setup_hw_btn, self._setup_pw_btn, self._setup_none_btn):
            btn_group.addButton(b)
            choice_lay.addWidget(b)

        choice_lay.addStretch()

        cont_row = QHBoxLayout()
        cont_row.addStretch()
        self._setup_continue_btn = QPushButton("Continue")
        self._setup_continue_btn.setStyleSheet(
            f"QPushButton {{ background: {SELECT}; border: 1px solid {LINE};"
            f"  min-height: 30px; min-width: 120px; font-weight: 700;"
            f"  text-align: center; color: {TEXT}; border-radius: 8px; }}"
            f"QPushButton:hover   {{ background: #2E3038; }}"
            f"QPushButton:pressed {{ background: #16171C; }}"
        )
        cont_row.addWidget(self._setup_continue_btn)
        choice_lay.addLayout(cont_row)

        self._setup_stack.addWidget(choice_w) # idx 0

        pw_w = QWidget()
        pw_lay = QVBoxLayout(pw_w)
        pw_lay.setContentsMargins(0, 0, 0, 0)
        pw_lay.setSpacing(10)

        warn = QLabel(
            "IMPORTANT: There is NO password recovery.\n"
            "A lost password means permanent data loss."
        )
        warn.setStyleSheet(f"color: {NOTE}; font-size: 11px;")
        pw_lay.addWidget(warn)

        pw_lay.addWidget(QLabel("Enter your password (min. 8 characters):"))
        self._setup_pw_entry1 = QLineEdit()
        self._setup_pw_entry1.setEchoMode(QLineEdit.EchoMode.Password)
        self._setup_pw_entry1.setPlaceholderText("Password")
        pw_lay.addWidget(self._setup_pw_entry1)

        pw_lay.addWidget(QLabel("Confirm password:"))
        self._setup_pw_entry2 = QLineEdit()
        self._setup_pw_entry2.setEchoMode(QLineEdit.EchoMode.Password)
        self._setup_pw_entry2.setPlaceholderText("Confirm password")
        pw_lay.addWidget(self._setup_pw_entry2)

        self._setup_pw_err = QLabel("")
        self._setup_pw_err.setStyleSheet("color: #E2665C; font-size: 11px;")
        pw_lay.addWidget(self._setup_pw_err)

        pw_lay.addStretch()

        pw_btn_row = QHBoxLayout()
        pw_btn_row.setSpacing(8)
        pw_back = QPushButton("Back")
        self._setup_pw_confirm_btn = QPushButton("Confirm")
        self._setup_pw_confirm_btn.setStyleSheet(
            f"QPushButton {{ background: {SELECT}; border: 1px solid {LINE};"
            f"  min-height: 30px; min-width: 120px; font-weight: 700;"
            f"  text-align: center; color: {TEXT}; border-radius: 8px; }}"
            f"QPushButton:hover   {{ background: #2E3038; }}"
            f"QPushButton:pressed {{ background: #16171C; }}"
        )
        pw_btn_row.addWidget(pw_back)
        pw_btn_row.addStretch()
        pw_btn_row.addWidget(self._setup_pw_confirm_btn)
        pw_lay.addLayout(pw_btn_row)

        self._setup_stack.addWidget(pw_w)       # idx 1

        def _on_continue():
            if self._setup_hw_btn.isChecked():
                _do_hardware()
            elif self._setup_none_btn.isChecked():
                _do_none()
            else:
                self._setup_pw_entry1.clear()
                self._setup_pw_entry2.clear()
                self._setup_pw_err.setText("")
                self._setup_stack.setCurrentIndex(1)

        def _do_hardware():
            data_folder = get_data_dir()
            enc = EncryptionConfig(os.path.join(data_folder, "encryption_config.json"))
            enc.enable_hardware_encryption()
            _show_info(self, "Hardware Encryption Enabled",
                       "Hardware-based encryption is now active.\n"
                       "Your accounts will be encrypted automatically.")
            self._on_setup_complete()

        def _do_none():
            res = QMessageBox.warning(
                self, "No Encryption",
                "Your account data will be stored in plain text.\n"
                "Anyone with access to your files can read your cookies.\n\n"
                "Are you sure you want to continue without encryption?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if res == QMessageBox.StandardButton.Yes:
                data_folder = get_data_dir()
                enc = EncryptionConfig(os.path.join(data_folder, "encryption_config.json"))
                enc.disable_encryption()
                self._on_setup_complete()

        def _on_confirm_pw():
            pw1 = self._setup_pw_entry1.text()
            pw2 = self._setup_pw_entry2.text()
            if len(pw1) < 8:
                self._setup_pw_err.setText("Password must be at least 8 characters.")
                return
            if pw1 != pw2:
                self._setup_pw_err.setText("Passwords do not match.")
                return
            data_folder = get_data_dir()
            enc = EncryptionConfig(os.path.join(data_folder, "encryption_config.json"))
            temp = PasswordEncryption(pw1)
            enc.enable_password_encryption(temp.get_salt_b64())
            _show_info(self, "Password Encryption Enabled",
                       "Password encryption is now active.\n"
                       "Keep your password safe, there is no recovery method.")
            self._on_setup_complete()

        self._setup_continue_btn.clicked.connect(_on_continue)
        pw_back.clicked.connect(lambda: self._setup_stack.setCurrentIndex(0))
        self._setup_pw_confirm_btn.clicked.connect(_on_confirm_pw)

        return panel

    def _on_setup_complete(self):
        self._setup_nav_btn.hide()
        for b in self._normal_nav_btns + self._nav_section_lbls:
            b.show()
        self._normal_nav_btns[0].setChecked(True) # Accounts
        self._page_stack.setCurrentIndex(0)
        self._set_page_header(0)
        self._setup_needed = False

    def _build_center_panel(self) -> QFrame: # Main account list
        panel = QFrame()
        panel.setObjectName("card")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(8)

        section_title = QLabel("Your accounts")
        section_title.setObjectName("sectionTitle")
        header_row.addWidget(section_title)
        self._account_count_lbl = QLabel("0")
        self._account_count_lbl.setObjectName("countChip")
        header_row.addWidget(self._account_count_lbl)

        header_row.addStretch(1)

        # encryption label
        self._enc_label = QLabel()
        header_row.addWidget(self._enc_label)

        lay.addLayout(header_row)

        self._account_search = QLineEdit()
        self._account_search.setObjectName("searchField")
        self._account_search.setPlaceholderText("Search accounts or notes")
        self._account_search.setClearButtonEnabled(True)
        self._account_search.addAction(
            _svg_icon("search", MUTED), QLineEdit.ActionPosition.LeadingPosition
        )
        self._account_search.textChanged.connect(self._apply_account_search)
        lay.addWidget(self._account_search)

        # group section
        self._group_scroll = QScrollArea()
        self._group_scroll.setObjectName("groupScroll")
        self._group_scroll.setWidgetResizable(True)
        self._group_scroll.setFixedHeight(32)
        self._group_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._group_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        _group_bar_widget = QWidget()
        _group_bar_widget.setStyleSheet(".QWidget { background: transparent; }")
        self._group_bar_lay = QHBoxLayout(_group_bar_widget)
        self._group_bar_lay.setContentsMargins(0, 0, 0, 0)
        self._group_bar_lay.setSpacing(6)
        self._group_scroll.setWidget(_group_bar_widget)
        lay.addWidget(self._group_scroll)

        # account list widget
        self._account_list = QListWidget()
        self._account_list.setObjectName("accountList")
        self._account_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._account_list.customContextMenuRequested.connect(self._on_account_context_menu)

        self._drag_filter = _DragDropFilter(
            self._account_list,
            get_avatar=lambda u: self._avatar_labels[u].pixmap() if u in self._avatar_labels else None,
            parent=self,
        )
        self._account_list.viewport().installEventFilter(self._drag_filter)
        self._drag_filter.reorder_requested.connect(self._on_account_reorder)
        self._account_columns = _ListColumns(self._account_list, 240, self)

        lay.addWidget(self._account_list, 1)

        # Add and Remove buttons row
        bottom = QHBoxLayout()
        bottom.setSpacing(8)

        # Add account button
        self._add_btn = QToolButton()
        self._add_btn.setText("  Add Account")
        self._add_btn.setIcon(_svg_icon("plus", INK))
        self._add_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self._add_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._add_btn.setFixedHeight(36)
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.setStyleSheet(
            f"QToolButton {{"
            f"  background: {PAPER}; border: 0; border-radius: 6px; font-size: 12px;"
            f"  font-weight: 600; padding: 2px 34px 2px 12px; color: {INK};"
            f"}}"
            f"QToolButton:hover {{ background: {PAPER_HOVER}; }}"
            f"QToolButton:pressed {{ background: {PAPER_PRESSED}; }}"
            f"QToolButton::menu-button {{ width: 30px; border: 0;"
            f"  border-left: 1px solid {PAPER_PRESSED}; border-top-right-radius: 6px;"
            f"  border-bottom-right-radius: 6px; }}"
            f"QToolButton::menu-button:hover {{ background: {PAPER_PRESSED}; }}"
            f"QToolButton::menu-arrow {{ image: url({_svg_file('chevron', INK)});"
            f"  width: 10px; height: 10px; }}"
        )

        # Dropdown menu for add button
        add_menu = QMenu(self._add_btn)
        add_menu.addAction("Sign In with Browser", self._on_add_account_browser)
        add_menu.addAction("Sign In with Roblox App", self._on_add_account_app)
        add_menu.addSeparator()
        act_cookie = add_menu.addAction("Import Cookie")
        act_userpass = add_menu.addAction("Import User:Pass")
        act_creator = add_menu.addAction("Account Creator")
        act_js = add_menu.addAction("Javascript")
        act_cookie.triggered.connect(self._on_import_cookie)
        act_userpass.triggered.connect(self._on_import_userpass)
        act_creator.triggered.connect(self._on_account_creator)
        act_js.triggered.connect(self._on_add_javascript)
        self._add_btn.setMenu(add_menu)
        self._add_btn.clicked.connect(self._on_add_account)
        self._add_btn.setToolTip("Sign in with a browser or the Roblox app; the arrow has more ways")

        # Remove Button
        remove_btn = QPushButton("  Remove")
        remove_btn.setObjectName("danger")
        remove_btn.setIcon(_svg_icon("trash", DANGER, size=15))
        remove_btn.setFixedHeight(36)
        remove_btn.setMinimumWidth(110)
        remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_btn.clicked.connect(self._on_remove_account)

        bottom.addWidget(self._add_btn, 1)
        bottom.addWidget(remove_btn)
        bottom.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(bottom)

        return panel

    def _build_auto_rejoin_panel(self) -> QFrame: # Auto Rejoin
        panel = QFrame()
        panel.setObjectName("card")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        ttl = QLabel("Watched accounts")
        ttl.setObjectName("sectionTitle")
        hdr.addWidget(ttl)
        hdr.addStretch(1)
        hint = QLabel("Right-click an account for actions")
        hint.setObjectName("fieldLabel")
        hdr.addWidget(hint)
        lay.addLayout(hdr)

        # Account list for auto rejoin
        self._ar_list = QListWidget()
        self._ar_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._ar_list.customContextMenuRequested.connect(self._ar_on_context_menu)
        lay.addWidget(self._ar_list, 1)
        QTimer.singleShot(0, self._ar_refresh_list) # defer

        bottom = QHBoxLayout() # Add / Start All / Stop All buttons
        bottom.setSpacing(6)
        add_btn = QPushButton("  Add Account")
        add_btn.setObjectName("primary")
        add_btn.setIcon(_svg_icon("plus", INK, size=14))
        add_btn.clicked.connect(self._ar_on_add)
        start_all_btn = QPushButton("Start All")
        start_all_btn.setObjectName("ghost")
        start_all_btn.clicked.connect(self._ar_on_start_all)
        stop_all_btn = QPushButton("Stop All")
        stop_all_btn.setObjectName("ghost")
        stop_all_btn.clicked.connect(self._ar_on_stop_all)
        bottom.addWidget(add_btn)
        bottom.addStretch(1)
        bottom.addWidget(start_all_btn)
        bottom.addWidget(stop_all_btn)
        lay.addLayout(bottom)
        return panel

    def _build_anti_afk_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("card")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(22, 18, 22, 8)
        lay.setSpacing(0)

        # Header: what it is, whether it runs, the switch and a test run
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 14)
        hdr.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(3)
        ttl = QLabel("Keep-alive")
        ttl.setObjectName("sectionTitle")
        words.addWidget(ttl)
        desc = QLabel("Presses a key in every Roblox client on a timer, so none of them gets kicked for idling.")
        desc.setWordWrap(True)
        desc.setObjectName("hint")
        words.addWidget(desc)
        hdr.addLayout(words, 1)
        self._afk_status_lbl = QLabel("Stopped")
        self._afk_status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        hdr.addWidget(self._afk_status_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self._afk_debug_btn = QPushButton("Run Now")
        self._afk_debug_btn.setObjectName("ghost")
        self._afk_debug_btn.setToolTip("Run one pass over every client right away")
        self._afk_debug_btn.clicked.connect(self._on_afk_debug_trigger)
        hdr.addWidget(self._afk_debug_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._afk_enabled_chk = QCheckBox("Enabled")
        self._afk_enabled_chk.setStyleSheet("QCheckBox { font-weight: 600; }")
        self._afk_enabled_chk.stateChanged.connect(self._on_afk_enabled_changed)
        hdr.addWidget(self._afk_enabled_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(hdr)

        def _spin(low, high, value, width=72, suffix=""):
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setValue(value)
            spin.setFixedWidth(width)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if suffix:
                spin.setSuffix(suffix)
            return spin

        # Action key
        self._afk_key_btn = QPushButton("W")
        self._afk_key_btn.setFixedWidth(96)
        self._afk_key_btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._afk_key_btn.setToolTip("Click, then press the key to use")
        self._afk_key_btn.setStyleSheet(
            f"QPushButton {{ background: {INPUT}; font-weight: 600; letter-spacing: 0.5px; }}"
            f"QPushButton:focus {{ border: 1px solid {FG_ACCENT}; }}"
        )
        self._afk_key_btn.clicked.connect(self._on_afk_record_key)
        self._afk_key_hint = QLabel("Press a key")
        self._afk_key_hint.setStyleSheet(f"color: {NOTE}; font-size: 11px;")
        self._afk_key_hint.hide()
        self._afk_f13_btn = QPushButton("Use F13")
        self._afk_f13_btn.setObjectName("linkButton")
        self._afk_f13_btn.setToolTip(
            "No game uses F13, so the press keeps the client active\n"
            "without moving your character (W walks it away from eggs, NPCs, etc.)."
        )
        self._afk_f13_btn.clicked.connect(self._on_afk_use_f13)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Action key", "F13 keeps a client active without moving your character.",
            self._afk_key_hint, self._afk_f13_btn, self._afk_key_btn,
        ))

        self._afk_idle_chk = QCheckBox("")
        self._afk_idle_chk.setChecked(True)
        self._afk_idle_chk.setToolTip(
            "Wait for a quiet moment before bringing Roblox windows to the front,\n"
            "and stop the moment you touch the keyboard or mouse.\n"
            "\"Run Now\" still runs at once."
        )
        self._afk_idle_chk.stateChanged.connect(self._on_afk_setting_changed)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Only while I'm away", "Waits for 5 s with no keyboard or mouse input, and stops when you touch either.",
            self._afk_idle_chk,
        ))

        self._afk_press_spin = _spin(1, 10, 1)
        self._afk_press_spin.setSuffix("×")
        self._afk_press_spin.valueChanged.connect(self._on_afk_setting_changed)
        self._afk_interval_spin = _spin(1, 120, 10, suffix=" min")
        self._afk_interval_spin.valueChanged.connect(self._on_afk_setting_changed)
        every = QLabel("every")
        every.setObjectName("hint")
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Timing", "Presses per client, and the time between passes.",
            self._afk_press_spin, every, self._afk_interval_spin,
        ))

        # Window handling: keep each client's size (default) or the old maximize pass
        self._afk_window_combo = QComboBox()
        self._afk_window_combo.addItem("Keep their size", False)
        self._afk_window_combo.addItem("Maximize during the pass", True)
        self._afk_window_combo.setMinimumWidth(200)
        self._afk_window_combo.setToolTip(
            "Keep their size: each client is focused where it is and a click lands at\n"
            "the point below, so tiled clients never leave their tile.\n"
            "Maximize: the old way, full screen and a click under the cursor."
        )
        self._afk_window_combo.setCurrentIndex(
            1 if actions.get_ui_setting("anti_afk_maximize", False) else 0
        )
        self._afk_window_combo.currentIndexChanged.connect(self._on_afk_window_mode_changed)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Windows", "Either way every client goes back to its exact size and spot afterwards.",
            self._afk_window_combo,
        ))

        self._afk_click_spins = []
        click_controls = []
        for index, (key, tip) in enumerate((
            ("anti_afk_click_x", "Across, from the left edge"),
            ("anti_afk_click_y", "Down, from the top edge"),
        )):
            if index:
                times = QLabel("×")
                times.setObjectName("hint")
                click_controls.append(times)
            spin = _spin(0, 100, int(actions.get_ui_setting(key, 50) or 0), suffix=" %")
            spin.setToolTip(tip)
            spin.valueChanged.connect(lambda value, key=key: actions.save_ui_setting(key, int(value)))
            click_controls.append(spin)
            self._afk_click_spins.append(spin)
        self._afk_click_hint = QLabel("")
        self._afk_click_hint.setStyleSheet(f"color: {FAINT}; font-size: 11px;")
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Click point", "Where mouse keys land, as a share of each client's width and height.",
            self._afk_click_hint, *click_controls,
        ))

        # Countdown tooltip
        self._afk_tooltip_chk = QCheckBox("")
        self._afk_tooltip_chk.setChecked(True)
        self._afk_tooltip_chk.stateChanged.connect(self._on_afk_setting_changed)
        self._afk_tooltip_preview_btn = QPushButton("Preview")
        self._afk_tooltip_preview_btn.setObjectName("ghost")
        self._afk_tooltip_preview_btn.clicked.connect(self._on_afk_tooltip_preview)
        self._afk_tooltip_size_spin = _spin(50, 200, 100, suffix=" %")
        self._afk_tooltip_size_spin.setSingleStep(10)
        self._afk_tooltip_size_spin.setToolTip("Tooltip size")
        self._afk_tooltip_size_spin.valueChanged.connect(self._on_afk_tooltip_size_changed)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Countdown", "A small timer by the cursor before each pass, so it never surprises you.",
            self._afk_tooltip_preview_btn, self._afk_tooltip_size_spin, self._afk_tooltip_chk,
        ))

        self._load_afk_settings()
        
        # Install event filter for key recording
        self._key_grab_active = False
        self._afk_key_btn.installEventFilter(self)
        
        self._afk_tooltip = _FloatingTooltip()
        self._afk_tooltip.set_size_percent(self._afk_tooltip_size)
        self._afk_tooltip.hide()
        self._afk_tooltip_preview_visible = False
        
        actions.set_afk_tooltip_callback(self._on_afk_tooltip_emit)
        
        return panel

    def _load_afk_settings(self):
        saved = actions.load_ui_settings()
        self._afk_key = saved.get("anti_afk_key", "f13")
        self._afk_press_count = saved.get("anti_afk_press_count", 1)
        self._afk_interval = saved.get("anti_afk_interval", 10)
        self._afk_tooltip_enabled = saved.get("anti_afk_tooltip_enabled", True)
        self._afk_tooltip_size = saved.get("anti_afk_tooltip_size", 100)
        self._afk_enabled = saved.get("anti_afk_enabled", False)
        self._afk_only_when_idle = bool(saved.get("anti_afk_only_when_idle", True))

        self._afk_idle_chk.blockSignals(True)
        self._afk_idle_chk.setChecked(self._afk_only_when_idle)
        self._afk_idle_chk.blockSignals(False)
        self._afk_key_btn.setText(self._afk_key.upper())
        self._afk_press_spin.setValue(int(self._afk_press_count))
        self._afk_interval_spin.setValue(int(self._afk_interval))
        self._afk_tooltip_chk.setChecked(bool(self._afk_tooltip_enabled))
        self._afk_tooltip_size_spin.setValue(
            max(50, min(200, int(self._afk_tooltip_size)))
        )
        self._afk_enabled_chk.setChecked(bool(self._afk_enabled))
        self._update_afk_status()
        self._update_afk_click_row()

    def _on_afk_setting_changed(self):
        self._afk_key = self._afk_key_btn.text().lower()
        self._update_afk_click_row()
        self._afk_press_count = self._afk_press_spin.value()
        self._afk_interval = self._afk_interval_spin.value()
        self._afk_tooltip_enabled = self._afk_tooltip_chk.isChecked()
        self._afk_only_when_idle = self._afk_idle_chk.isChecked()
        self._save_afk_settings()
        if (
            getattr(self, "_afk_enabled", False)
            and self._afk_enabled_chk.isChecked()
        ):
            actions.start_anti_afk(
                self._afk_key,
                self._afk_press_count,
                self._afk_interval,
                self._afk_tooltip_enabled,
                self._afk_only_when_idle,
            )

    def _on_afk_window_mode_changed(self, _index: int = 0) -> None:
        actions.save_ui_setting("anti_afk_maximize", bool(self._afk_window_combo.currentData()))
        self._update_afk_click_row()

    def _update_afk_click_row(self) -> None:
        if not hasattr(self, "_afk_click_spins"):
            return
        mouse = actions._is_afk_mouse_action(getattr(self, "_afk_key", ""))
        maximize = bool(self._afk_window_combo.currentData())
        usable = mouse and not maximize
        for spin in self._afk_click_spins:
            spin.setEnabled(usable)
        self._afk_click_hint.setText(
            "" if usable else ("mouse keys only" if not mouse else "clicks under the cursor")
        )

    def _on_afk_use_f13(self):
        self._key_grab_active = False
        self._afk_key_hint.hide()
        self._afk_key_btn.setText("F13")
        self._on_afk_setting_changed()

    def _on_afk_record_key(self):
        self._afk_key_btn.setText("...")
        self._afk_key_hint.show()
        self._afk_key_btn.setFocus()
        self._key_grab_active = True

    def _on_afk_debug_trigger(self):
        actions.trigger_anti_afk()

    def _show_afk_tooltip_preview(self):
        cursor = QCursor.pos()
        self._afk_tooltip.show_message(
            "Anti-AFK Maintenance in 30s",
            cursor.x(),
            cursor.y(),
        )

    def _on_afk_tooltip_preview(self):
        self._afk_tooltip_preview_visible = not self._afk_tooltip_preview_visible
        if self._afk_tooltip_preview_visible:
            self._afk_tooltip_preview_btn.setText("Hide Tooltip")
            self._show_afk_tooltip_preview()
        else:
            self._afk_tooltip_preview_btn.setText("Show Tooltip")
            self._afk_tooltip.hide()

    def _on_afk_tooltip_size_changed(self, value):
        self._afk_tooltip_size = int(value)
        actions.save_ui_setting("anti_afk_tooltip_size", self._afk_tooltip_size)
        if hasattr(self, "_afk_tooltip"):
            self._afk_tooltip.set_size_percent(self._afk_tooltip_size)
            if getattr(self, "_afk_tooltip_preview_visible", False):
                self._show_afk_tooltip_preview()
    
    def _on_afk_tooltip_emit(self, message, x, y):
        self._bridge.afk_tooltip.emit(message, x, y)
    
    def _on_afk_tooltip_signal(self, message, x, y):
        if message is None:
            if self._afk_tooltip_preview_visible:
                self._show_afk_tooltip_preview()
            else:
                self._afk_tooltip.hide()
        else:
            self._afk_tooltip.show_message(message, x, y)

    def eventFilter(self, obj, event): # Handle key recording via event filter on the key button
        if obj is getattr(self, "_clients_viewport", None) and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._relayout_client_cards)
            return False
        if obj == self._afk_key_btn and self._key_grab_active:
            if event.type() == event.Type.KeyPress:
                key_code = event.key()
                modifiers = event.modifiers()
                
                if key_code == Qt.Key_Escape:
                    self._key_grab_active = False
                    self._afk_key_hint.hide()
                    self._afk_key_btn.setText(self._afk_key.upper())
                    return True
                
                key_text = ""
                
                char_text = event.text().upper()
                if char_text and len(char_text) == 1 and char_text.isalpha() or char_text and len(char_text) == 1 and char_text.isdigit():
                    key_text = char_text
                
                if not key_text:
                    key_map = {
                        Qt.Key_Space: "SPACE",
                        Qt.Key_Tab: "TAB",
                        Qt.Key_Backspace: "BACKSPACE",
                        Qt.Key_Return: "ENTER",
                        Qt.Key_Enter: "NUMPADENTER",
                        Qt.Key_Delete: "DELETE",
                        Qt.Key_Insert: "INSERT",
                        Qt.Key_Home: "HOME",
                        Qt.Key_End: "END",
                        Qt.Key_PageUp: "PGUP",
                        Qt.Key_PageDown: "PGDOWN",
                        Qt.Key_Down: "DOWN",
                        Qt.Key_Left: "LEFT",
                        Qt.Key_Right: "RIGHT",
                        Qt.Key_Up: "UP",

                        Qt.Key_F1: "F1", Qt.Key_F2: "F2", Qt.Key_F3: "F3",
                        Qt.Key_F4: "F4", Qt.Key_F5: "F5", Qt.Key_F6: "F6",
                        Qt.Key_F7: "F7", Qt.Key_F8: "F8", Qt.Key_F9: "F9",
                        Qt.Key_F10: "F10", Qt.Key_F11: "F11", Qt.Key_F12: "F12",

                        Qt.Key_Shift: "SHIFT",
                        Qt.Key_Control: "CTRL",
                        Qt.Key_Alt: "ALT",
                        Qt.Key_Meta: "WIN",
                        Qt.Key_AltGr: "ALTGR",

                        Qt.Key_CapsLock: "CAPSLOCK",
                        Qt.Key_NumLock: "NUMLOCK",
                        Qt.Key_ScrollLock: "SCROLLLOCK",

                        Qt.Key_Minus: "-",
                        Qt.Key_Equal: "=",
                        Qt.Key_BracketLeft: "[",
                        Qt.Key_BracketRight: "]",
                        Qt.Key_Backslash: "\\",
                        Qt.Key_Semicolon: ";",
                        Qt.Key_QuoteLeft: "'",
                        Qt.Key_Comma: ",",
                        Qt.Key_Period: ".",
                        Qt.Key_Slash: "/",
                        Qt.Key_QuoteLeft: "`",

                        Qt.Key_A: "A", Qt.Key_B: "B", Qt.Key_C: "C",
                        Qt.Key_D: "D", Qt.Key_E: "E", Qt.Key_F: "F",
                        Qt.Key_G: "G", Qt.Key_H: "H", Qt.Key_I: "I",
                        Qt.Key_J: "J", Qt.Key_K: "K", Qt.Key_L: "L",
                        Qt.Key_M: "M", Qt.Key_N: "N", Qt.Key_O: "O",
                        Qt.Key_P: "P", Qt.Key_Q: "Q", Qt.Key_R: "R",
                        Qt.Key_S: "S", Qt.Key_T: "T", Qt.Key_U: "U",
                        Qt.Key_V: "V", Qt.Key_W: "W", Qt.Key_X: "X",
                        Qt.Key_Y: "Y", Qt.Key_Z: "Z",
                        Qt.Key_0: "0", Qt.Key_1: "1", Qt.Key_2: "2",
                        Qt.Key_3: "3", Qt.Key_4: "4", Qt.Key_5: "5",
                        Qt.Key_6: "6", Qt.Key_7: "7", Qt.Key_8: "8",
                        Qt.Key_9: "9",
                    }
                    key_text = key_map.get(key_code, "")
                    
                    if not key_text and Qt.Key_0 <= key_code <= Qt.Key_9:
                        if modifiers & Qt.KeyboardModifier.KeypadModifier:
                            key_text = f"NUMPAD{chr(key_code)}"
                
                if key_text:
                    self._afk_key = key_text.lower()
                    self._afk_key_btn.setText(key_text)
                    self._afk_key_hint.hide()
                    self._key_grab_active = False
                    self._on_afk_setting_changed()
                else:
                    self._key_grab_active = False
                    self._afk_key_hint.hide()
                    self._afk_key_btn.setText(self._afk_key.upper())
                return True

            if event.type() == QEvent.MouseButtonPress:
                button = event.button()

                mouse_map = {
                    Qt.LeftButton: "LMB",
                    Qt.RightButton: "RMB",
                    Qt.MiddleButton: "MMB",
                    Qt.BackButton: "MBACK",
                    Qt.ForwardButton: "MFWD",
                }

                key_text = mouse_map.get(button)

                if key_text:
                    self._afk_key = key_text.lower()
                    self._afk_key_btn.setText(key_text)
                    self._afk_key_hint.hide()
                    self._key_grab_active = False
                    self._on_afk_setting_changed()
                return True
        return super().eventFilter(obj, event)

    def _on_afk_enabled_changed(self, state):
        self._afk_enabled = (state == Qt.CheckState.Checked.value)
        self._save_afk_settings()
        self._update_afk_status()
        if self._afk_enabled:
            actions.start_anti_afk(
                self._afk_key,
                self._afk_press_count,
                self._afk_interval,
                self._afk_tooltip_enabled,
                self._afk_only_when_idle,
            )
        else:
            actions.stop_anti_afk()

    def _update_afk_status(self):
        status = "Running" if self._afk_enabled else "Stopped"
        color = self._AR_ACTIVE_COLOR if self._afk_enabled else self._AR_INACTIVE_COLOR
        self._afk_status_lbl.setText(f"●  {status}")
        self._afk_status_lbl.setStyleSheet(f"color: {color}; font-size: 11px;")
        self._afk_debug_btn.setEnabled(self._afk_enabled)

    def _save_afk_settings(self):
        actions.save_ui_setting("anti_afk_key", self._afk_key)
        actions.save_ui_setting("anti_afk_press_count", self._afk_press_count)
        actions.save_ui_setting("anti_afk_interval", self._afk_interval)
        actions.save_ui_setting("anti_afk_tooltip_enabled", self._afk_tooltip_enabled)
        actions.save_ui_setting("anti_afk_tooltip_size", self._afk_tooltip_size)
        actions.save_ui_setting("anti_afk_enabled", self._afk_enabled)
        actions.save_ui_setting("anti_afk_only_when_idle", self._afk_only_when_idle)

    def _build_multi_roblox_panel(self) -> QFrame: # Multi Roblox
        panel = QFrame()
        panel.setObjectName("card")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(22, 18, 22, 8)
        lay.setSpacing(0)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 14)
        hdr.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(3)
        ttl = QLabel("Client mode")
        ttl.setObjectName("sectionTitle")
        words.addWidget(ttl)
        desc = QLabel("Lets several Roblox clients run at the same time, one per account.")
        desc.setWordWrap(True)
        desc.setObjectName("hint")
        words.addWidget(desc)
        hdr.addLayout(words, 1)
        self._mr_status_lbl = QLabel("●  Off")
        self._mr_status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        hdr.addWidget(self._mr_status_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self._mr_enabled_chk = QCheckBox("Enabled")
        self._mr_enabled_chk.setStyleSheet("QCheckBox { font-weight: 600; }")
        self._mr_enabled_chk.stateChanged.connect(self._on_mr_enabled_changed)
        hdr.addWidget(self._mr_enabled_chk, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(hdr)

        self._mr_default_radio = QRadioButton("Default")
        self._mr_default_radio.setToolTip(
            "Uses a Windows mutex (ROBLOX_singletonEvent) to allow multiple\n"
            "Roblox instances. Works without administrator rights.\n"
            "Also applies the Error 773 (cookie lock) fix automatically."
        )
        self._mr_default_radio.toggled.connect(self._on_mr_method_changed)
        self._mr_handle64_radio = QRadioButton("Handle64")
        self._mr_handle64_radio.setToolTip(
            "Uses handle64.exe (Sysinternals) to close the singleton handle\n"
            "in each Roblox process as it launches. More reliable but\n"
            "REQUIRES administrator privileges and handle64.exe to be present."
        )
        self._mr_handle64_radio.toggled.connect(self._on_mr_method_changed)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Method", "Default holds Roblox's lock and needs no admin rights. "
                      "Handle64 closes it in each client and needs admin.",
            self._mr_default_radio, self._mr_handle64_radio,
        ))

        self._mr_h64_status_lbl = QLabel()
        self._mr_h64_status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        self._mr_dl_btn = QPushButton("Download")
        self._mr_dl_btn.setObjectName("ghost")
        self._mr_dl_btn.setToolTip(
            "Downloads handle64.exe from Sysinternals (Microsoft)\n"
            "and saves it to the AccountManagerData folder."
        )
        self._mr_dl_btn.clicked.connect(self._on_mr_download_handle64)
        lay.addWidget(_hairline())
        lay.addWidget(_form_row(
            "Handle64", "Microsoft's Sysinternals tool, saved next to your data.",
            self._mr_h64_status_lbl, self._mr_dl_btn,
        ))

        # Load saved state
        self._load_mr_settings()
        return panel

    def _is_admin(self) -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    def _load_mr_settings(self):
        saved = actions.load_ui_settings()
        self._mr_method = saved.get("multi_roblox_method", "default")
        self._mr_enabled = saved.get("multi_roblox_enabled", False)

        handle64_available = bool(actions.find_handle64())
        self._mr_handle64_radio.setEnabled(handle64_available)

        self._mr_handle64_radio.blockSignals(True)
        self._mr_default_radio.blockSignals(True)
        if self._mr_method == "handle64" and handle64_available:
            self._mr_handle64_radio.setChecked(True)
        else:
            if self._mr_method == "handle64" and not handle64_available:
                self._mr_method = "default"
                actions.save_ui_setting("multi_roblox_method", "default")
            self._mr_default_radio.setChecked(True)
        self._mr_handle64_radio.blockSignals(False)
        self._mr_default_radio.blockSignals(False)

        self._mr_enabled_chk.blockSignals(True)
        self._mr_enabled_chk.setChecked(self._mr_enabled)
        self._mr_enabled_chk.blockSignals(False)
        self._update_mr_h64_status()
        self._update_mr_status()

        if self._mr_enabled:
            self._start_multi_roblox()

    def _update_mr_h64_status(self):
        path = actions.find_handle64()
        if path:
            self._mr_h64_status_lbl.setText("Installed")
            self._mr_h64_status_lbl.setStyleSheet("color: #73C192; font-size: 11px;")
            self._mr_handle64_radio.setEnabled(True)
            self._mr_dl_btn.setText("Downloaded")
            self._mr_dl_btn.setEnabled(False)
        else:
            self._mr_h64_status_lbl.setText("Not installed")
            self._mr_h64_status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
            self._mr_handle64_radio.setEnabled(False)
            self._mr_dl_btn.setText("Download Handle64")
            self._mr_dl_btn.setEnabled(True)

    def _on_mr_method_changed(self, checked: bool = False):
        if not checked:
            return
        if self._mr_handle64_radio.isChecked():
            if not self._is_admin():
                self._mr_ask_restart_as_admin()
                self._mr_default_radio.blockSignals(True)
                self._mr_handle64_radio.blockSignals(True)
                self._mr_default_radio.setChecked(True)
                self._mr_default_radio.blockSignals(False)
                self._mr_handle64_radio.blockSignals(False)
                self._mr_method = "default"
                actions.save_ui_setting("multi_roblox_method", self._mr_method)
                if self._mr_enabled:
                    self._stop_multi_roblox()
                    self._start_multi_roblox()
                return
            self._mr_method = "handle64"
        else:
            self._mr_method = "default"
        actions.save_ui_setting("multi_roblox_method", self._mr_method)
        if self._mr_enabled:
            self._stop_multi_roblox()
            self._start_multi_roblox()
        else:
            self._update_mr_status()

    def _on_mr_enabled_changed(self, state):
        try:
            self._mr_enabled = (state == Qt.CheckState.Checked.value)
            actions.save_ui_setting("multi_roblox_enabled", self._mr_enabled)

            if self._mr_enabled:
                QTimer.singleShot(0, self._start_multi_roblox)
            else:
                self._stop_multi_roblox()

            self._update_mr_status()
            
        except Exception as e:
            print(f"Error in _on_mr_enabled_changed: {e}")

    def _start_multi_roblox(self):
        if actions.is_multi_roblox_running(self._mr_method):
            self._update_mr_status()
            return

        if self._mr_method == "default":
            # A tray app counts too when tray cleanup is off: enable_multi_roblox then
            # refuses it, so offer to close it here rather than fail with an error.
            roblox_running = actions.is_roblox_running() or (
                not actions.load_ui_settings().get("close_roblox_tray_apps", True)
                and bool(presence_mod.tray_apps())
            )
            if roblox_running:
                reply = QMessageBox.question(
                    self,
                    "Multi Roblox",
                    "Roblox is currently running.\n"
                    "Multi Roblox (default) must be enabled before Roblox starts.\n"
                    "Do you want to close all Roblox processes now?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                if reply == QMessageBox.StandardButton.Yes:
                    actions.kill_roblox()
                    deadline = time.time() + 3.0
                    while time.time() < deadline and actions.is_roblox_running():
                        time.sleep(0.2)
                else:
                    self._mr_enabled = False
                    self._mr_enabled_chk.blockSignals(True)
                    self._mr_enabled_chk.setChecked(False)
                    self._mr_enabled_chk.blockSignals(False)
                    actions.save_ui_setting("multi_roblox_enabled", False)
                    self._update_mr_status() 
                    return

        ok, msg = actions.enable_multi_roblox(self._mr_method)
        if not ok:
            if msg == "NEEDS_ADMIN":
                self._mr_ask_restart_as_admin()
            elif msg == "ROBLOX_RUNNING":
                QMessageBox.critical(
                    self,
                    "Multi Roblox",
                    "Roblox is still running. Close Roblox before enabling Default mode.",
                )
            elif msg == "HANDLE64_NOT_FOUND":
                QMessageBox.critical(
                    self,
                    "Multi Roblox",
                    "Handle64 was not found. Download Handle64 before enabling this mode.",
                )
            elif msg == "MUTEX_CREATE_FAILED":
                QMessageBox.critical(
                    self,
                    "Multi Roblox",
                    "Windows could not create the Roblox singleton mutex. "
                    "Check the console for the Windows error code.",
                )
            else:
                QMessageBox.critical(
                    self,
                    "Multi Roblox",
                    f"Multi Roblox could not be started.\n\n{msg}",
                )
            self._mr_enabled = False
            self._mr_enabled_chk.blockSignals(True)
            self._mr_enabled_chk.setChecked(False)
            self._mr_enabled_chk.blockSignals(False)
            actions.save_ui_setting("multi_roblox_enabled", False)
            self._update_mr_status()
        else:
            self._update_mr_status()

    def _mr_ask_restart_as_admin(self):
        reply = QMessageBox.question(
            self,
            "Administrator Required",
            "The program is not running as administrator.\n\n"
            "Handle64 mode requires administrator privileges.\n\n"
            "Do you want to relaunch the app as administrator?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                executable = sys.executable
                args = sys.argv[1:] if getattr(sys, "frozen", False) else list(sys.argv)
                if RELAUNCH_ARG not in args:
                    args.append(RELAUNCH_ARG) # tells the new copy to wait for this one to close
                params = " ".join(f'"{a}"' for a in args)
                os.environ.clear() # the relaunched exe must not inherit this onefile run's _PYI_* state
                os.environ.update(get_clean_child_env())
                shell32 = ctypes.WinDLL("shell32")
                shell32.ShellExecuteW.restype = ctypes.c_void_p
                result = shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
                if (result or 0) <= 32:
                    # UAC was declined or the start failed; keep this window open.
                    print(f"[WARNING] Administrator relaunch did not start (code {result}).")
                    return
                self._tray_exit_requested = True
                QApplication.quit()
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Failed to restart as administrator:\n{e}")

    def _stop_multi_roblox(self):
        actions.disable_multi_roblox()
        self._update_mr_status()

    def _update_mr_status(self):
        method_str = "Handle64" if getattr(self, "_mr_method", "default") == "handle64" else "Default"
        running = actions.is_multi_roblox_running(getattr(self, "_mr_method", "default"))
        if running:
            self._mr_status_lbl.setText(f"●  On · {method_str}")
            self._mr_status_lbl.setStyleSheet("color: #73C192; font-size: 11px;")
        else:
            self._mr_status_lbl.setText("●  Off")
            self._mr_status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")

    def _on_mr_download_handle64(self):
        self._mr_dl_btn.setText("Downloading...")
        self._mr_dl_btn.setEnabled(False)

        def _thread():
            ok = actions.download_handle64()
            self._bridge.mr_download_done.emit(ok)

        threading.Thread(target=_thread, daemon=True).start()

    def _build_settings_panel(self) -> QFrame: # Settings panel
        """Settings: categories (and a search box) on the left; for each category one scrolling
        page of cards on the right. Every row is a name and one line of help on the left and
        its control on the right. A row that only matters while another is on sits indented
        under it and greys out with it. Rarely needed tools fold away in Advanced."""
        panel = QFrame()
        panel.setObjectName("centerPanel")

        root_lay = QHBoxLayout(panel)
        root_lay.setContentsMargins(10, 4, 10, 10)
        root_lay.setSpacing(14)

        # Left: search and the category list
        cat_panel = QFrame()
        cat_panel.setObjectName('settingsNavSurface')
        cat_panel.setFixedWidth(200)
        cat_panel.setStyleSheet(
            "QFrame#settingsNavSurface { background: transparent; border: 0; }"
        )
        cat_lay = QVBoxLayout(cat_panel)
        cat_lay.setContentsMargins(0, 2, 0, 10)
        cat_lay.setSpacing(2)

        self._settings_search = QLineEdit()
        self._settings_search.setObjectName("searchField")
        self._settings_search.setPlaceholderText("Search settings")
        self._settings_search.setClearButtonEnabled(True)
        self._settings_search.addAction(_svg_icon("search", MUTED), QLineEdit.ActionPosition.LeadingPosition)
        cat_lay.addWidget(self._settings_search)
        cat_lay.addSpacing(6)
        settings_results = QListWidget()
        settings_results.setObjectName("settingsResults")
        settings_results.setFrameShape(QFrame.Shape.NoFrame)
        settings_results.setWordWrap(True)
        settings_results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        settings_results.setVisible(False)

        cat_header = QLabel("CATEGORIES")
        cat_header.setObjectName("navSection")
        cat_lay.addWidget(cat_header)

        content_stack = QStackedWidget()
        content_stack.setStyleSheet("QStackedWidget { background: transparent; }")
        cat_buttons: list[QPushButton] = []

        def _switch_cat(idx: int):
            content_stack.setCurrentIndex(idx)
            for page, button in enumerate(cat_buttons):
                button.setChecked(page == idx)

        for page_index, (name, icon, about) in enumerate(SETTINGS_CATEGORIES):
            btn = QPushButton(name.replace("&", "&&"))
            btn.setObjectName("navTab")
            btn.setCheckable(True)
            btn.setChecked(page_index == 0)
            btn.setIcon(_svg_icon(icon, FAINT, TEXT))
            btn.setIconSize(QSize(15, 15))
            btn.setToolTip(about)
            btn.clicked.connect(lambda _=False, idx=page_index: _switch_cat(idx))
            cat_lay.addWidget(btn)
            cat_buttons.append(btn)

        cat_lay.addWidget(settings_results, 1)
        cat_lay.addStretch(1)
        self._settings_switch_cat = _switch_cat
        self._settings_stack = content_stack

        def _search_settings(text: str) -> None:
            searching = bool(text.strip())
            for button in cat_buttons:
                button.setVisible(not searching)
            cat_header.setText("RESULTS" if searching else "CATEGORIES")
            settings_results.setVisible(searching)
            settings_results.clear()
            if not searching:
                return
            for label, _tip, page, category, widget in self._settings_matches(text):
                item = QListWidgetItem(f"{label}  ·  {category}")
                item.setData(Qt.ItemDataRole.UserRole, (page, widget))
                item.setToolTip(_tip or label)
                settings_results.addItem(item)
            if not settings_results.count():
                empty = QListWidgetItem("Nothing found")
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                settings_results.addItem(empty)

        def _open_result(item: QListWidgetItem) -> None:
            target = item.data(Qt.ItemDataRole.UserRole)
            if target:
                self._settings_goto(*target)

        self._settings_search.textChanged.connect(_search_settings)
        settings_results.itemClicked.connect(_open_result)
        self._settings_search.returnPressed.connect(
            lambda: settings_results.count() and _open_result(settings_results.item(0))
        )

        root_lay.addWidget(cat_panel)
        root_lay.addWidget(content_stack, 1)

        # Builders shared by every page
        S = actions.load_ui_settings() # Snapshot for initial values
        self._settings_index = []           # (label, help, page, category, widget) for search
        self._settings_fold_of = {}         # row -> opens the folded card it sits in
        built = {"page": -1, "fold": None, "rows": {}}

        def _page() -> QVBoxLayout:
            """The next category's page: its name, what it holds, then its cards."""
            built["page"] += 1
            name, _icon, about = SETTINGS_CATEGORIES[built["page"]]
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            sa.setStyleSheet("QScrollArea { background: transparent; border: none; }")
            body = QWidget()
            body.setStyleSheet(".QWidget { background: transparent; }")
            outer = QHBoxLayout(body)
            outer.setContentsMargins(2, 0, 12, 16)
            column_host = QWidget()
            column_host.setStyleSheet(".QWidget { background: transparent; }")
            column_host.setMaximumWidth(880)
            column = QVBoxLayout(column_host)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(10)
            outer.addWidget(column_host, 1)
            title = QLabel(name)
            title.setStyleSheet(f"color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 17px; font-weight: 600;")
            column.addWidget(title)
            sub = QLabel(about)
            sub.setObjectName("hint")
            column.addWidget(sub)
            column.addSpacing(4)
            sa.setWidget(body)
            content_stack.addWidget(sa)
            return column

        def _end_page(column: QVBoxLayout) -> None:
            column.addStretch(1)
            built["fold"] = None

        def _card(column: QVBoxLayout, title: str, note: str = "", folded: bool = False) -> QVBoxLayout:
            """A card of rows. Folded: only its title shows until clicked."""
            card = QFrame()
            card.setObjectName("card")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(16, 10, 16, 6)
            lay.setSpacing(0)
            column.addWidget(card)
            if folded:
                head = QPushButton(title.upper())
                head.setObjectName("foldHead")
                head.setCursor(Qt.CursorShape.PointingHandCursor)
                head.setIcon(_svg_icon("chevron-right", FAINT))
                head.setIconSize(QSize(12, 12))
                lay.addWidget(head)
                inner = QWidget()
                inner.setStyleSheet(".QWidget { background: transparent; }")
                inner_lay = QVBoxLayout(inner)
                inner_lay.setContentsMargins(0, 0, 0, 0)
                inner_lay.setSpacing(0)
                inner.setVisible(False)
                lay.addWidget(inner)

                def _open(show: bool = True) -> None:
                    inner.setVisible(show)
                    head.setIcon(_svg_icon("chevron" if show else "chevron-right", FAINT))

                head.clicked.connect(lambda: _open(not inner.isVisible()))
                built["fold"] = _open
                lay = inner_lay
            else:
                built["fold"] = None
                head = QLabel(title.upper())
                head.setStyleSheet(
                    f"color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;"
                )
                lay.addWidget(head)
            if note:
                note_lbl = QLabel(note)
                note_lbl.setObjectName("hint")
                note_lbl.setWordWrap(True)
                note_lbl.setContentsMargins(0, 4, 0, 2)
                lay.addWidget(note_lbl)
            built["rows"][id(lay)] = 0
            return lay

        def _index(label: str, hint: str, widget: QWidget) -> None:
            page = built["page"]
            self._settings_index.append((label, hint, page, SETTINGS_CATEGORIES[page][0], widget))
            if built["fold"] is not None:
                self._settings_fold_of[widget] = built["fold"]

        def _row(lay: QVBoxLayout, title: str, hint="", *controls, indent: int = 0,
                 wide: bool = False) -> QWidget:
            """One setting: its name and help on the left, its controls on the right.
            `hint` may be a QLabel that other code keeps up to date."""
            row = QWidget()
            row.setObjectName("settingRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            stack = QVBoxLayout(row)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(0)
            if built["rows"].get(id(lay)):
                stack.addWidget(_hairline())    # inside the row, so it hides with it
            h = QHBoxLayout()
            h.setContentsMargins(indent, 8, 0, 8)
            h.setSpacing(14)
            stack.addLayout(h)
            words = QVBoxLayout()
            words.setContentsMargins(0, 0, 0, 0)
            words.setSpacing(1)
            title_lbl = QLabel(title)
            title_lbl.setStyleSheet(f"color: {TEXT}; font-size: 12px; font-weight: 600;")
            words.addWidget(title_lbl)
            hint_text = ""
            if isinstance(hint, QLabel):
                hint.setObjectName("hint")
                hint.setWordWrap(True)
                words.addWidget(hint)
            elif hint:
                hint_text = hint
                hint_lbl = QLabel(hint)
                hint_lbl.setObjectName("hint")
                hint_lbl.setWordWrap(True)
                words.addWidget(hint_lbl)
            h.addLayout(words, 1)
            right = QHBoxLayout()
            right.setContentsMargins(0, 0, 0, 0)
            right.setSpacing(8)
            for control in controls:
                if isinstance(control, QLayout):
                    right.addLayout(control)
                else:
                    right.addWidget(control)
            h.addLayout(right, 1 if wide else 0)
            h.setAlignment(right, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
            built["rows"][id(lay)] = built["rows"].get(id(lay), 0) + 1
            lay.addWidget(row)
            _index(title, hint_text, row)
            return row

        def _depends(switch: QCheckBox, *rows: QWidget) -> None:
            """`rows` only matter while `switch` is on."""
            def _apply(_=None):
                on = switch.isChecked() and switch.isEnabled()
                for row in rows:
                    row.setEnabled(on)
            switch.toggled.connect(_apply)
            _apply()

        def _toggle(key: str, default: bool = False, on_change=None) -> _Switch:
            switch = _Switch(bool(S.get(key, default)))

            def _save(checked: bool) -> None:
                actions.save_ui_setting(key, bool(checked))
                if on_change:
                    on_change(bool(checked))

            switch.toggled.connect(_save)
            return switch

        def _spin(key: str, low: int, high: int, default: int, suffix: str = "", special: str = "",
                  on_change=None, step: int = 1, width: int = 108) -> QSpinBox:
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setSingleStep(step)
            value = S.get(key, default)
            try:
                spin.setValue(int(default if value is None else value))
            except (TypeError, ValueError):
                spin.setValue(default)
            spin.setSuffix(suffix)
            if special:
                spin.setSpecialValueText(special)
            spin.setFixedSize(width, 30)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)

            def _save(value):
                actions.save_ui_setting(key, int(value))
                if on_change:
                    on_change(int(value))

            spin.valueChanged.connect(_save)
            return spin

        def _combo(key: str, items: list[tuple[str, str]], default: str, on_change=None,
                   width: int = 210) -> QComboBox:
            combo = QComboBox()
            for label, value in items:
                combo.addItem(label, value)
            current = combo.findData(S.get(key, default))
            combo.setCurrentIndex(current if current >= 0 else max(0, combo.findData(default)))
            combo.setFixedSize(width, 30)

            def _save(_index_unused: int) -> None:
                value = combo.currentData()
                actions.save_ui_setting(key, value)
                if on_change:
                    on_change(value)

            combo.currentIndexChanged.connect(_save)
            return combo

        def _button(text: str, slot, name: str = "") -> QPushButton:
            button = QPushButton(text)
            if name:
                button.setObjectName(name)
            button.clicked.connect(slot)
            return button

        def _note(lay: QVBoxLayout, label: QLabel) -> QLabel:
            """A status line under a card's rows (kept up to date elsewhere)."""
            label.setObjectName("hint")
            label.setWordWrap(True)
            label.setContentsMargins(0, 0, 0, 8)
            lay.addWidget(label)
            return label

        # 0 General
        col = _page()
        c = _card(col, "Window")
        self._sett_topmost_chk = _toggle("enable_topmost", on_change=self._on_sett_topmost)
        _row(c, "Always on top", "Keep NIGHT MANAGER above other windows.", self._sett_topmost_chk)
        self._sett_tray_chk = _toggle("hide_to_system_tray", on_change=self._on_sett_tray)
        _row(c, "Close to the tray", "Closing the window keeps the app running in the system tray.",
             self._sett_tray_chk)
        _row(c, "Streamer mode", "\"Account 1\", \"Account 2\"... instead of names, and no avatars.",
             _toggle("streamer_mode", on_change=lambda _value: self._on_streamer_mode()))

        c = _card(col, "Startup and updates")
        self._sett_startup_chk = _Switch(windows_startup_mod.is_startup_enabled())
        self._sett_startup_chk.stateChanged.connect(self._on_sett_startup)
        _row(c, "Start with Windows", "Opens when you sign in to Windows.", self._sett_startup_chk)
        _sm_path = os.path.join(
            os.environ.get("APPDATA", ""),
            "Microsoft", "Windows", "Start Menu", "Programs",
            f"{APP_NAME}.lnk"
        )
        self._sett_startmenu_chk = _Switch(os.path.exists(_sm_path))
        self._sett_startmenu_chk.stateChanged.connect(
            lambda state: self._on_sett_start_menu(state, _sm_path)
        )
        _row(c, "Start Menu shortcut", "", self._sett_startmenu_chk)
        self._sett_update_chk = _toggle("check_updates_on_startup", default=True)
        _row(c, "Check for updates", "Looks for a new version each time the app starts.", self._sett_update_chk)
        self._sett_auto_install_chk = _toggle("auto_install_updates", default=True)
        auto_install_row = _row(
            c, "Install them by itself", "Downloads in the background and restarts into it when nothing runs.",
            self._sett_auto_install_chk, indent=18,
        )
        _depends(self._sett_update_chk, auto_install_row)

        c = _card(col, "Account list")
        self._sett_multisel_chk = _toggle("enable_multi_select", on_change=self._on_sett_multi_select)
        _row(c, "Select several accounts", "Ctrl or Shift + click, to launch or edit many at once.",
             self._sett_multisel_chk)
        self._sett_monitoring_chk = _toggle("presence_indicator", on_change=self._on_sett_presence_indicator)
        _row(c, "Activity on account rows", "Online status, and the RAM and CPU each client uses (read on this PC).",
             self._sett_monitoring_chk)
        if S.get("presence_indicator", False):
            self._start_presence_scanner()
        self._sett_mg_spin = _spin("max_recent_games", 5, 50, 10)
        _row(c, "Recent games to keep", "", self._sett_mg_spin)
        _end_page(col)

        # 1 Launching
        col = _page()
        c = _card(col, "Launcher")
        _cur_launcher = S.get("roblox_launcher", "default")
        self._sett_custom_launcher_edit = QLineEdit()
        self._sett_custom_launcher_edit.setPlaceholderText("Path to the launcher .exe")
        self._sett_custom_launcher_edit.setText(str(S.get("custom_roblox_launcher_path", "") or ""))
        self._sett_custom_launcher_edit.editingFinished.connect(
            lambda: actions.save_ui_setting(
                "custom_roblox_launcher_path",
                self._sett_custom_launcher_edit.text(),
            )
        )
        self._sett_browse_btn = _button("Browse", self._on_sett_browse_launcher)
        launcher_combo = _combo("roblox_launcher", [
            ("Automatic (roblox://)", "default"),
            ("Bloxstrap", "bloxstrap"),
            ("Fishstrap", "fishstrap"),
            ("Froststrap", "froststrap"),
            ("Roblox client (.exe)", "client"),
            ("Custom launcher", "custom"),
        ], "default", on_change=lambda value: custom_row.setVisible(value == "custom"))
        _row(c, "Launch with", "What starts Roblox when you join a game.", launcher_combo)
        custom_row = _row(c, "Custom launcher", "", self._sett_custom_launcher_edit, self._sett_browse_btn,
                          indent=18, wide=True)
        custom_row.setVisible(_cur_launcher == "custom")

        c = _card(col, "Every client you launch",
                  "Set just for the clients NIGHT MANAGER starts; your own Roblox settings come back "
                  "as soon as each one has read them.")
        self._sett_confirm_chk = _toggle("confirm_before_launch")
        _row(c, "Ask before launching", "A yes/no question before any join or launch.", self._sett_confirm_chk)
        self._sett_launch_delay_spin = QDoubleSpinBox()
        self._sett_launch_delay_spin.setRange(0.0, 300.0)
        self._sett_launch_delay_spin.setDecimals(1)
        self._sett_launch_delay_spin.setSingleStep(0.5)
        self._sett_launch_delay_spin.setValue(actions.get_launch_delay_seconds(S))
        self._sett_launch_delay_spin.setSuffix(" s")
        self._sett_launch_delay_spin.setFixedSize(108, 30)
        self._sett_launch_delay_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sett_launch_delay_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
        self._sett_launch_delay_spin.valueChanged.connect(
            lambda value: actions.save_ui_setting("launch_delay_seconds", round(float(value), 1))
        )
        _row(c, "Wait between accounts", "When several launch at once. 0 = no extra wait.",
             self._sett_launch_delay_spin)
        _row(c, "FPS cap", "Lower = less CPU and GPU per client.",
             _spin("launch_fps_cap", 0, 360, 0, " FPS", "Roblox's own"))
        _row(c, "Lowest graphics", "Each client starts at graphics quality 1: far less GPU.",
             _toggle("launch_lowest_graphics"))
        self._main_accounts_lbl = QLabel(self._accounts_text("full_quality_accounts"))
        self._main_accounts_lbl.setObjectName("hint")
        _row(c, "Main accounts", "Accounts you play yourself: they keep your graphics and are never limited "
             "or restarted.", self._main_accounts_lbl, _button("Choose...", self._choose_main_accounts))

        c = _card(col, "Windows")
        rename_combo = QComboBox()
        for label, value in (("Off", "off"), ("Account name", "username"), ("Account note", "note")):
            rename_combo.addItem(label, value)
        rename_mode = S.get("rename_roblox_windows_mode", "username")
        rename_combo.setCurrentIndex(
            max(0, rename_combo.findData(rename_mode if S.get("rename_roblox_windows", False) else "off"))
        )
        rename_combo.setFixedSize(210, 30)

        def _on_rename(_index_unused: int) -> None:
            value = rename_combo.currentData()
            enabled = value != "off"
            actions.save_ui_setting("rename_roblox_windows", enabled)
            if enabled:
                self._on_sett_rename_mode(value, True)
            self._on_sett_rename_windows(enabled)

        rename_combo.currentIndexChanged.connect(_on_rename)
        _row(c, "Window titles", "Name each Roblox window after its account.", rename_combo)

        grid_on = bool(S.get("window_grid_enabled", False))
        self._sett_window_grid_chk = _toggle("window_grid_enabled", on_change=self._on_sett_window_grid)
        self._sett_window_grid_key_btn = _HotkeyCaptureButton(
            str(S.get("window_grid_keybind", window_grid_mod.DEFAULT_HOTKEY) or window_grid_mod.DEFAULT_HOTKEY)
        )
        self._sett_window_grid_key_btn.setFixedWidth(150)
        self._sett_window_grid_key_btn.setEnabled(grid_on)
        self._sett_window_grid_key_btn.setToolTip(
            "Click to record a global keybind. Press Escape to cancel.\n"
            f"Default: {window_grid_mod.DEFAULT_HOTKEY}"
        )
        self._sett_window_grid_key_btn.recording_started.connect(self._unregister_window_grid_hotkey)
        self._sett_window_grid_key_btn.recording_canceled.connect(self._restore_window_grid_hotkey_after_recording)
        self._sett_window_grid_key_btn.sequence_changed.connect(self._on_sett_window_grid_keybind)
        _row(c, "Tile hotkey", "Arranges every Roblox window into a grid on the screen under the cursor.",
             self._sett_window_grid_key_btn, self._sett_window_grid_chk)
        self._sett_window_grid_size_spins = []
        size_controls: list = []
        for key, axis in (("window_grid_max_width", "width"), ("window_grid_max_height", "height")):
            if axis == "height":
                times = QLabel("×")
                times.setObjectName("hint")
                size_controls.append(times)
            spin = QSpinBox()
            spin.setRange(0, 7680)
            spin.setSingleStep(10)
            spin.setSpecialValueText("Fill")
            spin.setValue(int(S.get(key, 0) or 0))
            spin.setFixedSize(76, 30)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setEnabled(grid_on)
            spin.setToolTip(f"Largest tile {axis} in pixels. 0 = Fill.")
            spin.valueChanged.connect(lambda v, k=key: self._on_sett_window_grid_size(k, v))
            size_controls.append(spin)
            self._sett_window_grid_size_spins.append(spin)
        _row(c, "Largest tile", "Tiles can go smaller than Roblox normally allows. Fill = the whole screen.",
             *size_controls, indent=18)
        _row(c, "Free resizing", "Drag a Roblox window's edges below its ~800×600 minimum.",
             _toggle("free_resize_enabled", on_change=self._on_free_resize_toggled))
        _end_page(col)

        # 2 Memory & CPU
        col = _page()
        c = _card(col, "Memory",
                  "Roblox clients hold more memory the longer they run. Restarting one before the PC "
                  "runs out keeps the others, and the next one you open, from crashing.")
        recycler_chk = _toggle("memory_recycler_enabled", default=True)
        _row(c, "Restart clients before memory runs out",
             "Closes the background client using the most memory and rejoins it to the same server.",
             recycler_chk)
        recycle_rows = [
            _row(c, "When PC memory stays above", "For 30 seconds. At most one restart every 3 minutes.",
                 _spin("memory_recycler_percent", 50, 98, memory_recycler_mod.DEFAULT_PERCENT, " %"), indent=18),
            _row(c, "Or one client holds more than", "That client alone is restarted.",
                 _spin("recovery_memory_limit_mb", 0, 65536, 0, " MB", "No limit", step=256), indent=18),
        ]
        self._never_restart_lbl = QLabel(self._accounts_text("memory_recycler_never"))
        self._never_restart_lbl.setObjectName("hint")
        recycle_rows.append(_row(
            c, "Never restart", "Main accounts, the client you play and clients under 15 minutes old are "
            "always left alone.", self._never_restart_lbl, _button("Choose...", self._choose_never_restart),
            indent=18,
        ))
        _depends(recycler_chk, *recycle_rows)
        _row(c, "When memory is low before a launch",
             "Offers to restart the biggest background client first, so the new one doesn't crash while loading.",
             _combo("memory_launch_check", [
                 ("Ask me", memory_recycler_mod.LAUNCH_ASK),
                 ("Restart one by itself", memory_recycler_mod.LAUNCH_ALWAYS),
                 ("Don't check", memory_recycler_mod.LAUNCH_OFF),
             ], memory_recycler_mod.LAUNCH_ASK))
        self._memory_status = _note(c, QLabel(""))

        c = _card(col, "Background clients",
                  "Limits for the clients you aren't playing, set through Windows (nothing goes into Roblox). "
                  "The client in front, one still loading and main accounts are left alone; limits set on the "
                  "Clients page win over these.")
        limits_chk = _toggle("limits_background_enabled")
        _row(c, "Limit background clients", "", limits_chk)
        _depends(limits_chk, *[
            _row(c, "Cap their CPU", "Share of the whole CPU per client; their frame rate drops with it.",
                 _spin("limits_background_cpu_percent", 0, 100, 0, " %", "Fair share"),
                 _toggle("limits_background_cpu", default=True), indent=18),
            _row(c, "Efficiency mode", "Windows' EcoQoS, with lower CPU, memory, disk and GPU priority.",
                 _toggle("limits_background_efficiency", default=True), indent=18),
            _row(c, "Trim their memory every", "Moves it to the page file now and then; it comes back as used.",
                 _spin("limits_background_trim_minutes", 0, 240, 0, " min", "Never"), indent=18),
            _row(c, "Load shield", "While a client loads, the others get half their CPU so it gets in faster.",
                 _toggle("limits_load_shield", default=True), indent=18),
        ])

        c = _card(col, "Smooth play")
        plan = cpu_topology_mod.cached_plan()
        placement_chk = _toggle("limits_core_placement")
        placement_chk.setEnabled(plan.useful)
        _row(c, "Core placement", plan.summary + ("" if plan.useful else " Not useful on this PC."), placement_chk)
        self._tuner_combo = QComboBox()
        for label, value in (("Off", tuner_mod.OFF), ("Watch", tuner_mod.WATCH), ("Act", tuner_mod.ACT)):
            self._tuner_combo.addItem(label, value)
        self._tuner_combo.setCurrentIndex(max(0, self._tuner_combo.findData(tuner_mod.mode())))
        self._tuner_combo.setFixedSize(210, 30)
        self._tuner_combo.currentIndexChanged.connect(
            lambda _i: actions.save_ui_setting("tuner_mode", self._tuner_combo.currentData())
        )
        _row(c, "Tuner", "Watch tells you when the client you play gets choppy; Act also turns the background "
             "clients down until it's smooth again.", self._tuner_combo)
        _row(c, "Smooth means a 1% low of at least", "", _spin("tuner_target_low", 10, 240, 40, " FPS"), indent=18)
        self._tuner_status = _note(c, QLabel(""))
        self._frame_timing_allow = _button("Allow...", self._on_frame_timing_allow)
        self._frame_timing_allow.setToolTip("Adds your Windows user to Performance Log Users (asks for admin once).")
        self._frame_timing_status = QLabel("")
        _row(c, "FPS on client cards", self._frame_timing_status, self._frame_timing_allow,
             _toggle("frame_timing_enabled", on_change=lambda _v: self._on_frame_timing_toggled()))
        self._perf_status_timer = QTimer(self)
        self._perf_status_timer.setInterval(2000)
        self._perf_status_timer.timeout.connect(self._update_perf_status)
        self._perf_status_timer.start()
        _end_page(col)

        # 3 Recovery
        col = _page()
        c = _card(col, "Auto-Rejoin",
                  "For accounts on Auto-Rejoin. A drop is read from the client's own log within seconds, "
                  "and why Roblox dropped it decides what happens: a closed server is rejoined on another, "
                  "a ban or a join from another device is not. When 3 accounts drop within 30 s it counts as "
                  "an outage: one alert, and tries go on for up to 12 hours.")
        _row(c, "Restart frozen clients", "A client that hasn't responded for a minute is launched again.",
             _toggle("recovery_restart_on_hang"))
        _row(c, "Rejoin after I leave a game myself",
             "Off: leaving with the in-game Leave button stops Auto-Rejoin for that account.",
             _toggle("recovery_rejoin_after_leave"))
        _row(c, "Wait for memory before relaunching",
             "When there's no memory for one more client, a relaunch waits (up to 10 minutes) instead of crashing.",
             _toggle("wait_for_room", default=True))
        _row(c, "Keep the PC awake", "Windows doesn't sleep while a client runs; the screen may still turn off.",
             _toggle("keep_pc_awake", default=True))

        c = _card(col, "Crash breaker", "Stops relaunching an account that keeps failing, and waits longer "
                  "after each relaunch.")
        _row(c, "Give up after", "", _spin("recovery_breaker_max", 0, 50, 3, " relaunches", "Never", width=130))
        _row(c, "Counted within", "", _spin("recovery_breaker_window_min", 1, 240, 10, " min"))

        c = _card(col, "History")
        _row(c, "What happened", "Drops, rejoins, restarts and outages of the last 14 days.",
             _button("Activity", self._show_activity_log), _button("Crash History", self._show_crash_history))
        _end_page(col)

        # 4 Hotkeys & Timers
        col = _page()
        c = _card(col, "Hotkeys", "These work anywhere, even with Roblox in front. Click a key button, "
                  "press the shortcut, then let go.")
        panic_btn = _HotkeyCaptureButton(str(S.get("panic_hotkey", "Ctrl+Alt+End") or "Ctrl+Alt+End"))
        panic_btn.setFixedWidth(150)
        panic_btn.sequence_changed.connect(
            lambda sequence: (actions.save_ui_setting("panic_hotkey", sequence), self._apply_panic_hotkey())
        )
        _row(c, "Stop everything", "Closes every client and stops Auto-Rejoin.", panic_btn,
             _toggle("panic_hotkey_enabled", on_change=lambda _value: self._apply_panic_hotkey()))
        client_keys = []
        for key, default in (("client_hotkey_prev", "Ctrl+Alt+PgUp"), ("client_hotkey_next", "Ctrl+Alt+PgDown")):
            button = _HotkeyCaptureButton(str(S.get(key, default) or default))
            button.setFixedWidth(130)
            button.sequence_changed.connect(
                lambda sequence, k=key: (actions.save_ui_setting(k, sequence), self._apply_client_hotkeys())
            )
            client_keys.append(button)
        _row(c, "Previous / next client", "Brings the previous or next client to the front.", *client_keys,
             _toggle("client_hotkeys_enabled", on_change=lambda _value: self._apply_client_hotkeys()))

        c = _card(col, "Auto-shutdown", "At the time you set, every client closes and the PC shuts down after a "
                  "60 s warning (\"shutdown /a\" cancels it). Kept when NIGHT MANAGER restarts.")
        self._auto_shutdown_time = QTimeEdit(QTime(3, 0))
        self._auto_shutdown_time.setDisplayFormat("HH:mm")
        self._auto_shutdown_time.setFixedSize(80, 30)
        self._auto_shutdown_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._auto_shutdown_time.setButtonSymbols(QTimeEdit.ButtonSymbols.NoButtons)
        self._auto_shutdown_status = QLabel("")
        _row(c, "Time", self._auto_shutdown_status, self._auto_shutdown_time,
             _button("Set", self._on_auto_shutdown_set), _button("Cancel", self._on_auto_shutdown_cancel))
        _row(c, "Only close the clients", "Auto-Rejoin stops too; the PC stays on.",
             _toggle("auto_shutdown_clients_only", on_change=lambda _value: self._update_auto_shutdown_status()))
        self._update_auto_shutdown_status()
        _end_page(col)

        # 5 Discord
        col = _page()
        dc = S.get("discord_webhook", {})
        c = _card(col, "Webhook")
        self._sett_dc_enabled_chk = _Switch(dc.get("enabled", False))
        self._sett_dc_enabled_chk.stateChanged.connect(self._on_dc_save)
        _row(c, "Post to Discord", "Sends what you pick below to a channel through a webhook.",
             self._sett_dc_enabled_chk)
        self._sett_dc_url_edit = QLineEdit()
        self._sett_dc_url_edit.setPlaceholderText("https://discord.com/api/webhooks/...")
        self._sett_dc_url_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self._sett_dc_url_edit.setText(str(self.manager.get_secure_setting("discord_webhook_url", "") or ""))
        self._sett_dc_url_edit.editingFinished.connect(self._on_dc_save)
        _row(c, "Webhook URL", "Kept encrypted with your accounts.", self._sett_dc_url_edit,
             _button("Test", self._on_dc_test), wide=True)

        c = _card(col, "Client alerts", "Short messages; only account names are sent. Bundled every 2 seconds.")
        alerts_chk = _toggle("discord_alerts_enabled")
        _row(c, "Post client alerts", "", alerts_chk)
        alert_grid_host = QWidget()
        alert_grid_host.setStyleSheet(".QWidget { background: transparent; }")
        alert_grid = QGridLayout(alert_grid_host)
        alert_grid.setContentsMargins(18, 2, 0, 8)
        alert_grid.setHorizontalSpacing(24)
        alert_grid.setVerticalSpacing(6)
        for number, (key, label, default) in enumerate((
            ("alert_crash", "Crashes and frozen clients", True),
            ("alert_disconnect", "Disconnects", True),
            ("alert_restart", "Auto-Rejoin restarts", True),
            ("alert_batch", "Finished launches", True),
            ("alert_joined", "A client got into a game", False),
            ("alert_outage", "Outages and the PC sleeping", True),
            ("alert_standing", "Banned, warned or locked accounts", True),
        )):
            box = QCheckBox(label)
            box.setChecked(bool(S.get(key, default)))
            box.toggled.connect(lambda checked, k=key: actions.save_ui_setting(k, bool(checked)))
            alert_grid.addWidget(box, number // 2, number % 2)
            _index(label, "Discord client alert", box)
        c.addWidget(alert_grid_host)
        _depends(alerts_chk, alert_grid_host)
        report_time = QTimeEdit(QTime.fromString(str(S.get("night_report_time", "08:00") or "08:00"), "HH:mm"))
        report_time.setDisplayFormat("HH:mm")
        report_time.setFixedSize(80, 30)
        report_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        report_time.setButtonSymbols(QTimeEdit.ButtonSymbols.NoButtons)
        report_time.timeChanged.connect(
            lambda value: (
                actions.save_ui_setting("night_report_time", value.toString("HH:mm")),
                self._night_report_mark_today(),
            )
        )
        _row(c, "Daily report", "One message a day sums up drops, rejoins, outages and accounts that need a look.",
             report_time, _toggle("night_report_enabled",
                                  on_change=lambda value: value and self._night_report_mark_today()))

        c = _card(col, "Console messages")
        log_host = QWidget()
        log_host.setStyleSheet(".QWidget { background: transparent; }")
        log_grid = QGridLayout(log_host)
        log_grid.setContentsMargins(0, 6, 0, 8)
        log_grid.setHorizontalSpacing(24)
        log_grid.setVerticalSpacing(6)
        self._sett_dc_log_chks: dict[str, QCheckBox] = {}
        for number, (key, label, default) in enumerate((
            ("log_errors", "Errors", True),
            ("log_warnings", "Warnings", True),
            ("log_success", "Successes", True),
            ("log_info", "Info", False),
            ("log_auto_rejoin", "Auto-Rejoin events", True),
            ("log_auto_rejoin_console", "Auto-Rejoin console", False),
        )):
            box = QCheckBox(label)
            box.setChecked(dc.get(key, default))
            box.stateChanged.connect(self._on_dc_save)
            log_grid.addWidget(box, number // 2, number % 2)
            self._sett_dc_log_chks[key] = box
            _index(f"Post {label.lower()}", "Discord console messages", box)
        c.addWidget(log_host)
        self._sett_dc_ping_chk = _Switch(dc.get("enable_ping", False))
        self._sett_dc_ping_chk.stateChanged.connect(self._on_dc_save)
        self._sett_dc_pingid_edit = QLineEdit()
        self._sett_dc_pingid_edit.setPlaceholderText("Discord user ID")
        self._sett_dc_pingid_edit.setText(dc.get("ping_user_id", ""))
        self._sett_dc_pingid_edit.setFixedWidth(170)
        self._sett_dc_pingid_edit.editingFinished.connect(self._on_dc_save)
        _row(c, "Mention me", "Pings this Discord user in the messages.", self._sett_dc_pingid_edit,
             self._sett_dc_ping_chk)
        self._sett_dc_pingerr_chk = _Switch(dc.get("ping_on_error", True))
        self._sett_dc_pingerr_chk.stateChanged.connect(self._on_dc_save)
        _depends(self._sett_dc_ping_chk, _row(c, "Only for errors", "", self._sett_dc_pingerr_chk, indent=18))
        self._sett_dc_ss_chk = _Switch(dc.get("screenshot_enabled", False))
        self._sett_dc_ss_chk.stateChanged.connect(self._on_dc_save)
        self._sett_dc_ss_spin = QSpinBox()
        self._sett_dc_ss_spin.setRange(1, 1440)
        self._sett_dc_ss_spin.setValue(int(dc.get("screenshot_interval_minutes", 60)))
        self._sett_dc_ss_spin.setSuffix(" min")
        self._sett_dc_ss_spin.setFixedSize(108, 30)
        self._sett_dc_ss_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sett_dc_ss_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self._sett_dc_ss_spin.valueChanged.connect(self._on_dc_save)
        _row(c, "Screenshot every", "Uploads a picture of the whole screen.", self._sett_dc_ss_spin,
             self._sett_dc_ss_chk)

        c = _card(col, "Rich presence")
        rpc_chk = _toggle("discord_rpc_enabled", on_change=lambda _value: self._apply_discord_presence())
        _row(c, "Show NIGHT MANAGER on my profile",
             "Tells the Discord app on this PC the game and how many clients run. Nothing leaves this PC.",
             rpc_chk)
        self._sett_rpc_id_edit = QLineEdit(str(S.get("discord_rpc_client_id", "") or ""))
        self._sett_rpc_id_edit.setPlaceholderText("from discord.com/developers")
        self._sett_rpc_id_edit.editingFinished.connect(self._on_rpc_id_changed)
        _depends(rpc_chk, _row(c, "Application ID", "Create a free application at discord.com/developers and "
                               "paste its ID.", self._sett_rpc_id_edit, indent=18, wide=True))
        _end_page(col)

        # 6 Appearance
        col = _page()
        config = themes_mod.load_background()
        c = _card(col, "Background")
        self._theme_enabled = _Switch(config['enabled'])
        self._theme_enabled.toggled.connect(self._on_background_changed)
        _row(c, "Custom background", "An image, GIF or video behind the app.", self._theme_enabled)
        self._theme_path = QLineEdit(config['path'])
        self._theme_path.setPlaceholderText('Image, GIF or video file')
        self._theme_path.editingFinished.connect(self._on_background_changed)
        _row(c, "File", "", self._theme_path, _button("Browse", self._browse_background), indent=18, wide=True)
        self._theme_blur = QSlider(Qt.Orientation.Horizontal)
        self._theme_blur.setRange(0, 100)
        self._theme_blur.setValue(config['blur'])
        self._theme_blur.setAccessibleName('Blur')
        self._theme_blur.setFixedWidth(220)
        self._theme_blur.valueChanged.connect(self._on_background_blur)
        self._theme_blur_label = QLabel(f"{config['blur']}%")
        self._theme_blur_label.setFixedWidth(38)
        _row(c, "Blur", "", self._theme_blur, self._theme_blur_label, indent=18)
        self._theme_save_timer = QTimer(self)
        self._theme_save_timer.setSingleShot(True)
        self._theme_save_timer.timeout.connect(self._save_background_blur)

        c = _card(col, "Colors")
        self._theme_color_buttons = {}
        for key, title, hint in (
            ('text', "Text", ""), ('muted', "Muted text", "Help lines and secondary text."),
            ('outline', "Outlines", "Card and field borders."), ('tint', "Surface tint", "Over the background."),
        ):
            button = QPushButton(config[key].upper())
            button.setFixedWidth(108)
            button.clicked.connect(lambda checked=False, name=key: self._choose_theme_color(name))
            self._theme_color_buttons[key] = button
            _row(c, title, hint, button)
        _row(c, "Reset", "Back to the default look.", _button("Reset Theme", self._reset_theme))
        _end_page(col)

        # 7 Data & Security
        col = _page()
        c = _card(col, "Accounts")
        self._vault_btn = _button("", self._on_vault_button)
        self._vault_note = QLabel("")
        _row(c, "Encryption", self._vault_note, _button("Switch Method...", self._on_sett_switch_encryption),
             self._vault_btn)
        self._update_vault_controls()
        _row(c, "Refresh sign-ins every 3 days",
             "Each account gets a new Roblox session so its cookie never runs out. Running accounts are skipped; "
             "an exported copy of the old cookie stops working.",
             _toggle("refresh_sessions_enabled"))
        _row(c, "Connect my accounts",
             "Makes your accounts Roblox connections of each other: one main account with the others, "
             "or everyone with everyone.",
             _button("Connect...", lambda: self._show_connect_dialog()))
        _row(c, "Accept requests between my accounts",
             "Every 10 minutes each account accepts connection requests from your other saved accounts. "
             "Requests from anyone else are left alone.",
             _toggle("friends_auto_accept", on_change=self._on_friends_auto_accept))

        c = _card(col, "Backups")
        _row(c, "Backup file", "Every account with its sign-in, in a password-protected file.",
             _button("Export...", self._on_backup_export), _button("Import...", self._on_backup_import))
        _row(c, "Automatic backups", "A password-locked backup every day or week, into a folder you pick.",
             _button("Set Up...", self._show_auto_backup_dialog))

        c = _card(col, "Browser for sign-ins")
        _row(c, "Browser", "Used to add and sign in accounts. Opera GX users: pick Chromium.",
             _combo("browser_type", [
                 ("Google Chrome", "chrome"), ("Mozilla Firefox", "firefox"), ("Microsoft Edge", "edge"),
                 ("Brave", "brave"), ("Chromium (built in)", "chromium"),
             ], "chrome"))
        self._sett_chromium_btn = _button(
            "Reinstall" if chromium_mod.validate_chromium() else "Download", self._on_sett_dl_chromium,
        )
        self._sett_chromium_btn.setToolTip(
            "Download the latest portable Chromium and matching ChromeDriver.\n"
            "Reinstalling replaces the current Chromium folder with a clean copy."
        )
        _row(c, "Built-in Chromium", "A portable copy with its matching driver.", self._sett_chromium_btn, indent=18)
        if self._chromium_status_result is not None:
            self._on_chromium_status(self._chromium_status_result)

        c = _card(col, "Danger zone")
        _row(c, "Wipe all data", "Deletes every saved account, setting and cache. Can't be undone.",
             _button("Wipe All Data", self._on_sett_wipe_data, "danger"))
        _end_page(col)

        # 8 Advanced
        col = _page()
        c = _card(col, "Roblox")
        _row(c, "Close every Roblox process", "Game clients and Roblox's tray apps.",
             _button("Close All", self._on_kill_all_roblox, "danger"))
        _row(c, "Clean old Roblox logs", "Every hour: logs over a day old or over 50 MB, never a running client's.",
             _toggle("clean_roblox_logs"))
        _row(c, "Close Roblox's tray app", "Roblox leaves one behind (about 150 MB) each time a client closes.",
             _toggle("close_roblox_tray_apps", default=True))
        self._sett_installer_fix_chk = _toggle("roblox_installer_fix", on_change=self._on_sett_installer_fix)
        _row(c, "Installer fix", "Moves RobloxPlayerInstaller.exe aside while you play, so its popup never shows.",
             self._sett_installer_fix_chk)
        self._roblox_update_lbl = QLabel("Checking Roblox's version...")
        self._roblox_update_btn = _button("Update Roblox", self._on_roblox_update_install)
        self._roblox_update_btn.setToolTip(
            "Downloads Roblox's own installer and runs it only if Windows confirms it is signed by\n"
            "Roblox Corporation. Every client must be closed first."
        )
        self._roblox_update_btn.setEnabled(False)
        _row(c, "Roblox version", self._roblox_update_lbl, _button("Check Now", self._start_roblox_update_check),
             self._roblox_update_btn)
        if getattr(self, "_roblox_update_state", None):
            self._on_roblox_update_status(self._roblox_update_state)
        else:
            self._start_roblox_update_check()
        _row(c, "Windows settings", "Page file, power plan, Game Bar, GPU scheduling and disk: what slows many "
             "clients down.", _button("Check...", self._show_windows_check))
        self._bandwidth_spin = QSpinBox()
        self._bandwidth_spin.setRange(bandwidth_mod.MIN_KBPS, bandwidth_mod.MAX_KBPS)
        self._bandwidth_spin.setValue(bandwidth_mod.active_kbps() or 2000)
        self._bandwidth_spin.setSuffix(" kbit/s")
        self._bandwidth_spin.setFixedSize(120, 30)
        self._bandwidth_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._bandwidth_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        _row(c, "Upload cap for all clients", "A Windows QoS policy: asks for admin, gone after a restart.",
             self._bandwidth_spin, _button("Apply", self._on_bandwidth_apply),
             _button("Remove", self._on_bandwidth_clear))

        c = _card(col, "Trim RAM of every client",
                  "The old RAM boost: moves each client's memory to the page file every 15 s. The RAM number "
                  "drops but the memory clients hold doesn't, and it can make them crash. Restarting clients "
                  "(Memory & CPU) fixes the cause instead.")
        self._sett_boost_ram_chk = _toggle("optimize_roblox_ram")
        _row(c, "Trim RAM", "Clients still loading are skipped.", self._sett_boost_ram_chk)
        self._sett_ram_spin = _spin("optimize_roblox_ram_limit_mb", 100, 8192, 750, " MB", step=50)
        _depends(self._sett_boost_ram_chk, _row(c, "For clients over", "", self._sett_ram_spin, indent=18))

        c = _card(col, "Performance profiles", "Share these performance settings as a code or a file. Only "
                  "performance settings travel: never accounts, cookies, webhooks or hotkeys.")
        _row(c, "Share code", "", _button("Copy Code", self._on_profile_copy),
             _button("Paste Code...", self._on_profile_import))
        _row(c, "File", "", _button("Export...", self._on_profile_export_file),
             _button("Import...", self._on_profile_import_file))

        c = _card(col, "Roblox downloader", "Download a Windows Roblox Player version straight from Roblox.",
                  folded=True)
        _roblox_downloader_custom = bool(S.get("roblox_downloader_customizations", False))
        self._sett_roblox_downloader_custom_chk = _toggle(
            "roblox_downloader_customizations", on_change=self._on_sett_roblox_downloader_customizations,
        )
        _row(c, "Pick the version and folder", "Off: the latest LIVE version, into Roblox's own Versions folder.",
             self._sett_roblox_downloader_custom_chk)
        self._sett_roblox_downloader_version_edit = QLineEdit()
        self._sett_roblox_downloader_version_edit.setPlaceholderText("LIVE")
        self._sett_roblox_downloader_version_edit.setText(str(S.get("roblox_downloader_version", "LIVE") or "LIVE"))
        self._sett_roblox_downloader_version_edit.setEnabled(_roblox_downloader_custom)
        self._sett_roblox_downloader_version_edit.editingFinished.connect(
            lambda: actions.save_ui_setting(
                "roblox_downloader_version", self._sett_roblox_downloader_version_edit.text(),
            )
        )
        _row(c, "Version", "LIVE, or a version hash.", self._sett_roblox_downloader_version_edit,
             indent=18, wide=True)
        default_versions = roblox_downloader_mod.get_default_versions_path()
        self._sett_roblox_downloader_location_edit = QLineEdit()
        self._sett_roblox_downloader_location_edit.setPlaceholderText(default_versions)
        self._sett_roblox_downloader_location_edit.setText(
            str(S.get("roblox_downloader_location", default_versions) or default_versions)
        )
        self._sett_roblox_downloader_location_edit.setEnabled(_roblox_downloader_custom)
        self._sett_roblox_downloader_location_edit.editingFinished.connect(
            lambda: actions.save_ui_setting(
                "roblox_downloader_location", self._sett_roblox_downloader_location_edit.text(),
            )
        )
        self._sett_roblox_downloader_browse_btn = _button("Browse", self._on_sett_browse_roblox_download_path)
        self._sett_roblox_downloader_browse_btn.setEnabled(_roblox_downloader_custom)
        _row(c, "Folder", "", self._sett_roblox_downloader_location_edit, self._sett_roblox_downloader_browse_btn,
             indent=18, wide=True)
        self._sett_roblox_downloader_btn = _button("Download Latest Roblox", self._on_sett_download_roblox)
        self._sett_roblox_downloader_btn.setToolTip("Download and extract the selected WindowsPlayer deployment.")
        _row(c, "Download", "", self._sett_roblox_downloader_btn)

        c = _card(col, "Roblox settings editor", "Roblox's own saved settings. Close Roblox before applying, "
                  "or it writes over them.", folded=True)
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(settings=S)
        self._roblox_settings_search = QLineEdit()
        self._roblox_settings_search.setPlaceholderText("Search Roblox settings...")
        self._roblox_settings_search.textChanged.connect(self._filter_roblox_settings)
        c.addSpacing(6)
        c.addWidget(self._roblox_settings_search)
        c.addSpacing(6)
        self._roblox_settings_tree = QTreeWidget()
        self._roblox_settings_tree.setColumnCount(3)
        self._roblox_settings_tree.setHeaderLabels(["Setting", "Type", "Value"])
        self._roblox_settings_tree.setFixedHeight(200)
        self._roblox_settings_tree.setRootIsDecorated(False)
        self._roblox_settings_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._roblox_settings_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._roblox_settings_tree.header().setStretchLastSection(True)
        self._roblox_settings_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._roblox_settings_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._roblox_settings_tree.itemSelectionChanged.connect(self._on_roblox_setting_selected)
        c.addWidget(self._roblox_settings_tree)
        self._roblox_settings_selected_label = QLabel("None")
        self._roblox_settings_type_label = QLabel("None")
        self._roblox_settings_state_label = QLabel("Ready")
        for label in (self._roblox_settings_selected_label, self._roblox_settings_type_label,
                      self._roblox_settings_state_label):
            label.setStyleSheet(f"color: {MUTED};")
        _row(c, "Selected", "", self._roblox_settings_selected_label)
        _row(c, "Type", "", self._roblox_settings_type_label)
        _row(c, "State", "", self._roblox_settings_state_label)
        self._roblox_settings_value_stack = QStackedWidget()
        self._roblox_settings_value_edit = QLineEdit()
        self._roblox_settings_value_edit.editingFinished.connect(self._on_roblox_setting_text_finished)
        self._roblox_settings_value_stack.addWidget(self._roblox_settings_value_edit)
        self._roblox_settings_bool_edit = QCheckBox("false")
        self._roblox_settings_bool_edit.stateChanged.connect(self._on_roblox_setting_bool_changed)
        self._roblox_settings_value_stack.addWidget(self._roblox_settings_bool_edit)
        self._roblox_settings_value_stack.setEnabled(False)
        self._roblox_settings_value_stack.setFixedHeight(32)
        _row(c, "Value", "", self._roblox_settings_value_stack, wide=True)
        self._roblox_settings_reload_btn = _button("Reload from Roblox", self._reload_roblox_settings)
        self._roblox_settings_apply_btn = _button("Apply to Roblox", self._apply_roblox_settings)
        self._roblox_settings_apply_btn.setEnabled(False)
        self._roblox_settings_auto_apply_chk = _Switch(bool(self._roblox_settings_config.get("auto_apply", False)))
        self._roblox_settings_auto_apply_chk.stateChanged.connect(self._on_roblox_advanced_auto_apply_toggle)
        _row(c, "Apply", "Auto: put them back before every launch.", self._roblox_settings_reload_btn,
             self._roblox_settings_apply_btn, self._roblox_settings_auto_apply_chk)

        c = _card(col, "Hidden windows", "Every running Roblox process, to hide or show its window. Right-click "
                  "a row.", folded=True)
        self._sett_headless_chk = _toggle("headless_manager_enabled", on_change=self._on_sett_headless_manager)
        _row(c, "Headless manager", "", self._sett_headless_chk)
        self._headless_list = QListWidget()
        self._headless_list.setFixedHeight(160)
        self._headless_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._headless_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._headless_list.customContextMenuRequested.connect(self._headless_on_context_menu)
        c.addWidget(self._headless_list)
        c.addSpacing(8)
        self._refresh_headless_list([])

        c = _card(col, "Developer", "", folded=True)
        _dev_on = bool(S.get("developer_mode", False))
        self._sett_devmode_chk = _toggle("developer_mode", on_change=self._on_sett_developer_mode)
        _row(c, "Developer mode", "Unlocks Copy Cookie and the WebSocket server.", self._sett_devmode_chk)
        self._sett_copycookie_chk = _toggle("enable_copy_cookie")
        self._sett_copycookie_chk.setEnabled(_dev_on)
        _row(c, "Copy Cookie button", "On each account. A cookie is the whole account: never share it.",
             self._sett_copycookie_chk, indent=18)
        self._sett_ws_chk = _toggle("websocket_enabled", on_change=self._on_sett_ws_changed)
        self._sett_ws_chk.setEnabled(_dev_on)
        _row(c, "WebSocket server", "Lets your own scripts on this PC read accounts and start actions.",
             _button("Docs", lambda: webbrowser.open("https://www.evanovarram.com/documentation/developer"),
                     "ghost"),
             self._sett_ws_chk, indent=18)
        self._sett_ws_port = _spin("websocket_port", 1024, 65535, 7963)
        _row(c, "Port", "", self._sett_ws_port, indent=36)
        self._sett_ws_pw_chk = _toggle("websocket_require_password", on_change=self._on_sett_ws_password_required)
        _row(c, "Require a password", "Clients send AUTH <password> | <command>.", self._sett_ws_pw_chk, indent=36)
        self._sett_ws_saved_password = str(self.manager.get_secure_setting("websocket_password", "") or "")
        self._sett_ws_password_edit = QLineEdit()
        self._sett_ws_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._sett_ws_password_edit.setMaxLength(256)
        self._sett_ws_password_edit.setFixedWidth(180)
        self._sett_ws_password_edit.setText(self._sett_ws_saved_password)
        self._sett_ws_password_set_btn = _button("Set", self._on_sett_ws_password_save)
        _row(c, "Password", "", self._sett_ws_password_edit, self._sett_ws_password_set_btn, indent=54)
        self._update_ws_password_controls()
        _end_page(col)

        self._update_perf_status()
        return panel

    def _on_sett_topmost(self, enabled: bool):
        current = bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        if current == enabled:
            return
        restore_window_grid = self._window_grid_hotkey_registered
        if restore_window_grid:
            self._unregister_window_grid_hotkey()
        self.hide()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        self.show()
        for detached in self._detached_windows.values():
            was_visible = detached.isVisible()
            was_maximized = detached.isMaximized()
            was_minimized = detached.isMinimized()
            detached.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
            if not was_visible:
                continue
            if was_maximized:
                detached.showMaximized()
            elif was_minimized:
                detached.showMinimized()
            else:
                detached.showNormal()
        if restore_window_grid:
            QTimer.singleShot(
                0,
                lambda: self._apply_window_grid_hotkey(show_error=False),
            )
        print(f"[INFO] Always on Top {'enabled' if enabled else 'disabled'}")

    def _on_sett_multi_select(self, enabled: bool):
        if hasattr(self, "_account_list") and self._account_list:
            mode = (QAbstractItemView.SelectionMode.ExtendedSelection
                    if enabled else
                    QAbstractItemView.SelectionMode.SingleSelection)
            self._account_list.setSelectionMode(mode)

    def _on_sett_start_menu(self, state: int, path: str):
        enabled = (state == Qt.CheckState.Checked.value)
        if enabled:
            try:
                if getattr(sys, "frozen", False):
                    exe = sys.executable
                else:
                    exe = os.path.abspath(sys.argv[0])
                ps = (
                    f'$s=New-Object -comObject WScript.Shell;'
                    f'$l=$s.CreateShortcut("{path}");'
                    f'$l.TargetPath="{exe}";'
                    f'$l.WorkingDirectory="{os.path.dirname(exe)}";'
                    f'$l.Description="{APP_NAME}";$l.Save()'
                )
                subprocess.run(["powershell", "-Command", ps],
                               capture_output=True, creationflags=0x08000000)
                print("[INFO] Start Menu shortcut created")
            except Exception as e:
                print(f"[ERROR] Failed to create shortcut: {e}")
                self._sett_startmenu_chk.setChecked(False)
        else:
            try:
                if os.path.exists(path):
                    os.remove(path)
                    print("[INFO] Start Menu shortcut removed")
            except Exception as e:
                print(f"[ERROR] Failed to remove shortcut: {e}")

    def _set_startup_checkbox(self, enabled: bool) -> None:
        if not hasattr(self, "_sett_startup_chk"):
            return
        self._sett_startup_chk.blockSignals(True)
        self._sett_startup_chk.setChecked(enabled)
        self._sett_startup_chk.blockSignals(False)

    def _on_sett_startup(self, state: int) -> None:
        enabled = state == Qt.CheckState.Checked.value
        result = (
            windows_startup_mod.enable_startup()
            if enabled
            else windows_startup_mod.disable_startup()
        )
        if result:
            actions.save_ui_setting("start_with_windows", enabled)
            print(f"[INFO] Start with Windows {'enabled' if enabled else 'disabled'}")
            return

        self._set_startup_checkbox(not enabled)
        actions.save_ui_setting("start_with_windows", not enabled)
        self._show_operation_error(result)

    def _on_sett_rename_windows(self, enabled: bool):
        if enabled:
            self._start_rename_windows()
        else:
            self._stop_rename_windows()

    def _on_sett_rename_mode(self, mode: str, checked: bool):
        if not checked:
            return
        if mode not in ("username", "note"):
            mode = "username"
        actions.save_ui_setting("rename_roblox_windows_mode", mode)
        if self._window_renamer is not None:
            self._window_renamer.set_title_mode(mode)

    def _on_sett_presence_indicator(self, enabled: bool):
        if enabled:
            self._start_presence_scanner()
        else:
            self._stop_presence_scanner()
        self._refresh_account_list()

    def _on_sett_installer_fix(self, enabled: bool):
        try:
            if enabled:
                RobloxAPI.quarantine_installers()
            else:
                RobloxAPI.restore_installers()
        except Exception as e:
            print(f"[ERROR] Roblox Installer Fix toggle failed: {e}")

    def _load_roblox_settings(
        self,
        show_error: bool = True,
        reload_from_roblox: bool = False,
    ):
        if self._roblox_settings_loading or self._roblox_settings_applying:
            return
        self._roblox_settings_loading = True
        self._roblox_settings_show_load_error = show_error
        self._roblox_settings_reload_btn.setEnabled(False)
        self._roblox_settings_apply_btn.setEnabled(False)
        self._roblox_settings_auto_apply_chk.setEnabled(False)
        if reload_from_roblox:
            roblox_settings_mod.reload_local_profile_from_roblox_async(
                self._bridge.roblox_settings_loaded.emit
            )
        else:
            roblox_settings_mod.load_local_profile_async(
                self._bridge.roblox_settings_loaded.emit
            )

    def _on_roblox_settings_loaded(self, result: OperationResult):
        self._roblox_settings_loading = False
        self._roblox_settings_reload_btn.setEnabled(True)
        if not result:
            self._roblox_settings_records.clear()
            self._roblox_settings_pending.clear()
            self._roblox_settings_tree.clear()
            self._roblox_settings_selected_label.setText("None")
            self._roblox_settings_type_label.setText("None")
            self._roblox_settings_value_stack.setEnabled(False)
            self._roblox_settings_auto_apply_chk.setEnabled(False)
            self._roblox_settings_startup_reload = False
            self._update_roblox_settings_apply_state()
            if self._roblox_settings_show_load_error:
                self._show_operation_error(result)
            return

        data = result.data or {}
        self._roblox_settings_records = {
            str(record["key"]): dict(record)
            for record in data.get("settings", [])
        }
        self._roblox_settings_pending.clear()
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(
            settings=actions.load_ui_settings(),
            records=self._roblox_settings_records,
        )
        self._populate_roblox_settings_tree()
        self._roblox_settings_auto_apply_chk.blockSignals(True)
        self._roblox_settings_auto_apply_chk.setEnabled(True)
        self._roblox_settings_auto_apply_chk.setChecked(
            bool(self._roblox_settings_config.get("auto_apply", False))
        )
        self._roblox_settings_auto_apply_chk.blockSignals(False)
        self._update_roblox_settings_apply_state()
        if self._roblox_settings_startup_reload:
            self._roblox_settings_startup_reload = False
            if (
                bool(self._roblox_settings_config.get("auto_apply", False))
                or bool(self._roblox_settings_config.get("lock_owned", False))
            ):
                QTimer.singleShot(0, self._start_roblox_auto_apply)

    def _populate_roblox_settings_tree(self):
        selected_key = self._current_roblox_setting_key()
        self._roblox_settings_tree.clear()
        search_text = self._roblox_settings_search.text().strip().lower()
        selected_item = None
        for key, record in sorted(
            self._roblox_settings_records.items(),
            key=lambda item: item[1].get("name", item[0]).lower(),
        ):
            value = str(record.get("value", ""))
            searchable = " ".join((
                key,
                str(record.get("name", "")),
                str(record.get("xml_type", "")),
                value,
            )).lower()
            if search_text and search_text not in searchable:
                continue
            setting_name = str(record.get("name", key))
            if bool(record.get("pending", False)):
                setting_name = f"{setting_name} *"
            item = QTreeWidgetItem([
                setting_name,
                str(record.get("xml_type", "")),
                value,
            ])
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            self._roblox_settings_tree.addTopLevelItem(item)
            if key == selected_key:
                selected_item = item

        if self._roblox_settings_tree.topLevelItemCount() == 0:
            empty_item = QTreeWidgetItem(["No settings found", "", ""])
            empty_item.setFlags(
                empty_item.flags() & ~Qt.ItemFlag.ItemIsEnabled
            )
            self._roblox_settings_tree.addTopLevelItem(empty_item)
            self._on_roblox_setting_selected()
        elif selected_item is not None:
            self._roblox_settings_tree.setCurrentItem(selected_item)
        else:
            self._roblox_settings_tree.setCurrentItem(
                self._roblox_settings_tree.topLevelItem(0)
            )

    def _filter_roblox_settings(self, _text: str):
        self._populate_roblox_settings_tree()

    def _current_roblox_setting_key(self) -> str:
        item = self._roblox_settings_tree.currentItem()
        if item is None:
            return ""
        return str(item.data(0, Qt.ItemDataRole.UserRole) or "")

    def _on_roblox_setting_selected(self):
        key = self._current_roblox_setting_key()
        record = self._roblox_settings_records.get(key)
        if record is None:
            self._roblox_settings_selected_label.setText("None")
            self._roblox_settings_type_label.setText("None")
            self._roblox_settings_state_label.setText("Ready")
            self._roblox_settings_value_stack.setEnabled(False)
            return

        value = str(record.get("value", ""))
        xml_type = str(record.get("xml_type", "string"))
        self._roblox_settings_editor_active = True
        self._roblox_settings_value_stack.setEnabled(
            bool(record.get("editable", True))
        )
        self._roblox_settings_selected_label.setText(key)
        self._roblox_settings_type_label.setText(xml_type)
        if bool(record.get("pending", False)):
            self._roblox_settings_state_label.setText("Pending")
        else:
            self._roblox_settings_state_label.setText("Ready")
        if xml_type == "bool":
            self._roblox_settings_value_stack.setCurrentIndex(1)
            checked = value.strip().lower() == "true"
            self._roblox_settings_bool_edit.setChecked(checked)
            self._roblox_settings_bool_edit.setText("true" if checked else "false")
        else:
            self._roblox_settings_value_stack.setCurrentIndex(0)
            self._roblox_settings_value_edit.setText(value)
        self._roblox_settings_editor_active = False

    def _on_roblox_setting_text_finished(self):
        if not self._roblox_settings_editor_active:
            self._stage_roblox_setting_value(
                self._roblox_settings_value_edit.text()
            )

    def _on_roblox_setting_bool_changed(self, state: int):
        checked = state == Qt.CheckState.Checked.value
        self._roblox_settings_bool_edit.setText("true" if checked else "false")
        if not self._roblox_settings_editor_active:
            self._stage_roblox_setting_value("true" if checked else "false")

    def _stage_roblox_setting_value(self, value: str):
        key = self._current_roblox_setting_key()
        record = self._roblox_settings_records.get(key)
        if record is None or not bool(record.get("editable", True)):
            return
        save_result = roblox_settings_mod.save_advanced_setting(key, str(value))
        if not save_result:
            self._roblox_settings_editor_active = True
            if str(record.get("xml_type", "string")) == "bool":
                checked = str(record.get("value", "")).lower() == "true"
                self._roblox_settings_bool_edit.setChecked(checked)
                self._roblox_settings_bool_edit.setText(
                    "true" if checked else "false"
                )
            else:
                self._roblox_settings_value_edit.setText(
                    str(record.get("value", ""))
                )
            self._roblox_settings_editor_active = False
            self._show_operation_error(save_result)
            return
        normalized = str((save_result.data or {}).get("settings", {}).get(key, {}).get("value", value))
        record["value"] = normalized
        record["pending"] = normalized != str(record.get("source_value", ""))
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(
            records=self._roblox_settings_records
        )
        self._refresh_roblox_setting_row(key)
        self._update_roblox_settings_apply_state()
        self._on_roblox_setting_selected()

    def _refresh_roblox_setting_row(self, key: str):
        for index in range(self._roblox_settings_tree.topLevelItemCount()):
            item = self._roblox_settings_tree.topLevelItem(index)
            if item.data(0, Qt.ItemDataRole.UserRole) == key:
                record = self._roblox_settings_records.get(key, {})
                setting_name = str(record.get("name", key))
                if bool(record.get("pending", False)):
                    setting_name = f"{setting_name} *"
                item.setText(
                    2,
                    str(record.get("value", "")),
                )
                item.setText(
                    0,
                    setting_name,
                )
                break

    def _update_roblox_settings_apply_state(self):
        enabled = any(
            bool(record.get("pending", False))
            for record in self._roblox_settings_records.values()
        )
        self._roblox_settings_apply_btn.setEnabled(
            enabled
            and bool(self._roblox_settings_records)
            and not self._roblox_settings_loading
            and not self._roblox_settings_applying
        )

    def _reload_roblox_settings(self):
        self._load_roblox_settings(
            show_error=True,
            reload_from_roblox=True,
        )

    def _apply_roblox_settings(self):
        if self._roblox_settings_applying:
            return
        if not any(
            bool(record.get("pending", False))
            for record in self._roblox_settings_records.values()
        ):
            return
        self._roblox_settings_applying = True
        self._roblox_settings_apply_btn.setEnabled(False)
        self._roblox_settings_reload_btn.setEnabled(False)
        roblox_settings_mod.apply_local_profile_async(
            self._bridge.roblox_settings_applied.emit
        )

    def _on_roblox_settings_applied(self, result: OperationResult):
        self._roblox_settings_applying = False
        self._roblox_settings_reload_btn.setEnabled(True)
        if not result:
            self._update_roblox_settings_apply_state()
            self._show_operation_error(result)
            return
        data = result.data or {}
        self._roblox_settings_records = {
            str(record["key"]): dict(record)
            for record in data.get("settings", [])
        }
        self._roblox_settings_pending.clear()
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(
            records=self._roblox_settings_records
        )
        self._populate_roblox_settings_tree()
        self._roblox_settings_auto_apply_chk.blockSignals(True)
        self._roblox_settings_auto_apply_chk.setChecked(
            bool(self._roblox_settings_config.get("auto_apply", False))
        )
        self._roblox_settings_auto_apply_chk.blockSignals(False)
        self._update_roblox_settings_apply_state()

    def _on_roblox_advanced_auto_apply_toggle(self, state: int):
        enabled = state == Qt.CheckState.Checked.value
        result = roblox_settings_mod.save_advanced_auto_apply(enabled)
        if not result:
            self._roblox_settings_auto_apply_chk.blockSignals(True)
            self._roblox_settings_auto_apply_chk.setChecked(not enabled)
            self._roblox_settings_auto_apply_chk.blockSignals(False)
            self._show_operation_error(result)
            return
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(
            records=self._roblox_settings_records
        )

    def _start_roblox_auto_apply(self):
        if self._roblox_settings_auto_applying:
            return
        self._roblox_settings_auto_applying = True
        roblox_settings_mod.apply_saved_customizations_async(
            None,
            self._bridge.roblox_settings_auto_applied.emit,
        )

    def _on_roblox_settings_auto_applied(self, result: OperationResult):
        self._roblox_settings_auto_applying = False
        if not result:
            print(
                f"[ERROR] Roblox settings Auto Apply failed: "
                f"{result.code} {result.message}"
            )
            self._show_operation_error(result)
            return
        if 4 not in self._built_pages:
            return
        data = result.data or {}
        self._roblox_settings_records = {
            str(record["key"]): dict(record)
            for record in data.get("settings", [])
        }
        self._roblox_settings_config = roblox_settings_mod.get_customization_config(
            records=self._roblox_settings_records
        )
        self._populate_roblox_settings_tree()
        self._roblox_settings_auto_apply_chk.blockSignals(True)
        self._roblox_settings_auto_apply_chk.setChecked(
            bool(self._roblox_settings_config.get("auto_apply", False))
        )
        self._roblox_settings_auto_apply_chk.blockSignals(False)
        self._update_roblox_settings_apply_state()

    def _unregister_window_grid_hotkey(self) -> None:
        if self._window_grid_hotkey_registered:
            window_grid_mod.unregister_hotkey(
                self._window_grid_hotkey_hwnd
            )
        self._window_grid_hotkey_registered = False
        self._window_grid_hotkey_hwnd = 0

    def _apply_window_grid_hotkey(self, show_error: bool = True) -> bool:
        self._unregister_window_grid_hotkey()
        settings = actions.load_ui_settings()
        if not settings.get("window_grid_enabled", False):
            return True

        sequence = str(
            settings.get(
                "window_grid_keybind",
                window_grid_mod.DEFAULT_HOTKEY,
            )
            or window_grid_mod.DEFAULT_HOTKEY
        )
        window_handle = int(self.winId())
        result = window_grid_mod.register_hotkey(window_handle, sequence)
        if result:
            self._window_grid_hotkey_registered = True
            self._window_grid_hotkey_hwnd = window_handle
            print(f"[Window Grid] Keybind enabled: {sequence}")
            return True

        print(f"[Window Grid] {result.code}: {result.message}")
        if result.code == "WINDOW_GRID_KEYBIND_INVALID":
            invalid_result = result
            default_sequence = window_grid_mod.DEFAULT_HOTKEY
            actions.save_ui_setting(
                "window_grid_keybind",
                default_sequence,
            )
            if hasattr(self, "_sett_window_grid_key_btn"):
                self._sett_window_grid_key_btn.set_sequence(
                    default_sequence
                )

            result = window_grid_mod.register_hotkey(
                window_handle,
                default_sequence,
            )
            if result:
                self._window_grid_hotkey_registered = True
                self._window_grid_hotkey_hwnd = window_handle
                print(
                    f"[Window Grid] Invalid keybind reset to "
                    f"{default_sequence}."
                )
                if show_error:
                    self._show_operation_error(invalid_result)
                return True

        actions.save_ui_setting("window_grid_enabled", False)
        if hasattr(self, "_sett_window_grid_chk"):
            self._sett_window_grid_chk.blockSignals(True)
            self._sett_window_grid_chk.setChecked(False)
            self._sett_window_grid_chk.blockSignals(False)
        if hasattr(self, "_sett_window_grid_key_btn"):
            self._sett_window_grid_key_btn.setEnabled(False)
        if show_error:
            self._show_operation_error(result)
        return False

    def _on_sett_window_grid(self, enabled: bool) -> None:
        if hasattr(self, "_sett_window_grid_key_btn"):
            self._sett_window_grid_key_btn.setEnabled(enabled)
        for spin in getattr(self, "_sett_window_grid_size_spins", ()):
            spin.setEnabled(enabled)
        if enabled:
            self._apply_window_grid_hotkey()
        else:
            self._unregister_window_grid_hotkey()
            print("[Window Grid] Keybind disabled.")

    def _restore_window_grid_hotkey_after_recording(self) -> None:
        if actions.load_ui_settings().get("window_grid_enabled", False):
            self._apply_window_grid_hotkey(show_error=False)

    def _on_sett_window_grid_keybind(self, sequence: str) -> None:
        actions.save_ui_setting("window_grid_keybind", sequence)
        if actions.load_ui_settings().get("window_grid_enabled", False):
            self._apply_window_grid_hotkey()

    _HM_HIDDEN_COLOR = "#73C192"
    _HM_SHOWN_COLOR = "#E2665C"

    def _on_sett_headless_manager(self, enabled: bool):
        if enabled:
            self._start_headless_manager()
        else:
            self._stop_headless_manager()

    def _start_headless_manager(self) -> None:
        if self._headless_manager is not None:
            return
        self._headless_manager = headless_manager_mod.HeadlessManager(
            on_update=lambda rows: self._bridge.headless_update.emit(rows),
        )
        self._headless_manager.start()
        print("[INFO] Headless Manager started.")

    def _stop_headless_manager(self) -> None:
        if self._headless_manager is None:
            return
        self._headless_manager.stop(restore=True)
        self._headless_manager = None
        self._headless_latest_rows = []
        if hasattr(self, "_headless_list"):
            self._refresh_headless_list([])
        print("[INFO] Headless Manager stopped, Roblox windows restored.")

    def _headless_selected_pid(self) -> int | None:
        item = self._headless_list.currentItem() if self._headless_list else None
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _headless_selected_pids(self) -> list[int]:
        if not self._headless_list:
            return []
        pids = []
        for it in self._headless_list.selectedItems():
            pid = it.data(Qt.ItemDataRole.UserRole)
            if pid:
                pids.append(pid)
        return pids

    def _on_headless_update(self, rows: list[dict]):
        if self._headless_manager is None:
            return
        self._headless_latest_rows = [dict(row) for row in rows]
        if hasattr(self, "_headless_list"):
            self._refresh_headless_list(rows)

    def _refresh_headless_list(self, rows: list[dict]):
        cur = self._headless_selected_pid()
        selected = set(self._headless_selected_pids())
        self._headless_list.clear()
        self._headless_avatar_labels.clear()
        self._headless_status_labels.clear()

        AV = avatars.AVATAR_SIZE
        ITEM_H = AV + 6

        if not rows:
            empty = QListWidgetItem(
                "No Roblox processes found." if self._headless_manager else
                "Headless Manager is disabled."
            )
            empty.setForeground(QColor(MUTED))
            empty.setFlags(empty.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._headless_list.addItem(empty)
            return

        for row_data in rows:
            pid = row_data["pid"]
            username = row_data["username"]
            hidden = row_data["hidden"]

            item = QListWidgetItem("")
            item.setSizeHint(QSize(0, ITEM_H))
            item.setData(Qt.ItemDataRole.UserRole, pid)

            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(4, 0, 6, 0)
            row_lay.setSpacing(6)

            av_lbl = QLabel()
            av_lbl.setFixedSize(AV, AV)
            av_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)
            av_lbl.setPixmap(self._make_placeholder_pixmap(AV))
            row_lay.addWidget(av_lbl)
            self._headless_avatar_labels[pid] = av_lbl

            name_lbl = QLabel(username)
            name_lbl.setObjectName("accountName")
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            row_lay.addWidget(name_lbl)

            sep = QLabel("|")
            sep.setObjectName("noteSep")
            sep.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            row_lay.addWidget(sep)

            status_str = "hidden" if hidden else "shown"
            status_color = self._HM_HIDDEN_COLOR if hidden else self._HM_SHOWN_COLOR
            status_lbl = QLabel(status_str)
            status_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            status_lbl.setStyleSheet(f"color: {status_color}; font-size: 10px;")
            row_lay.addWidget(status_lbl)
            self._headless_status_labels[pid] = status_lbl

            row_lay.addStretch(1)

            row.setFixedHeight(ITEM_H)
            self._headless_list.addItem(item)
            self._headless_list.setItemWidget(item, row)

        for i in range(self._headless_list.count()):
            it = self._headless_list.item(i)
            pid = it.data(Qt.ItemDataRole.UserRole) if it else None
            if pid in selected:
                it.setSelected(True)
            if cur and pid == cur:
                self._headless_list.setCurrentItem(it)

        self._headless_load_avatars_async(rows)

    def _headless_load_avatars_async(self, rows: list[dict]):
        by_pid = {r["pid"]: r for r in rows}
        for pid, label in list(self._headless_avatar_labels.items()):
            row_data = by_pid.get(pid)
            if not row_data:
                continue
            user_id = row_data.get("user_id")
            username = row_data.get("username")
            if not user_id:
                continue
            avatars.fetch_avatar_async(
                user_id, username,
                on_done=lambda u, b, p=pid: self._bridge.headless_avatar_ready.emit(p, b),
            )

    def _on_headless_avatar_ready(self, pid: int, img_bytes: object):
        try:
            pix = self._make_circular_pixmap(bytes(img_bytes), avatars.AVATAR_SIZE)
            if pix.isNull():
                return
            lbl = self._headless_avatar_labels.get(pid)
            if lbl is not None:
                lbl.setPixmap(pix)
        except Exception:
            pass

    def _headless_set_status_label(self, pid: int, hidden: bool) -> None:
        lbl = self._headless_status_labels.get(pid)
        if lbl is None:
            return
        lbl.setText("hidden" if hidden else "shown")
        color = self._HM_HIDDEN_COLOR if hidden else self._HM_SHOWN_COLOR
        lbl.setStyleSheet(f"color: {color}; font-size: 10px;")

    def _headless_on_context_menu(self, pos):
        item = self._headless_list.itemAt(pos)
        if item is None or self._headless_manager is None:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if not pid:
            return

        if pid not in self._headless_selected_pids():
            self._headless_list.setCurrentItem(item)

        pids = self._headless_selected_pids()
        any_shown = any(not self._headless_manager.is_hidden(p) for p in pids)
        any_hidden = any(self._headless_manager.is_hidden(p) for p in pids)

        menu = QMenu(self)
        act_hide = menu.addAction("Hide") if any_shown else None
        act_show = menu.addAction("Show") if any_hidden else None

        chosen = menu.exec(self._headless_list.mapToGlobal(pos))
        if act_hide and chosen == act_hide:
            for p in pids:
                self._headless_manager.set_hidden(p, True)
                self._headless_set_status_label(p, True)
        elif act_show and chosen == act_show:
            for p in pids:
                self._headless_manager.set_hidden(p, False)
                self._headless_set_status_label(p, False)

    def _start_update_check(self) -> None:
        if not actions.load_ui_settings().get("check_updates_on_startup", True):
            return
        if self._update_check_busy or self._update_staging or self._staged_update or self._update_dialog_open:
            return
        self._update_check_busy = True

        def _worker():
            try:
                latest = updater_mod.check_latest_version()
                if latest and updater_mod.is_newer(APP_VERSION, latest):
                    self._bridge.update_available.emit(latest)
            finally:
                self._update_check_busy = False

        threading.Thread(target=_worker, daemon=True, name="UpdateCheck").start()

    def _on_update_available(self, latest_version: str) -> None:
        auto = actions.load_ui_settings().get("auto_install_updates", True)
        if auto and updater_mod.get_update_target():
            if self._update_staging or self._staged_update:
                return
            self._update_staging = True
            print(f"[INFO] {APP_NAME} v{latest_version} is out. Downloading it in the background.")
            updater_mod.stage_update(
                lambda ok, err, staged: self._bridge.update_staged.emit({
                    "ok": ok, "error": err, "staged": staged, "version": latest_version,
                })
            )
            return
        if not self._update_dialog_open:
            self._show_update_dialog(latest_version)

    def _on_update_staged(self, payload: dict) -> None:
        self._update_staging = False
        if not payload.get("ok"):
            # Fall back to the manual window so the user still hears about the release
            if not self._update_dialog_open:
                self._show_update_dialog(payload["version"])
            return
        self._staged_update = payload["staged"]
        self._show_update_ready_notice(payload["version"])

    def _show_update_ready_notice(self, version: str) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{APP_NAME} Update")
        dlg.setFixedWidth(400)
        dlg.setStyleSheet(f"""
            QDialog {{ background: {BG}; }}
            QLabel {{ color: {TEXT}; background: transparent; }}
            QPushButton {{
                background: {INPUT}; color: {TEXT}; border: 1px solid {LINE};
                border-radius: 8px; padding: 6px 14px; font-size: 12px;
            }}
            QPushButton:hover {{ background: {SELECT}; border-color: #2E3038; }}
        """)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)
        hdr = QLabel(f"{APP_NAME} v{version} is ready")
        hdr.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {CREAM};")
        lay.addWidget(hdr)
        info = QLabel()
        info.setWordWrap(True)
        info.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        lay.addWidget(info)

        row = QHBoxLayout()
        row.setSpacing(8)
        restart_btn = QPushButton("Restart now")
        restart_btn.setStyleSheet(_primary_button_style())
        restart_btn.setFixedHeight(34)
        later_btn = QPushButton("Later")
        later_btn.setFixedHeight(34)
        row.addWidget(restart_btn, 1)
        row.addWidget(later_btn)
        lay.addLayout(row)

        # Only count down when an unattended restart would interrupt nothing
        hold_reason = self._update_restart_hold_reason()
        remaining = [0 if hold_reason else 15]
        countdown = QTimer(dlg)
        countdown.setInterval(1000)

        def _render():
            if remaining[0] > 0:
                info.setText(f"Downloaded in the background. Restarting in {remaining[0]}s to finish updating.")
            else:
                prefix = f"No automatic restart: {hold_reason}. " if hold_reason else ""
                info.setText(
                    f"Downloaded in the background. {prefix}Restart whenever you like; "
                    f"otherwise it installs the next time you close {APP_NAME}."
                )

        def _tick():
            remaining[0] -= 1
            if remaining[0] <= 0:
                countdown.stop()
                dlg.accept()
                self._restart_for_update()
                return
            _render()

        def _later():
            countdown.stop()
            dlg.accept()
            print(f"[INFO] v{version} will install when {APP_NAME} closes.")

        countdown.timeout.connect(_tick)
        restart_btn.clicked.connect(lambda: (countdown.stop(), dlg.accept(), self._restart_for_update()))
        later_btn.clicked.connect(_later)
        _render()
        if remaining[0] > 0:
            countdown.start()
        dlg.show()
        dlg.raise_()

    def _update_restart_hold_reason(self) -> str:
        """Why the update must wait for the user instead of restarting on a timer ("" = safe)."""
        if self._ar_workers:
            return "Auto-Rejoin is running"
        if getattr(self, "_afk_enabled", False):
            return "Anti-AFK is on"
        try:
            password_locked = self.manager.get_encryption_method() == "password"
        except Exception:
            password_locked = False
        if password_locked:
            # A restart would stop at the password prompt until someone types it
            return "your password is needed to reopen"
        return ""

    def _restart_for_update(self) -> None:
        if self._staged_update_installed:
            return
        if updater_mod.install_staged_update(self._staged_update, relaunch=True):
            self._staged_update_installed = True
            self._quit_for_update()
        else:
            _show_error(self, "Update", "The update could not be installed. It will be retried next launch.")
            updater_mod.discard_staged_update(self._staged_update)
            self._staged_update = None

    def _show_update_dialog(self, latest_version: str) -> None:
        self._update_dialog_open = True
        dlg = QDialog(self)
        dlg.finished.connect(lambda _code: setattr(self, "_update_dialog_open", False))
        dlg.setWindowTitle(f"{APP_NAME} Update")
        dlg.setFixedSize(440, 290)
        dlg.setStyleSheet(f"""
            QDialog   {{ background: {BG}; }}
            QLabel    {{ color: {TEXT}; background: transparent; }}
            QPushButton {{
                background: {INPUT}; color: {TEXT};
                border: 1px solid {LINE}; border-radius: 8px;
                padding: 6px 14px; font-size: 12px;
            }}
            QPushButton:hover    {{ background: {SELECT}; border-color: #2E3038; }}
            QPushButton:disabled {{ color: #5F5E5B; }}
        """)

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)

        # Header
        hdr = QLabel(f"A new {APP_NAME} is available")
        hdr.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {CREAM};")
        lay.addWidget(hdr)

        # Version Info Card
        card = QFrame()
        card.setStyleSheet(f"QFrame {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 8px; }}")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(14, 10, 14, 10)
        card_lay.setSpacing(4)
        lbl_cur = QLabel(f"Your version is outdated:  v{APP_VERSION}")
        lbl_cur.setStyleSheet(f"color: {MUTED}; font-size: 12px; border: 0;")
        lbl_new = QLabel(f"Latest version:  v{latest_version}")
        lbl_new.setStyleSheet(f"color: {ACCENT_TEXT}; font-size: 13px; font-weight: 600; border: 0;")
        card_lay.addWidget(lbl_cur)
        card_lay.addWidget(lbl_new)
        lay.addWidget(card)

        # Progress download button (mimics chromium bar)
        dl_btn = QPushButton("Download Automatically")
        dl_btn.setFixedHeight(36)
        dl_btn.setStyleSheet(_primary_button_style())
        lay.addWidget(dl_btn)

        # Status label
        status_lbl = QLabel("")
        status_lbl.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        status_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(status_lbl)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        manual_btn = QPushButton("Manual Download")
        ignore_btn = QPushButton("Ignore")
        btn_row.addWidget(manual_btn)
        btn_row.addWidget(ignore_btn)
        lay.addLayout(btn_row)

        # Helpers for the chromium-style progress bar
        def _set_progress(pct: int) -> None:
            pct = max(0, min(100, pct))
            dl_btn.setText(f"Downloading...  {pct}%")
            if pct == 0:
                dl_btn.setStyleSheet(_primary_button_style())
            else:
                a = f"{pct / 100:.4f}"
                b = f"{min(pct / 100 + 0.001, 1.0):.4f}"
                dl_btn.setStyleSheet(
                    f"QPushButton {{"
                    f"  background: qlineargradient("
                    f"    x1:0, y1:0, x2:1, y2:0,"
                    f"    stop:0 #3E68C2, stop:{a} #3E68C2,"
                    f"    stop:{b} {INPUT}, stop:1 {INPUT}"
                    f"  );"
                    f"  color: {TEXT}; border: 1px solid {LINE}; border-radius: 4px;"
                    f"}}"
                )

        def _set_buttons_enabled(enabled: bool) -> None:
            dl_btn.setEnabled(enabled)
            manual_btn.setEnabled(enabled)
            ignore_btn.setEnabled(enabled)

        # Download signal connections
        def _on_progress(pct: int) -> None:
            _set_progress(pct)

        def _on_done(success: bool, err: str) -> None:
            try:
                self._bridge.update_progress.disconnect(_on_progress)
                self._bridge.update_done.disconnect(_on_done)
            except RuntimeError:
                pass
            if success:
                dl_btn.setText("Downloaded. Closing...")
                dl_btn.setStyleSheet(
                    f"QPushButton {{ background: #13241B; color: {TEXT}; "
                    f"border: 1px solid #24513A; border-radius: 4px; }}"
                )
                status_lbl.setText("The app will close and install the update.")
                dlg.setEnabled(False)
                QTimer.singleShot(1500, self._quit_for_update)
            else:
                _set_buttons_enabled(True)
                dl_btn.setText("Download Automatically")
                dl_btn.setStyleSheet(_primary_button_style())
                status_lbl.setText(f"Download failed: {err}")

        # Button actions
        def _on_download_clicked() -> None:
            _set_buttons_enabled(False)
            _set_progress(0)
            status_lbl.setText("Starting download...")
            try:
                self._bridge.update_progress.disconnect()
            except RuntimeError:
                pass
            try:
                self._bridge.update_done.disconnect()
            except RuntimeError:
                pass
            self._bridge.update_progress.connect(_on_progress)
            self._bridge.update_done.connect(_on_done)
            updater_mod.download_update(
                on_progress=lambda p: self._bridge.update_progress.emit(p),
                on_done=lambda ok, e: self._bridge.update_done.emit(ok, e),
            )

        dl_btn.clicked.connect(_on_download_clicked)
        manual_btn.clicked.connect(lambda: (
            webbrowser.open(updater_mod.RELEASES_PAGE),
            dlg.accept(),
        ))
        ignore_btn.clicked.connect(dlg.accept)

        dlg.exec()

    # Cookie Validator
    def _start_cookie_validator(self) -> None:
        if self._cv_validator is not None and self._cv_validator.is_running():
            return
        self._last_signin_check = time.time()
        self._cv_validator = self._cv_mod.CookieValidator(
            self.manager,
            on_result=lambda u, status: self._bridge.cookie_validated.emit(
                u,
                status,
            ),
            delay_sec=1.5,
        )
        self._cv_validator.start()

    def _on_cookie_validated(self, username: str, status: str) -> None:
        self._apply_cookie_status_to_row(
            username,
            status == self._cv_mod.INVALID,
        )
        tag = self._standing_tags.get(username)
        if tag is not None:
            self._style_standing_tag(tag, self.manager.accounts.get(username))

    @staticmethod
    def _style_standing_tag(tag: QLabel, data) -> None:
        """A small BANNED / LOCKED / WARNED tag next to an account's name (hidden when fine)."""
        standing = standing_mod.get(data)
        label = standing_mod.LABELS.get(standing, "")
        tag.setVisible(bool(label))
        if not label:
            return
        colour = WARN if standing == standing_mod.WARNED else DANGER
        tag.setText(label.upper())
        tag.setStyleSheet(
            f"color: {colour}; border: 1px solid {colour}; border-radius: 3px; "
            "padding: 0 4px; font-size: 9px; font-weight: 600; letter-spacing: 1px;"
        )
        note = standing_mod.NOTES.get(standing, "")
        until = data.get("standing_until") if isinstance(data, dict) else None
        if standing == standing_mod.BANNED and until:
            note += "\nUntil " + time.strftime("%d %b %Y %H:%M", time.localtime(float(until)))
        tag.setToolTip(note)

    def _apply_cookie_status_to_row(self, username: str, flagged: bool) -> None:
        badge = self._invalid_badges.get(username)
        if badge is None and flagged:
            container = self._account_avatar_containers.get(username)
            if container is not None:
                badge = self._create_invalid_badge(container)
                self._invalid_badges[username] = badge
        if badge is not None:
            badge.setVisible(flagged)
        name_label = self._account_name_labels.get(username)
        if name_label is not None:
            name_label.setStyleSheet(
                "color: #E0A64E; font-style: italic;" if flagged else ""
            )
            name_label.setToolTip(
                "Cookie validation received repeated unauthorized responses.\n"
                "You can still try launching this account."
                if flagged else ""
            )
        row = self._account_rows.get(username)
        if row is not None:
            row.setStyleSheet(
                "QWidget { background: rgba(200, 50, 50, 0.06); }"
                if flagged else ""
            )

    def _is_account_invalid(self, username: str) -> bool:
        data = self.manager.accounts.get(username)
        return self._cv_mod.is_flagged(data) if isinstance(data, dict) else False

    def _guard_invalid(self, usernames: list[str]) -> bool:
        bad = [u for u in usernames if self._is_account_invalid(u)]
        blocked = [
            u for u in usernames
            if standing_mod.get(self.manager.accounts.get(u)) in (standing_mod.BANNED, standing_mod.LOCKED)
        ]
        if not bad and not blocked:
            return self._make_room(usernames)
        parts = []
        if bad:
            parts.append(
                "Cookie validation received repeated unauthorized responses for:\n\n  "
                + ", ".join(bad)
            )
        if blocked:
            parts.append(
                "Roblox banned or locked:\n\n  " + ", ".join(
                    f"{u} ({standing_mod.LABELS[standing_mod.get(self.manager.accounts.get(u))].lower()})"
                    for u in blocked
                )
            )
        reply = QMessageBox.question(
            self,
            "Check These Accounts",
            "\n\n".join(parts) + "\n\nWould you like to try launching anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes if not blocked else QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes and self._make_room(usernames)

    def _make_room(self, usernames: list[str]) -> bool:
        """Before a launch: is there memory for the new clients? If not, offer to restart the
        background clients holding the most memory first, so the new one doesn't crash while
        it loads. Settings > Memory > Before a launch decides whether to ask."""
        settings = actions.load_ui_settings()
        mode = memory_recycler_mod.launch_mode(settings)
        if mode == memory_recycler_mod.LAUNCH_OFF:
            return True
        clients = client_tracker_mod.get_tracker(self.manager).clients()
        running = {client.username for client in clients if client.username}
        new = [name for name in usernames if name not in running]
        room = memory_recycler_mod.room_for(
            len(new), clients, client_limits_mod.played_pid(),
            memory_recycler_mod.exempt_accounts(settings),
        )
        if room.fits:
            return True
        names = [self._display_name(client.username) for client in room.candidates]

        def _restart() -> None:
            for client in room.candidates:
                memory_recycler_mod.restart_client(client, "making room for a launch", wait_for_room=True)

        if room.candidates and mode == memory_recycler_mod.LAUNCH_ALWAYS:
            print(f"[INFO] Low on memory before a launch: restarting {', '.join(names)} first")
            _restart()
            return True

        def gb(mb: float) -> str:
            return f"{mb / 1024:.1f} GB"

        count = len(new)
        box = QMessageBox(self)
        box.setWindowTitle("Low on Memory")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(
            f"Memory is {room.percent:.0f}% used ({gb(room.available_mb)} free). "
            f"{'The new client needs' if count == 1 else f'{count} new clients need'} about "
            f"{gb(room.need_mb)}, so {'it' if count == 1 else 'they'} may crash while loading."
        )
        restart_btn = None
        if room.candidates:
            who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
            box.setInformativeText(
                f"Restart {who} first? {'It holds' if len(names) == 1 else 'They hold'} "
                f"{gb(room.freed_mb)} and {'rejoins' if len(names) == 1 else 'rejoin'} "
                "the same server once there is room."
            )
            restart_btn = box.addButton("Restart and Launch", QMessageBox.ButtonRole.AcceptRole)
            always = QCheckBox("Always do this without asking")
            box.setCheckBox(always)
        else:
            box.setInformativeText(
                "Nothing can be restarted to make room: the client you play, main accounts and "
                "clients under 15 minutes old are left alone. Close another app or a client first."
            )
        anyway_btn = box.addButton("Launch Anyway", QMessageBox.ButtonRole.DestructiveRole)
        cancel_btn = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(restart_btn or cancel_btn)
        box.exec()
        clicked = box.clickedButton()
        if restart_btn is not None and clicked is restart_btn:
            if box.checkBox() is not None and box.checkBox().isChecked():
                actions.save_ui_setting("memory_launch_check", memory_recycler_mod.LAUNCH_ALWAYS)
            self._launch_confirmed_at = time.monotonic()
            _restart()
            return True
        if clicked is anyway_btn:
            self._launch_confirmed_at = time.monotonic()
            return True
        return False

    def _toast_loading_crash(self, name: str, memory: float) -> None:
        if memory >= 80:
            self._toast(
                f"{name} crashed while loading: PC memory was {memory:.0f}% used. "
                "Restart a long-running client or close another app, then try again.", "bad",
            )
        else:
            self._toast(f"{name} crashed while loading.", "warn")

    def _start_presence_scanner(self) -> None:
        if self._presence_scanner is not None:
            return
        self._presence_scanner = self._presence_mod.PresenceScanner(
            self.manager,
            on_update=lambda snapshot: self._bridge.presence_update.emit(snapshot),
            interval_sec=5,
        )
        self._presence_scanner.start()
        print("[INFO] Account Activity Monitor started.")

    def _stop_presence_scanner(self) -> None:
        if self._presence_scanner is None:
            self._online_usernames = set()
            self._activity_snapshot = {}
            self._update_presence_dots()
            self._update_activity_rows()
            return
        self._presence_scanner.stop()
        self._presence_scanner = None
        self._online_usernames = set()
        self._activity_snapshot = {}
        self._update_presence_dots()
        self._update_activity_rows()
        print("[INFO] Account Activity Monitor stopped.")

    def _on_presence_update(self, snapshot: object) -> None:
        if isinstance(snapshot, dict):
            self._activity_snapshot = {
                str(username): dict(metrics)
                for username, metrics in snapshot.items()
                if isinstance(metrics, dict)
            }
        else:
            self._activity_snapshot = {}
        self._online_usernames = set(self._activity_snapshot)
        self._update_presence_dots()
        self._update_activity_rows()

    def _update_presence_dots(self) -> None:
        for username, dot in self._presence_dots.items():
            dot.setVisible(username in self._online_usernames)

    def _update_activity_rows(self) -> None:
        for username, container in self._activity_widgets.items():
            metrics = self._activity_snapshot.get(username)
            if not metrics:
                container.setVisible(False)
                continue

            ram_mb = float(metrics.get("ram_mb", 0.0) or 0.0)
            cpu_percent = float(metrics.get("cpu_percent", 0.0) or 0.0)
            ram_text = (
                f"{ram_mb:.0f} MB"
                if metrics.get("ram_available", False)
                else "N/A"
            )
            cpu_text = (
                f"{cpu_percent:.1f}%"
                if metrics.get("cpu_available", False)
                else "N/A"
            )
            labels = self._activity_labels.get(username)
            if labels is not None:
                ram_label, cpu_label = labels
                if ram_label.text() != ram_text:
                    ram_label.setText(ram_text)
                if cpu_label.text() != cpu_text:
                    cpu_label.setText(cpu_text)
            container.setVisible(True)

    # RAM boost background worker
    # Rename Roblox Windows worker
    def _start_rename_windows(self):
        if self._window_renamer is not None:
            return
        self._window_renamer = window_renamer_mod.RobloxWindowRenamer(
            self.manager,
            title_mode=actions.get_ui_setting(
                "rename_roblox_windows_mode",
                "username",
            ),
        )
        self._window_renamer.start()

    def _stop_rename_windows(self):
        renamer = self._window_renamer
        self._window_renamer = None
        if renamer is not None:
            renamer.stop()

    def _on_sett_browse_launcher(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Launcher", "", "Executables (*.exe);;All files (*)"
        )
        if path:
            self._sett_custom_launcher_edit.setText(path)
            actions.save_ui_setting(
                "custom_roblox_launcher_path",
                path,
            )

    def _on_sett_roblox_downloader_customizations(self, enabled: bool):
        if hasattr(self, "_sett_roblox_downloader_version_edit"):
            self._sett_roblox_downloader_version_edit.setEnabled(enabled)
        if hasattr(self, "_sett_roblox_downloader_location_edit"):
            self._sett_roblox_downloader_location_edit.setEnabled(enabled)
        if hasattr(self, "_sett_roblox_downloader_browse_btn"):
            self._sett_roblox_downloader_browse_btn.setEnabled(enabled)

    def _on_sett_browse_roblox_download_path(self):
        current_path = self._sett_roblox_downloader_location_edit.text().strip()
        if not current_path:
            current_path = roblox_downloader_mod.get_default_versions_path()
        path = QFileDialog.getExistingDirectory(
            self,
            "Select Roblox Versions Folder",
            current_path,
        )
        if path:
            self._sett_roblox_downloader_location_edit.setText(path)

    def _on_sett_download_roblox(self):
        button = self._sett_roblox_downloader_btn
        customizations_enabled = (
            self._sett_roblox_downloader_custom_chk.isChecked()
        )
        version_value = self._sett_roblox_downloader_version_edit.text()
        location_path = self._sett_roblox_downloader_location_edit.text()

        button.setEnabled(False)
        button.setText("0%")
        self._sett_roblox_downloader_custom_chk.setEnabled(False)
        self._sett_roblox_downloader_version_edit.setEnabled(False)
        self._sett_roblox_downloader_location_edit.setEnabled(False)
        self._sett_roblox_downloader_browse_btn.setEnabled(False)

        def _worker():
            success, result_type, message = roblox_downloader_mod.download_roblox(
                version_value,
                location_path,
                customizations_enabled,
                progress_callback=(
                    lambda percent, text: self._bridge.roblox_download_progress.emit(
                        percent,
                        text,
                    )
                ),
            )
            self._bridge.roblox_download_done.emit(
                success,
                result_type,
                message,
            )

        threading.Thread(
            target=_worker,
            daemon=True,
            name="roblox-downloader",
        ).start()

    def _on_roblox_download_progress(self, percent: int, operation: str):
        if not hasattr(self, "_sett_roblox_downloader_btn"):
            return
        button = self._sett_roblox_downloader_btn
        filled = max(0, min(100, int(percent)))
        button.setText(f"{filled}%")
        button.setToolTip(operation)
        if filled == 0:
            button.setStyleSheet(
                f"QPushButton {{ background: {INPUT}; color: {TEXT}; "
                f"border: 1px solid {LINE}; border-radius: 8px; "
                f"text-align: center; }}"
            )
            return

        stop_a = f"{filled / 100:.4f}"
        stop_b = f"{min(filled / 100 + 0.001, 1.0):.4f}"
        button.setStyleSheet(
            f"QPushButton {{"
            f"  background: qlineargradient("
            f"    x1:0, y1:0, x2:1, y2:0,"
            f"    stop:0 #3E68C2,"
            f"    stop:{stop_a} #3E68C2,"
            f"    stop:{stop_b} {INPUT},"
            f"    stop:1 {INPUT}"
            f"  );"
            f"  color: {TEXT}; border: 1px solid {LINE};"
            f"  border-radius: 8px; text-align: center;"
            f"}}"
        )

    def _on_roblox_download_done(
        self,
        success: bool,
        result_type: str,
        message: str,
    ):
        if not hasattr(self, "_sett_roblox_downloader_btn"):
            return

        button = self._sett_roblox_downloader_btn
        button.setText("Download Latest Roblox")
        button.setEnabled(True)
        button.setToolTip(
            "Download and extract the selected WindowsPlayer deployment."
        )
        button.setStyleSheet(
            f"QPushButton {{ background: {INPUT}; color: {TEXT}; "
            f"border: 1px solid {LINE}; border-radius: 8px; "
            f"text-align: center; }}"
            f"QPushButton:hover {{ background: {SELECT}; }}"
        )

        self._sett_roblox_downloader_custom_chk.setEnabled(True)
        customizations_enabled = (
            self._sett_roblox_downloader_custom_chk.isChecked()
        )
        self._sett_roblox_downloader_version_edit.setEnabled(
            customizations_enabled
        )
        self._sett_roblox_downloader_location_edit.setEnabled(
            customizations_enabled
        )
        self._sett_roblox_downloader_browse_btn.setEnabled(
            customizations_enabled
        )

        if success and result_type == "already_exists":
            QMessageBox.information(
                self,
                "Roblox Downloader",
                "The latest Roblox version has already been downloaded.\n\n"
                f"{message}",
            )
        elif success:
            QMessageBox.information(
                self,
                "Roblox Downloader",
                "Roblox was downloaded successfully.\n\n"
                f"Location:\n{message}",
            )
        else:
            QMessageBox.critical(
                self,
                "Roblox Downloader",
                f"Failed to download Roblox.\n\n{message}",
            )

    def _set_chromium_button_idle(self) -> None:
        if not hasattr(self, "_sett_chromium_btn"):
            return
        installed = bool(chromium_mod.validate_chromium())
        self._sett_chromium_btn.setText(
            "Reinstall Chromium" if installed else "Download Chromium"
        )
        self._sett_chromium_btn.setEnabled(True)
        self._sett_chromium_btn.setStyleSheet("")

    def _start_chromium_status_check(self) -> None:
        chromium_mod.check_chromium_status(
            lambda result: self._bridge.chromium_status.emit(result)
        )

    def _on_chromium_status(self, result) -> None:
        operation_result = ensure_result(
            result,
            failure_code="CHROMIUM_STATUS_FAILED",
            failure_title="Chromium Check Failed",
            failure_message="The latest Chromium version could not be checked.",
        )
        if not operation_result:
            print(
                f"[WARNING] Chromium status check failed: "
                f"{operation_result.code}: {operation_result.detail}"
            )
            return
        if self._chromium_download_active:
            return

        self._chromium_status_result = operation_result
        if not hasattr(self, "_sett_chromium_btn"):
            return

        data = operation_result.data or {}
        installed = bool(data.get("installed"))
        installed_build = str(data.get("installed_build", "") or "")
        latest_build = str(data.get("latest_build", "") or "")
        outdated = bool(data.get("outdated"))

        self._sett_chromium_btn.setText(
            "Reinstall Chromium" if installed else "Download Chromium"
        )
        if installed:
            if outdated:
                detail = (
                    f"Installed snapshot: {installed_build}\n"
                    f"Latest snapshot: {latest_build}\n"
                    "Reinstall Chromium to update it."
                )
            else:
                detail = (
                    f"Installed snapshot: {installed_build or 'Unknown'}\n"
                    f"Latest snapshot: {latest_build}\n"
                    "You can reinstall Chromium with a clean copy."
                )
        else:
            detail = (
                f"Latest snapshot: {latest_build}\n"
                "Download portable Chromium and its matching ChromeDriver."
            )
        self._sett_chromium_btn.setToolTip(detail)

    def _on_chromium_progress(self, pct: int, label: str) -> None:
        if not hasattr(self, "_sett_chromium_btn"):
            return
        btn = self._sett_chromium_btn
        btn.setText(label if label else f"{pct}%")
        filled = max(0, min(100, pct))
        if filled == 0:
            btn.setStyleSheet(
                f"QPushButton {{ background: {INPUT}; color: {TEXT}; "
                f"border: 1px solid {LINE}; text-align: center; }}"
            )
            return

        stop_a = f"{filled / 100:.4f}"
        stop_b = f"{min(filled / 100 + 0.001, 1.0):.4f}"
        btn.setStyleSheet(
            f"QPushButton {{"
            f"  background: qlineargradient("
            f"    x1:0, y1:0, x2:1, y2:0,"
            f"    stop:0 #3E68C2,"
            f"    stop:{stop_a} #3E68C2,"
            f"    stop:{stop_b} {INPUT},"
            f"    stop:1 {INPUT}"
            f"  );"
            f"  color: {TEXT}; border: 1px solid {LINE}; text-align: center;"
            f"}}"
        )

    def _on_chromium_done(self, result) -> None:
        self._chromium_download_active = False
        operation_result = ensure_result(
            result,
            failure_code="CHROMIUM_DOWNLOAD_FAILED",
            failure_title="Chromium Download Failed",
            failure_message="Chromium could not be downloaded.",
        )
        self._set_chromium_button_idle()
        if operation_result:
            print("[INFO] Chromium download and extraction complete.")
            return

        print(
            f"[ERROR] Chromium download failed: "
            f"{operation_result.code}: {operation_result.detail}"
        )
        self._show_operation_error(operation_result)

    def _on_sett_dl_chromium(self):
        if self._chromium_download_active:
            return

        target_exe = chromium_mod.get_chromium_path()
        action = (
            "Reinstall"
            if bool(chromium_mod.validate_chromium())
            else "Download"
        )
        print(f"[INFO] {action} requested. Target: {target_exe}")

        self._chromium_download_active = True
        self._sett_chromium_btn.setEnabled(False)
        self._sett_chromium_btn.setText("0%")
        print("[INFO] Starting Chromium download thread...")

        chromium_mod.download_chromium(
            lambda percent, label: self._bridge.chromium_progress.emit(
                percent,
                label,
            ),
            lambda result: self._bridge.chromium_done.emit(result),
        )

    # Home (accounts and the Play / Discover / Servers / Live dock), settings search and toasts

    def _toast(self, text: str, kind: str = "ok") -> None:
        """A short note at the bottom of the window that goes away by itself."""
        host = self.centralWidget()
        if host is None or not text:
            return
        toast = getattr(self, "_toast_lbl", None)
        if toast is None:
            toast = self._toast_lbl = QLabel(host)
            toast.setWordWrap(True)
            toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._toast_timer = QTimer(self)
            self._toast_timer.setSingleShot(True)
            self._toast_timer.timeout.connect(toast.hide)
        color = {"ok": SUCCESS, "warn": WARN, "bad": DANGER}.get(kind, ACCENT_TEXT)
        toast.setStyleSheet(
            f"background: {CARD}; color: {TEXT}; border: 1px solid {color};"
            f" border-left: 4px solid {color}; border-radius: 8px; padding: 9px 16px;"
        )
        toast.setText(text)
        metrics = toast.fontMetrics()
        width = max(160, min(560, host.width() - 80, metrics.horizontalAdvance(text) + 48))
        text_height = metrics.boundingRect(QRect(0, 0, width - 40, 2000), int(Qt.TextFlag.TextWordWrap), text).height()
        toast.setFixedSize(width, text_height + 22)
        toast.move((host.width() - toast.width()) // 2, 62)
        toast.show()
        toast.raise_()
        self._toast_timer.start(3800 if len(text) < 80 else 6000)

    # Home

    def _build_home_panel(self) -> QWidget:
        colors = {
            "text": TEXT, "muted": MUTED, "faint": FAINT, "line": LINE, "card": CARD, "hover": HOVER,
            "accent": FG_ACCENT, "accent_text": ACCENT_TEXT, "ok": SUCCESS, "warn": WARN, "danger": DANGER,
        }
        accounts_card = self._build_center_panel()
        play = self._build_right_panel()
        games = self._build_games_pane()
        self._home_split_timer = QTimer(self)
        self._home_split_timer.setSingleShot(True)
        self._home_split_timer.setInterval(600)
        self._home_split_timer.timeout.connect(
            lambda: actions.save_ui_setting("home_split", self._home_page.splitter.sizes()))
        self._home_page = HomePage(
            colors=colors,
            open_pane=lambda key: self._show_home_pane(key),
            accounts=accounts_card,
            panes=[("play", "Play", play), ("discover", "Discover", games), ("servers", "Servers", games)],
            actions={
                "accounts": lambda: self._account_search.setFocus(),
                "clients": lambda: self._show_page(9),
                "rejoin": lambda: self._show_page(1),
                "performance": lambda: self._open_settings(2),
                "tile": self._on_clients_tile,
                "minimize": lambda: self._show_all_clients(win32con.SW_MINIMIZE),
                "restore": lambda: self._show_all_clients(win32con.SW_RESTORE),
                "stop_all": lambda: self._stop_everything(confirm=True),
                "focus_client": self._focus_client,
                "activity": self._show_activity_log,
                "split_changed": lambda _sizes: self._home_split_timer.start(),
            },
        )
        split = actions.get_ui_setting("home_split", None)
        if isinstance(split, list) and len(split) == 2 and all(isinstance(v, int) and v > 0 for v in split):
            self._home_page.splitter.setSizes(split)
        else:
            self._home_page.splitter.setSizes([640, 420])
        self._home_page.pane_changed.connect(self._on_home_pane)
        pane = actions.get_ui_setting("home_pane", "play")
        if pane in ("discover", "live"):
            QTimer.singleShot(0, lambda: self._home_page.show_pane(pane))
        self._account_list.itemSelectionChanged.connect(self._update_chart_join_button)
        self._home_timer = QTimer(self)
        self._home_timer.setInterval(2000)
        self._home_timer.timeout.connect(self._home_tick)
        self._home_timer.start()
        QTimer.singleShot(0, self._home_tick)
        return self._home_page

    def _home_data(self) -> HomeData:
        try:
            memory = psutil.virtual_memory()
            mem_percent, used, total = memory.percent, (memory.total - memory.available) / 1024 ** 3, memory.total / 1024 ** 3
        except (psutil.Error, OSError):
            mem_percent, used, total = 0.0, 0.0, 0.0
        try:
            cpu = psutil.cpu_percent(interval=None)
        except (psutil.Error, OSError):
            cpu = 0.0
        flagged = []
        for username, data in self.manager.accounts.items():
            standing = str((data or {}).get("standing") or "") if isinstance(data, dict) else ""
            if standing and standing != standing_mod.GOOD:
                label = standing_mod.LABELS.get(standing, standing).lower()
                flagged.append(f"{self._display_name(username)} ({label})")
        outage = ""
        if outage_mod.active():
            since = outage_mod.since()
            outage = ("Roblox looks down: several clients dropped at once"
                      + (f" {_short_duration(time.time() - since)} ago" if since else "")
                      + ". Auto-Rejoin keeps trying on a slow schedule.")
        held, why = memory_recycler_mod.status()
        try:
            configs = ar.load_configs()
        except Exception:
            configs = {}
        return HomeData(
            accounts=len(self.manager.accounts),
            flagged=flagged,
            clients=list(self._latest_clients),
            game_names={**{str(g.get("place_id")): g.get("name", "") for g in actions.load_recent_games()
                            if g.get("place_id") and g.get("name")}, **self._game_names},
            rejoin_active=sum(1 for w in self._ar_workers.values() if w.is_alive()),
            rejoin_configured=len(configs) if isinstance(configs, dict) else 0,
            memory_percent=mem_percent, memory_used_gb=used, memory_total_gb=total,
            cpu_percent=cpu,
            outage=outage,
            memory_held=why if held else "",
            activity=activity_log_mod.entries(since=time.time() - 3 * 86400)[:30],
            activity_labels=dict(activity_log_mod.KINDS),
            countdown=self._countdown_text(),
            streamer=bool(actions.get_ui_setting("streamer_mode", False)),
            avatar_for=self._avatar_pixmap,
        )

    def _home_tick(self) -> None:
        page = getattr(self, "_home_page", None)
        if page is None or not page.isVisible():
            return
        try:
            data = self._home_data()
            page.update_data(data)
            subtitle = f"{home_greeting(time.localtime().tm_hour)}  ·  {home_summary(data)}"
            if subtitle != self._page_subtitles.get(0):
                self._page_subtitles[0] = subtitle
                if self._page_stack.currentIndex() == 0:
                    self._page_subtitle_lbl.setText(subtitle)
        except Exception as exc:
            print(f"[WARNING] Home: {type(exc).__name__}: {exc}")

    def _update_account_live(self) -> None:
        """What each account's client is doing, at the right end of its row in the list."""
        labels = getattr(self, "_account_live_labels", {})
        if not labels:
            return
        by_name = {c.get("username"): c for c in self._latest_clients if c.get("username")}
        watched = {name for name, worker in self._ar_workers.items() if worker.is_alive()}
        colors = {"in game": SUCCESS, "joining": WARN, "starting": WARN, "teleporting": WARN,
                  "disconnected": DANGER}
        for username, label in labels.items():
            if not isValid(label):
                continue
            client = by_name.get(username)
            parts, color = [], MUTED
            if client:
                state = "not responding" if client.get("hung") else client.get("state", "")
                color = DANGER if client.get("hung") else colors.get(client.get("state", ""), MUTED)
                game = self._game_names.get(str(client.get("place_id") or ""), "")
                parts.append(game[:28] + ("…" if len(game) > 28 else "") if game and state == "in game" else state)
            if username in watched:
                parts.append("Auto-Rejoin")
            text = "  ·  ".join(p for p in parts if p)
            if text != label.text():
                label.setText(text)
                label.setStyleSheet(f"color: {color}; font-size: 11px;")
                label.setVisible(bool(text))

    def _avatar_pixmap(self, username: str, size: int = 28):
        cached = self._avatar_cache.get((username, size))
        if cached is not None:
            return cached
        data = self.manager.accounts.get(username)
        user_id = str(data.get("user_id") or "") if isinstance(data, dict) else ""
        raw = avatars.load_cached_bytes(user_id) if user_id and user_id != "0" else None
        if not raw:
            placeholder = self._avatar_cache.get(("", size))
            if placeholder is None:
                placeholder = self._avatar_cache[("", size)] = self._make_placeholder_pixmap(size)
            return placeholder
        pix = self._make_circular_pixmap(raw, size)
        self._avatar_cache[(username, size)] = pix
        return pix

    # Games: Discover and Servers share the selected game and the Join with list

    def _show_home_pane(self, key: str) -> None:
        if self._page_stack.currentIndex() != 0:
            self._show_page(0)
        if self._home_page.pane != key:
            self._home_page.show_pane(key)     # calls _on_home_pane
        else:
            self._on_home_pane(key)

    def _on_home_pane(self, key: str) -> None:
        if key in ("play", "discover", "live"):
            actions.save_ui_setting("home_pane", key)
        if key in ("discover", "servers"):
            self._enter_games_tab(key)

    def _show_games_tab(self, key: str) -> None:
        if key in ("discover", "servers"):
            self._show_home_pane(key)

    def _enter_games_tab(self, key: str) -> None:
        self._games_tab = key
        self._games_stack.setCurrentIndex(0 if key == "discover" else 1)
        self._charts_on_shown()
        if key == "servers":
            place = str((self._charts_game or {}).get("place_id", ""))
            if place != self._games_servers.place or not self._games_servers.tree.topLevelItemCount():
                self._games_servers.refresh()
        self._update_chart_join_button()

    def _games_on_game_changed(self) -> None:
        if getattr(self, "_games_tab", "discover") == "servers":
            place = str((self._charts_game or {}).get("place_id", ""))
            if place != self._games_servers.place:
                self._games_servers.refresh()

    def _cookie_of_first(self, usernames: list[str]) -> str:
        return self.manager.accounts.get(usernames[0], {}).get("cookie", "") if usernames else ""

    def _game_name_async(self, place: str, done) -> None:
        def _work():
            name = actions.fetch_game_name(place)
            self._bridge.ui_call.emit(lambda: done(name))

        threading.Thread(target=_work, daemon=True, name="game-name").start()

    def _join_server(self, usernames: list[str], place: str, job: str) -> None:
        if not usernames:
            _show_error(self, "No accounts selected", "Select at least one account in the list on the left.")
            return
        if not self._guard_invalid(usernames) or not self._confirm_launch("this server", usernames):
            return
        self._note_launch_batch(usernames)
        print(f"[INFO] Joining server {job[:8]} of place {place} with {len(usernames)} account(s)")
        actions.join_job_id(self.manager, usernames, place, job, on_done=self._emit_launch_done)

    def _games_show_place(self, place_id: str, tab: str = "servers") -> None:
        """Opens Discover or Servers on a place (looked up so the game footer can show it)."""
        place_id = str(place_id or "").strip()
        self._show_page(8)
        if not place_id.isdigit():
            return

        def _work():
            game = charts_mod.lookup_place(place_id) or {
                "universe_id": "", "place_id": place_id, "name": f"Place {place_id}", "playing": 0,
                "up_votes": 0, "down_votes": 0, "genre": "", "maturity": "", "sponsored": False,
            }
            self._bridge.ui_call.emit(lambda: self._games_set_game(game, tab))

        threading.Thread(target=_work, daemon=True, name="games-lookup").start()

    def _games_set_game(self, game: dict, tab: str) -> None:
        self._charts_game = game
        self._update_chart_detail()
        self._show_games_tab(tab)
        self._games_on_game_changed()

    def _open_servers_for_play_box(self) -> None:
        text = self._place_id_edit.currentText().strip()
        place = text if text.isdigit() else str(launch_target_mod.parse(text).get("place_id") or "") if text else ""
        if not place:
            self._show_page(8)
            self._show_games_tab("servers")
            return
        self._games_show_place(place, "servers")

    # Settings search

    def _settings_goto(self, page: int, widget) -> None:
        self._show_page(4)
        self._settings_switch_cat(page)
        opener = getattr(self, "_settings_fold_of", {}).get(widget)
        if opener is not None:
            opener(True)
        stack = getattr(self, "_settings_stack", None)
        host = stack.widget(page) if stack is not None else None
        if isinstance(host, QScrollArea) and widget is not None and isValid(widget):
            QTimer.singleShot(0, lambda: host.ensureWidgetVisible(widget, 40, 120))
            before = widget.styleSheet()
            if widget.objectName() == "settingRow":
                # A whole row: the selector keeps the colour off its children.
                widget.setStyleSheet(f"QWidget#settingRow {{ background: {ACCENT_SOFT}; border-radius: 6px; }}")
            else:
                widget.setStyleSheet(before + f"; background: {ACCENT_SOFT}; border-radius: 4px;")
            QTimer.singleShot(1600, lambda: isValid(widget) and widget.setStyleSheet(before))

    def _settings_matches(self, text: str, limit: int = 40) -> list[tuple]:
        index = getattr(self, "_settings_index", [])
        words = [w for w in text.lower().split() if w]
        exact = [entry for entry in index
                 if all(w in f"{entry[0]} {entry[1]} {entry[3]}".lower() for w in words)]
        if exact:
            exact.sort(key=lambda e: (not all(w in e[0].lower() for w in words), e[0].lower().find(words[0]), e[0]))
            return exact[:limit]
        scored = []
        for entry in index:
            label, tip, _page, category, _widget = entry
            best = max(command_palette_score(text, label), command_palette_score(text, tip) // 3,
                       command_palette_score(text, category) // 4)
            if best:
                scored.append((-best, label, entry))
        scored.sort(key=lambda row: (row[0], row[1]))
        return [entry for _, _, entry in scored[:limit]]

    # Tier 4: command palette, paste anywhere, game suggestions, client selection and
    # countdowns, taskbar progress, client hotkeys, command line, Servers page

    _NEXT_CLIENT_HOTKEY_ID = 0x52414D49
    _PREV_CLIENT_HOTKEY_ID = 0x52414D4A
    _SETTINGS_CATEGORY_PAGES = tuple((name, page) for page, (name, _icon, _about) in enumerate(SETTINGS_CATEGORIES))

    def _show_whats_new(self) -> None:
        """The bell: what changed in this version. Opening it once clears the red dot."""
        notes = whats_new_mod.notes_for(APP_VERSION)
        if not notes:
            self._toast(f"You're on {APP_VERSION}. Nothing new to read.", "info")
            return
        actions.save_ui_setting("whats_new_seen", APP_VERSION)
        self._bell_btn.set_unread(False)
        dialog = _WhatsNewDialog(self, APP_VERSION, notes, open_settings=lambda: self._open_settings(2))
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    def _open_settings(self, category_page: int) -> None:
        self._show_page(4)
        switch = getattr(self, "_settings_switch_cat", None)
        if switch is not None:
            switch(category_page)

    def _close_all_clients_now(self) -> None:
        tracker = client_tracker_mod.get_tracker(self.manager)
        threading.Thread(target=tracker.close_all, daemon=True, name="close-all").start()

    def _palette_items(self) -> list[PaletteItem]:
        items: list[PaletteItem] = []
        for index, name in sorted(self._page_names.items()):
            if index in self._MERGED_PAGES:
                continue
            items.append(PaletteItem(f"Go to {name}", "Page", lambda i=index: self._show_page(i),
                                     self._page_subtitles.get(index, "")))
        for name, page in self._SETTINGS_CATEGORY_PAGES:
            items.append(PaletteItem(f"Settings: {name}", "Settings", lambda p=page: self._open_settings(p)))
        items.append(PaletteItem("What's new", "Help", self._show_whats_new, f"Version {APP_VERSION}"))

        for title, run, words in (
            ("Join the game in the Play box", self._on_join_place, "launch play start"),
            ("Paste a link from the clipboard", lambda: self._on_paste_anywhere(quiet=False), "url join"),
            ("Servers of the game in the Play box", self._open_servers_for_play_box, "server browser job"),
            ("Find a game", lambda: self._show_games_tab("discover"), "charts search trending discover"),
            ("Running clients and recent activity", lambda: self._show_home_pane("live"), "live lately"),
            ("Stop All: close every client and stop Auto-Rejoin", lambda: self._stop_everything(confirm=True),
             "panic kill"),
            ("Close all clients", lambda: self._confirm_then(
                "Close All Clients", "Close every Roblox client? Auto-Rejoin keeps running.",
                self._close_all_clients_now), "kill end"),
            ("Tile client windows", self._on_clients_tile, "grid arrange layout"),
            ("Minimize all clients", lambda: self._show_all_clients(win32con.SW_MINIMIZE), "hide"),
            ("Restore all clients", lambda: self._show_all_clients(win32con.SW_RESTORE), "show"),
            ("Next client", lambda: self._cycle_client(1), "focus switch"),
            ("Previous client", lambda: self._cycle_client(-1), "focus switch"),
            ("Activity log", self._show_activity_log, "history events"),
            ("Open Connect Accounts", lambda: self._show_connect_dialog(), "connect my accounts friends connections add accept"),
            ("Crash history", self._show_crash_history, "crashes"),
            ("Windows check", self._show_windows_check, "power page file game bar"),
            ("Toggle Streamer Mode", self._toggle_streamer_mode, "hide names"),
            ("Create desktop shortcut: Close all clients", lambda: self._make_shortcut(
                "NIGHT MANAGER - Close All", "close-all", "Closes every Roblox client"), "lnk"),
        ):
            items.append(PaletteItem(title, "Action", run, words))
        for number, favourite in enumerate(favorites_mod.load_favorites(), start=1):
            name = favourite.get("name") or str(favourite.get("place_id", ""))
            items.append(PaletteItem(
                f"Join {name}", "Favourite",
                lambda f=favourite: self._join_favourite(f, self._get_selected_usernames()),
                f"favourite {number} {favourite.get('place_id', '')}",
            ))
        for username in self.manager.accounts:
            items.append(PaletteItem(f"Select {self._display_name(username)}", "Account",
                                     lambda u=username: self._select_account(u), "account"))
        # Single settings last, so on a tie a page or an action comes first.
        self._ensure_page_built(4)
        for label, tip, page, category, widget in getattr(self, "_settings_index", []):
            items.append(PaletteItem(f"{label}", f"Setting · {category}",
                                     lambda p=page, w=widget: self._settings_goto(p, w), tip[:120]))
        return items

    def _show_command_palette(self) -> None:
        CommandPalette(self, self._palette_items()).show_over(self)

    def _confirm_then(self, title: str, question: str, run) -> None:
        if QMessageBox.question(self, title, question,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                                ) == QMessageBox.StandardButton.Yes:
            run()

    def _toggle_streamer_mode(self) -> None:
        actions.save_ui_setting("streamer_mode", not actions.get_ui_setting("streamer_mode", False))
        self._on_streamer_mode()

    def _select_account(self, username: str) -> None:
        self._select_accounts([username])

    def _on_paste_anywhere(self, quiet: bool = True) -> None:
        """Ctrl+V outside a text box: a Roblox link on the clipboard goes into the Play box."""
        text = (QApplication.clipboard().text() or "").strip()
        parsed = launch_target_mod.parse(text) if text and len(text) < 2000 else {"kind": "Invalid"}
        if parsed.get("kind") in ("Invalid", "Unsupported"):
            if not quiet:
                _show_info(self, "Paste a Link", "The clipboard has no Roblox link or place ID.")
            return
        self._show_home_pane("play")
        self._place_id_edit.setCurrentText(text)
        self._place_id_edit.setFocus()
        print(f"[INFO] Pasted {launch_target_mod.describe(parsed)}: pick accounts and press Join")
        self._toast(f"Pasted {launch_target_mod.describe(parsed)}. Pick accounts and press Join.", "info")

    # Game-name suggestions in the Play box

    def _setup_game_suggestions(self) -> None:
        self._suggest_model = QStandardItemModel(self)
        self._suggest_completer = QCompleter(self._suggest_model, self)
        self._suggest_completer.setCompletionMode(QCompleter.CompletionMode.UnfilteredPopupCompletion)
        self._suggest_completer.setWidget(self._place_id_edit.lineEdit())
        self._suggest_completer.activated[QModelIndex].connect(self._on_suggestion_chosen)
        self._suggest_timer = QTimer(self)
        self._suggest_timer.setSingleShot(True)
        self._suggest_timer.setInterval(450)
        self._suggest_timer.timeout.connect(self._fetch_game_suggestions)
        self._suggest_query = ""
        self._place_id_edit.lineEdit().textEdited.connect(self._on_place_text_edited)
        self._place_id_edit.lineEdit().returnPressed.connect(self._on_place_enter)
        self._bridge.game_suggestions.connect(self._on_game_suggestions)

    def _on_place_text_edited(self, text: str) -> None:
        text = text.strip()
        if len(text) < 3 or text.isdigit() or text.startswith("@") or "/" in text or ":" in text:
            self._suggest_timer.stop()
            self._suggest_completer.popup().hide()
            return
        self._suggest_query = text
        self._suggest_timer.start()

    def _fetch_game_suggestions(self) -> None:
        query = self._suggest_query

        def _work():
            result = charts_mod.search_games(query)
            games = list(result.data or []) if result else []
            self._bridge.game_suggestions.emit(query, games)

        threading.Thread(target=_work, daemon=True, name="game-suggestions").start()

    def _on_game_suggestions(self, query: str, games: list) -> None:
        if query != self._suggest_query or self._place_id_edit.lineEdit().text().strip() != query:
            return
        self._suggest_model.clear()
        for game in games[:8]:
            playing = int(game.get("playing") or 0)
            name = str(game.get("name", ""))
            label = f"{name}  ·  {playing:,} playing" if playing else name
            item = QStandardItem(label)
            item.setData(str(game.get("place_id", "")), Qt.ItemDataRole.UserRole)
            self._suggest_model.appendRow(item)
        if self._suggest_model.rowCount():
            self._suggest_completer.complete()

    def _on_place_enter(self) -> None:
        """Enter on a typed game name takes the first suggestion."""
        text = self._place_id_edit.currentText().strip()
        if not text or text.isdigit() or not self._suggest_model.rowCount() or text != self._suggest_query:
            return
        place = self._suggest_model.item(0).data(Qt.ItemDataRole.UserRole)
        if place:
            self._suggest_completer.popup().hide()
            QTimer.singleShot(0, lambda: self._place_id_edit.setCurrentText(str(place)))

    def _on_suggestion_chosen(self, index) -> None:
        place = index.data(Qt.ItemDataRole.UserRole)
        if place:
            QTimer.singleShot(0, lambda: self._place_id_edit.setCurrentText(str(place)))

    # Several clients at once, and countdowns on the cards

    def _on_card_selection(self, key, selected: bool) -> None:
        if selected:
            self._selected_client_keys.add(tuple(key))
        else:
            self._selected_client_keys.discard(tuple(key))
        self._update_selection_bar()

    def _update_selection_bar(self) -> None:
        if not hasattr(self, "_selection_bar"):
            return
        self._selected_client_keys &= set(self._client_cards)
        count = len(self._selected_client_keys)
        for card in self._client_cards.values():
            card.set_selecting(bool(count))
        self._selection_bar.setVisible(bool(count))
        self._selection_lbl.setText(f"{count} selected")

    def _select_all_clients(self, on: bool) -> None:
        for card in list(self._client_cards.values()):
            card.select_chk.setChecked(on)

    def _selected_cards(self) -> list:
        return [self._client_cards[k] for k in list(self._selected_client_keys) if k in self._client_cards]

    def _on_selection_action(self, what: str) -> None:
        cards = self._selected_cards()
        if not cards:
            return
        if what == "close":
            names = ", ".join((c.snapshot.get("username") or f"PID {c.key[0]}") for c in cards[:5])
            if QMessageBox.question(
                self, "Close Clients", f"Close {len(cards)} client(s)?\n{names}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            tracker = client_tracker_mod.get_tracker(self.manager)
            keys = [tuple(c.key) for c in cards]

            def _close_them():
                for key in keys:
                    tracker.close(key)

            threading.Thread(target=_close_them, daemon=True, name="close-selected").start()
            return
        for card in cards:
            key, hwnd = tuple(card.key), int(card.snapshot.get("hwnd") or 0)
            if what in ("minimize", "restore") and hwnd:
                window_operations_mod.show_window_async(
                    hwnd, win32con.SW_MINIMIZE if what == "minimize" else win32con.SW_RESTORE)
            elif what == "eco_on":
                client_limits_mod.set_manual(key, efficiency=True)
            elif what == "eco_off":
                client_limits_mod.set_manual(key, efficiency=None)
            elif what == "trim":
                self._trim_client(key)

    def _countdown_text(self) -> str:
        now = time.time()
        parts = []
        afk_at = actions.anti_afk_next_at()
        if afk_at > now:
            parts.append(f"Anti-AFK in {_clock(afk_at - now)}")
        stop_at = float(actions.get_ui_setting("auto_shutdown_at", 0) or 0)
        if now < stop_at < now + 24 * 3600:
            what = "Closes" if actions.get_ui_setting("auto_shutdown_clients_only", False) else "PC off"
            parts.append(f"{what} in {_clock(stop_at - now)}")
        return "  ·  ".join(parts)

    def _countdown_tick(self) -> None:
        if not self._client_cards or not self.isVisible():
            return
        text = self._countdown_text()
        for card in self._client_cards.values():
            card.set_countdown(text)

    # Taskbar progress

    def _taskbar_tick(self, clients: list) -> None:
        if self._taskbar is None:
            if time.monotonic() - self._shown_at < 3 or not self.isVisible():
                return
            self._taskbar = taskbar_mod.Taskbar(int(self.winId()))
        bar = self._taskbar
        if not bar.ok:
            return
        if outage_mod.active():
            bar.set(taskbar_mod.ERROR, 1, 1)
            return
        batch = self._launch_batch
        if batch:
            names, started = batch
            inside = {
                c.get("username") for c in clients
                if c.get("username") in names and c.get("state") == "in game"
                and float(c.get("create_time") or 0) >= started - 5
            }
            if len(inside) >= len(names) or time.time() - started > 360:
                self._launch_batch = None
            else:
                bar.set(taskbar_mod.NORMAL, len(inside), len(names))
                return
        if memory_recycler_mod.status()[0]:
            bar.set(taskbar_mod.PAUSED, 1, 1)
            return
        bar.clear()

    def _note_launch_batch(self, usernames: list[str]) -> None:
        if len(usernames) > 1:
            self._launch_batch = (set(usernames), time.time())

    # Next / previous client hotkeys

    def _apply_client_hotkeys(self) -> None:
        if self._client_hotkeys_hwnd:
            for hotkey_id in (self._NEXT_CLIENT_HOTKEY_ID, self._PREV_CLIENT_HOTKEY_ID):
                window_grid_mod.unregister_hotkey(self._client_hotkeys_hwnd, hotkey_id)
        self._client_hotkeys_hwnd = 0
        settings = actions.load_ui_settings()
        if not settings.get("client_hotkeys_enabled", False):
            return
        hwnd = int(self.winId())
        for hotkey_id, key, default in (
            (self._NEXT_CLIENT_HOTKEY_ID, "client_hotkey_next", "Ctrl+Alt+PgDown"),
            (self._PREV_CLIENT_HOTKEY_ID, "client_hotkey_prev", "Ctrl+Alt+PgUp"),
        ):
            sequence = str(settings.get(key, default) or default)
            result = window_grid_mod.register_hotkey(hwnd, sequence, hotkey_id)
            if result:
                self._client_hotkeys_hwnd = hwnd
            else:
                print(f"[WARNING] Client hotkey {sequence} couldn't be set: {result.message}")

    def _cycle_client(self, step: int) -> None:
        clients = sorted((c for c in self._latest_clients if c.get("hwnd")), key=lambda c: c.get("create_time", 0))
        if not clients:
            return
        front = win32gui.GetForegroundWindow()
        hwnds = [int(c["hwnd"]) for c in clients]
        index = hwnds.index(front) if front in hwnds else (-1 if step > 0 else 0)
        target = hwnds[(index + step) % len(hwnds)]
        try:
            if win32gui.IsIconic(target):
                win32gui.ShowWindow(target, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(target)
        except Exception:
            threading.Thread(target=actions._focus_afk_window, args=(target,), daemon=True).start()

    # Command line and desktop shortcuts

    def _resolve_cli_accounts(self, names: list[str]) -> tuple[list[str], list[str]]:
        by_lower = {name.lower(): name for name in self.manager.accounts}
        found, missing = [], []
        for name in names:
            real = by_lower.get(name.lower())
            if real:
                found.append(real)
            else:
                missing.append(name)
        return found, missing

    def _run_cli_command(self, command: dict) -> None:
        verb = command.get("cmd")
        print(f"[INFO] Command: {verb}")
        if verb == "show":
            self._show_from_tray()
            return
        if verb == "stop-all":
            self._stop_everything(confirm=False)
            return
        if verb == "close-all":
            self._close_all_clients_now()
            return
        wanted = command.get("accounts") or []
        if wanted:
            accounts, missing = self._resolve_cli_accounts(wanted)
        else:
            accounts, missing = self._get_selected_usernames(), []
        if missing:
            print(f"[WARNING] Command: no saved account named {', '.join(missing)}")
        if not accounts:
            self._cli_problem("No accounts: add --accounts to the command, or select accounts first.")
            return
        if verb == "link":
            if self._guard_invalid(accounts):
                self._join_pasted_target(accounts, command.get("link", ""), "")
            return
        place, private = command.get("place", ""), command.get("private", "")
        if command.get("favourite"):
            favourite = cli_mod.find_favourite(favorites_mod.load_favorites(), command["favourite"])
            if favourite is None:
                self._cli_problem(f"No favourite matches \"{command['favourite']}\".")
                return
            place = str(favourite.get("place_id", ""))
            private = private or favourite.get("private_server", "")
        if not self._guard_invalid(accounts):
            return
        if command.get("job"):
            self._note_launch_batch(accounts)
            actions.join_job_id(self.manager, accounts, place, command["job"], on_done=self._emit_launch_done)
            return
        self._dispatch_join_place(accounts, place, private, place)

    def _cli_problem(self, text: str) -> None:
        print(f"[WARNING] Command: {text}")
        if self._tray_icon is not None and not self.isVisible():
            self._tray_icon.showMessage(APP_NAME, text)
        else:
            _show_error(self, "Command", text)

    def _run_pending_cli(self) -> None:
        command, self._pending_cli = self._pending_cli, None
        if command:
            self._run_cli_command(command)

    def _join_favourite(self, favourite: dict, accounts: list[str]) -> None:
        if not accounts:
            _show_error(self, "No selection", "Select the accounts to join with first.")
            return
        place = str(favourite.get("place_id", ""))
        if not self._guard_invalid(accounts) or not self._confirm_launch(favourite.get("name") or place, accounts):
            return
        self._dispatch_join_place(accounts, place, favourite.get("private_server", ""), place)

    def _make_shortcut(self, name: str, arguments: str, description: str) -> None:
        result = shortcuts_mod.create(name, arguments, description)
        if result:
            self._toast(result.message)
        else:
            _show_error(self, "Desktop Shortcut", result.message)

    def _favourite_shortcut_dialog(self, favourite: dict) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Desktop Shortcut")
        dialog.resize(380, 460)
        lay = QVBoxLayout(dialog)
        title = favourite.get("name") or str(favourite.get("place_id", ""))
        name_edit = QLineEdit(f"Join {title}")
        lay.addWidget(QLabel("Shortcut name"))
        lay.addWidget(name_edit)
        lay.addWidget(QLabel("Accounts it launches"))
        accounts = QListWidget()
        chosen = set(self._get_selected_usernames())
        for username in self.manager.accounts:
            item = QListWidgetItem(self._display_name(username))
            item.setData(Qt.ItemDataRole.UserRole, username)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if username in chosen else Qt.CheckState.Unchecked)
            accounts.addItem(item)
        lay.addWidget(accounts, 1)
        note = QLabel("With no account ticked, it uses the accounts selected in the list when it runs.")
        note.setWordWrap(True)
        note.setObjectName("hint")
        lay.addWidget(note)
        row = QHBoxLayout()
        row.addStretch(1)
        create = QPushButton("Create")
        create.setObjectName("primary")
        create.clicked.connect(dialog.accept)
        row.addWidget(create)
        lay.addLayout(row)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        picked = [accounts.item(i).data(Qt.ItemDataRole.UserRole) for i in range(accounts.count())
                  if accounts.item(i).checkState() == Qt.CheckState.Checked]
        self._make_shortcut(name_edit.text(), cli_mod.shortcut_arguments(favourite, picked),
                            f"NIGHT MANAGER: join {title}")

    # Tier 3: frame timing, tuner, Windows check

    def _on_frame_timing_toggled(self) -> None:
        timing = frame_timing_mod.get()
        timing.error = ""          # try again with the new setting
        if not actions.get_ui_setting("frame_timing_enabled", False):
            timing.stop()
        self._update_perf_status()

    def _on_frame_timing_allow(self) -> None:
        if not frame_timing_mod.allow():
            _show_error(self, "Frame Timing", "Windows didn't add you to Performance Log Users.")
            return
        _show_info(
            self, "Frame Timing",
            "If you allowed the admin prompt, sign out of Windows and back in (or restart), then "
            "turn on \"Show FPS on client cards\" again.",
        )

    def _update_perf_status(self) -> None:
        if not hasattr(self, "_tuner_status") or not self._tuner_status.isVisible():
            return
        self._update_memory_status()
        timing = frame_timing_mod.get()
        enabled = bool(actions.get_ui_setting("frame_timing_enabled", False))
        if timing.running:
            text = "Reading frame times."
        elif timing.error == "needs permission":
            text = "Needs permission: click Allow..., then sign out of Windows and back in."
        elif timing.error:
            text = f"Not running: {timing.error}."
        elif enabled:
            text = "Starts with the first Roblox client."
        else:
            text = "Off."
        self._frame_timing_status.setText(text)
        self._frame_timing_allow.setVisible(
            timing.error == "needs permission" and not frame_timing_mod.is_admin()
        )
        mode = tuner_mod.mode()
        if mode == tuner_mod.OFF:
            self._tuner_status.setText("")
            return
        reading = tuner_mod.reading()
        parts = []
        if reading.get("choppy") is None:
            parts.append("Waiting for a client you play.")
        else:
            parts.append(("Choppy: " if reading["choppy"] else "Smooth: ") + reading.get("why", ""))
        if mode == tuner_mod.ACT:
            parts.append(f"Background share {int(tuner_mod.factor() * 100)}%.")
        last = tuner_mod.events()[-1:] if tuner_mod.events() else []
        if last:
            parts.append(time.strftime("%H:%M", time.localtime(last[0][0])) + " " + last[0][1])
        self._tuner_status.setText("  ".join(parts))

    def _update_memory_status(self) -> None:
        """The line under Settings > Memory & CPU > Memory: memory now and what the recycler did."""
        label = getattr(self, "_memory_status", None)
        if label is None:
            return
        try:
            memory = psutil.virtual_memory()
            used_gb = (memory.total - memory.available) / 1073741824
            parts = [f"Now {memory.percent:.0f}% used ({used_gb:.1f} of {memory.total / 1073741824:.1f} GB)."]
        except (psutil.Error, OSError):
            parts = []
        busy, why = memory_recycler_mod.status()
        if busy:
            parts.append(why.replace("Memory recycler: ", "") + ".")
        done = memory_recycler_mod.recent(24 * 3600)
        if done:
            at, account, held = done[-1]
            parts.append(
                f"Restarted {len(done)} client{'s' if len(done) != 1 else ''} in the last 24 hours; last "
                f"{self._display_name(account)} ({held / 1024:.1f} GB) at {time.strftime('%H:%M', time.localtime(at))}."
            )
        label.setText("  ".join(parts))

    def _show_windows_check(self) -> None:
        findings = windows_check_mod.run()
        dialog = QDialog(self)
        dialog.setWindowTitle("Windows Check")
        dialog.resize(560, 0)
        lay = QVBoxLayout(dialog)
        warns = windows_check_mod.warnings_count(findings)
        head = QLabel(f"{warns} thing(s) to change." if warns else "Nothing here slows your clients down.")
        head.setStyleSheet("font-weight: 600;")
        lay.addWidget(head)
        colors = {windows_check_mod.OK: SUCCESS, windows_check_mod.WARN: WARN, windows_check_mod.INFO: MUTED}
        marks = {windows_check_mod.OK: "OK", windows_check_mod.WARN: "Change", windows_check_mod.INFO: "Note"}
        grid = QGridLayout()
        for row, finding in enumerate(findings):
            mark = QLabel(marks[finding.status])
            mark.setStyleSheet(f"color: {colors[finding.status]}; font-weight: 600;")
            grid.addWidget(mark, row, 0, Qt.AlignmentFlag.AlignTop)
            text = QLabel(f"<b>{html.escape(finding.title)}</b>: {html.escape(finding.detail)}"
                          + (f"<br><span style='color:{MUTED}'>{html.escape(finding.fix)}</span>" if finding.fix else ""))
            text.setWordWrap(True)
            grid.addWidget(text, row, 1)
            if finding.key == "plan" and finding.status == windows_check_mod.WARN:
                button = QPushButton("Use High Performance")
                button.clicked.connect(lambda _c=False: (
                    _show_info(dialog, "Power Plan", "High performance is on.") if windows_check_mod.set_high_performance()
                    else _show_error(dialog, "Power Plan", "Windows didn't switch the power plan.")
                ))
                grid.addWidget(button, row, 2, Qt.AlignmentFlag.AlignTop)
            elif finding.open_target:
                button = QPushButton("Open")
                button.clicked.connect(lambda _c=False, t=finding.open_target: windows_check_mod.open_target(t))
                grid.addWidget(button, row, 2, Qt.AlignmentFlag.AlignTop)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    # Tier 2: streamer mode, vault, sign-ins, automatic backups

    def _display_name(self, username: str) -> str:
        if not actions.get_ui_setting("streamer_mode", False):
            return username
        names = list(self.manager.accounts)
        return f"Account {names.index(username) + 1}" if username in names else "Account"

    def _on_streamer_mode(self) -> None:
        self._refresh_account_list()   # reloads avatars when streamer mode goes off
        if self._latest_clients:
            self._on_clients_update(self._latest_clients)

    def _update_vault_controls(self) -> None:
        if not hasattr(self, "_vault_btn"):
            return
        method = self.manager.get_encryption_method()
        if self.manager.vault_enabled():
            self._vault_btn.setText("New Recovery Code...")
            self._vault_btn.setEnabled(True)
            self._vault_note.setText(
                "Windows vault on: the account key is sealed by Windows for this Windows account. "
                "If Windows can't open it (new install, profile reset), the recovery code does."
            )
        elif method == "hardware":
            self._vault_btn.setText("Protect with Windows...")
            self._vault_btn.setEnabled(True)
            self._vault_note.setText(
                "Hardware encryption derives its key from this PC's hardware IDs, which aren't secret. "
                "The Windows vault seals a random key with your Windows sign-in instead."
            )
        else:
            self._vault_btn.setText("Protect with Windows...")
            self._vault_btn.setEnabled(False)
            self._vault_note.setText(
                "The Windows vault replaces Hardware encryption. Password encryption already uses "
                "scrypt (older password data is upgraded at the next unlock)."
            )

    def _show_recovery_code(self, code: str, title: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        lay = QVBoxLayout(dialog)
        intro = QLabel(
            "Save this recovery code somewhere safe, away from this PC (a password manager, or on "
            "paper). It opens your accounts if Windows can't, for example after reinstalling "
            "Windows. It is shown only now and is not stored anywhere."
        )
        intro.setWordWrap(True)
        lay.addWidget(intro)
        field = QLineEdit(code)
        field.setReadOnly(True)
        field.setAlignment(Qt.AlignmentFlag.AlignCenter)
        field.setStyleSheet("font-family: Consolas, 'Cascadia Mono'; font-size: 18px; padding: 8px;")
        lay.addWidget(field)
        row = QHBoxLayout()
        copy_btn = QPushButton("Copy")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(code))
        row.addWidget(copy_btn)

        def _save():
            path, _ = QFileDialog.getSaveFileName(dialog, "Save Recovery Code", "NIGHT MANAGER recovery code.txt", "Text (*.txt)")
            if path:
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(f"NIGHT MANAGER vault recovery code\n{code}\n")
        save_btn = QPushButton("Save as File...")
        save_btn.clicked.connect(_save)
        row.addWidget(save_btn)
        row.addStretch(1)
        lay.addLayout(row)
        saved = QCheckBox("I saved the recovery code")
        lay.addWidget(saved)
        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setEnabled(False)
        saved.toggled.connect(done.setEnabled)
        done.clicked.connect(dialog.accept)
        lay.addWidget(done)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    def _on_vault_button(self) -> None:
        if self.manager.vault_enabled():
            if QMessageBox.question(
                self, "New Recovery Code",
                "Make a new recovery code? The old one stops working.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return
            try:
                code = self.manager.new_vault_recovery_code()
            except Exception as exc:
                _show_error(self, "Recovery Code", f"No new code was made:\n{exc}")
                return
            self._show_recovery_code(code, "New Recovery Code")
            return
        if QMessageBox.question(
            self, "Protect with Windows",
            "Move your accounts into the Windows vault?\n\n"
            "A random key seals them, and Windows keeps that key for your Windows account only. "
            "You get a recovery code for when Windows can't open it (for example after "
            "reinstalling Windows).\n\nThe current files are copied first and put back if "
            "anything fails.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            code = self.manager.upgrade_to_vault()
        except Exception as exc:
            _show_error(self, "Windows Vault", f"The accounts were not moved; nothing changed.\n\n{exc}")
            return
        activity_log_mod.record("standing", "", "accounts moved to the Windows vault")
        self._update_encryption_badge()
        self._update_vault_controls()
        self._show_recovery_code(code, "Windows Vault On")

    def _on_security_checkup(self, username: str) -> None:
        data = self.manager.accounts.get(username) or {}
        cookie, user_id = data.get("cookie", ""), str(data.get("user_id", "") or "")
        if not cookie or not user_id:
            _show_error(self, "Security Checkup", "This account has no saved sign-in or user ID.")
            return
        print(f"[INFO] Security checkup for {username}...")

        def _work():
            result = sessions_mod.security_checkup(cookie, user_id)
            self._bridge.ui_call.emit(lambda: self._show_checkup(username, result))

        threading.Thread(target=_work, daemon=True, name="SecurityCheckup").start()

    def _show_checkup(self, username: str, result: dict) -> None:
        labels = {
            "two_step": ("2-step verification", "https://www.roblox.com/my/account#!/security"),
            "email": ("Verified email", "https://www.roblox.com/my/account#!/info"),
            "phone": ("Verified phone", "https://www.roblox.com/my/account#!/info"),
            "pin": ("Account PIN", "https://www.roblox.com/my/account#!/parental-controls"),
        }
        marks = {sessions_mod.OK: "OK", sessions_mod.MISSING: "Missing", sessions_mod.UNKNOWN: "Unknown"}
        lines = []
        for key, (label, _url) in labels.items():
            state, detail = result.get(key, (sessions_mod.UNKNOWN, ""))
            lines.append(f"{label}: {marks[state]}" + (f" ({detail})" if detail else ""))
        missing = [k for k, v in result.items() if v[0] == sessions_mod.MISSING]
        text = "\n".join(lines)
        if missing:
            text += ("\n\nRecovery needs a verified email plus a phone (or a passkey). Fix what is "
                     "missing on roblox.com while signed in as this account.")
        box = QMessageBox(self)
        box.setWindowTitle(f"Security Checkup: {self._display_name(username)}")
        box.setText(text)
        box.exec()

    def _on_sign_out_others(self, username: str) -> None:
        running = {c.get("username") for c in self._latest_clients if c.get("username")}
        if username in running:
            _show_error(self, "Client Running", "Close this account's Roblox client first: signing out "
                                               "other sessions would end its game too.")
            return
        if QMessageBox.question(
            self, "Sign Out Other Sessions",
            f"End every other sign-in of {self._display_name(username)}: web browsers, other tools "
            "and any cookie you exported or shared?\n\nNIGHT MANAGER gets a new sign-in and keeps working.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return

        def _work():
            result = sessions_mod.sign_out_other_sessions(self.manager, username)
            self._bridge.ui_call.emit(lambda: (
                _show_info(self, "Other Sessions Signed Out", result.message) if result
                else _show_error(self, result.title or "Not Signed Out", result.message)
            ))
            activity_log_mod.record("signin", username, "other sessions signed out" if result else result.message)

        threading.Thread(target=_work, daemon=True, name="SignOutOthers").start()

    def _refresh_sessions_tick(self, settings: dict, now: float) -> None:
        if not settings.get("refresh_sessions_enabled", False):
            return
        if now - getattr(self, "_last_session_refresh", 0.0) < 300:
            return
        self._last_session_refresh = now
        running = {c.get("username") for c in self._latest_clients if c.get("username")}
        due = sessions_mod.due_for_refresh(self.manager, running, now)
        if not due:
            return
        username = due[0]    # one account per 5 minutes, never a burst

        def _work():
            result = sessions_mod.sign_out_other_sessions(self.manager, username)
            if result:
                print(f"[INFO] Refreshed {username}'s Roblox session")
            else:
                print(f"[WARNING] Session refresh for {username}: {result.message}")
                activity_log_mod.record("signin", username, f"session refresh: {result.message}")

        threading.Thread(target=_work, daemon=True, name="SessionRefresh").start()

    def _friends_tick(self, settings: dict | None = None, force: bool = False) -> None:
        """Auto-accept: requests between the user's own accounts, every 10 minutes."""
        settings = actions.load_ui_settings() if settings is None else settings
        if getattr(self, "_friends_pass_running", False):
            return
        due = friends_mod.auto_accept_due(settings, getattr(self, "_friends_last_pass", 0.0))
        if not due and not (force and settings.get("friends_auto_accept", False)):
            return
        self._friends_last_pass = time.time()
        self._friends_pass_running = True
        stop = self._friends_stop = threading.Event()

        def _work():
            try:
                for receiver, requester in friends_mod.accept_own_requests(self.manager, stop=stop):
                    activity_log_mod.record("connections", receiver, f"accepted {requester}'s request")
            except Exception as exc:
                print(f"[WARNING] Connections: auto-accept stopped: {type(exc).__name__}: {exc}")
            finally:
                self._friends_pass_running = False

        threading.Thread(target=_work, daemon=True, name="FriendsAutoAccept").start()

    def _on_friends_auto_accept(self, on: bool) -> None:
        if on:
            self._friends_tick(force=True)
        elif getattr(self, "_friends_stop", None) is not None:
            self._friends_stop.set()    # a pass that is running stops at its next step

    def _show_connect_dialog(self, usernames: list[str] | None = None, main: str = "") -> None:
        if len(self.manager.accounts) < 2:
            _show_info(self, "Connect Accounts", "Add at least two accounts first.")
            return
        picked = usernames if usernames and len(usernames) > 1 else None
        dialog = _ConnectAccountsDialog(self, picked, main)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    def _auto_backup_tick(self, settings: dict) -> None:
        if not backup_mod.auto_due(settings) or getattr(self, "_auto_backup_running", False):
            return
        password = str(self.manager.get_secure_setting("auto_backup_password", "") or "")
        if not password:
            return
        self._auto_backup_running = True
        actions.save_ui_setting("auto_backup_last", time.time())
        folder = str(settings.get("auto_backup_folder", ""))
        keep = int(settings.get("auto_backup_keep", 7) or 7)
        with self.manager._accounts_lock:
            accounts = copy.deepcopy(self.manager.accounts)

        def _work():
            try:
                result = backup_mod.run_auto(folder, accounts, password, keep)
                print(("[INFO] Automatic backup: " if result else "[WARNING] Automatic backup failed: ") + result.message)
            finally:
                self._auto_backup_running = False

        threading.Thread(target=_work, daemon=True, name="AutoBackup").start()

    def _show_auto_backup_dialog(self) -> None:
        S = actions.load_ui_settings()
        dialog = QDialog(self)
        dialog.setWindowTitle("Automatic Backups")
        dialog.resize(520, 0)
        lay = QVBoxLayout(dialog)
        note = QLabel(
            "Saves a password-locked backup (the same kind as Export Backup) every day or week into "
            "the folder below and keeps the newest ones. A backup opens on any PC with its password."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        lay.addWidget(note)
        enabled = QCheckBox("Back up automatically")
        enabled.setChecked(bool(S.get("auto_backup_enabled", False)))
        lay.addWidget(enabled)
        folder_row = QHBoxLayout()
        folder = QLineEdit(str(S.get("auto_backup_folder", "") or ""))
        folder.setPlaceholderText("Folder (another drive or a synced folder is best)")
        folder_row.addWidget(folder, 1)
        browse = QPushButton("Browse...")
        browse.clicked.connect(lambda: folder.setText(
            QFileDialog.getExistingDirectory(dialog, "Backup Folder", folder.text()) or folder.text()
        ))
        folder_row.addWidget(browse)
        lay.addLayout(folder_row)
        options = QHBoxLayout()
        every = QComboBox()
        every.addItem("Every day", "daily")
        every.addItem("Every week", "weekly")
        every.setCurrentIndex(1 if S.get("auto_backup_every") == "weekly" else 0)
        options.addWidget(every)
        options.addWidget(QLabel("Keep"))
        keep = QSpinBox()
        keep.setRange(1, 60)
        keep.setValue(int(S.get("auto_backup_keep", 7) or 7))
        options.addWidget(keep)
        options.addStretch(1)
        lay.addLayout(options)
        has_password = bool(self.manager.get_secure_setting("auto_backup_password", ""))
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        password.setPlaceholderText(
            "Backup password set (type to change it)" if has_password else "Backup password (at least 8 characters)"
        )
        lay.addWidget(password)
        status = QLabel("")
        status.setWordWrap(True)
        status.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        last = float(S.get("auto_backup_last", 0) or 0)
        if last:
            status.setText("Last backup: " + time.strftime("%d %b %Y %H:%M", time.localtime(last)))
        lay.addWidget(status)

        def _save() -> bool:
            typed = password.text()
            if typed and len(typed) < 8:
                status.setText("The password needs at least 8 characters.")
                return False
            if enabled.isChecked():
                if not folder.text().strip() or not os.path.isdir(folder.text().strip()):
                    status.setText("Pick a folder that exists.")
                    return False
                if not typed and not self.manager.get_secure_setting("auto_backup_password", ""):
                    status.setText("Set a backup password first.")
                    return False
            if typed:
                result = self.manager.set_secure_setting("auto_backup_password", typed)
                if not result:
                    status.setText(result.message)
                    return False
                password.clear()
                password.setPlaceholderText("Backup password set (type to change it)")
            actions.save_ui_setting("auto_backup_folder", folder.text().strip())
            actions.save_ui_setting("auto_backup_every", every.currentData())
            actions.save_ui_setting("auto_backup_keep", keep.value())
            actions.save_ui_setting("auto_backup_enabled", enabled.isChecked())
            return True

        def _now():
            if not _save():
                return
            secret = str(self.manager.get_secure_setting("auto_backup_password", "") or "")
            if not secret:
                status.setText("Set a backup password first.")
                return
            with self.manager._accounts_lock:
                accounts = copy.deepcopy(self.manager.accounts)
            result = backup_mod.run_auto(folder.text().strip(), accounts, secret, keep.value())
            if result:
                actions.save_ui_setting("auto_backup_last", time.time())
            status.setText(result.message)

        def _test():
            secret = str(self.manager.get_secure_setting("auto_backup_password", "") or "")
            result = backup_mod.test_restore(folder.text().strip(), secret)
            status.setText(("Test restore OK: " if result else "Test restore failed: ") + result.message)

        buttons = QHBoxLayout()
        now_btn = QPushButton("Back Up Now")
        now_btn.clicked.connect(_now)
        buttons.addWidget(now_btn)
        test_btn = QPushButton("Test Restore")
        test_btn.setToolTip("Opens the newest automatic backup with the saved password; nothing is imported.")
        test_btn.clicked.connect(_test)
        buttons.addWidget(test_btn)
        buttons.addStretch(1)
        save_btn = QPushButton("Save")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(lambda: _save() and dialog.accept())
        buttons.addWidget(save_btn)
        lay.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    def _on_sett_switch_encryption(self):
        method_labels = {"hardware": "Hardware", "password": "Password", "none": "No Encryption"}
        current_method = self.manager.get_encryption_method() or "none"

        other_methods = [m for m in ("hardware", "password", "none") if m != current_method]
        choice, ok = QInputDialog.getItem(
            self, "Switch Encryption Method",
            f"Current method: {method_labels[current_method]}\n"
            "Choose the new encryption method:",
            [method_labels[m] for m in other_methods], 0, False,
        )
        if not ok or not choice:
            return
        new_method = other_methods[[method_labels[m] for m in other_methods].index(choice)]

        new_password = None
        if new_method == "password":
            while True:
                pw1, ok1 = QInputDialog.getText(
                    self, "Set Password", "Enter new password (min. 8 characters):",
                    QLineEdit.EchoMode.Password,
                )
                if not ok1:
                    return
                if len(pw1) < 8:
                    QMessageBox.warning(self, "Invalid Password", "Password must be at least 8 characters.")
                    continue
                pw2, ok2 = QInputDialog.getText(
                    self, "Confirm Password", "Confirm new password:",
                    QLineEdit.EchoMode.Password,
                )
                if not ok2:
                    return
                if pw1 != pw2:
                    QMessageBox.warning(self, "Password Mismatch", "Passwords do not match.")
                    continue
                new_password = pw1
                break

        if new_method == "none":
            reply = QMessageBox.warning(
                self, "No Encryption",
                "Your account data will be stored in plain text.\n"
                "Anyone with access to your files can read your cookies.\n\n"
                "Are you sure you want to continue without encryption?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
        else:
            reply = QMessageBox.question(
                self, "Switch Encryption Method",
                f"Switch encryption to {method_labels[new_method]}?\n"
                "Your existing accounts will be re-encrypted in place.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.manager.switch_encryption_method(new_method, password=new_password)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to switch encryption method:\n{e}")
            return

        self._update_encryption_badge()
        self._update_vault_controls()
        _show_info(
            self, "Encryption Switched",
            f"Encryption method switched to {method_labels[new_method]}.",
        )

    def _on_sett_wipe_data(self):
        reply = QMessageBox.warning(
            self, "Wipe All Data",
            "This will permanently delete ALL saved accounts, settings,\n"
            "and cached data. This action CANNOT be undone.\n\n"
            "Are you absolutely sure?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            data_dir = get_data_dir()
            try:
                shutil.rmtree(data_dir, ignore_errors=True)
                QMessageBox.information(
                    self, "Done",
                    "All data wiped. The application will now close."
                )
                QApplication.quit()
            except Exception as e:
                QMessageBox.critical(self, "Error", f"Wipe failed:\n{e}")

    def _on_sett_developer_mode(self, enabled: bool):
        self._sett_copycookie_chk.setEnabled(enabled)
        self._sett_ws_chk.setEnabled(enabled)
        self._update_ws_password_controls()
        if not enabled:
            self._sett_copycookie_chk.setChecked(False)
            self._sett_ws_chk.setChecked(False)
            actions.save_ui_setting("enable_copy_cookie", False)
            actions.save_ui_setting("websocket_enabled", False)
            self._stop_ws_server()

    def _on_sett_ws_changed(self, enabled: bool):
        self._update_ws_password_controls()
        if enabled:
            self._start_ws_server()
        else:
            self._stop_ws_server()

    def _update_ws_password_controls(self):
        if not hasattr(self, "_sett_ws_pw_chk"):
            return
        developer_enabled = bool(
            hasattr(self, "_sett_devmode_chk")
            and self._sett_devmode_chk.isChecked()
        )
        websocket_enabled = bool(
            hasattr(self, "_sett_ws_chk")
            and self._sett_ws_chk.isChecked()
        )
        controls_enabled = developer_enabled and websocket_enabled
        self._sett_ws_pw_chk.setEnabled(controls_enabled)
        password_enabled = controls_enabled and self._sett_ws_pw_chk.isChecked()
        if hasattr(self, "_sett_ws_password_edit"):
            self._sett_ws_password_edit.setEnabled(password_enabled)
        if hasattr(self, "_sett_ws_password_set_btn"):
            self._sett_ws_password_set_btn.setEnabled(password_enabled)

    def _on_sett_ws_password_required(self, enabled: bool):
        self._update_ws_password_controls()
        if enabled and not self._sett_ws_saved_password:
            self._sett_ws_password_edit.setFocus()

    def _on_sett_ws_password_save(self):
        password = self._sett_ws_password_edit.text()
        previous = self._sett_ws_saved_password
        if password == previous:
            return True
        if not password:
            self._sett_ws_password_edit.setText(previous)
            self._show_operation_error(OperationResult.failure(
                "WEBSOCKET_PASSWORD_REQUIRED",
                "WebSocket Password Required",
                "Enter a WebSocket password before clicking Set.",
            ))
            return False

        result = self.manager.set_secure_setting(
            "websocket_password",
            password,
        )

        if not result:
            self._sett_ws_password_edit.setText(previous)
            self._show_operation_error(result)
            return False

        self._sett_ws_saved_password = password
        return True

    def _start_ws_server(self) -> None:
        if self._ws_server:
            self._ws_server.start()

    def _stop_ws_server(self) -> None:
        if self._ws_server:
            self._ws_server.stop()

    def _on_dc_save(self, *_):
        try:
            dc = actions.load_ui_settings().get("discord_webhook", {})
            dc["enabled"] = self._sett_dc_enabled_chk.isChecked()
            url = self._sett_dc_url_edit.text().strip()
            if url != str(self.manager.get_secure_setting("discord_webhook_url", "") or ""):
                if url:
                    saved = self.manager.set_secure_setting("discord_webhook_url", url)
                else:
                    saved = self.manager.remove_secure_setting("discord_webhook_url")
                if not saved:
                    self._show_operation_error(saved)
            dc.pop("url", None)
            dc["enable_ping"] = self._sett_dc_ping_chk.isChecked()
            dc["ping_user_id"] = self._sett_dc_pingid_edit.text().strip()
            dc["ping_on_error"] = self._sett_dc_pingerr_chk.isChecked()
            dc["screenshot_enabled"] = self._sett_dc_ss_chk.isChecked()
            dc["screenshot_interval_minutes"] = self._sett_dc_ss_spin.value()
            for key, cb in self._sett_dc_log_chks.items():
                dc[key] = cb.isChecked()
            actions.save_ui_setting("discord_webhook", dc)
            if dc.get("enabled") and dc.get("screenshot_enabled"):
                webhook.start_screenshot_loop(actions.get_discord_config)
            else:
                webhook.stop_screenshot_loop()
        except Exception as e:
            print(f"[Discord] Failed to save settings: {e}")

    def _on_rpc_id_changed(self):
        actions.save_ui_setting(
            "discord_rpc_client_id", "".join(ch for ch in self._sett_rpc_id_edit.text() if ch.isdigit())
        )
        self._apply_discord_presence()

    def _apply_discord_presence(self):
        settings = actions.load_ui_settings()
        client_id = str(settings.get("discord_rpc_client_id", "") or "")
        if settings.get("discord_rpc_enabled", False) and client_id:
            discord_rpc_mod.PRESENCE.start(client_id)
            self._update_discord_presence(client_tracker_mod.get_tracker(self.manager).snapshots())
        else:
            discord_rpc_mod.PRESENCE.stop()

    def _update_discord_presence(self, clients: list[dict]):
        in_game = [c for c in clients if c.get("state") == "in game"]
        names = {self._game_names.get(str(c.get("place_id") or ""), "") for c in in_game} - {""}
        if len(names) == 1:
            details = f"Playing {names.pop()}"
        elif in_game:
            details = "Playing Roblox"
        else:
            details = "Idling"
        count = len(clients)
        discord_rpc_mod.PRESENCE.update(details, f"{count} client{'s' if count != 1 else ''} running")

    def _on_dc_test(self):
        url = self._sett_dc_url_edit.text().strip()
        if not url:
            QMessageBox.warning(self, "Missing URL", "Enter a Webhook URL first.")
            return
        def _do():
            try:
                payload = {
                    "embeds": [{
                        "title": f"{APP_NAME} Test",
                        "description": "Discord webhook integration is working correctly!",
                        "color": 0x2ECC71,
                        "footer": {"text": APP_NAME},
                    }]
                }
                resp = requests.post(
                    url, json=payload,
                    headers={"Content-Type": "application/json"},
                    timeout=10,
                )
                if resp.status_code in (200, 204):
                    print("[SUCCESS] Discord test webhook sent.")
                else:
                    print(f"[ERROR] Discord test failed: HTTP {resp.status_code} | {resp.text[:120]}")
            except Exception as e:
                print(f"[ERROR] Discord test exception: {e}")
        threading.Thread(target=_do, daemon=True).start()

    _AR_ACTIVE_COLOR = "#73C192"
    _AR_INACTIVE_COLOR = "#8E8B84"

    def _ar_refresh_list(self):
        if self._ar_list is None:
            return

        cur = self._ar_selected_account()
        self._ar_list.clear()
        if not hasattr(self, "_ar_avatar_labels"):
            self._ar_avatar_labels: dict[str, QLabel] = {}
        self._ar_avatar_labels.clear()

        AV = avatars.AVATAR_SIZE
        ITEM_H = AV + 6

        if not self._ar_configs:
            empty = QListWidgetItem("No accounts watched yet. Press Add Account to pick the ones to keep in game.")
            empty.setForeground(QColor(MUTED))
            empty.setFlags(empty.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._ar_list.addItem(empty)
            return

        for account, cfg in self._ar_configs.items():
            worker = self._ar_workers.get(account)
            active = worker is not None and worker.is_alive()

            item = QListWidgetItem("")
            item.setSizeHint(QSize(0, ITEM_H))
            item.setData(Qt.ItemDataRole.UserRole, account)

            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(4, 0, 6, 0)
            row_lay.setSpacing(6)

            # Avatar
            av_lbl = QLabel()
            av_lbl.setFixedSize(AV, AV)
            av_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)
            av_lbl.setPixmap(self._make_placeholder_pixmap(AV))
            row_lay.addWidget(av_lbl)
            self._ar_avatar_labels[account] = av_lbl

            # Username
            name_lbl = QLabel(account)
            name_lbl.setObjectName("accountName")
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            row_lay.addWidget(name_lbl)

            # status
            sep = QLabel("|")
            sep.setObjectName("noteSep")
            sep.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            row_lay.addWidget(sep)

            status_str = "active"   if active else "inactive"
            status_color = self._AR_ACTIVE_COLOR if active else self._AR_INACTIVE_COLOR
            status_lbl = QLabel(status_str)
            status_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
            status_lbl.setStyleSheet(f"color: {status_color}; font-size: 10px;")
            row_lay.addWidget(status_lbl)

            row_lay.addStretch(1)

            pid_lbl = QLabel(f"Place: {cfg.get('place_id', '?')}")
            pid_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
            pid_lbl.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
            row_lay.addWidget(pid_lbl)

            row.setFixedHeight(ITEM_H)
            self._ar_list.addItem(item)
            self._ar_list.setItemWidget(item, row)

        # Restore selection
        if cur:
            for i in range(self._ar_list.count()):
                it = self._ar_list.item(i)
                if it and it.data(Qt.ItemDataRole.UserRole) == cur:
                    self._ar_list.setCurrentItem(it)
                    break
        if self._ar_list.count() > 0 and not self._ar_list.currentItem():
            self._ar_list.setCurrentRow(0)

        self._ar_load_avatars_async()

    def _ar_load_avatars_async(self): # Load avatar for auto rejoin accounts
        ar_labels = getattr(self, "_ar_avatar_labels", {})
        for account in list(ar_labels.keys()):
            acc_data = self.manager.accounts.get(account, {})
            if not isinstance(acc_data, dict):
                continue
            user_id = str(acc_data.get("user_id") or "")
            if not user_id or user_id == "0":
                continue
            avatars.fetch_avatar_async(
                user_id, account,
                on_done=lambda u, b: self._bridge.avatar_ready.emit(u, b),
            )

    def _on_rejoin_status(self, account: str, status: str) -> None:
        self._ar_refresh_list()

    def _ar_selected_account(self) -> str | None: # get selected account
        item = self._ar_list.currentItem() if self._ar_list else None
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _ar_start_worker(self, account: str) -> None: # start worker for an account
        if account in self._ar_workers and self._ar_workers[account].is_alive():
            return
        cfg = self._ar_configs.get(account)
        if not cfg:
            return
        worker = ar.AutoRejoinWorker(
            account, cfg, self.manager,
            on_status=lambda u, s: self._bridge.rejoin_status.emit(u, s),
        )
        self._ar_workers[account] = worker
        worker.start()

    def _ar_on_context_menu(self, pos): # Context menu for auto rejoin accounts
        # Start: start worker to monitor and auto-rejoin for this account
        # Stop: stop worker and auto-rejoin for this account
        # Edit: edit the account's auto-rejoin configuration
        # Remove: stop worker if active, remove account from auto-rejoin list and erase configuration
        item = self._ar_list.itemAt(pos)
        if item is None:
            return
        account = item.data(Qt.ItemDataRole.UserRole)
        if not account:
            return

        self._ar_list.setCurrentItem(item)
        worker = self._ar_workers.get(account)
        active = worker is not None and worker.is_alive()

        menu = QMenu(self)
        act_start = menu.addAction("Start") if not active else None
        act_stop = menu.addAction("Stop") if active else None
        act_edit = menu.addAction("Edit")
        menu.addSeparator()
        act_remove = menu.addAction("Remove")

        chosen = menu.exec(self._ar_list.mapToGlobal(pos))
        if act_start  and chosen == act_start:
            self._ar_on_start()
        elif act_stop  and chosen == act_stop:
            self._ar_on_stop()
        elif chosen == act_edit:
            self._ar_on_edit()
        elif chosen == act_remove:
            self._ar_on_remove()

    # Auto-Rejoin button slots
    def _ar_on_add(self):
        win = _AutoRejoinAddWindow(self.manager, self)
        if win.exec() == QDialog.DialogCode.Accepted:
            for account, cfg in win.result_configs.items():
                self._ar_configs[account] = cfg
            ar.save_configs(self._ar_configs)
            self._ar_refresh_list()

    def _ar_on_edit(self): # Edit config for the selected account
        account = self._ar_selected_account()
        if not account:
            _show_error(self, "No Selection", "Select an account to edit.")
            return
        cfg = self._ar_configs.get(account)
        if not cfg:
            return
        # pre fill the add/edit form with the existing config for this account
        win = _AutoRejoinAddWindow(self.manager, self, edit_account=account, edit_config=cfg)
        if win.exec() == QDialog.DialogCode.Accepted:
            for acc, config in win.result_configs.items():
                self._ar_configs[acc] = config
            ar.save_configs(self._ar_configs)
            self._ar_refresh_list()

    def _ar_on_start(self):
        account = self._ar_selected_account()
        if not account:
            _show_error(self, "No Selection", "Select an account to start.")
            return
        self._ar_start_worker(account)
        self._ar_show_launching_status(account)
        QTimer.singleShot(500, self._ar_refresh_list)

    def _ar_show_launching_status(self, account: str):
        for i in range(self._ar_list.count()):
            item = self._ar_list.item(i)
            if item and item.data(Qt.ItemDataRole.UserRole) == account:
                widget = self._ar_list.itemWidget(item)
                if widget:
                    # Find and update the status label
                    for child in widget.children():
                        if isinstance(child, QLabel):
                            style = child.styleSheet()
                            if "active" in style or "inactive" in style:
                                child.setText("launching")
                                child.setStyleSheet(f"color: {NOTE}; font-size: 10px;")
                                break
                break 

    def _ar_on_stop(self):
        account = self._ar_selected_account()
        if not account:
            _show_error(self, "No Selection", "Select an account to stop.")
            return
        worker = self._ar_workers.pop(account, None)
        if worker:
            worker.stop()
        self._ar_refresh_list()

    def _ar_on_start_all(self):
        for account in list(self._ar_configs.keys()):
            self._ar_start_worker(account)
        for account in list(self._ar_configs.keys()):
            self._ar_show_launching_status(account)
        QTimer.singleShot(500, self._ar_refresh_list)

    def _ar_on_stop_all(self):
        for worker in list(self._ar_workers.values()):
            worker.stop()
        self._ar_workers.clear()
        self._ar_refresh_list()

    def nativeEvent(self, event_type, message):
        session_change = _session_change(message)
        if session_change == _WTS_SESSION_LOCK:
            self._mark_away()
        elif session_change == _WTS_SESSION_UNLOCK:
            QTimer.singleShot(1500, self._show_away_summary)
        if window_grid_mod.is_hotkey_message(message, self._NEXT_CLIENT_HOTKEY_ID):
            self._cycle_client(1)
            return True, 0
        if window_grid_mod.is_hotkey_message(message, self._PREV_CLIENT_HOTKEY_ID):
            self._cycle_client(-1)
            return True, 0
        if window_grid_mod.is_hotkey_message(message, window_grid_mod.PANIC_HOTKEY_ID):
            print("[WARNING] Stop All hotkey pressed")
            self._stop_everything(confirm=False)
            return True, 0
        if window_grid_mod.is_hotkey_message(message):
            if self._layout_settings().mode != "off":
                # With a layout on, the grid hotkey applies it (a plain grid would be undone).
                self._layout_tick(force=True)
                return True, 0
            settings = actions.load_ui_settings()
            result = window_grid_mod.tile_roblox_windows(
                int(settings.get("window_grid_max_width", 0) or 0),
                int(settings.get("window_grid_max_height", 0) or 0),
            )
            if not result:
                print(f"[Window Grid] {result.code}: {result.message}")
                if result.detail:
                    print(f"[Window Grid] {result.detail}")
            return True, 0
        return super().nativeEvent(event_type, message)

    def _setup_system_tray(self) -> None:
        if actions.load_ui_settings().get("hide_to_system_tray", False):
            result = self._enable_system_tray()
            if not result:
                self._set_tray_checkbox(False)
                actions.save_ui_setting("hide_to_system_tray", False)
                self._show_operation_error(result)

    def _set_tray_checkbox(self, enabled: bool) -> None:
        if not hasattr(self, "_sett_tray_chk"):
            return
        self._sett_tray_chk.blockSignals(True)
        self._sett_tray_chk.setChecked(enabled)
        self._sett_tray_chk.blockSignals(False)

    def _enable_system_tray(self) -> OperationResult:
        if self._tray_icon:
            self._tray_icon.show()
            QApplication.instance().setQuitOnLastWindowClosed(False)
            return OperationResult.success()

        if not QSystemTrayIcon.isSystemTrayAvailable():
            return OperationResult.failure(
                "SYSTEM_TRAY_UNAVAILABLE",
                "System Tray Unavailable",
                f"Windows did not provide a system tray for {APP_NAME}.",
                detail="QSystemTrayIcon.isSystemTrayAvailable() returned false.",
            )

        try:
            icon = QIcon(self._icon_path) if self._icon_path else QApplication.windowIcon()
            if icon.isNull():
                return OperationResult.failure(
                    "SYSTEM_TRAY_SETUP_FAILED",
                    "System Tray Setup Failed",
                    "The application icon could not be loaded for the system tray.",
                    detail="No valid application icon was available.",
                )

            tray_icon = QSystemTrayIcon(icon, self)
            tray_icon.setToolTip(APP_NAME)
            menu = QMenu(self)
            show_action = QAction("Show UI", self)
            exit_action = QAction("Exit", self)
            show_action.triggered.connect(self._show_from_tray)
            exit_action.triggered.connect(self._exit_from_tray)
            menu.addAction(show_action)
            menu.addSeparator()
            menu.addAction(exit_action)
            tray_icon.setContextMenu(menu)
            tray_icon.activated.connect(self._on_tray_activated)
            tray_icon.show()

            self._tray_icon = tray_icon
            self._tray_menu = menu
            QApplication.instance().setQuitOnLastWindowClosed(False)
            return OperationResult.success()
        except Exception as exc:
            print(f"[ERROR] Failed to create system tray icon: {exc}")
            return OperationResult.failure(
                "SYSTEM_TRAY_SETUP_FAILED",
                "System Tray Setup Failed",
                "The system tray icon could not be created.",
                detail=f"{type(exc).__name__}: {exc}",
            )

    def _disable_system_tray(self) -> None:
        tray_icon = self._tray_icon
        tray_menu = self._tray_menu
        self._tray_icon = None
        self._tray_menu = None
        if tray_icon:
            tray_icon.hide()
            tray_icon.setContextMenu(None)
            tray_icon.deleteLater()
        if tray_menu:
            tray_menu.deleteLater()
        app = QApplication.instance()
        if app:
            app.setQuitOnLastWindowClosed(True)

    def _on_sett_tray(self, enabled: bool) -> None:
        if enabled:
            result = self._enable_system_tray()
            if result:
                actions.save_ui_setting("hide_to_system_tray", True)
                return
            self._set_tray_checkbox(False)
            actions.save_ui_setting("hide_to_system_tray", False)
            self._show_operation_error(result)
            return

        actions.save_ui_setting("hide_to_system_tray", False)
        self._disable_system_tray()

    def _on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()

    def _show_from_tray(self) -> None:
        try:
            self.show()
            if self._tray_restore_maximized:
                self.showMaximized()
            else:
                self.showNormal()
            self._restore_detached_pages_from_tray()
            self.raise_()
            self.activateWindow()
            QTimer.singleShot(500, self._show_away_summary)
        except Exception as exc:
            print(f"[ERROR] Failed to restore UI from system tray: {exc}")
            _show_error(
                self,
                "System Tray Restore Failed",
                "The main window could not be restored from the system tray.\n\n"
                f"Error code: SYSTEM_TRAY_RESTORE_FAILED\n\n{exc}",
            )

    def _exit_from_tray(self) -> None:
        self._tray_exit_requested = True
        self.close()

    def _quit_for_update(self) -> None:
        self._tray_exit_requested = True
        self._disable_system_tray()
        self.close()
        app = QApplication.instance()
        if app:
            app.quit()

    def _perform_shutdown_cleanup(self) -> None:
        private_manager = getattr(self, '_private_server_manager', None)
        if private_manager is not None and isValid(private_manager):
            private_manager.close()
        if hasattr(self, '_background'):
            self._background.stop()
            QApplication.instance().removeEventFilter(self._background)
        if hasattr(self, '_theme_save_timer') and self._theme_save_timer.isActive():
            self._theme_save_timer.stop()
            self._save_background_blur()
        if self._shutdown_cleanup_done:
            return
        self._shutdown_cleanup_done = True

        try:
            self._close_detached_pages()
        except Exception:
            pass

        try:
            self._unregister_window_grid_hotkey()
            if self._panic_hotkey_hwnd:
                window_grid_mod.unregister_hotkey(self._panic_hotkey_hwnd, window_grid_mod.PANIC_HOTKEY_ID)
        except Exception:
            pass
        try:
            for worker in list(self._ar_workers.values()):
                worker.stop(join_timeout=1.0)
        except Exception:
            pass
        # Clients keep running after we exit: give them back everything we limited.
        for step in (
            self._hide_client_thumbnails,
            client_tracker_mod.shutdown,
            client_limits_mod.release_all,
            lambda: free_resize_mod.get().stop(),
            discord_rpc_mod.PRESENCE.stop,
            _stop_app_signup,
        ):
            try:
                step()
            except Exception as exc:
                print(f"[WARNING] Shutdown step failed: {type(exc).__name__}: {exc}")
        try:
            if self._cv_validator is not None:
                stopped = self._cv_validator.stop(join_timeout=2.0)
                if not stopped:
                    print("[WARNING] Cookie validator did not stop before UI shutdown.")
                self._cv_validator = None
        except Exception as exc:
            print(f"[WARNING] Failed to stop cookie validator: {exc}")
        # Stop WebSocket server
        try:
            if self._ws_server:
                self._ws_server.stop()
        except Exception:
            pass
        # Stop screenshot loop
        try:
            webhook.stop_screenshot_loop()
        except Exception:
            pass
        # Anti-AFK puts back the Roblox windows it maximized and focused when it stops
        try:
            actions.stop_anti_afk()
        except Exception:
            pass
        try:
            actions.disable_multi_roblox()
        except Exception:
            pass
        # Stop presence scanner
        try:
            self._stop_presence_scanner()
        except Exception:
            pass
        # Stop Roblox window renamer
        try:
            self._stop_rename_windows()
        except Exception:
            pass
        # Cleanup drag-drop filter
        try:
            if hasattr(self, "_drag_filter"):
                self._drag_filter.cleanup()
        except Exception:
            pass
        # Restore quarantined installers
        try:
            if actions.load_ui_settings().get("roblox_installer_fix", False):
                RobloxAPI.restore_installers()
        except Exception as e:
            print(f"[ERROR] Failed to restore installers: {e}")
        # Unlock the Roblox settings file only when this app owns the lock.
        try:
            profile_result = roblox_settings_mod.load_local_profile()
            profile = (profile_result.data or {}).get("profile", {})
            if profile_result and bool(profile.get("lock_owned", False)):
                unlock_result = roblox_settings_mod.unlock_framerate_cap()
                if not unlock_result:
                    print(
                        f"[ERROR] {unlock_result.code}: "
                        f"{unlock_result.message} {unlock_result.detail}"
                    )
                else:
                    profile["lock_owned"] = False
                    roblox_settings_mod.save_local_profile(profile)
        except Exception as e:
            print(f"[ERROR] Failed to unlock framerate cap file: {e}")
        try:
            self._stop_headless_manager()
        except Exception as e:
            print(f"[ERROR] Failed to restore Roblox windows: {e}")
        # An update downloaded earlier and postponed with Later goes in now
        if self._staged_update and not self._staged_update_installed:
            self._staged_update_installed = updater_mod.install_staged_update(
                self._staged_update, relaunch=False,
            )
        self._disable_system_tray()

    def closeEvent(self, event):
        hide_to_tray = actions.load_ui_settings().get(
            "hide_to_system_tray",
            False,
        )
        if hide_to_tray and not self._tray_exit_requested:
            self._tray_restore_maximized = self.isMaximized()
            self._mark_away()
            event.ignore()
            self._hide_detached_pages_for_tray()
            self.hide()
            return

        self._perform_shutdown_cleanup()
        super().closeEvent(event)

    def _ar_on_remove(self):
        account = self._ar_selected_account()
        if not account:
            _show_error(self, "No Selection", "Select an account to remove.")
            return
        reply = QMessageBox.question(
            self, "Remove Auto-Rejoin",
            f"Remove auto-rejoin for '{account}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        worker = self._ar_workers.pop(account, None)
        if worker:
            worker.stop()
        self._ar_configs.pop(account, None)
        ar.save_configs(self._ar_configs)
        self._ar_refresh_list()

    def _build_right_panel(self) -> QFrame: # Right panel actions
        panel = QFrame()
        panel.setObjectName("playPane")
        panel.setStyleSheet("QFrame#playPane { background: transparent; border: 0; }")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # Current place label
        self._game_name_label = QLabel("")
        self._game_name_label.setObjectName("gameName")
        self._game_name_label.setWordWrap(True)
        lay.addWidget(self._game_name_label)
        lay.addSpacing(2)

        # Place ID
        place_lbl = QLabel("Place ID or link")
        place_lbl.setObjectName("fieldLabel")
        lay.addWidget(place_lbl)

        self._place_id_edit = QComboBox()
        self._place_id_edit.setEditable(True)
        self._place_id_edit.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._place_id_edit.lineEdit().setPlaceholderText("ID, game / share link or @user")
        self._place_id_edit.setToolTip(
            "A place ID, or paste any Roblox link: game pages, server links,\n"
            "private server and share links, roblox:// links, profiles or @username."
        )
        self._place_id_edit.currentTextChanged.connect(self._on_place_id_changed)
        self._place_id_edit.activated.connect(self._on_favorite_selected)
        self._favorite_ctx_filter = _ComboRightClickFilter(self)
        self._favorite_ctx_filter.right_clicked.connect(self._on_favorite_context_menu)
        self._place_id_edit.view().viewport().installEventFilter(self._favorite_ctx_filter)
        self._setup_game_suggestions()
        self._refresh_favorites_dropdown()
        lay.addWidget(self._place_id_edit)

        # Private server
        priv_lbl = QLabel("Private server link (optional)")
        priv_lbl.setObjectName("fieldLabel")
        lay.addWidget(priv_lbl)

        self._private_server_edit = _ActionComboBox("Private Server Manager")
        self._private_server_edit.setEditable(True)
        self._private_server_edit.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._private_server_edit.lineEdit().setPlaceholderText("VIP Link or Link Code")
        self._private_server_edit.currentTextChanged.connect(self._on_private_server_changed)
        self._private_server_edit.action_requested.connect(self._open_private_server_manager)
        lay.addWidget(self._private_server_edit)

        # join button
        join_btn = QPushButton("  Join Place")
        join_btn.setObjectName("primary")
        join_btn.setIcon(_svg_icon("play", INK, size=14))
        join_btn.setMinimumHeight(36)
        join_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        join_btn.clicked.connect(self._on_join_place)

        self._join_menu = QMenu(self)
        act_join_user = self._join_menu.addAction("Join User")
        act_job_id = self._join_menu.addAction("Job ID")
        act_small_srv = self._join_menu.addAction("Small Server")
        self._join_menu.addSeparator()
        act_same_pick = self._join_menu.addAction("Same Server: Pick One With Room")
        act_same_pick.setToolTip("Find one public server with room for every selected account")
        act_same_follow = self._join_menu.addAction("Same Server: Follow the First")
        act_same_follow.setToolTip("Launch the first account, then send the rest to its server")
        self._join_menu.addSeparator()
        act_save_fav = self._join_menu.addAction("Save Current Game")
        act_join_user.triggered.connect(self._on_join_user)
        act_job_id.triggered.connect(self._on_join_job_id)
        act_small_srv.triggered.connect(self._on_join_small_server)
        act_same_pick.triggered.connect(lambda: self._on_join_same_server("pick"))
        act_same_follow.triggered.connect(lambda: self._on_join_same_server("follow"))
        act_save_fav.triggered.connect(self._on_save_current_game)

        self._join_arrow = QToolButton()
        self._join_arrow.setObjectName("splitArrow")
        self._join_arrow.setIcon(_svg_icon("chevron", INK, size=14))
        self._join_arrow.setToolTip("More ways to join")
        self._join_arrow.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._join_arrow.setMenu(self._join_menu)
        self._join_arrow.setFixedWidth(34)
        self._join_arrow.setFixedHeight(36)

        lay.addSpacing(4)
        join_row = QHBoxLayout()
        join_row.setSpacing(6)
        join_row.addWidget(join_btn, 1)
        join_row.addWidget(self._join_arrow)
        lay.addLayout(join_row)

        # One 22 px row: the label, then Clear and the Discord icon on a shared centre line.
        recent_header = QHBoxLayout()
        recent_header.setContentsMargins(0, 0, 0, 0)
        recent_header.setSpacing(6)

        lay.addSpacing(6)
        recent_lbl = QLabel("Recent games")
        recent_lbl.setObjectName("fieldLabel")
        recent_lbl.setFixedHeight(22)
        recent_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        recent_header.addWidget(recent_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        recent_header.addStretch(1)

        self._recent_clear_btn = QPushButton("Clear")
        self._recent_clear_btn.setObjectName("recentClearBtn")
        self._recent_clear_btn.setFlat(True)
        self._recent_clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._recent_clear_btn.setToolTip(
            "Clear all recent games\nRight-click a game to remove only that one"
        )
        self._recent_clear_btn.setStyleSheet(
            f"QPushButton#recentClearBtn {{ background: transparent; border: 0; border-radius: 6px;"
            f" padding: 0 8px; min-height: 22px; max-height: 22px; color: {MUTED};"
            f" font-size: 11px; font-weight: 600; }}"
            f"QPushButton#recentClearBtn:hover {{ background: {HOVER}; color: {TEXT}; }}"
        )
        self._recent_clear_btn.setFixedHeight(22)
        self._recent_clear_btn.clicked.connect(self._on_clear_recent_games)
        recent_header.addWidget(self._recent_clear_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        _discord_path = os.path.join(get_data_dir(), "discordlogo.png")
        if not os.path.exists(_discord_path):
            _discord_path = get_resource_path("assets", "discordlogo.png")
        discord_btn = QPushButton()
        discord_btn.setObjectName("discordBtn")
        discord_btn.setFixedSize(22, 22)
        discord_btn.setToolTip("Join the NightHub Discord")
        discord_btn.setFlat(True)
        discord_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        discord_btn.setStyleSheet(
            "QPushButton#discordBtn { background: transparent; border: 0; padding: 0;"
            " border-radius: 6px; min-height: 22px; max-height: 22px; }"
            f"QPushButton#discordBtn:hover {{ background: {HOVER}; }}"
        )
        if os.path.exists(_discord_path):
            _dpix = QPixmap(_discord_path).scaled(
                16, 16,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            discord_btn.setIcon(QIcon(_dpix))
            discord_btn.setIconSize(QSize(16, 16))
        discord_btn.clicked.connect(
            lambda: webbrowser.open(NIGHTHUB_DISCORD)
        )
        recent_header.addWidget(discord_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addLayout(recent_header)

        self._recent_list = QListWidget()
        self._recent_list.setMinimumHeight(90)
        self._recent_list.itemDoubleClicked.connect(self._on_recent_game_double_click)
        self._recent_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._recent_list.customContextMenuRequested.connect(self._on_recent_context_menu)
        _remove_recent = QShortcut(QKeySequence(Qt.Key.Key_Delete), self._recent_list)
        _remove_recent.setContext(Qt.ShortcutContext.WidgetShortcut)
        _remove_recent.activated.connect(self._on_remove_recent_game)

        lay.addWidget(self._recent_list, 1)

        # Quick action buttons
        quick = QHBoxLayout()
        quick.setSpacing(6)
        for label, icon_name, tip, slot in [
            ("Note", "note", "Edit the selected account's note", self._on_edit_note),
            ("Refresh", "refresh", "Reload the account list", self._refresh_account_list),
            ("Roblox Home", "home", "Launch Roblox to its home page, no game", self._on_launch_home),
        ]:
            btn = QPushButton(f" {label}")
            btn.setObjectName("ghost")
            btn.setIcon(_svg_icon(icon_name, MUTED, size=14))
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            quick.addWidget(btn, 1)
        lay.addLayout(quick)
        return panel

    _ACCOUNT_AVATAR = 32

    @staticmethod
    def _make_circular_pixmap(data: bytes, size: int = avatars.AVATAR_SIZE) -> QPixmap: # Avatar helpers
        src = QPixmap()
        src.loadFromData(data)
        if src.isNull():
            return QPixmap()
        src = src.scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        result = QPixmap(size, size)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addEllipse(0, 0, size, size)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, src)
        painter.end()
        return result

    def _make_placeholder_pixmap(self, size: int = avatars.AVATAR_SIZE) -> QPixmap: # Gray icon
        cached = self._placeholder_pixmaps.get(size)
        if cached is not None:
            return cached
        result = QPixmap(size, size)
        result.fill(Qt.GlobalColor.transparent)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(SELECT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(0, 0, size, size)
        painter.end()
        self._placeholder_pixmaps[size] = result
        return result

    @staticmethod
    def _create_invalid_badge(container: QWidget) -> QLabel:
        badge_size = 8
        ring = 2
        badge = QLabel(container)
        badge.setFixedSize(badge_size + ring * 2, badge_size + ring * 2)
        badge.move(0, 0)
        badge.setStyleSheet(f"""
            QLabel {{
                background: {WARN};
                border-radius: {(badge_size + ring * 2) // 2}px;
                border: {ring}px solid {CARD};
            }}
        """)
        badge.setToolTip(
            "Cookie validation received repeated unauthorized responses.\n"
            "You can still try launching this account."
        )
        return badge

    def _open_private_server_manager(self):
        dialog = getattr(self, '_private_server_manager', None)
        if dialog is not None and isValid(dialog):
            dialog.showNormal()
            dialog.raise_()
            dialog.activateWindow()
            return
        dialog = _PrivateServerManagerDialog(self.manager, self._get_selected_username(), self)
        dialog.apply_server.connect(self._apply_private_server_fields)
        self._private_server_manager = dialog
        dialog.show()

    def _apply_private_server_fields(self, place_id, private_server):
        self._place_id_edit.setCurrentText(str(place_id or ''))
        self._private_server_edit.setCurrentText(str(private_server or ''))

    def _get_selected_username(self) -> str | None:
        item = self._account_list.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def _get_selected_usernames(self) -> list[str]:
        items = self._account_list.selectedItems()
        names = []
        for it in items:
            u = it.data(Qt.ItemDataRole.UserRole)
            if u:  # skip group-header rows which have no UserRole data
                names.append(u)
        return names

    def _confirm_launch(self, action_label: str, accounts: list[str]) -> bool:
        if not actions.load_ui_settings().get("confirm_before_launch", False):
            return True
        if time.monotonic() - getattr(self, "_launch_confirmed_at", 0.0) < 5.0:
            return True     # just answered the low-memory question with a launch
        if len(accounts) == 1:
            msg = f"Launch {action_label} for {accounts[0]}?"
        else:
            names_preview = ", ".join(accounts[:5])
            if len(accounts) > 5:
                names_preview += f" (+{len(accounts)-5} more)"
            msg = f"Launch {action_label} for {len(accounts)} accounts:\n{names_preview}"
        reply = QMessageBox.question(
            self, "Confirm Launch", msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _refresh_account_list(self): # Main account list population and refresh
        if hasattr(self, "_drag_filter"):
            self._drag_filter.abort()
        cur_item = self._account_list.currentItem()
        cur_username = cur_item.data(Qt.ItemDataRole.UserRole) if cur_item else None
        selected_usernames = {
            it.data(Qt.ItemDataRole.UserRole) for it in self._account_list.selectedItems()
        }
        scroll_value = self._account_list.verticalScrollBar().value()
        self._account_list.clear()
        self._avatar_labels.clear()
        self._presence_dots.clear()
        self._activity_widgets.clear()
        self._activity_labels.clear()
        self._invalid_badges.clear()
        self._account_avatar_containers.clear()
        self._account_name_labels.clear()
        self._account_live_labels.clear()
        QTimer.singleShot(0, self._update_account_live)
        self._standing_tags.clear()
        self._account_rows.clear()
        account_items = list(self.manager.accounts.items())
        activity_enabled = bool(
            actions.load_ui_settings().get("presence_indicator", False)
        )

        # Filter by groups
        if self._current_group is not None:
            assignments = groups.get_assignments()
            account_items = [
                (u, d) for u, d in account_items
                if assignments.get(u) == self._current_group
            ]

        if hasattr(self, "_account_count_lbl"):
            self._account_count_lbl.setText(str(len(account_items)))
        if hasattr(self, "_stat_accounts_lbl"):
            self._stat_accounts_lbl.setText(str(len(self.manager.accounts)))

        if not account_items:
            item = QListWidgetItem("No accounts yet. Use Add Account to add one.")
            item.setForeground(QColor(MUTED))
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            self._account_list.addItem(item)
            self._rebuild_group_bar()
            return

        AV = self._ACCOUNT_AVATAR
        ITEM_H = AV + 16

        for username, data in account_items:
            note = data.get("note", "") if isinstance(data, dict) else ""

            item = QListWidgetItem("")
            item.setSizeHint(QSize(0, ITEM_H))
            item.setData(Qt.ItemDataRole.UserRole, username)

            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(8, 0, 10, 0)
            row_lay.setSpacing(10)
            row.setStyleSheet(".QWidget { background: transparent; }")

            av_container = QWidget()
            av_container.setFixedSize(AV, AV)

            av_lbl = QLabel(av_container)
            av_lbl.setFixedSize(AV, AV)
            av_lbl.setAlignment(
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter
            )
            av_lbl.setPixmap(self._make_placeholder_pixmap(AV))

            DOT_SIZE = 8
            RING = 2
            dot_lbl = QLabel(av_container)
            dot_lbl.setFixedSize(DOT_SIZE + RING * 2, DOT_SIZE + RING * 2)
            dot_lbl.move(AV - DOT_SIZE - RING, AV - DOT_SIZE - RING)
            dot_lbl.setStyleSheet(f"""
                QLabel {{
                    background: {SUCCESS};
                    border-radius: {(DOT_SIZE + RING * 2) // 2}px;
                    border: {RING}px solid {CARD};
                }}
            """)
            is_online = username in self._online_usernames
            dot_lbl.setVisible(is_online)
            self._presence_dots[username] = dot_lbl

            row_lay.addWidget(av_container)
            self._avatar_labels[username] = av_lbl
            self._account_avatar_containers[username] = av_container

            flagged = self._cv_mod.is_flagged(data) if isinstance(data, dict) else False

            if flagged:
                bad_lbl = self._create_invalid_badge(av_container)
                self._invalid_badges[username] = bad_lbl

            name_lbl = QLabel(self._display_name(username))
            name_lbl.setObjectName("accountName")
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            if flagged:
                name_lbl.setStyleSheet(f"color: {WARN}; font-style: italic;")
                name_lbl.setToolTip(
                    "Cookie validation received repeated unauthorized responses.\n"
                    "You can still try launching this account."
                )
            row_lay.addWidget(name_lbl)
            self._account_name_labels[username] = name_lbl
            standing_tag = QLabel()
            self._style_standing_tag(standing_tag, data)
            row_lay.addWidget(standing_tag)
            self._standing_tags[username] = standing_tag

            if note: # Note display
                sep = QLabel("\u2022")
                sep.setObjectName("noteSep")
                sep.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                note_lbl = QLabel(note)
                note_lbl.setObjectName("noteText")
                note_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                row_lay.addWidget(sep)
                row_lay.addWidget(note_lbl)

            if activity_enabled:
                activity_container = QWidget(row)
                activity_lay = QHBoxLayout(activity_container)
                activity_lay.setContentsMargins(0, 0, 0, 0)
                activity_lay.setSpacing(4)

                ram_sep = QLabel("\u2022")
                ram_sep.setObjectName("performanceSep")
                ram_lbl = QLabel("0 MB")
                ram_lbl.setObjectName("ramUsage")
                ram_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
                )

                cpu_sep = QLabel("\u2022")
                cpu_sep.setObjectName("performanceSep")
                cpu_lbl = QLabel("0.0%")
                cpu_lbl.setObjectName("cpuUsage")
                cpu_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
                )

                activity_lay.addWidget(ram_sep)
                activity_lay.addWidget(ram_lbl)
                activity_lay.addWidget(cpu_sep)
                activity_lay.addWidget(cpu_lbl)
                row_lay.addWidget(activity_container)
                self._activity_widgets[username] = activity_container
                self._activity_labels[username] = (ram_lbl, cpu_lbl)
                activity_container.setVisible(username in self._activity_snapshot)
            row_lay.addStretch(1)
            live_lbl = QLabel("")
            live_lbl.setVisible(False)
            row_lay.addWidget(live_lbl)
            self._account_live_labels[username] = live_lbl
            row.setFixedHeight(ITEM_H)

            if flagged:
                row.setStyleSheet(
                    "QWidget { background: rgba(255, 92, 114, 0.05); }"
                )

            self._account_list.addItem(item)
            self._account_list.setItemWidget(item, row)
            self._account_rows[username] = row

        restored_current = False
        for i in range(self._account_list.count()):
            it = self._account_list.item(i)
            username = it.data(Qt.ItemDataRole.UserRole)
            if username in selected_usernames:
                it.setSelected(True)
            if username == cur_username:
                self._account_list.setCurrentItem(it)
                restored_current = True

        if not restored_current and self._account_list.count() > 0:
            self._account_list.setCurrentRow(0)

        # setCurrentItem/setCurrentRow above auto-scroll to keep the current
        # item visible - restore the scroll position the user actually had.
        self._account_list.verticalScrollBar().setValue(scroll_value)

        self._rebuild_group_bar()
        self._apply_account_search()
        self._load_avatars_async()
        self._update_activity_rows()

    def _apply_account_search(self, *_):
        query = self._account_search.text().strip().casefold() if hasattr(self, "_account_search") else ""
        if hasattr(self, "_drag_filter"):
            # Reordering maps rows to the full list, so it only works unfiltered.
            self._drag_filter.enabled = not query
        for i in range(self._account_list.count()):
            item = self._account_list.item(i)
            username = item.data(Qt.ItemDataRole.UserRole)
            if not username:
                continue
            data = self.manager.accounts.get(username, {})
            note = data.get("note", "") if isinstance(data, dict) else ""
            haystack = f"{username} {note}".casefold()
            item.setHidden(bool(query) and query not in haystack)

    def _rebuild_group_bar(self):
        if self._group_bar_lay is None:
            return
        
        while self._group_bar_lay.count():
            child = self._group_bar_lay.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        # [All] group
        all_btn = QPushButton("All")
        all_btn.setObjectName("groupTab")
        all_btn.setCheckable(True)
        all_btn.setChecked(self._current_group is None)
        all_btn.clicked.connect(lambda: self._on_group_tab_clicked(None))
        self._group_bar_lay.addWidget(all_btn)

        for gname in groups.get_group_names():
            btn = QPushButton(gname)
            btn.setObjectName("groupTab")
            btn.setCheckable(True)
            btn.setChecked(self._current_group == gname)
            btn.clicked.connect(lambda _=False, n=gname: self._on_group_tab_clicked(n))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, n=gname, b=btn: self._on_group_tab_context(pos, n, b)
            )
            self._group_bar_lay.addWidget(btn)

        # + button to add new group
        plus_btn = QPushButton()
        plus_btn.setObjectName("groupTab")
        plus_btn.setIcon(_svg_icon("plus", MUTED, size=12))
        plus_btn.setStyleSheet("QPushButton#groupTab { padding: 0; }")
        plus_btn.setFixedWidth(30)
        plus_btn.setToolTip("Create new group")
        plus_btn.clicked.connect(self._on_add_group)
        self._group_bar_lay.addWidget(plus_btn)

        self._group_bar_lay.addStretch(1)

    def _on_group_tab_clicked(self, group_name: str | None):
        self._current_group = group_name
        self._rebuild_group_bar()
        self._refresh_account_list()

    def _on_group_tab_context(self, pos, group_name: str, btn: QPushButton):
        # Context menu for group tabs
        # Rename: change the group's name
        # Delete: remove the group, accounts become ungrouped
        menu = QMenu(self)
        act_rename = menu.addAction("Rename")
        act_delete = menu.addAction("Delete")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen == act_rename:
            self._on_rename_group(group_name)
        elif chosen == act_delete:
            self._on_delete_group(group_name)

    def _save_group_change(self, operation, *args):
        try:
            return operation(*args) is not False
        except OSError as exc:
            self._show_operation_error(OperationResult.failure(
                "GROUP_SAVE_FAILED", "Group Changes Could Not Be Saved",
                "Check that the application data folder is writable and try again.",
                detail=str(exc),
            ))
            return None

    def _on_add_group(self):
        name, ok = QInputDialog.getText(self, "New Group", "Group name:")
        if not ok or not name.strip():
            return
        saved = self._save_group_change(groups.create_group, name.strip())
        if saved is None:
            return
        if not saved:
            _show_error(self, "Error", f"Group '{name.strip()}' already exists.")
            return
        self._rebuild_group_bar()

    def _on_rename_group(self, old_name: str):
        new_name, ok = QInputDialog.getText(
            self, "Rename Group", "New name:", text=old_name
        )
        if not ok or not new_name.strip():
            return
        saved = self._save_group_change(groups.rename_group, old_name, new_name.strip())
        if saved is None:
            return
        if not saved:
            _show_error(self, "Error", "Could not rename, name may already exist.")
            return
        if self._current_group == old_name:
            self._current_group = new_name.strip()
        self._rebuild_group_bar()
        self._refresh_account_list()

    def _on_delete_group(self, name: str):
        reply = QMessageBox.question(
            self, "Delete Group",
            f"Delete group '{name}'?\nAccounts in this group will become ungrouped.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if not self._save_group_change(groups.delete_group, name):
            return
        if self._current_group == name:
            self._current_group = None
        self._rebuild_group_bar()
        self._refresh_account_list()

    def _on_assign_to_group(self, usernames, group_name: str):
        if isinstance(usernames, str):
            usernames = [usernames]
        for username in usernames:
            if not self._save_group_change(groups.set_account_group, username, group_name):
                break
        self._refresh_account_list()

    def _on_remove_from_group(self, usernames):
        if isinstance(usernames, str):
            usernames = [usernames]
        for username in usernames:
            if not self._save_group_change(groups.set_account_group, username, None):
                break
        self._refresh_account_list()

    def _load_avatars_async(self):
        avatars.sync_missing_avatar_cache(
            self.manager.accounts,
            on_avatar_ready=lambda u, b: self._bridge.avatar_ready.emit(u, b),
            on_complete=lambda: self.manager.save_accounts(),
        )

    def _on_avatar_ready(self, username: str, img_bytes: object):
        # Convert byte to circular pixmap
        if actions.get_ui_setting("streamer_mode", False):
            return
        try:
            pix = self._make_circular_pixmap(bytes(img_bytes), avatars.AVATAR_SIZE)
            if pix.isNull():
                return
            lbl = self._avatar_labels.get(username)
            if lbl is not None:
                lbl.setPixmap(self._make_circular_pixmap(bytes(img_bytes), self._ACCOUNT_AVATAR))
            ar_lbl = getattr(self, "_ar_avatar_labels", {}).get(username)
            if ar_lbl is not None:
                ar_lbl.setPixmap(pix)
            # Feed avatar into drag floating label if user is being dragged
            df = getattr(self, "_drag_filter", None)
            if df and df._dragging and df._username == username:
                df.update_float_avatar(pix)
        except Exception:
            pass

    # Recent games
    def _refresh_recent_games(self):
        self._recent_list.clear()
        for entry in actions.load_recent_games():
            pid = entry.get("place_id", "")
            name = entry.get("name", pid)
            private_server = entry.get("private_server", "")
            is_private = entry.get("private", bool(private_server))

            label = name if (name and name != pid) else pid

            if is_private:
                label = f"[P] {label}"

            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, {"place_id": pid, "private_server": private_server})
            self._recent_list.addItem(item)
        self._recent_clear_btn.setVisible(self._recent_list.count() > 0)

    def _on_recent_context_menu(self, pos):
        item = self._recent_list.itemAt(pos)
        if item is not None:
            self._recent_list.setCurrentItem(item)
        menu = QMenu(self)
        act_use = menu.addAction("Use This Game") if item is not None else None
        act_remove = menu.addAction("Remove from Recent") if item is not None else None
        if item is not None:
            menu.addSeparator()
        act_clear = menu.addAction("Clear All Recent Games")
        act_clear.setEnabled(self._recent_list.count() > 0)
        chosen = menu.exec(self._recent_list.mapToGlobal(pos))
        if chosen is None:
            return
        if act_use and chosen == act_use:
            self._on_recent_game_double_click(item)
        elif act_remove and chosen == act_remove:
            self._on_remove_recent_game()
        elif chosen == act_clear:
            self._on_clear_recent_games()

    def _on_remove_recent_game(self):
        item = self._recent_list.currentItem()
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        row = self._recent_list.row(item)
        try:
            actions.remove_recent_game(data.get("place_id", ""), data.get("private_server", ""))
        except OSError as exc:
            _show_error(self, "Recent Games", f"The recent game could not be removed.\n\n{exc}")
            return
        self._refresh_recent_games()
        if self._recent_list.count():
            self._recent_list.setCurrentRow(min(row, self._recent_list.count() - 1))

    def _on_clear_recent_games(self):
        if not self._recent_list.count():
            return
        reply = QMessageBox.question(
            self,
            "Clear Recent Games",
            f"Remove all {self._recent_list.count()} recent games from the list?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            actions.clear_recent_games()
        except OSError as exc:
            _show_error(self, "Recent Games", f"Recent games could not be cleared.\n\n{exc}")
            return
        self._refresh_recent_games()

    def _on_recent_game_double_click(self, item: QListWidgetItem):
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        pid = data.get("place_id", "")
        private_server = data.get("private_server", "")
        if pid:
            self._place_id_edit.setCurrentText(pid)
            self._private_server_edit.setCurrentText(private_server)

    def _update_encryption_badge(self):
        text, _color = actions.get_encryption_status(self.manager)
        label = text.strip("[]").capitalize()
        palette = {
            "hardware encrypted": (SUCCESS, "#13241B"),
            "password encrypted": (ACCENT_TEXT, ACCENT_SOFT),
            "not encrypted": (DANGER, DANGER_SOFT),
        }
        fg, _bg = palette.get(label.lower(), (MUTED, INPUT))
        if label.lower() == "hardware encrypted" and self.manager.vault_enabled():
            label = "Windows vault"
        # A quiet status line, not a badge: the dot carries the colour.
        self._enc_label.setTextFormat(Qt.TextFormat.RichText)
        self._enc_label.setText(f"<span style='color:{fg}'>●</span>&nbsp;&nbsp;{label}")
        self._enc_label.setVisible(bool(label))
        self._enc_label.setStyleSheet(f"color: {MUTED}; background: transparent; font-size: 11px;")

    def _on_place_id_changed(self, text: str):
        self._game_name_label.setText("")
        self._game_name_timer.start(350)

    def _on_private_server_changed(self, text: str):
        self._game_name_label.setText("")
        self._game_name_timer.start(350)

    def _schedule_game_name_fetch(self):
        self._game_name_timer.start(350)

    def _fetch_game_name_for(self, place_id: str):
        def _cb(name):
            if name:
                truncated = name if len(name) <= 28 else name[:26] + ".."
                display = f"Current: {truncated}"
            else:
                display = ""

            self._bridge.game_name_ready.emit(display) # emit to main thread

        actions.fetch_game_name_async(place_id, _cb)

    def _do_fetch_game_name(self):
        place_id = self._place_id_edit.currentText().strip()
        private = self._private_server_edit.currentText().strip()
        actions.save_ui_setting("last_place_id", place_id)
        actions.save_ui_setting("last_private_server", private)
        if place_id:
            if not place_id.isdigit():
                parsed = launch_target_mod.parse(place_id)
                linked_place = parsed.get("place_id")
                if linked_place:
                    self._fetch_game_name_for(str(linked_place))
                elif re.fullmatch(r"[^/:.@]{2,60}", place_id) and re.search(r"[A-Za-z]", place_id):
                    self._game_name_label.setText("Pick a game from the list (or press Enter for the first)")
                elif parsed["kind"] in ("Invalid", "Unsupported"):
                    self._game_name_label.setText(parsed["reason"])
                else:
                    self._game_name_label.setText(launch_target_mod.describe(parsed))
                return
            self._fetch_game_name_for(place_id)
            return

        if not private:
            self._game_name_label.setText("")
            return

        # Place ID box is empty: resolve a place id from the Private Server
        # Link off the UI thread (the "now" share-link format needs a network call).
        usernames = self._get_selected_usernames()
        cookie = self.manager.accounts.get(usernames[0], {}).get("cookie", "") if usernames else ""

        def _resolve_worker():
            resolved_pid, _ = RobloxAPI.resolve_share_url(private, cookie=cookie)
            if resolved_pid and str(resolved_pid).isdigit():
                self._fetch_game_name_for(str(resolved_pid))
            else:
                self._bridge.game_name_ready.emit("")

        threading.Thread(target=_resolve_worker, daemon=True, name="resolve-current-place").start()

    def _refresh_favorites_dropdown(self):
        current = self._place_id_edit.currentText()
        self._place_id_edit.blockSignals(True)
        self._place_id_edit.clear()
        for fav in favorites_mod.load_favorites():
            place_id = str(fav.get("place_id", ""))
            name = fav.get("name") or place_id
            private_server = fav.get("private_server", "")
            self._place_id_edit.addItem(name, (place_id, private_server))
        self._place_id_edit.setCurrentText(current)
        self._place_id_edit.blockSignals(False)

    def _on_favorite_selected(self, index: int):
        data = self._place_id_edit.itemData(index)
        if not data:
            return
        place_id, private_server = data
        self._place_id_edit.setCurrentText(str(place_id))
        self._private_server_edit.setCurrentText(private_server or "")

    def _on_favorite_context_menu(self, pos):
        view = self._place_id_edit.view()
        index = view.indexAt(pos)
        if not index.isValid():
            return
        data = self._place_id_edit.itemData(index.row())
        if not data:
            return
        place_id, private_server = data

        menu = QMenu(self)
        act_shortcut = menu.addAction("Create Desktop Shortcut...")
        act_remove = menu.addAction("Remove")
        chosen = menu.exec(view.viewport().mapToGlobal(pos))
        if chosen == act_shortcut:
            self._place_id_edit.hidePopup()
            favourite = next(
                (f for f in favorites_mod.load_favorites()
                 if str(f.get("place_id")) == str(place_id) and f.get("private_server", "") == (private_server or "")),
                {"place_id": place_id, "private_server": private_server, "name": str(place_id)},
            )
            self._favourite_shortcut_dialog(favourite)
        elif chosen == act_remove:
            favorites_mod.remove_favorite(place_id, private_server)
            self._refresh_favorites_dropdown()
            self._place_id_edit.hidePopup()

    def _on_save_current_game(self):
        place_id = self._place_id_edit.currentText().strip()
        private = self._private_server_edit.currentText().strip()

        if not place_id and not private:
            _show_error(self, "Missing Place ID", "Enter a Place ID or a Private Server Link first.")
            return

        if place_id:
            self._prompt_save_favorite(place_id, private)
            return

        usernames = self._get_selected_usernames()
        cookie = self.manager.accounts.get(usernames[0], {}).get("cookie", "") if usernames else ""

        def _resolve_worker():
            resolved_pid, _ = RobloxAPI.resolve_share_url(private, cookie=cookie)
            self._bridge.favorite_place_resolved.emit({
                "private": private,
                "effective_place_id": str(resolved_pid) if resolved_pid else "",
            })

        threading.Thread(target=_resolve_worker, daemon=True, name="resolve-save-favorite").start()

    def _on_favorite_place_resolved(self, payload: dict):
        effective_place_id = payload.get("effective_place_id", "")
        if not effective_place_id:
            _show_error(
                self, "Invalid Private Server",
                "Could not resolve a Place ID from the Private Server Link.",
            )
            return
        self._prompt_save_favorite(effective_place_id, payload["private"])

    def _prompt_save_favorite(self, place_id: str, private: str):
        default_name = self._game_name_label.text().replace("Current: ", "").strip() or place_id
        name, ok = QInputDialog.getText(
            self, "Save Current Game", "Name for this favorite:", text=default_name,
        )
        if not ok or not name.strip():
            return

        favorites_mod.add_favorite(place_id, name.strip(), private)
        self._refresh_favorites_dropdown()
        print(f"[SUCCESS] Saved favorite: {name.strip()} (Place {place_id})")
        self._toast(f"Saved {name.strip()} to favourites")

    def _on_add_account(self):
        dialog = _AddAccountDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.choice in ("browser", "app"):
            actions.save_ui_setting("add_account_method", dialog.choice)
        {
            "browser": self._on_add_account_browser,
            "app": self._on_add_account_app,
            "cookie": self._on_import_cookie,
            "userpass": self._on_import_userpass,
            "creator": self._on_account_creator,
        }[dialog.choice]()

    def _on_add_account_app(self):
        from features import app_signup

        if app_signup.is_running():
            _show_error(self, "Add Account", "The Roblox app is busy adding or creating an account. "
                                             "Wait for it to finish first.")
            return
        self._toast("Sign in to the Roblox app window that opens. Your own app sign-in comes back after.", "info")
        actions.add_account_app(self.manager, on_done=self._on_add_done)

    def _on_add_account_browser(self):
        actions.add_account_browser(
            self.manager,
            on_done=self._on_add_done,
        )

    def _on_import_cookie(self):
        dlg = _ImportCookieDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.cookie_value:
            actions.import_cookie(
                self.manager,
                dlg.cookie_value,
                on_done=self._on_add_done,
            )

    def _on_import_userpass(self):
        dlg = _ImportUserPassDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.pairs:
            actions.import_user_pass(
                self.manager,
                dlg.pairs,
                on_done=self._on_add_done,
            )

    def _on_account_creator(self):
        dlg = _AccountCreatorDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            in_app = dlg.options.get("method") == "app"
            if in_app:
                from features import app_signup

                if app_signup.is_running():
                    _show_error(
                        self, "Account Creator",
                        "The Roblox app is already creating accounts. Wait for it to "
                        "finish, or press Stop on its card.",
                    )
                    return
                self._show_creator_overlay(dlg.amount)
            account_creator_mod.create_accounts(
                self.manager,
                dlg.amount,
                options=dlg.options,
                on_done=(
                    lambda success, message:
                    self._bridge.account_creator_done.emit(success, message)
                ),
                on_progress=(
                    (lambda event: self._bridge.account_creator_progress.emit(event))
                    if in_app else None
                ),
            )

    def _show_creator_overlay(self, amount: int) -> None:
        """The floating hands-off card for the Roblox app creator (utils/creator_overlay)."""
        from utils.creator_overlay import CreatorOverlay, stage_text

        overlay = getattr(self, "_creator_overlay", None)
        if overlay is None:
            overlay = CreatorOverlay()
            overlay.stop_requested.connect(self._on_creator_overlay_stop)
            self._bridge.account_creator_progress.connect(self._on_creator_progress)
            self._creator_overlay = overlay
        overlay.set_stage(*stage_text({"stage": "ready"}), f"Account 1 of {amount}")
        overlay.popup()

    def _on_creator_progress(self, event: dict) -> None:
        from utils.creator_overlay import counter_text, stage_text

        overlay = getattr(self, "_creator_overlay", None)
        if overlay is None:
            return
        if overlay.stage == "stopping" and event.get("stage") != "done":
            return
        overlay.set_stage(*stage_text(event), counter_text(event))
        overlay.popup()

    def _on_creator_overlay_stop(self) -> None:
        from features import app_signup
        from utils.creator_overlay import stage_text

        app_signup.cancel()
        overlay = getattr(self, "_creator_overlay", None)
        if overlay is not None:
            overlay.set_stage(*stage_text({"stage": "stopping"}))

    def _on_account_creator_done(self, success: bool, message: str):
        from features import app_signup

        overlay = getattr(self, "_creator_overlay", None)
        if (
            overlay is not None and overlay.isVisible() and overlay.stage != "done"
            and not app_signup.is_running()
        ):
            overlay.dismiss()     # ended before any app step (a setup error)
        if success:
            self._refresh_account_list()
            _show_info(self, "Account Creator", message)
        else:
            _show_error(self, "Account Creator", message)

    def _on_add_javascript(self):
        dlg = _AddJavascriptDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            actions.add_account_browser(
                self.manager,
                on_done=self._on_add_done,
                javascript=dlg.js_value,
            )

    def _on_add_done(self, success: bool, result):
        if isinstance(result, OperationResult):
            operation_result = result
        elif success:
            operation_result = OperationResult.success(str(result or ""))
        else:
            operation_result = OperationResult.failure(
                "ACCOUNT_ADD_FAILED",
                "Account Could Not Be Added",
                str(result or "The account could not be added."),
            )
        self._bridge.account_added.emit(operation_result)

    def _on_add_done_main(self, result):
        operation_result = ensure_result(
            result,
            failure_code="ACCOUNT_ADD_FAILED",
            failure_title="Account Could Not Be Added",
            failure_message="The account could not be added.",
        )
        if operation_result:
            self._refresh_account_list()
            names = self._account_names_in(operation_result.message or "")
            if names:
                QTimer.singleShot(0, lambda: self._announce_added(names))
            elif operation_result.message:
                _show_info(self, "Account Added", operation_result.message)
        else:
            self._show_operation_error(operation_result)

    def _account_names_in(self, text: str) -> list[str]:
        """Saved account names that appear in an add flow's message, in the order given."""
        found = []
        for name in self.manager.accounts:
            match = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text)
            if match:
                found.append((match.start(), name))
        return [name for _, name in sorted(found)]

    def _announce_added(self, names: list[str]) -> None:
        """The account(s) just added: picked in the list, and a card that says so (it was a
        plain message box that only showed the name)."""
        self._select_accounts(names)
        renewed = []
        for name in names:
            stamp = str((self.manager.accounts.get(name) or {}).get("added_date") or "")
            try:
                if time.time() - time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S")) > 300:
                    renewed.append(name)
            except ValueError:
                pass
        card = getattr(self, "_added_card", None)
        if card is None:
            card = self._added_card = _AddedCard(self.centralWidget())
            card.add_another.connect(self._on_add_account)
            card.add_note.connect(self._on_edit_note)
        shown = [self._display_name(n) for n in names]
        if len(names) == 1:
            title = "Signed in again" if renewed else "Account added"
            body = (f"{shown[0]} has a fresh sign-in. Its note and password are kept." if renewed
                    else f"{shown[0]} is in your list and selected, ready to join a game.")
        else:
            title = f"{len(names)} accounts added"
            body = ", ".join(shown[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
            if renewed:
                body += f"  ·  {len(renewed)} signed in again"
        streamer = bool(actions.get_ui_setting("streamer_mode", False))
        card.show_for(title, body, None if streamer else self._avatar_pixmap(names[0], 40), note=len(names) == 1)
        if not streamer and len(names) == 1:
            # A new account's picture arrives a moment later.
            QTimer.singleShot(2500, lambda n=names[0]: card.set_avatar(self._avatar_pixmap(n, 40))
                              if card.isVisible() else None)

    def _select_accounts(self, names: list[str]) -> None:
        single = self._account_list.selectionMode() == QAbstractItemView.SelectionMode.SingleSelection
        wanted = set(names[:1] if single else names)
        self._show_page(0)
        self._account_list.clearSelection()
        first = None
        for row in range(self._account_list.count()):
            item = self._account_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) in wanted:
                item.setSelected(True)
                first = first or item
        if first is not None:
            self._account_list.scrollToItem(first)

    def _on_account_reorder(self, from_row: int, insert_before_row: int): # Reoder accounts
        items = list(self.manager.accounts.items())
        if from_row < 0 or from_row >= len(items):
            return

        moved = items.pop(from_row)

        # Adjust target index after removal
        target = insert_before_row
        if insert_before_row > from_row:
            target -= 1
        target = max(0, min(target, len(items)))

        items.insert(target, moved)
        self.manager.accounts = dict(items)

        try:
            self.manager.save_accounts()
        except Exception as e:
            print(f"[WARNING] Could not save account order: {e}")

        self._refresh_account_list()
        print(f"[INFO] Moved '{moved[0]}' to position {target + 1}.")

    # Remove account
    def _on_remove_account(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select an account to remove.")
            return
        if len(usernames) == 1:
            reply = QMessageBox.question(
                self, "Confirm Removal",
                f"Remove account '{usernames[0]}'? This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                ok, msg = actions.remove_account(self.manager, usernames[0])
                if ok:
                    self._refresh_account_list()
                else:
                    _show_error(self, "Error", msg)
        else:
            reply = QMessageBox.question(
                self, "Confirm Removal",
                f"Remove {len(usernames)} accounts? This cannot be undone.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                for username in usernames:
                    ok, msg = actions.remove_account(self.manager, username)
                    if ok:
                        self._refresh_account_list()
                    else:
                        _show_error(self, "Error", msg)

    # Join Place ID
    def _on_join_place(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select at least one account first.")
            return
        if not self._guard_invalid(usernames):
            return

        place_id = self._place_id_edit.currentText().strip()
        private = self._private_server_edit.currentText().strip()

        # Place ID is only required when there's no Private Server Link to
        # resolve a Place ID from - the Place ID inputbox is never rewritten.
        if not place_id and not private:
            _show_error(self, "Missing Place ID", "Enter a Place ID or a Private Server Link.")
            return

        if not self._confirm_launch("Join Place ID", usernames):
            return

        if place_id and not place_id.isdigit():
            # A pasted link, share link, @user...: work out what it is, then join it.
            self._join_pasted_target(usernames, place_id, private)
            return

        if place_id:
            # Place ID inputbox takes priority over any place id embedded in the link
            self._dispatch_join_place(usernames, place_id, private, place_id)
            return

        cookie = self.manager.accounts.get(usernames[0], {}).get("cookie", "")

        def _resolve_worker():
            resolved_pid, _ = RobloxAPI.resolve_share_url(private, cookie=cookie)
            self._bridge.join_place_resolved.emit({
                "usernames": usernames,
                "private": private,
                "effective_place_id": str(resolved_pid) if resolved_pid else "",
            })

        threading.Thread(target=_resolve_worker, daemon=True, name="resolve-join-place").start()

    def _join_pasted_target(self, usernames: list[str], text: str, private: str) -> None:
        parsed = launch_target_mod.parse(text)
        if parsed["kind"] in ("Invalid", "Unsupported"):
            _show_error(self, "Can't Join That", parsed["reason"])
            return
        if parsed["kind"] == "Place" and not parsed.get("launch_data"):
            place_id = str(parsed["place_id"])
            self._dispatch_join_place(usernames, place_id, private, place_id)
            return
        cookie = self.manager.accounts.get(usernames[0], {}).get("cookie", "")

        def _resolve_worker():
            try:
                action, warning = launch_target_mod.resolve(parsed, cookie)
                payload = {"usernames": usernames, "action": action, "warning": warning}
            except launch_target_mod.ResolveError as exc:
                payload = {"usernames": usernames, "error": str(exc)}
            except Exception as exc:
                payload = {"usernames": usernames, "error": f"{type(exc).__name__}: {exc}"}
            self._bridge.link_resolved.emit(payload)

        threading.Thread(target=_resolve_worker, daemon=True, name="resolve-pasted-link").start()

    def _on_link_resolved(self, payload: dict) -> None:
        if payload.get("error"):
            _show_error(self, "Can't Join That", payload["error"])
            return
        if payload.get("warning"):
            print(f"[WARNING] {payload['warning']}")
        usernames = payload["usernames"]
        action = payload["action"]
        kind = action["action"]
        if kind == "place":
            place_id = str(action["place_id"])
            self._dispatch_join_place(usernames, place_id, "", place_id)
        elif kind == "private":
            place_id = str(action["place_id"])
            self._dispatch_join_place(usernames, place_id, str(action["private"]), place_id)
        elif kind == "job":
            self._note_launch_batch(usernames)
            actions.join_job_id(
                self.manager, usernames, str(action["place_id"]), action["job_id"],
                on_done=self._emit_launch_done,
            )
        elif kind in ("follow", "username"):
            target = action.get("name") or ""

            def _follow_worker():
                name = target or RobloxAPI.get_username_from_user_id(action["user_id"]) or ""
                if not name:
                    self._bridge.link_resolved.emit({"error": "That player couldn't be found."})
                    return
                actions.join_user(self.manager, usernames, name, on_done=self._emit_launch_done)

            threading.Thread(target=_follow_worker, daemon=True, name="join-pasted-user").start()

    def _on_join_place_resolved(self, payload: dict):
        effective_place_id = payload.get("effective_place_id", "")
        if not effective_place_id:
            _show_error(
                self, "Invalid Private Server",
                "Could not resolve a Place ID from the Private Server Link.",
            )
            return
        self._dispatch_join_place(
            payload["usernames"], "", payload["private"], effective_place_id,
        )

    def _dispatch_join_place(self, usernames: list[str], place_id: str, private: str, effective_place_id: str):
        self._note_launch_batch(usernames)
        if len(usernames) == 1:
            print(f"[INFO] Joining place {effective_place_id} for {usernames[0]}")
            actions.join_place(
                self.manager, usernames[0], place_id, private,
                on_done=self._emit_launch_done,
            )
        else:
            print(f"[INFO] Joining place {effective_place_id} for {len(usernames)} accounts")
            actions.join_place_all(
                self.manager, usernames, place_id, private,
                on_done=self._emit_launch_done,
            )

        # Fetch the game name fresh instead of trusting the "Current Place" label,
        # which is populated by an independent debounced fetch that may not have
        # finished yet (especially for share links, which need two network calls).
        def _save_recent_worker():
            name = actions.fetch_game_name(effective_place_id)
            actions.save_recent_game(effective_place_id, name, private)
            self._bridge.recent_game_saved.emit()

        threading.Thread(target=_save_recent_worker, daemon=True, name="save-recent-game").start()

    # Clients: the client tracker and everything that runs off it
    def _start_client_features(self) -> None:
        self._game_names: dict[str, str] = {}
        self._game_name_pending: set[str] = set()
        self._game_name_failed: dict[str, float] = {}
        self._latest_clients: list[dict] = []
        self._client_cards: dict[tuple, _ClientCard] = {}
        self._micro_placements: dict[int, object] = {}
        self._layout_engine = client_layout_mod.LayoutEngine(busy=actions.afk_pass_active)
        self._panic_hotkey_hwnd = 0

        # The webhook URL moves out of the plain settings file into the encrypted account data.
        legacy = dict(actions.get_ui_setting("discord_webhook", {}) or {})
        legacy_url = str(legacy.get("url", "") or "").strip()
        if legacy_url:
            stored = str(self.manager.get_secure_setting("discord_webhook_url", "") or "")
            if stored or self.manager.set_secure_setting("discord_webhook_url", legacy_url):
                legacy.pop("url", None)
                actions.save_ui_setting("discord_webhook", legacy)
                print("[INFO] Discord webhook URL moved into the encrypted account data")
        actions.set_discord_url_provider(
            lambda: str(self.manager.get_secure_setting("discord_webhook_url", "") or "")
        )

        self._bridge.clients_update.connect(self._on_clients_update)
        self._bridge.client_event.connect(self._on_client_event)
        self._bridge.roblox_update_status.connect(self._on_roblox_update_status)
        tracker = client_tracker_mod.get_tracker(self.manager)

        def _listen(event, data):
            if event == "clients":
                self._bridge.clients_update.emit(data)
            else:
                self._bridge.client_event.emit(event, data)

        tracker.add_listener(_listen)
        tracker.add_tick_hook(client_limits_mod.plan_tick)
        tracker.add_tick_hook(lambda clients: free_resize_mod.get().set_pids({c.pid for c in clients}))
        tracker.add_tick_hook(keep_awake_mod.tick)
        memory_recycler_mod.attach(
            self.manager,
            rejoin_owner=lambda account: (
                (worker := self._ar_workers.get(account)) is not None and worker.is_alive()
            ),
            notify=lambda account, text, kind: self._bridge.ui_call.emit(
                lambda: self._toast(text.replace("{name}", self._display_name(account)), kind)
            ),
        )
        threading.Thread(target=roblox_leftovers_mod.sweep, daemon=True, name="RobloxLeftovers").start()
        if actions.get_ui_setting("free_resize_enabled", False):
            free_resize_mod.get().start()
        self._apply_discord_presence()

        # Housekeeping that runs while the app is open.
        self._housekeeping_timer = QTimer(self)
        self._housekeeping_timer.setInterval(30_000)
        self._housekeeping_timer.timeout.connect(self._on_housekeeping_tick)
        self._housekeeping_timer.start()
        self._last_log_clean = 0.0
        self._last_roblox_check = 0.0
        QTimer.singleShot(4000, self._on_housekeeping_tick)
        QTimer.singleShot(0, self._apply_panic_hotkey)
        QTimer.singleShot(0, self._apply_client_hotkeys)

    def _on_housekeeping_tick(self) -> None:
        now = time.time()
        settings = actions.load_ui_settings()
        if settings.get("clean_roblox_logs", False) and now - self._last_log_clean >= 3600:
            self._last_log_clean = now
            live = {c.get("log_path") for c in self._latest_clients if c.get("log_path")}

            def _clean():
                files, freed = roblox_logs_mod.clean_old_logs(live)
                if files:
                    print(f"[INFO] Cleaned {files} old Roblox log(s), {freed / 1048576:.0f} MB")

            threading.Thread(target=_clean, daemon=True, name="RobloxLogCleaner").start()
        if settings.get("close_roblox_tray_apps", True):
            threading.Thread(target=presence_mod.close_tray_apps, daemon=True,
                             name="RobloxTrayCleaner").start()
        if now - self._last_roblox_check >= 3600:
            self._last_roblox_check = now
            self._start_roblox_update_check()
        # Sign-in checks (cookies, bans, locks) every 6 hours, like at start.
        if now - self._last_signin_check >= 6 * 3600:
            self._start_cookie_validator()
        self._night_report_tick(settings)
        self._refresh_sessions_tick(settings, now)
        self._friends_tick(settings)
        self._auto_backup_tick(settings)
        shutdown_at = float(settings.get("auto_shutdown_at", 0) or 0)
        if shutdown_at and now >= shutdown_at:
            actions.save_ui_setting("auto_shutdown_at", 0)
            self._run_auto_shutdown()
        if hasattr(self, "_auto_shutdown_status"):
            self._update_auto_shutdown_status()

    def _on_clients_update(self, clients: list) -> None:
        self._latest_clients = list(clients)
        self._on_client_count(len(clients))   # the sidebar's RUNNING count
        self._update_account_live()
        self._taskbar_tick(clients)
        now = time.time()
        for client in clients:
            place = str(client.get("place_id") or "")
            if (place and place not in self._game_names and place not in self._game_name_pending
                    and now - self._game_name_failed.get(place, 0.0) >= 300):
                self._game_name_pending.add(place)

                def _named(name, place=place):
                    # On the UI thread: the card code reads these dicts there.
                    self._game_name_pending.discard(place)
                    if name:
                        self._game_names[place] = name
                        self._game_name_failed.pop(place, None)
                    else:
                        # Offline or rate limited: ask again in 5 minutes, not every tick.
                        self._game_name_failed[place] = time.time()

                actions.fetch_game_name_async(
                    place, lambda name, done=_named: self._bridge.ui_call.emit(lambda: done(name)),
                )
        if actions.get_ui_setting("discord_rpc_enabled", False):
            self._update_discord_presence(clients)
        self._layout_tick()
        if not hasattr(self, "_clients_grid"):
            return
        live = {(c["pid"], c["create_time"]): c for c in clients}
        for key in [k for k in self._client_cards if k not in live]:
            card = self._client_cards.pop(key)
            card.thumbnail.release()
            self._clients_grid.removeWidget(card)
            card.hide()
            card.deleteLater()
            self._client_layout_sig = None
            self._selected_client_keys.discard(key)
        view = self._clients_view
        streamer = bool(actions.get_ui_setting("streamer_mode", False))
        rejoins = client_view_mod.rejoin_counts(
            activity_log_mod.entries(since=time.time() - 86400, kinds={"rejoined"})
        ) if view["show"]["rejoins"] else {}
        for key, snapshot in live.items():
            card = self._client_cards.get(key)
            if card is None:
                card = _ClientCard(key, view["size"])
                card.menu_requested.connect(self._on_client_menu)
                card.focus_requested.connect(self._focus_client)
                card.selection_changed.connect(self._on_card_selection)
                card.set_countdown(self._countdown_text())
                card.set_selecting(bool(self._selected_client_keys))
                self._client_cards[key] = card
            username = snapshot.get("username") or ""
            shown = dict(snapshot, username=self._display_name(username)) if username and streamer else snapshot
            card.update_from(
                shown,
                self._game_names.get(str(snapshot.get("place_id") or ""), ""),
                client_limits_mod.applied_of(key),
                view,
                avatar=self._avatar_pixmap(username, 22) if username and not streamer else None,
                avatar_big=self._avatar_pixmap(username, 48) if username and not streamer else None,
                rejoins=rejoins.get(username, 0),
            )
        count = len(clients)
        self._clients_count_lbl.setText(
            f"{count} client{'s' if count != 1 else ''} running" if count else "No clients running"
        )
        ram = sum(float(c.get("rss_mb") or 0) for c in clients) / 1024
        cpu = sum(float(c.get("cpu_percent") or 0) for c in clients)
        self._clients_totals_lbl.setText(f"·   {ram:.1f} GB  ·  CPU {cpu:.0f}% in all" if count else "")
        counts = client_view_mod.filter_counts(clients)
        for key, label in client_view_mod.FILTERS:
            text = f"{label}  {counts[key]}" if counts[key] else label
            if self._clients_filter_btns[key].text() != text:
                self._clients_filter_btns[key].setText(text)
        if hasattr(self, "_clients_tab_btns"):
            self._clients_tab_btns["running"].setText(f"Running  {count}" if count else "Running")
        self._relayout_client_cards()

    def _on_client_event(self, event: str, snapshot: dict) -> None:
        name = snapshot.get("username") or f"PID {snapshot.get('pid')}"
        if event == "ended":
            kind = snapshot.get("kind", "")
            if kind in ("crashed", "hung", "disconnected"):
                reason = snapshot.get("reason_plain") or snapshot.get("reason") or ""
                shown = self._display_name(name) if snapshot.get("username") else name
                if snapshot.get("auth_failed"):
                    reason = "couldn't sign in to Roblox"
                    self._toast(f"{shown} couldn't sign in to Roblox. Its sign-in may have run out: "
                                "add the account again.", "bad")
                elif snapshot.get("loading"):
                    memory = float(snapshot.get("memory_percent") or 0)
                    reason = f"crashed while loading (PC memory {memory:.0f}% used)"
                    self._toast_loading_crash(shown, memory)
                discord_alerts_mod.notify(kind, name, reason)
            threading.Thread(target=launch_settings_mod.settle, daemon=True, name="launch-settings-settle").start()
        elif event == "joined":
            place = str(snapshot.get("place_id") or "")
            discord_alerts_mod.notify("joined", name, self._game_names.get(place) or f"Place {place}")

    def _build_clients_panel(self) -> QWidget:
        """Clients: two sub-pages. Running shows every client live; Layout plans where they go."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(10, 0, 10, 10)
        outer.setSpacing(10)

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(8)
        tabs = QFrame()
        tabs.setObjectName("segmented")
        tabs_lay = QHBoxLayout(tabs)
        tabs_lay.setContentsMargins(0, 0, 0, 0)
        tabs_lay.setSpacing(4)
        self._clients_tab_group = QButtonGroup(tabs)
        self._clients_tab_group.setExclusive(True)
        self._clients_tab_btns: dict[str, QPushButton] = {}
        for key, label in (("running", "Running"), ("layout", "Layout")):
            seg = QPushButton(label)
            seg.setObjectName("segment")
            seg.setCheckable(True)
            seg.setCursor(Qt.CursorShape.PointingHandCursor)
            seg.clicked.connect(lambda _=False, k=key: self._show_clients_tab(k))
            self._clients_tab_group.addButton(seg)
            tabs_lay.addWidget(seg)
            self._clients_tab_btns[key] = seg
        tabs_row.addWidget(tabs)
        tabs_row.addStretch(1)
        outer.addLayout(tabs_row)

        self._clients_stack = QStackedWidget()
        self._clients_stack.setStyleSheet("QStackedWidget { background: transparent; }")
        self._clients_stack.addWidget(self._build_clients_running_page())
        self._clients_stack.addWidget(self._build_client_layout_page())
        outer.addWidget(self._clients_stack, 1)

        self._show_clients_tab(str(actions.get_ui_setting("clients_tab", "running") or "running"))
        QTimer.singleShot(0, lambda: self._on_clients_update(self._latest_clients))
        return page

    def _show_clients_tab(self, key: str) -> None:
        if key not in ("running", "layout"):
            key = "running"
        self._clients_tab_btns[key].setChecked(True)
        self._clients_stack.setCurrentIndex(0 if key == "running" else 1)
        actions.save_ui_setting("clients_tab", key)
        if key == "layout":
            self._fill_layout_accounts()
            self._refresh_layout_map()
        # Pictures are drawn over the window by Windows: hide or show them with the tab.
        QTimer.singleShot(0, self._refresh_client_thumbnails)

    def _build_clients_running_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        words = QVBoxLayout()
        words.setSpacing(1)
        self._clients_count_lbl = QLabel("No clients running")
        self._clients_count_lbl.setObjectName("sectionTitle")
        words.addWidget(self._clients_count_lbl)
        layout_line = QHBoxLayout()
        layout_line.setSpacing(6)
        self._clients_layout_summary = QLabel("")
        self._clients_layout_summary.setObjectName("hint")
        layout_line.addWidget(self._clients_layout_summary)
        edit_layout = QPushButton("Edit layout")
        edit_layout.setObjectName("linkButton")
        edit_layout.setCursor(Qt.CursorShape.PointingHandCursor)
        edit_layout.clicked.connect(lambda: self._show_clients_tab("layout"))
        layout_line.addWidget(edit_layout)
        self._clients_totals_lbl = QLabel("")
        self._clients_totals_lbl.setObjectName("hint")
        layout_line.addWidget(self._clients_totals_lbl)
        layout_line.addStretch(1)
        words.addLayout(layout_line)
        bar.addLayout(words)
        bar.addStretch(1)
        for label, tip, slot in (
            ("Tile", "Arrange every client: the layout when one is on,\n"
                     "otherwise a grid on the screen under the mouse", self._on_clients_tile),
            ("Minimize All", "Minimize every client", lambda: self._show_all_clients(win32con.SW_MINIMIZE)),
            ("Restore All", "Bring every minimized client back", lambda: self._show_all_clients(win32con.SW_RESTORE)),
            ("Crash History", "Clients that crashed, froze or were disconnected", self._show_crash_history),
        ):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.setToolTip(tip)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(slot)
            bar.addWidget(button)
        stop_btn = QPushButton("  Stop All")
        stop_btn.setObjectName("danger")
        stop_btn.setIcon(_svg_icon("stop", DANGER, size=14))
        stop_btn.setToolTip("End every Roblox client and stop auto-rejoin (also the panic hotkey)")
        stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        stop_btn.clicked.connect(lambda: self._stop_everything(confirm=True))
        bar.addWidget(stop_btn)
        outer.addLayout(bar)

        saved_view = actions.get_ui_setting("clients_view", None)
        self._clients_view = client_view_mod.normalize(saved_view)
        if saved_view is None:      # the old Live previews switch carries over
            self._clients_view["show"]["pictures"] = bool(actions.get_ui_setting("clients_previews", True))
        self._clients_filter = "all"
        self._client_layout_sig = None

        tools = QHBoxLayout()
        tools.setSpacing(10)
        self._clients_search = QLineEdit()
        self._clients_search.setObjectName("searchField")
        self._clients_search.setPlaceholderText("Find a client: account, game or PID")
        self._clients_search.setClearButtonEnabled(True)
        self._clients_search.addAction(_svg_icon("search", MUTED), QLineEdit.ActionPosition.LeadingPosition)
        self._clients_search.setFixedWidth(260)
        self._clients_search.textChanged.connect(lambda _t: self._relayout_client_cards())
        tools.addWidget(self._clients_search)
        filters = QFrame()
        filters.setObjectName("segmented")
        filters_lay = QHBoxLayout(filters)
        filters_lay.setContentsMargins(0, 0, 0, 0)
        filters_lay.setSpacing(2)
        filter_group = QButtonGroup(filters)
        filter_group.setExclusive(True)
        self._clients_filter_btns: dict[str, QPushButton] = {}
        for key, label in client_view_mod.FILTERS:
            seg = QPushButton(label)
            seg.setObjectName("segment")
            seg.setCheckable(True)
            seg.setChecked(key == "all")
            seg.setCursor(Qt.CursorShape.PointingHandCursor)
            seg.clicked.connect(lambda _=False, k=key: self._set_clients_filter(k))
            filter_group.addButton(seg)
            filters_lay.addWidget(seg)
            self._clients_filter_btns[key] = seg
        tools.addWidget(filters)
        tools.addStretch(1)
        customize = QPushButton("  Customize")
        customize.setObjectName("ghost")
        customize.setIcon(_svg_icon("settings", MUTED, size=14))
        customize.setToolTip("Sort, card size and what each client shows")
        customize.setCursor(Qt.CursorShape.PointingHandCursor)
        customize.clicked.connect(self._customize_clients)
        tools.addWidget(customize)
        outer.addLayout(tools)

        self._selection_bar = QFrame()
        self._selection_bar.setObjectName("card")
        sel_lay = QHBoxLayout(self._selection_bar)
        sel_lay.setContentsMargins(10, 6, 10, 6)
        sel_lay.setSpacing(6)
        self._selection_lbl = QLabel("")
        self._selection_lbl.setObjectName("countChip")
        sel_lay.addWidget(self._selection_lbl)
        for label, what in (("Minimize", "minimize"), ("Restore", "restore"), ("Efficiency On", "eco_on"),
                            ("Efficiency Auto", "eco_off"), ("Trim Memory", "trim")):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.clicked.connect(lambda _=False, w=what: self._on_selection_action(w))
            sel_lay.addWidget(button)
        sel_lay.addStretch(1)
        for label, on in (("Select All", True), ("Clear", False)):
            button = QPushButton(label)
            button.setObjectName("linkButton")
            button.clicked.connect(lambda _=False, v=on: self._select_all_clients(v))
            sel_lay.addWidget(button)
        close_sel = QPushButton("Close")
        close_sel.setObjectName("danger")
        close_sel.clicked.connect(lambda: self._on_selection_action("close"))
        sel_lay.addWidget(close_sel)
        self._selection_bar.setVisible(False)
        outer.addWidget(self._selection_bar)
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._countdown_tick)
        self._countdown_timer.start()

        self._clients_scroll = QScrollArea()
        self._clients_scroll.setWidgetResizable(True)
        self._clients_scroll.setFrameShape(QFrame.Shape.NoFrame)
        host = QWidget()
        host.setStyleSheet(".QWidget { background: transparent; }")
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        self._clients_empty_lbl = QLabel(
            "Running Roblox clients show up here with a live picture, their game, "
            "uptime and what they use.\nRight-click a client (or its ⋯) to focus it, "
            "shrink it, limit it or close it; double-click to bring it to the front."
        )
        self._clients_empty_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px; padding: 24px 2px;")
        self._clients_empty_lbl.setWordWrap(True)
        host_lay.addWidget(self._clients_empty_lbl)
        grid_host = QWidget()
        self._clients_grid = QGridLayout(grid_host)
        self._clients_grid.setContentsMargins(0, 0, 0, 0)
        self._clients_grid.setSpacing(14)
        self._clients_grid.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        host_lay.addWidget(grid_host)
        host_lay.addStretch(1)
        self._clients_scroll.setWidget(host)
        self._clients_viewport = self._clients_scroll.viewport()
        self._clients_viewport.installEventFilter(self)
        self._clients_scroll.verticalScrollBar().valueChanged.connect(
            lambda _value: self._refresh_client_thumbnails()
        )
        outer.addWidget(self._clients_scroll, 1)
        return page

    # ----- Client layout (auto grid / manual spots, planned ahead of time) -----

    _LAYOUT_MODES = (("off", "Off"), ("auto", "Auto"), ("manual", "Manual"))
    _LAYOUT_DEFAULT_SPOT = (800, 600)  # a new planned spot when the grid has no tile size

    def _build_client_layout_page(self) -> QWidget:
        S = actions.load_ui_settings()
        page = QWidget()
        root = QHBoxLayout(page)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Left: the map, with the mode above it
        canvas = QFrame()
        canvas.setObjectName("card")
        canvas_lay = QVBoxLayout(canvas)
        canvas_lay.setContentsMargins(16, 12, 16, 12)
        canvas_lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        strip = QFrame()
        strip.setObjectName("segmented")
        strip_lay = QHBoxLayout(strip)
        strip_lay.setContentsMargins(0, 0, 0, 0)
        strip_lay.setSpacing(2)
        self._layout_mode_group = QButtonGroup(strip)
        self._layout_mode_group.setExclusive(True)
        self._layout_mode_btns: dict[str, QPushButton] = {}
        tips = {
            "off": "Leave client windows where they are",
            "auto": "Tile every client in a grid on one monitor, and re-tile when one starts or ends",
            "manual": "Each account's client opens at the spot planned for it",
        }
        for mode, label in self._LAYOUT_MODES:
            seg = QPushButton(label)
            seg.setObjectName("segment")
            seg.setCheckable(True)
            seg.setToolTip(tips[mode])
            seg.setCursor(Qt.CursorShape.PointingHandCursor)
            seg.clicked.connect(lambda _=False, m=mode: self._set_layout_mode(m))
            self._layout_mode_group.addButton(seg)
            strip_lay.addWidget(seg)
            self._layout_mode_btns[mode] = seg
        top.addWidget(strip)
        top.addStretch(1)
        self._layout_lock_chk = QCheckBox("Keep in place")
        self._layout_lock_chk.setChecked(bool(S.get("client_layout_lock", True)))
        self._layout_lock_chk.setToolTip(
            "Put a client back into its spot whenever it moves or changes size\n"
            "(Roblox resizing itself, Anti-AFK, a stray drag). Maximized clients are left alone.\n"
            "Off: clients are only placed when one starts or ends, or when you press Apply."
        )
        self._layout_lock_chk.toggled.connect(
            lambda on: self._on_layout_option("client_layout_lock", bool(on))
        )
        top.addWidget(self._layout_lock_chk)
        apply_btn = QPushButton("Apply Now")
        apply_btn.setObjectName("primary")
        apply_btn.setToolTip("Put every running client into its spot now (maximized ones too)")
        apply_btn.clicked.connect(lambda: self._layout_tick(force=True))
        self._layout_apply_btn = apply_btn
        top.addWidget(apply_btn)
        canvas_lay.addLayout(top)

        self._layout_view_combo = QComboBox()
        self._layout_view_combo.setToolTip("Which screen the map shows")
        try:
            found = window_grid_mod.monitors()
        except Exception:
            found = []
        for index, (full, _work) in enumerate(found):
            self._layout_view_combo.addItem(
                f"Screen {index + 1}{' (primary)' if index == 0 else ''}", index
            )
        if len(found) > 1:
            self._layout_view_combo.addItem("All screens", -1)
        view = int(S.get("client_layout_view", S.get("client_layout_monitor", 0)) or 0)
        found_index = self._layout_view_combo.findData(view)
        self._layout_view_combo.setCurrentIndex(max(0, found_index))
        self._layout_view_combo.currentIndexChanged.connect(self._on_layout_view_changed)
        self._layout_view_combo.setVisible(len(found) > 1)
        # Next to the mode, before "Keep in place".
        top.insertWidget(top.indexOf(self._layout_lock_chk), self._layout_view_combo)

        self._layout_map = _LayoutMap()
        self._layout_map.set_view(self._layout_view_combo.currentData() if found else -1)
        self._layout_map.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._layout_map.window_moved.connect(self._on_layout_map_moved)
        self._layout_map.slot_moved.connect(self._on_layout_slot_moved)
        self._layout_map.slot_removed.connect(self._on_layout_slot_removed)
        self._layout_map.selection_changed.connect(self._on_layout_selection)
        canvas_lay.addWidget(self._layout_map, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._layout_status_lbl = QLabel("")
        self._layout_status_lbl.setStyleSheet(f"color: {TEXT}; font-size: 11px;")
        foot.addWidget(self._layout_status_lbl)
        foot.addStretch(1)
        legend = QLabel(
            f"<span style='color:{FG_ACCENT}'>■</span>&nbsp; running&nbsp;&nbsp;&nbsp;&nbsp;"
            f"<span style='color:{PAPER}'>□</span>&nbsp; planned&nbsp;&nbsp;&nbsp;&nbsp;"
            f"<span style='color:{FAINT}'>┅</span>&nbsp; grid preview"
        )
        legend.setTextFormat(Qt.TextFormat.RichText)
        legend.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        legend.setToolTip(
            "Drag a box to move it, drag its bottom-right corner to resize it.\n"
            "Right-click a planned spot (or press Delete) to remove it."
        )
        foot.addWidget(legend)
        canvas_lay.addLayout(foot)
        root.addWidget(canvas, 1)

        # Right: settings for the mode
        side = QFrame()
        side.setObjectName("card")
        side.setFixedWidth(300)
        side_lay = QVBoxLayout(side)
        side_lay.setContentsMargins(16, 14, 16, 14)
        side_lay.setSpacing(6)

        def _label(text):
            label = QLabel(text)
            label.setObjectName("fieldLabel")
            return label

        def _spin(low, high, value, special="", step=1, width=0):
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setSingleStep(step)
            if special:
                spin.setSpecialValueText(special)
            if width:
                spin.setFixedWidth(width)
            spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
            spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
            spin.setValue(value)
            return spin

        self._layout_off_hint = QLabel(
            "Clients stay wherever they open.\n\n"
            "Auto tiles them in a grid on one monitor.\n"
            "Manual sends each account's client to a spot you plan here, "
            "before or after it starts."
        )
        self._layout_off_hint.setWordWrap(True)
        self._layout_off_hint.setObjectName("hint")
        side_lay.addWidget(self._layout_off_hint)

        # Grid: drives Auto, and "Arrange as Grid" / new spots in Manual
        self._layout_grid_box = QWidget()
        grid = QGridLayout(self._layout_grid_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self._layout_grid_title = QLabel("GRID")
        self._layout_grid_title.setStyleSheet(
            f"color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;"
        )
        grid.addWidget(self._layout_grid_title, 0, 0, 1, 4)
        grid.addWidget(_label("Monitor"), 1, 0)
        self._layout_monitor_combo = QComboBox()
        self._layout_monitor_combo.setToolTip("The monitor the grid fills")
        self._fill_layout_monitors(int(S.get("client_layout_monitor", 0) or 0))
        self._layout_monitor_combo.currentIndexChanged.connect(self._on_layout_monitor_changed)
        grid.addWidget(self._layout_monitor_combo, 1, 1, 1, 3)
        grid.addWidget(_label("Order"), 2, 0)
        self._layout_order_combo = QComboBox()
        self._layout_order_combo.addItem("Launch order", "launch")
        self._layout_order_combo.addItem("Account name", "name")
        self._layout_order_combo.setCurrentIndex(1 if S.get("client_layout_order") == "name" else 0)
        self._layout_order_combo.setToolTip(
            "Launch order: oldest client top-left.\nAccount name: A-Z, so an account keeps its place."
        )
        self._layout_order_combo.currentIndexChanged.connect(
            lambda _i: self._on_layout_option(
                "client_layout_order", self._layout_order_combo.currentData(), apply=True
            )
        )
        grid.addWidget(self._layout_order_combo, 2, 1, 1, 3)
        grid.addWidget(_label("Columns"), 3, 0)
        self._layout_columns_spin = _spin(0, 12, int(S.get("client_layout_columns", 0) or 0), "Auto")
        self._layout_columns_spin.setToolTip("Auto: as many as fit at the tile size")
        self._layout_columns_spin.valueChanged.connect(
            lambda value: self._on_layout_option("client_layout_columns", int(value), apply=True)
        )
        grid.addWidget(self._layout_columns_spin, 3, 1, 1, 3)
        grid.addWidget(_label("Tile"), 4, 0)
        self._layout_size_spins = []
        for index, key in enumerate(("window_grid_max_width", "window_grid_max_height")):
            spin = _spin(0, 7680, int(S.get(key, 0) or 0), "Fill", step=10)
            spin.setToolTip("Largest tile size (same as Window Grid's Max Tile Size). Fill: share the screen")
            spin.valueChanged.connect(
                lambda value, key=key: self._on_layout_option(key, int(value), apply=True)
            )
            grid.addWidget(spin, 4, 1 + index * 2)
            self._layout_size_spins.append(spin)
        times = QLabel("×")
        times.setObjectName("hint")
        grid.addWidget(times, 4, 2)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        side_lay.addWidget(self._layout_grid_box)

        # Auto: how many clients the preview shows before any run
        self._layout_auto_box = QWidget()
        auto = QHBoxLayout(self._layout_auto_box)
        auto.setContentsMargins(0, 4, 0, 0)
        auto.setSpacing(8)
        auto.addWidget(_label("Preview with"))
        self._layout_preview_spin = _spin(0, 40, 0, "running", width=84)
        self._layout_preview_spin.setSuffix(" clients")
        self._layout_preview_spin.setToolTip(
            "Shows the grid for this many clients, so you can set it up before launching.\n"
            "\"running\": as many as are open now."
        )
        self._layout_preview_spin.valueChanged.connect(lambda _v: self._refresh_layout_map())
        auto.addWidget(self._layout_preview_spin)
        auto.addStretch(1)
        side_lay.addWidget(self._layout_auto_box)

        # Manual: plan each account's spot, running or not
        self._layout_manual_box = QWidget()
        manual = QVBoxLayout(self._layout_manual_box)
        manual.setContentsMargins(0, 8, 0, 0)
        manual.setSpacing(6)
        accounts_head = QHBoxLayout()
        accounts_title = QLabel("ACCOUNTS")
        accounts_title.setStyleSheet(
            f"color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;"
        )
        accounts_head.addWidget(accounts_title)
        accounts_head.addStretch(1)
        self._layout_planned_lbl = QLabel("")
        self._layout_planned_lbl.setObjectName("hint")
        accounts_head.addWidget(self._layout_planned_lbl)
        manual.addLayout(accounts_head)
        self._layout_account_filter = QLineEdit()
        self._layout_account_filter.setPlaceholderText("Find an account")
        self._layout_account_filter.setClearButtonEnabled(True)
        self._layout_account_filter.textChanged.connect(self._filter_layout_accounts)
        manual.addWidget(self._layout_account_filter)
        self._layout_accounts_list = QListWidget()
        self._layout_accounts_list.setToolTip(
            "Tick an account to give its client a spot; it shows on the map even before it runs.\n"
            "Click a name to select its box."
        )
        self._layout_accounts_list.itemChanged.connect(self._on_layout_account_toggled)
        self._layout_accounts_list.currentItemChanged.connect(self._on_layout_account_current)
        manual.addWidget(self._layout_accounts_list, 1)

        # The selected spot, to the pixel
        self._layout_edit_box = QWidget()
        edit = QGridLayout(self._layout_edit_box)
        edit.setContentsMargins(0, 4, 0, 0)
        edit.setHorizontalSpacing(6)
        edit.setVerticalSpacing(4)
        self._layout_edit_title = QLabel("Select a spot")
        self._layout_edit_title.setObjectName("fieldLabel")
        edit.addWidget(self._layout_edit_title, 0, 0, 1, 4)
        self._layout_edit_spins = []
        for index, (caption, low, high) in enumerate(
            (("X", -16000, 16000), ("Y", -16000, 16000), ("W", 200, 7680), ("H", 150, 4320))
        ):
            cap = QLabel(caption)
            cap.setObjectName("hint")
            cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
            edit.addWidget(cap, 1, index)
            spin = _spin(low, high, 0)
            spin.setEnabled(False)
            spin.editingFinished.connect(self._on_layout_edit_spins)
            edit.addWidget(spin, 2, index)
            self._layout_edit_spins.append(spin)
        manual.addWidget(self._layout_edit_box)

        actions_row = QGridLayout()
        actions_row.setHorizontalSpacing(6)
        actions_row.setVerticalSpacing(6)
        for position, (label, tip, slot) in enumerate((
            ("Arrange as Grid", "Lay the planned spots out with the grid settings above, in list order",
             self._layout_arrange_grid),
            ("Same Size", "Give every planned spot the size of the selected one", self._layout_same_size),
            ("Use Running", "Plan a spot for each running client where it is now", self._layout_save_spots),
            ("Clear All", "Forget every planned spot", self._layout_forget_spots),
        )):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.setToolTip(tip)
            button.clicked.connect(slot)
            actions_row.addWidget(button, position // 2, position % 2)
        manual.addLayout(actions_row)
        side_lay.addWidget(self._layout_manual_box, 1)
        self._layout_side_stretch = QWidget()
        self._layout_side_stretch.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        side_lay.addWidget(self._layout_side_stretch)
        root.addWidget(side)

        self._sync_layout_controls()
        return page

    def _on_layout_monitor_changed(self, index: int) -> None:
        self._on_layout_option("client_layout_monitor", max(0, index), apply=True)
        found = self._layout_view_combo.findData(max(0, index))
        if found >= 0 and self._layout_view_combo.currentData() != -1:
            self._layout_view_combo.setCurrentIndex(found)

    def _on_layout_view_changed(self, _index: int) -> None:
        view = self._layout_view_combo.currentData()
        view = -1 if view is None else int(view)
        actions.save_ui_setting("client_layout_view", view)
        self._layout_map.set_view(view)

    def _on_sett_window_grid_size(self, key: str, value: int) -> None:
        actions.save_ui_setting(key, value)
        spins = getattr(self, "_layout_size_spins", None)
        if spins:
            spin = spins[0 if key.endswith("width") else 1]
            if spin.value() != value:
                spin.blockSignals(True)
                spin.setValue(int(value))
                spin.blockSignals(False)
            self._layout_engine.resettle()
            self._update_layout_status()
            self._refresh_layout_map()

    def _fill_layout_monitors(self, selected: int) -> None:
        combo = self._layout_monitor_combo
        combo.blockSignals(True)
        combo.clear()
        try:
            found = window_grid_mod.monitors()
        except Exception:
            found = []
        for index, (full, _work) in enumerate(found):
            size = f"{full[2] - full[0]}×{full[3] - full[1]}"
            combo.addItem(f"{index + 1}{'  (primary)' if index == 0 else ''}  ·  {size}")
        if not found:
            combo.addItem("Primary")
        combo.setCurrentIndex(min(max(0, selected), combo.count() - 1))
        combo.blockSignals(False)

    def _layout_settings(self) -> "client_layout_mod.LayoutSettings":
        return client_layout_mod.LayoutSettings.from_ui(actions.load_ui_settings())

    def _layout_account_names(self) -> dict[str, str]:
        """slot key -> the account's name as saved (keeps its capitals)."""
        names = {}
        try:
            for username in self.manager.accounts.keys():
                names[client_layout_mod.slot_key(username)] = username
        except Exception:
            pass
        for client in self._latest_clients:
            name = client.get("username")
            if name:
                names.setdefault(client_layout_mod.slot_key(name), name)
        return names

    def _sync_layout_controls(self) -> None:
        if not hasattr(self, "_layout_mode_btns"):
            return
        settings = self._layout_settings()
        for mode, button in self._layout_mode_btns.items():
            button.setChecked(mode == settings.mode)
        self._layout_lock_chk.setEnabled(settings.mode != "off")
        self._layout_apply_btn.setEnabled(settings.mode != "off")
        self._layout_off_hint.setVisible(settings.mode == "off")
        self._layout_grid_box.setVisible(settings.mode != "off")
        self._layout_auto_box.setVisible(settings.mode == "auto")
        self._layout_manual_box.setVisible(settings.mode == "manual")
        self._layout_side_stretch.setVisible(settings.mode != "manual")
        if settings.mode == "manual":
            self._fill_layout_accounts()
        self._update_layout_status()

    def _update_layout_status(self) -> None:
        if not hasattr(self, "_layout_status_lbl"):
            return
        settings = self._layout_settings()
        running = [c for c in self._latest_clients if int(c.get("hwnd") or 0)]
        count = len(running)
        if settings.mode == "auto":
            if settings.max_width or settings.max_height:
                size = f"{settings.max_width or 'fill'}×{settings.max_height or 'fill'} tiles"
            else:
                size = "filling the screen"
            text = f"Grid on monitor {settings.monitor + 1}, {size}"
            summary = f"Layout: Auto · {size} on monitor {settings.monitor + 1}"
        elif settings.mode == "manual":
            have = sum(
                1 for c in running if client_layout_mod.slot_key(c.get("username")) in settings.slots
            )
            planned = len(settings.slots)
            text = (f"{planned} spot{'s' if planned != 1 else ''} planned"
                    + (f" · {have} of {count} running placed" if count else ""))
            summary = f"Layout: Manual · {planned} spot{'s' if planned != 1 else ''} planned"
            if hasattr(self, "_layout_planned_lbl"):
                self._layout_planned_lbl.setText(f"{planned} planned")
        else:
            text = "Clients stay where they open"
            summary = "Layout: Off"
        self._layout_status_lbl.setText(text)
        if hasattr(self, "_clients_layout_summary"):
            self._clients_layout_summary.setText(summary)

    def _set_layout_mode(self, mode: str) -> None:
        if mode not in client_layout_mod.MODES:
            return
        actions.save_ui_setting("client_layout_mode", mode)
        if mode == "manual" and not self._layout_settings().slots:
            # Start from where the clients are now, so nothing jumps.
            spots = client_layout_mod.capture(self._latest_clients)
            if spots:
                actions.save_ui_setting("client_layout_slots", spots)
        self._layout_engine.resettle()
        self._sync_layout_controls()
        if mode != "off":
            self._layout_tick(force=True)
        self._refresh_layout_map()

    def _on_layout_option(self, key: str, value, apply: bool = False) -> None:
        actions.save_ui_setting(key, value)
        if key.startswith("window_grid_max_") and hasattr(self, "_sett_window_grid_size_spins"):
            spin = self._sett_window_grid_size_spins[0 if key.endswith("width") else 1]
            if spin.value() != value:
                spin.blockSignals(True)
                spin.setValue(int(value))
                spin.blockSignals(False)
        self._layout_engine.resettle()
        self._update_layout_status()
        if apply and self._layout_settings().mode == "auto":
            self._layout_tick(force=True)
        self._refresh_layout_map()

    def _layout_tick(self, force: bool = False) -> None:
        engine = getattr(self, "_layout_engine", None)
        if engine is None:
            return
        moved = engine.tick(self._latest_clients, self._layout_settings(), force=force)
        if moved:
            QTimer.singleShot(400, self._refresh_layout_map)
            QTimer.singleShot(400, self._refresh_client_thumbnails)
        self._refresh_layout_map()
        self._update_layout_status()

    def _layout_grid_rects(self, count: int, settings=None) -> list:
        settings = settings or self._layout_settings()
        if count <= 0:
            return []
        rects, _columns, _rows = window_grid_mod.grid_rects(
            count,
            client_layout_mod.work_area(settings.monitor),
            settings.max_width,
            settings.max_height,
            settings.gap,
            settings.columns,
        )
        return [tuple(r) for r in rects]

    def _refresh_layout_map(self) -> None:
        layout_map = getattr(self, "_layout_map", None)
        if layout_map is None or not layout_map.isVisible():
            return
        windows = []
        for client in self._latest_clients:
            hwnd = int(client.get("hwnd") or 0)
            state = client_layout_mod.window_state(hwnd) if hwnd else "gone"
            if state in ("gone", "hidden"):
                continue
            try:
                if state == "minimized":
                    left, top, right, bottom = win32gui.GetWindowPlacement(hwnd)[4]
                    rect = (left, top, right - left, bottom - top)
                else:
                    rect = window_grid_mod.frame_rect(hwnd)
            except Exception:
                continue
            windows.append({
                "hwnd": hwnd,
                "key": client_layout_mod.slot_key(client.get("username")),
                "name": client.get("username") or f"PID {client.get('pid')}",
                "rect": tuple(rect),
                "state": state,
            })
        settings = self._layout_settings()
        try:
            monitors = window_grid_mod.monitors()
        except Exception:
            monitors = []
        ghosts = []
        if settings.mode == "auto":
            count = self._layout_preview_spin.value() or len(windows)
            try:
                ghosts = self._layout_grid_rects(count, settings)
            except Exception:
                ghosts = []
        layout_map.set_state(
            monitors, windows,
            settings.slots if settings.mode == "manual" else {},
            self._layout_account_names(),
            ghosts,
        )
        running_keys = frozenset(w["key"] for w in windows if w["key"])
        if settings.mode == "manual" and running_keys != getattr(self, "_layout_running_keys", None):
            self._layout_running_keys = running_keys
            self._fill_layout_accounts()
        self._on_layout_selection(layout_map.selected())

    # Manual planning

    def _save_layout_slots(self, slots: dict, apply: bool = True) -> None:
        actions.save_ui_setting("client_layout_slots", slots)
        self._layout_engine.resettle()
        self._update_layout_status()
        self._fill_layout_accounts()
        if apply and self._layout_settings().mode == "manual":
            self._layout_tick(force=True)
        self._refresh_layout_map()

    def _layout_free_spot(self, slots: dict) -> list[int]:
        """Where a newly planned account goes: the first grid cell no spot covers yet."""
        settings = self._layout_settings()
        taken = [tuple(rect) for rect in slots.values()]
        width = settings.max_width or self._LAYOUT_DEFAULT_SPOT[0]
        height = settings.max_height or self._LAYOUT_DEFAULT_SPOT[1]
        gap = settings.gap
        left, top, right, bottom = client_layout_mod.work_area(settings.monitor)
        # Same spacing as the automatic grid: `gap` at the edges, twice that between cells.
        columns = max(1, (right - left) // (width + 2 * gap))
        rows = max(1, (bottom - top) // (height + 2 * gap))
        for row in range(rows):
            for column in range(columns):
                rect = (left + gap + column * (width + 2 * gap), top + gap + row * (height + 2 * gap), width, height)
                overlaps = any(
                    rect[0] < t[0] + t[2] and t[0] < rect[0] + rect[2]
                    and rect[1] < t[1] + t[3] and t[1] < rect[1] + rect[3]
                    for t in taken
                )
                if not overlaps:
                    return list(rect)
        offset = 28 * (len(taken) % 12)
        return [left + 40 + offset, top + 40 + offset, width, height]

    def _fill_layout_accounts(self) -> None:
        lst = getattr(self, "_layout_accounts_list", None)
        if lst is None:
            return
        slots = self._layout_settings().slots
        running = {
            client_layout_mod.slot_key(c.get("username"))
            for c in self._latest_clients if c.get("username")
        }
        names = self._layout_account_names()
        current = lst.currentItem().data(Qt.ItemDataRole.UserRole) if lst.currentItem() else ""
        lst.blockSignals(True)
        lst.clear()
        # Planned first (in the order they were planned), then the rest A-Z.
        ordered = [key for key in slots if key in names] + sorted(
            (key for key in names if key not in slots), key=lambda k: names[k].lower()
        )
        for key in ordered:
            label = names[key] + ("   ● running" if key in running else "")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if key in slots else Qt.CheckState.Unchecked)
            if key in running:
                item.setForeground(QColor(ACCENT_TEXT))
            lst.addItem(item)
            if key == current:
                lst.setCurrentItem(item)
        lst.blockSignals(False)
        self._filter_layout_accounts(self._layout_account_filter.text())

    def _filter_layout_accounts(self, text: str) -> None:
        needle = (text or "").strip().lower()
        lst = self._layout_accounts_list
        for row in range(lst.count()):
            item = lst.item(row)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    def _on_layout_account_toggled(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if not key:
            return
        slots = dict(self._layout_settings().slots)
        if item.checkState() == Qt.CheckState.Checked:
            if key in slots:
                return
            spot = None
            for client in self._latest_clients:
                hwnd = int(client.get("hwnd") or 0)
                if client_layout_mod.slot_key(client.get("username")) == key and hwnd:
                    if client_layout_mod.window_state(hwnd) == "normal":
                        spot = list(window_grid_mod.frame_rect(hwnd))
            slots[key] = spot or self._layout_free_spot(slots)
        else:
            slots.pop(key, None)
        self._save_layout_slots(slots, apply=False)
        self._layout_map.select(key if key in slots else "")

    def _on_layout_account_current(self, current, _previous) -> None:
        if current is None:
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        if key and self._layout_map.rect_of(key) is not None:
            self._layout_map.select(key)

    def _on_layout_selection(self, key: str) -> None:
        spins = getattr(self, "_layout_edit_spins", None)
        if not spins:
            return
        if any(spin.hasFocus() for spin in spins) and key == getattr(self, "_layout_edit_key", None):
            return
        self._layout_edit_key = key
        slots = self._layout_settings().slots
        rect = slots.get(key) if key else None
        for spin, value in zip(spins, rect or (0, 0, 0, 0)):
            spin.blockSignals(True)
            spin.setEnabled(rect is not None)
            if rect is None:
                spin.lineEdit().clear()
            elif spin.value() != int(value) or not spin.text():
                spin.setValue(int(value))
            spin.blockSignals(False)
        if rect is None:
            title = "Select a planned spot to size it exactly"
        else:
            title = self._layout_account_names().get(key, key)
        if self._layout_edit_title.text() != title:
            self._layout_edit_title.setText(title)

    def _on_layout_edit_spins(self) -> None:
        key = self._layout_map.selected()
        slots = dict(self._layout_settings().slots)
        if not key or key not in slots:
            return
        rect = [spin.value() for spin in self._layout_edit_spins]
        if rect != list(slots[key]):
            slots[key] = rect
            self._save_layout_slots(slots)

    def _on_layout_slot_moved(self, key: str, rect: tuple) -> None:
        slots = dict(self._layout_settings().slots)
        slots[key] = list(rect)
        self._save_layout_slots(slots, apply=False)

    def _on_layout_slot_removed(self, key: str) -> None:
        slots = dict(self._layout_settings().slots)
        if slots.pop(key, None) is not None:
            self._layout_map.select("")
            self._save_layout_slots(slots, apply=False)

    def _layout_arrange_grid(self) -> None:
        settings = self._layout_settings()
        keys = list(settings.slots)
        if not keys:
            QMessageBox.information(self, "Arrange as Grid", "Tick the accounts to plan first.")
            return
        if settings.order == "name":
            keys.sort()
        rects = self._layout_grid_rects(len(keys), settings)
        self._save_layout_slots({key: list(rect) for key, rect in zip(keys, rects)})

    def _layout_same_size(self) -> None:
        key = self._layout_map.selected()
        slots = dict(self._layout_settings().slots)
        if key not in slots:
            QMessageBox.information(self, "Same Size", "Select a planned spot on the map first.")
            return
        width, height = slots[key][2], slots[key][3]
        self._save_layout_slots({k: [r[0], r[1], width, height] for k, r in slots.items()})

    def _on_layout_map_moved(self, hwnd: int, name: str, rect: tuple) -> None:
        settings = self._layout_settings()
        signed_in = any(
            int(c.get("hwnd") or 0) == hwnd and c.get("username") for c in self._latest_clients
        )
        if settings.mode in ("auto", "manual") and signed_in:
            slots = dict(settings.slots)
            if settings.mode == "auto":
                # Moving one client by hand means a hand-made layout: keep the others where
                # the grid put them and switch to Manual, or Auto would pull it straight back.
                slots.update(client_layout_mod.capture(self._latest_clients))
                actions.save_ui_setting("client_layout_mode", "manual")
                print("[Layout] A client was moved by hand; the layout is now Manual")
            slots[client_layout_mod.slot_key(name)] = list(rect)
            actions.save_ui_setting("client_layout_slots", slots)
            self._sync_layout_controls()
        elif settings.mode != "off":
            # No account to keep a spot for yet: don't pull it straight back.
            self._layout_engine.pause(10)

        def _move():
            try:
                window_grid_mod.place_frame(hwnd, rect)
            except Exception as exc:
                print(f"[Layout] Couldn't move that client: {exc}")

        threading.Thread(target=_move, daemon=True, name="layout-map-move").start()
        QTimer.singleShot(350, self._refresh_layout_map)
        QTimer.singleShot(350, self._refresh_client_thumbnails)

    def _layout_save_spots(self) -> None:
        spots = client_layout_mod.capture(self._latest_clients)
        if not spots:
            QMessageBox.information(
                self, "Use Running",
                "No signed-in client window to take a spot from. Restore minimized clients first;\n"
                "maximized ones are skipped too.",
            )
            return
        slots = dict(self._layout_settings().slots)
        slots.update(spots)
        print(f"[Layout] Saved spots for {len(spots)} account(s)")
        self._save_layout_slots(slots, apply=False)

    def _layout_forget_spots(self) -> None:
        if not self._layout_settings().slots:
            return
        if QMessageBox.question(
            self, "Clear All", "Forget every planned spot?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self._layout_map.select("")
        self._save_layout_slots({}, apply=False)

    def _relayout_client_cards(self, force: bool = False) -> None:
        """Sorts and filters the cards by the view, and lays them out in as many columns as
        fit. Only moves widgets when the order, the filter or the column count changed."""
        if not hasattr(self, "_clients_grid"):
            return
        view = self._clients_view
        query = self._clients_search.text()
        snapshots = [card.snapshot for card in self._client_cards.values() if card.snapshot]
        ordered = client_view_mod.sort_clients(snapshots, view["sort"])
        shown = [
            (s["pid"], s["create_time"]) for s in ordered
            if client_view_mod.matches(s, self._game_names.get(str(s.get("place_id") or ""), ""),
                                       query, self._clients_filter)
        ]
        spacing = self._clients_grid.spacing()
        card_width = client_view_mod.SIZES[view["size"]][0] + 16 + spacing
        columns = max(1, (self._clients_viewport.width() + spacing) // card_width)
        signature = (tuple(shown), columns, view["size"])
        if force or signature != self._client_layout_sig:
            self._client_layout_sig = signature
            for card in self._client_cards.values():
                self._clients_grid.removeWidget(card)
            shown_set = set(shown)
            for key, card in self._client_cards.items():
                card.setVisible(key in shown_set)
            for index, key in enumerate(shown):
                self._clients_grid.addWidget(self._client_cards[key], index // columns, index % columns)
        if not self._client_cards:
            self._clients_empty_lbl.setText(
                "Running Roblox clients show up here with a live picture, their game, "
                "uptime and what they use.\nRight-click a client (or its ⋯) to focus it, "
                "shrink it, limit it or close it; double-click to bring it to the front."
            )
        else:
            self._clients_empty_lbl.setText("No client matches. Clear the search or pick All.")
        self._clients_empty_lbl.setVisible(not shown)
        QTimer.singleShot(0, self._refresh_client_thumbnails)

    def _set_clients_filter(self, key: str) -> None:
        self._clients_filter = key
        self._clients_filter_btns[key].setChecked(True)
        self._relayout_client_cards()

    def _customize_clients(self) -> None:
        colors = {"text": TEXT, "muted": MUTED, "faint": FAINT, "line": LINE, "line_strong": LINE_STRONG,
                  "input": INPUT, "accent": FG_ACCENT, "accent_soft": ACCENT_SOFT}

        def _apply(view: dict) -> None:
            self._clients_view = view
            actions.save_ui_setting("clients_view", view)
            self._on_clients_update(self._latest_clients)

        # The live pictures sit above every widget, the dialog too: out of the way meanwhile.
        self._hide_client_thumbnails()
        client_view_mod.CustomizeDialog(self._clients_view, _apply, colors, self).exec()
        self._relayout_client_cards(force=True)

    def _refresh_client_thumbnails(self) -> None:
        cards = getattr(self, "_client_cards", {})
        if not cards:
            return
        previews_on = self._clients_view["show"]["pictures"]
        viewport = getattr(self, "_clients_viewport", None)
        for card in cards.values():
            hwnd = int(card.snapshot.get("hwnd") or 0)
            window = card.window()
            reason = ""
            if not previews_on:
                reason = "Previews off"
            elif not hwnd or not win32gui.IsWindow(hwnd):
                reason = "No window yet"
            elif win32gui.IsIconic(hwnd):
                reason = "Minimized"
            elif not win32gui.IsWindowVisible(hwnd):
                reason = "Hidden"
            visible = card.isVisible() and window is not None and not window.isMinimized()
            if visible and viewport is not None:
                top_left = card.preview.mapTo(viewport, QPoint(0, 0))
                inside = QRect(top_left, card.preview.size())
                visible = viewport.rect().contains(inside)
            if reason or not visible:
                card.thumbnail.hide()
                card.set_placeholder(reason)
                continue
            rect = card.preview_rect()
            if rect and card.thumbnail.bind(int(window.winId()), hwnd):
                card.set_placeholder("")
                card.thumbnail.show(*rect)
            else:
                card.set_placeholder("No picture")

    def _hide_client_thumbnails(self) -> None:
        for card in getattr(self, "_client_cards", {}).values():
            card.thumbnail.release()

    def _client_snapshot(self, key) -> dict:
        card = self._client_cards.get(key)
        if card is not None:
            return card.snapshot
        return next(
            (c for c in self._latest_clients if (c["pid"], c["create_time"]) == tuple(key)), {}
        )

    def _focus_client(self, key) -> None:
        hwnd = int(self._client_snapshot(key).get("hwnd") or 0)
        if not hwnd:
            return
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        threading.Thread(target=actions._focus_afk_window, args=(hwnd,), daemon=True).start()

    def _on_client_menu(self, key, global_pos) -> None:
        snapshot = self._client_snapshot(key)
        if not snapshot:
            return
        hwnd = int(snapshot.get("hwnd") or 0)
        username = snapshot.get("username") or ""
        manual = client_limits_mod.manual_of(key)
        applied = client_limits_mod.applied_of(key)
        menu = QMenu(self)
        menu.addAction("Bring to Front", lambda: self._focus_client(key))
        if hwnd:
            menu.addAction("Minimize", lambda: window_operations_mod.show_window_async(hwnd, win32con.SW_MINIMIZE))
            menu.addAction("Restore", lambda: window_operations_mod.show_window_async(hwnd, win32con.SW_RESTORE))
            if hwnd in self._micro_placements:
                menu.addAction("Back to Normal Size", lambda: self._unmicro_client(hwnd))
            else:
                menu.addAction("Small Window (320×240)", lambda: self._micro_client(hwnd))
        menu.addSeparator()
        cpu_menu = menu.addMenu("CPU Limit")
        current_cap = manual.get("cpu_cap", None)
        auto = cpu_menu.addAction("Automatic (background limits)")
        auto.setCheckable(True)
        auto.setChecked(current_cap is None)
        auto.triggered.connect(lambda: client_limits_mod.set_manual(key, cpu_cap=None))
        for percent in (0, 5, 10, 25, 50):
            action = cpu_menu.addAction("No limit" if percent == 0 else f"{percent}% of the CPU")
            action.setCheckable(True)
            action.setChecked(current_cap == percent)
            action.triggered.connect(lambda _=False, p=percent: client_limits_mod.set_manual(key, cpu_cap=p))
        eco = menu.addAction("Efficiency Mode")
        eco.setCheckable(True)
        eco.setChecked(bool(applied.get("efficiency")))
        eco.setToolTip("Lower priority and Windows' EcoQoS: less power and heat for a background client")
        eco.triggered.connect(lambda on: client_limits_mod.set_manual(key, efficiency=bool(on)))
        menu.addAction("Trim Memory Now", lambda: self._trim_client(key))
        servers = client_history_mod.recent_servers(username) if username else []
        if servers:
            recent = menu.addMenu("Send to a Recent Server")
            for row in servers[:8]:
                place = row.get("place_id", "")
                name = self._game_names.get(place) or f"Place {place}"
                ago = _short_duration(time.time() - float(row.get("at", 0)))
                recent.addAction(
                    f"{name}  ·  {row['job_id'][:8]}  ·  {ago} ago",
                    lambda p=place, j=row["job_id"]: self._send_to_server(username, p, j),
                )
        menu.addSeparator()
        menu.addAction("Close Client", lambda: self._close_client(key, username))
        menu.exec(global_pos)

    def _micro_client(self, hwnd: int) -> None:
        try:
            placement = win32gui.GetWindowPlacement(hwnd)
            left, top, _right, _bottom = win32gui.GetWindowRect(hwnd)
            self._micro_placements[hwnd] = placement
            window_grid_mod._place_window(hwnd, left + 7, top, 320, 240)
        except Exception as exc:
            print(f"[WARNING] Couldn't shrink that client: {exc}")

    def _unmicro_client(self, hwnd: int) -> None:
        placement = self._micro_placements.pop(hwnd, None)
        if placement is not None:
            try:
                win32gui.SetWindowPlacement(hwnd, placement)
            except Exception as exc:
                print(f"[WARNING] Couldn't restore that client's size: {exc}")

    def _trim_client(self, key) -> None:
        before = self._client_snapshot(key).get("rss_mb", 0)
        if client_limits_mod.trim(key):
            print(f"[INFO] Trimmed a client's memory ({before:.0f} MB in use before)")

    def _send_to_server(self, username: str, place_id: str, job_id: str) -> None:
        if not self._confirm_launch("Join a Recent Server", [username]):
            return
        actions.join_job_id(self.manager, [username], place_id, job_id, on_done=self._emit_launch_done)

    def _close_client(self, key, username: str) -> None:
        name = username or f"PID {key[0]}"
        if QMessageBox.question(
            self, "Close Client", f"Close the Roblox client for {name}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        tracker = client_tracker_mod.get_tracker(self.manager)
        threading.Thread(target=tracker.close, args=(tuple(key),), daemon=True, name="close-client").start()

    def _on_clients_tile(self) -> None:
        if self._layout_settings().mode != "off":
            self._layout_tick(force=True)
            return
        settings = actions.load_ui_settings()
        result = window_grid_mod.tile_roblox_windows(
            int(settings.get("window_grid_max_width", 0) or 0),
            int(settings.get("window_grid_max_height", 0) or 0),
        )
        if not result:
            self._show_operation_error(result)
        QTimer.singleShot(300, self._refresh_client_thumbnails)

    def _show_all_clients(self, command: int) -> None:
        for client in self._latest_clients:
            hwnd = int(client.get("hwnd") or 0)
            if hwnd:
                window_operations_mod.show_window_async(hwnd, command)
        QTimer.singleShot(400, self._refresh_client_thumbnails)

    def _stop_everything(self, confirm: bool = False) -> None:
        """Stop All / the panic hotkey: auto-rejoin stops, then every Roblox client ends."""
        if confirm and QMessageBox.question(
            self, "Stop All",
            "End every Roblox client and stop auto-rejoin for all accounts?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        for worker in list(self._ar_workers.values()):
            worker.stop(join_timeout=0.2)
        self._ar_workers.clear()
        outage_mod.reset()
        if self._ar_list is not None:
            self._ar_refresh_list()
        tracker = client_tracker_mod.get_tracker(self.manager)

        def _close_all():
            closed = tracker.close_all()
            print(f"[INFO] Stop All: auto-rejoin stopped, {closed} client(s) closed")

        threading.Thread(target=_close_all, daemon=True, name="stop-all").start()

    def _apply_panic_hotkey(self) -> None:
        if self._panic_hotkey_hwnd:
            window_grid_mod.unregister_hotkey(self._panic_hotkey_hwnd, window_grid_mod.PANIC_HOTKEY_ID)
            self._panic_hotkey_hwnd = 0
        settings = actions.load_ui_settings()
        if not settings.get("panic_hotkey_enabled", False):
            return
        sequence = str(settings.get("panic_hotkey", "Ctrl+Alt+End") or "Ctrl+Alt+End")
        hwnd = int(self.winId())
        result = window_grid_mod.register_hotkey(hwnd, sequence, window_grid_mod.PANIC_HOTKEY_ID)
        if result:
            self._panic_hotkey_hwnd = hwnd
            print(f"[INFO] Stop All hotkey: {sequence}")
        else:
            print(f"[WARNING] Stop All hotkey {sequence} couldn't be set: {result.message}")

    def _show_crash_history(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Crash History")
        dialog.resize(720, 420)
        lay = QVBoxLayout(dialog)
        tree = QTreeWidget()
        tree.setHeaderLabels(["When", "Account", "What", "Reason", "Ran for"])
        tree.setRootIsDecorated(False)
        for row in client_history_mod.crashes():
            when = time.strftime("%d %b %H:%M", time.localtime(row.get("at", 0)))
            tree.addTopLevelItem(QTreeWidgetItem([
                when, row.get("account") or "?", row.get("kind", ""),
                row.get("reason", ""), _short_duration(row.get("uptime", 0)),
            ]))
        for column, width in enumerate((110, 140, 100, 260)):
            tree.setColumnWidth(column, width)
        lay.addWidget(tree, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(lambda: (client_history_mod.clear_crashes(), tree.clear()))
        buttons.addWidget(clear_btn)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dialog.accept)
        buttons.addWidget(close_btn)
        lay.addLayout(buttons)
        dialog.exec()
        dialog.deleteLater()   # its own lambdas keep it alive otherwise

    # Settings helpers for the Performance / Recovery / Automation pages
    def _pick_accounts(self, key: str, title: str, note: str, label_attr: str) -> None:
        """A checklist of every account, saved as the list in ui setting `key`."""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(360, 420)
        lay = QVBoxLayout(dialog)
        hint = QLabel(note)
        hint.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        lay.addWidget(hint)
        chosen = set(actions.get_ui_setting(key, []) or [])
        listing = QListWidget()
        for username in sorted(self.manager.accounts, key=str.lower):
            item = QListWidgetItem(username)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if username in chosen else Qt.CheckState.Unchecked)
            listing.addItem(item)
        lay.addWidget(listing, 1)
        save = QPushButton("Save")
        save.setObjectName("primary")
        save.clicked.connect(dialog.accept)
        lay.addWidget(save)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            picked = [
                listing.item(i).text() for i in range(listing.count())
                if listing.item(i).checkState() == Qt.CheckState.Checked
            ]
            actions.save_ui_setting(key, picked)
            label = getattr(self, label_attr, None)
            if label is not None:
                label.setText(self._accounts_text(key))

    @staticmethod
    def _accounts_text(key: str) -> str:
        picked = actions.get_ui_setting(key, []) or []
        return ", ".join(picked) if picked else "None"

    def _choose_main_accounts(self) -> None:
        self._pick_accounts(
            "full_quality_accounts", "Main Accounts",
            "Main accounts keep your own Roblox graphics and are never limited\n"
            "or restarted in the background. Tick the accounts you play on yourself.",
            "_main_accounts_lbl",
        )

    def _choose_never_restart(self) -> None:
        self._pick_accounts(
            "memory_recycler_never", "Never Restart",
            "The memory recycler never restarts these accounts' clients.\n"
            "Main accounts are always left alone too.",
            "_never_restart_lbl",
        )

    def _on_free_resize_toggled(self, enabled: bool) -> None:
        if enabled:
            free_resize_mod.get().start()
        else:
            free_resize_mod.get().stop()

    def _on_bandwidth_apply(self) -> None:
        kbps = self._bandwidth_spin.value()

        def _apply():
            result = bandwidth_mod.apply(kbps)
            print(f"[{'INFO' if result else 'ERROR'}] Bandwidth: {result.message or f'{kbps} kbit/s for all Roblox clients'}")

        threading.Thread(target=_apply, daemon=True, name="bandwidth").start()

    def _on_bandwidth_clear(self) -> None:
        threading.Thread(
            target=lambda: print(f"[INFO] Bandwidth limit {'removed' if bandwidth_mod.clear() else 'not removed'}"),
            daemon=True, name="bandwidth",
        ).start()

    def _on_profile_copy(self) -> None:
        QApplication.clipboard().setText(perf_profiles_mod.to_code())
        print("[INFO] Performance profile code copied")

    def _on_profile_import(self) -> None:
        code, ok = QInputDialog.getMultiLineText(self, "Import Performance Profile", "Paste a share code:")
        if ok and code.strip():
            self._apply_profile_text(code)

    def _on_profile_export_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Performance Profile", "night-manager-performance.json", "JSON (*.json)")
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(perf_profiles_mod.current(), handle, indent=2)

    def _on_profile_import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Import Performance Profile", "", "JSON (*.json)")
        if path:
            with open(path, "r", encoding="utf-8") as handle:
                self._apply_profile_text(handle.read(8192))

    def _apply_profile_text(self, text: str) -> None:
        try:
            profile = perf_profiles_mod.from_code(text)
        except (ValueError, json.JSONDecodeError) as exc:
            _show_error(self, "Profile Not Imported", str(exc))
            return
        diff = perf_profiles_mod.changes(profile)
        if not diff:
            _show_info(self, "Nothing to Change", "Your performance settings already match that profile.")
            return
        lines = "\n".join(f"• {label}: {before} → {after}" for label, before, after in diff)
        if QMessageBox.question(
            self, "Apply Performance Profile", f"This changes:\n\n{lines}\n\nApply it?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            perf_profiles_mod.apply(profile)
            self._on_free_resize_toggled(bool(actions.get_ui_setting("free_resize_enabled", False)))
            _show_info(self, "Profile Applied", "Reopen Settings to see the new values.")

    def _start_roblox_update_check(self) -> None:
        launcher = str(actions.get_ui_setting("roblox_launcher", "default") or "default")

        def _check():
            result = roblox_update_mod.check(launcher)
            payload = {"ok": bool(result), "message": result.message, **(result.data or {})}
            if result and not result.data.get("current") and not result.data.get("managed") and result.data.get("installed"):
                print(f"[INFO] A Roblox update is out ({result.data.get('latest')}); install it from Settings > Performance")
            self._bridge.roblox_update_status.emit(payload)

        threading.Thread(target=_check, daemon=True, name="roblox-version-check").start()

    def _on_roblox_update_status(self, status: dict) -> None:
        self._roblox_update_state = status
        if not hasattr(self, "_roblox_update_lbl"):
            return
        if status.get("installing"):
            text = status.get("message", "")
        elif not status.get("ok"):
            text = status.get("message") or "Roblox's version couldn't be checked."
        elif status.get("managed"):
            text = f"Latest Roblox: {status.get('latest')}. Your launcher brings its own Roblox and updates it."
        elif not status.get("installed"):
            text = f"Latest Roblox: {status.get('latest')}. Roblox isn't installed in its usual folder."
        elif status.get("current"):
            text = f"Roblox is up to date ({status.get('latest')})."
        else:
            text = f"A Roblox update is out: {status.get('latest')}."
        self._roblox_update_lbl.setText(text)
        self._roblox_update_btn.setEnabled(
            bool(status.get("ok")) and not status.get("current") and not status.get("managed")
            and not status.get("installing")
        )

    def _on_roblox_update_install(self) -> None:
        state = getattr(self, "_roblox_update_state", {}) or {}
        upload = state.get("upload", "")
        if not upload:
            return

        def _install():
            report = lambda text: self._bridge.roblox_update_status.emit({**state, "installing": True, "message": text})
            result = roblox_update_mod.install(upload, report)
            print(f"[{'SUCCESS' if result else 'ERROR'}] {result.message}")
            self._start_roblox_update_check()

        threading.Thread(target=_install, daemon=True, name="roblox-install").start()

    def _on_backup_export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Export Accounts Backup", f"night-manager-accounts{backup_mod.EXTENSION}",
            f"NIGHT MANAGER backup (*{backup_mod.EXTENSION})",
        )
        if not path:
            return
        password, ok = QInputDialog.getText(
            self, "Backup Password",
            "Choose a password for this backup (8+ characters).\nAnyone with the file and the password gets these accounts.",
            QLineEdit.EchoMode.Password,
        )
        if not ok:
            return
        again, ok = QInputDialog.getText(self, "Backup Password", "Type it again:", QLineEdit.EchoMode.Password)
        if not ok or again != password:
            _show_error(self, "Backup Not Saved", "The passwords didn't match.")
            return
        with self.manager._accounts_lock:
            accounts = {name: dict(data) for name, data in self.manager.accounts.items()}
        result = backup_mod.export(path, accounts, password)
        if result:
            _show_info(self, "Backup Saved", result.message)
        else:
            self._show_operation_error(result)

    def _on_backup_import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Import Accounts Backup", "", f"NIGHT MANAGER backup (*{backup_mod.EXTENSION})",
        )
        if not path:
            return
        password, ok = QInputDialog.getText(self, "Backup Password", "This backup's password:", QLineEdit.EchoMode.Password)
        if not ok:
            return
        result = backup_mod.read(path, password)
        if not result:
            self._show_operation_error(result)
            return
        accounts = result.data
        existing = [name for name in accounts if name in self.manager.accounts]
        replace = False
        if existing:
            answer = QMessageBox.question(
                self, "Accounts Already Here",
                f"{len(existing)} of the {len(accounts)} accounts are already saved.\n\n"
                "Replace them with the backup's copies? (No keeps yours.)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return
            replace = answer == QMessageBox.StandardButton.Yes
        added, skipped = backup_mod.merge(self.manager, accounts, replace=replace)
        self._refresh_account_list()
        _show_info(self, "Backup Imported", f"Added {added} account(s); kept {skipped} you already had.")

    def _on_auto_shutdown_set(self) -> None:
        at = self._auto_shutdown_time.time()
        now = time.localtime()
        target = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, at.hour(), at.minute(), 0, 0, 0, -1))
        if target <= time.time():
            target += 24 * 3600
        actions.save_ui_setting("auto_shutdown_at", target)
        self._update_auto_shutdown_status()
        print(f"[INFO] Auto-shutdown set for {time.strftime('%a %H:%M', time.localtime(target))}")

    def _on_auto_shutdown_cancel(self) -> None:
        actions.save_ui_setting("auto_shutdown_at", 0)
        self._update_auto_shutdown_status()
        print("[INFO] Auto-shutdown cancelled")

    def _update_auto_shutdown_status(self) -> None:
        at = float(actions.get_ui_setting("auto_shutdown_at", 0) or 0)
        what = "Close clients" if actions.get_ui_setting("auto_shutdown_clients_only", False) else "Shut down"
        self._auto_shutdown_status.setText(
            f"{what} at {time.strftime('%a %H:%M', time.localtime(at))}" if at else "Off"
        )

    def _run_auto_shutdown(self) -> None:
        if actions.get_ui_setting("auto_shutdown_clients_only", False):
            print("[INFO] Set time reached: closing every client and stopping Auto-Rejoin")
            activity_log_mod.record("closed_all", "", "at the set time")
            self._stop_everything(confirm=False)
            return
        print("[WARNING] Auto-shutdown: closing every client; the PC shuts down in 60 s (run 'shutdown /a' to stop it)")
        self._stop_everything(confirm=False)
        subprocess.Popen(
            ["shutdown", "/s", "/t", "60", "/c", "NIGHT MANAGER auto-shutdown"],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    # Charts tab
    def _build_games_pane(self) -> QWidget:
        """Discover (Roblox charts and game search) and Servers, sharing the game footer.
        Both join with the accounts selected in the list on the left."""
        pane = QWidget()
        pane.setStyleSheet(".QWidget { background: transparent; }")
        pane_lay = QVBoxLayout(pane)
        pane_lay.setContentsMargins(0, 0, 0, 0)
        pane_lay.setSpacing(10)
        self._games_tab = "discover"

        discover = QWidget()
        discover.setStyleSheet(".QWidget { background: transparent; }")
        lay = QVBoxLayout(discover)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        self._chart_title_lbl = QLabel("Games")
        self._chart_title_lbl.setObjectName("sectionTitle")
        header.addWidget(self._chart_title_lbl)
        self._chart_count_lbl = QLabel("0")
        self._chart_count_lbl.setObjectName("countChip")
        header.addWidget(self._chart_count_lbl)
        header.addStretch(1)
        self._chart_status_lbl = QLabel("")
        self._chart_status_lbl.setObjectName("fieldLabel")
        header.addWidget(self._chart_status_lbl)
        lay.addLayout(header)

        controls = QHBoxLayout()
        controls.setSpacing(6)
        self._chart_sort_combo = QComboBox()
        self._chart_sort_combo.setMinimumWidth(120)
        self._chart_sort_combo.setToolTip("Which Roblox chart to show")
        self._chart_sort_combo.currentIndexChanged.connect(self._on_chart_sort_changed)
        controls.addWidget(self._chart_sort_combo, 2)

        self._chart_search = QLineEdit()
        self._chart_search.setObjectName("searchField")
        self._chart_search.setPlaceholderText("Search games or a Place ID")
        self._chart_search.setToolTip("Type a game name, or paste a Place ID or a roblox.com/games link")
        self._chart_search.setClearButtonEnabled(True)
        self._chart_search.addAction(_svg_icon("search", MUTED), QLineEdit.ActionPosition.LeadingPosition)
        self._chart_search.textChanged.connect(lambda _text: self._chart_search_timer.start())
        self._chart_search.returnPressed.connect(self._run_chart_search)
        controls.addWidget(self._chart_search, 3)

        refresh_btn = QPushButton()
        refresh_btn.setObjectName("ghost")
        refresh_btn.setIcon(_svg_icon("refresh", MUTED, size=14))
        refresh_btn.setFixedWidth(36)
        refresh_btn.setToolTip("Reload from Roblox")
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.clicked.connect(self._on_chart_refresh)
        controls.addWidget(refresh_btn)
        lay.addLayout(controls)

        self._chart_search_timer = QTimer(self)
        self._chart_search_timer.setSingleShot(True)
        self._chart_search_timer.setInterval(450)
        self._chart_search_timer.timeout.connect(self._run_chart_search)
        self._chart_repaint_timer = QTimer(self)
        self._chart_repaint_timer.setSingleShot(True)
        self._chart_repaint_timer.setInterval(60)
        self._chart_repaint_timer.timeout.connect(lambda: self._chart_list.viewport().update())

        self._chart_list = QListWidget()
        self._chart_list.setObjectName("chartList")
        self._chart_list.setItemDelegate(_ChartGameDelegate(self._chart_small_icon, self._chart_list))
        self._chart_list.setMouseTracking(True)
        self._chart_list.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._chart_list.setUniformItemSizes(True)
        self._chart_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._chart_list.verticalScrollBar().setSingleStep(18)
        self._chart_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._chart_list.customContextMenuRequested.connect(self._on_chart_context_menu)
        self._chart_list.currentItemChanged.connect(self._on_chart_item_changed)
        self._chart_list.itemDoubleClicked.connect(lambda _item: self._on_charts_join())
        self._chart_columns = _ListColumns(self._chart_list, 280, self)
        lay.addWidget(self._chart_list, 1)
        self._games_servers = ServersPage(
            place_text=lambda: str((self._charts_game or {}).get("place_id", "")),
            selected=self._chart_checked_usernames,
            cookie_for=self._cookie_of_first,
            join=self._join_server,
            game_name=self._game_name_async,
        )
        self._games_stack = QStackedWidget()
        self._games_stack.setStyleSheet("QStackedWidget { background: transparent; }")
        self._games_stack.addWidget(discover)
        self._games_stack.addWidget(self._games_servers)
        pane_lay.addWidget(self._games_stack, 1)
        pane_lay.addWidget(self._build_game_footer())
        self._games_servers.server_changed.connect(self._update_chart_join_button)
        self._update_chart_detail()
        return pane

    def _build_game_footer(self) -> QFrame:
        """The picked game under Discover and Servers: what it is, and the ways to play it."""
        footer = QFrame()
        footer.setObjectName("gameFooter")
        footer.setStyleSheet(f"QFrame#gameFooter {{ border: 0; border-top: 1px solid {LINE}; background: transparent; }}")
        lay = QVBoxLayout(footer)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        self._chart_icon_lbl = QLabel()
        self._chart_icon_lbl.setObjectName("chartIcon")
        self._chart_icon_lbl.setFixedSize(52, 52)
        head.addWidget(self._chart_icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(2)
        self._chart_name_lbl = QLabel()
        self._chart_name_lbl.setObjectName("gameName")
        self._chart_name_lbl.setStyleSheet("font-size: 13px;")
        self._chart_name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self._chart_name_lbl)
        self._chart_meta_lbl = QLabel()
        self._chart_meta_lbl.setObjectName("fieldLabel")
        self._chart_meta_lbl.setWordWrap(True)
        names.addWidget(self._chart_meta_lbl)
        names.addStretch(1)
        head.addLayout(names, 1)
        self._chart_copy_btn = QPushButton()
        self._chart_copy_btn.setObjectName("ghost")
        self._chart_copy_btn.setIcon(_svg_icon("copy", MUTED, size=13))
        self._chart_copy_btn.setFixedSize(30, 26)
        self._chart_copy_btn.setStyleSheet("min-height: 24px; padding: 0;")
        self._chart_copy_btn.setToolTip("Copy Place ID")
        self._chart_copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chart_copy_btn.clicked.connect(self._on_chart_copy_place_id)
        head.addWidget(self._chart_copy_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(head)

        join_row = QHBoxLayout()
        join_row.setSpacing(6)
        self._chart_join_btn = QPushButton("  Join Game")
        self._chart_join_btn.setObjectName("primary")
        self._chart_join_btn.setIcon(_svg_icon("play", INK, size=14))
        self._chart_join_btn.setMinimumHeight(36)
        self._chart_join_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chart_join_btn.clicked.connect(self._on_charts_join)
        join_row.addWidget(self._chart_join_btn, 1)
        self._chart_servers_btn = QPushButton("  Servers")
        self._chart_servers_btn.setObjectName("ghost")
        self._chart_servers_btn.setIcon(_svg_icon("search", MUTED, size=14))
        self._chart_servers_btn.setMinimumHeight(36)
        self._chart_servers_btn.setToolTip("This game's public servers: players, room, ping and FPS")
        self._chart_servers_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._chart_servers_btn.clicked.connect(
            lambda: self._show_games_tab("discover" if self._games_tab == "servers" else "servers")
        )
        join_row.addWidget(self._chart_servers_btn)
        lay.addLayout(join_row)

        quick = QHBoxLayout()
        quick.setSpacing(6)
        self._chart_action_btns: list[QPushButton] = []
        for label, icon_name, tip, slot in (
            ("Play box", "accounts", "Put this game in the Play box", self._on_chart_use_in_launch),
            ("Favorite", "star", "Save this game to the Place ID favorites", self._on_chart_add_favorite),
            ("Roblox", "external", "Open the game page on roblox.com", self._on_chart_open_web),
        ):
            btn = QPushButton(f" {label}")
            btn.setObjectName("ghost")
            btn.setIcon(_svg_icon(icon_name, MUTED, size=14))
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(slot)
            quick.addWidget(btn, 1)
            self._chart_action_btns.append(btn)
        lay.addLayout(quick)
        return footer

    def _charts_on_shown(self) -> None:
        self._update_chart_join_button()
        stale = time.time() - self._charts_loaded_at > 5 * 60
        if (not self._charts_sorts or stale) and not self._charts_loading_sorts:
            self._charts_load()

    def _charts_load(self, force: bool = False) -> None:
        self._charts_request += 1
        request = self._charts_request
        self._charts_loading_sorts = True
        self._chart_status_lbl.setText("Loading charts...")

        def _worker():
            result = charts_mod.fetch_sorts(force=force)
            self._bridge.charts_loaded.emit({"request": request, "kind": "sorts", "result": result})

        threading.Thread(target=_worker, daemon=True, name="charts-load").start()

    def _run_chart_search(self) -> None:
        self._chart_search_timer.stop()
        self._charts_search_request += 1
        request = self._charts_search_request
        query = self._chart_search.text().strip()
        if not query:
            self._chart_status_lbl.setText("")
            self._show_current_chart()
            return
        self._chart_status_lbl.setText("Searching...")

        def _worker():
            result = charts_mod.search_games(query)
            self._bridge.charts_loaded.emit({
                "request": request, "kind": "search", "query": query, "result": result,
            })

        threading.Thread(target=_worker, daemon=True, name="charts-search").start()

    def _on_charts_loaded(self, payload: dict) -> None:
        if payload.get("kind") == "sorts":
            if payload.get("request") != self._charts_request:
                return
            self._charts_loading_sorts = False
        elif payload.get("request") != self._charts_search_request:
            return
        result: OperationResult = payload["result"]
        if not result:
            self._chart_status_lbl.setText("")
            print(f"[Charts] {result.message} {result.detail}".strip())
            if payload["kind"] == "sorts" and self._charts_sorts:
                self._chart_status_lbl.setText("Showing the last loaded charts")
                return
            self._show_chart_games([], result.message)
            return

        self._chart_status_lbl.setText("")
        if payload["kind"] == "search":
            self._chart_title_lbl.setText(f'Results for "{payload["query"]}"')
            self._show_chart_games(result.data, "No games matched that search.", ranked=False)
            return

        self._charts_sorts = result.data
        self._charts_loaded_at = time.time()
        wanted = self._chart_sort_combo.currentData() or actions.get_ui_setting("charts_last_sort", "top-trending")
        self._chart_sort_combo.blockSignals(True)
        self._chart_sort_combo.clear()
        for sort in self._charts_sorts:
            self._chart_sort_combo.addItem(sort["name"], sort["id"])
        found = self._chart_sort_combo.findData(wanted)
        self._chart_sort_combo.setCurrentIndex(max(0, found))
        self._chart_sort_combo.blockSignals(False)
        if not self._chart_search.text().strip():
            self._show_current_chart()

    def _show_current_chart(self) -> None:
        sort_id = self._chart_sort_combo.currentData()
        sort = next((s for s in self._charts_sorts if s["id"] == sort_id), None)
        if sort is None:
            if not getattr(self, "_charts_loading_sorts", False):
                self._chart_title_lbl.setText("Games")
                self._show_chart_games([], "Charts are not loaded yet. Press Refresh.")
            return
        self._chart_title_lbl.setText("Games")    # the chart's name is in the box below
        self._show_chart_games(sort["games"], "This chart is empty right now.")

    def _on_chart_sort_changed(self, _index: int) -> None:
        sort_id = self._chart_sort_combo.currentData()
        if sort_id:
            actions.save_ui_setting("charts_last_sort", sort_id)
        if self._chart_search.text():
            self._chart_search.blockSignals(True)
            self._chart_search.clear()
            self._chart_search.blockSignals(False)
            self._chart_search_timer.stop()
            self._charts_search_request += 1 # drop any search still in flight
            self._chart_status_lbl.setText("")
        self._show_current_chart()

    def _on_chart_refresh(self) -> None:
        if self._chart_search.text().strip():
            self._run_chart_search()
        else:
            self._charts_load(force=True)

    def _show_chart_games(self, games: list[dict], empty_text: str, ranked: bool = True) -> None:
        games = [g for g in games if not g.get("sponsored")]
        selected_id = self._charts_game["universe_id"] if self._charts_game else None
        self._chart_list.blockSignals(True)
        self._chart_list.clear()
        self._chart_count_lbl.setText(str(len(games)))
        if not games:
            item = QListWidgetItem(empty_text)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self._chart_list.addItem(item)
        for rank, game in enumerate(games, 1):
            item = QListWidgetItem(game["name"])
            item.setData(Qt.ItemDataRole.UserRole, game)
            item.setData(Qt.ItemDataRole.UserRole + 1, rank if ranked else 0)
            item.setToolTip(f"{game['name']}\nPlace ID {game['place_id']}\nDouble-click to join")
            self._chart_list.addItem(item)
            if game["universe_id"] == selected_id:
                self._chart_list.setCurrentItem(item)
        self._chart_list.blockSignals(False)
        self._chart_list.scrollToTop()
        missing = [g["universe_id"] for g in games if g["universe_id"] not in self._chart_icons]
        if missing:
            charts_mod.fetch_icons_async(missing, self._bridge.chart_icon_ready.emit)

    def _chart_small_icon(self, universe_id: str) -> QPixmap | None:
        icons = self._chart_icons.get(universe_id)
        return icons[0] if icons else None

    def _on_chart_icon_ready(self, universe_id: str, data: bytes) -> None:
        small = _rounded_pixmap(data, _ChartGameDelegate.ICON_SIZE, 9)
        if small.isNull():
            return
        self._chart_icons[universe_id] = (small, _rounded_pixmap(data, 72, 14))
        self._chart_repaint_timer.start()
        if self._charts_game and self._charts_game["universe_id"] == universe_id:
            self._update_chart_detail()

    def _on_chart_item_changed(self, current: QListWidgetItem | None, _previous=None) -> None:
        game = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        if isinstance(game, dict):
            self._charts_game = game
            self._update_chart_detail()
            self._games_on_game_changed()

    def _update_chart_detail(self) -> None:
        game = self._charts_game
        enabled = game is not None
        self._chart_copy_btn.setEnabled(enabled)
        for btn in self._chart_action_btns:
            btn.setEnabled(enabled)
        self._update_chart_join_button()
        if game is None:
            self._chart_icon_lbl.clear()
            self._chart_name_lbl.setText("No game picked")
            self._chart_meta_lbl.setText("Pick one from the chart, or search for it.")
            return
        icons = self._chart_icons.get(game["universe_id"])
        if icons:
            self._chart_icon_lbl.setPixmap(icons[1].scaled(
                52, 52, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self._chart_icon_lbl.clear()
        name = game["name"]
        self._chart_name_lbl.setText(name if len(name) <= 40 else name[:39] + "…")
        self._chart_name_lbl.setToolTip(name)
        rating = charts_mod.rating_percent(game)
        facts = [f"{charts_mod.format_count(game['playing'])} playing"]
        if rating is not None:
            facts.append(f"{rating}% liked")
        facts += [p for p in (game.get("genre"), game.get("maturity")) if p]
        self._chart_meta_lbl.setText("  ·  ".join(facts))
        self._chart_copy_btn.setToolTip(f"Copy Place ID {game['place_id']}")

    def _chart_checked_usernames(self) -> list[str]:
        return self._get_selected_usernames()

    def _update_chart_join_button(self) -> None:
        if not hasattr(self, "_chart_join_btn"):
            return
        count = len(self._chart_checked_usernames())
        if count > 1:
            text = f"  Join with {count} accounts"
        elif count == 1:
            text = "  Join with 1 account"
        else:
            text = "  Select accounts on the left"
        on_servers = getattr(self, "_games_tab", "") == "servers"
        if count and on_servers and hasattr(self, "_games_servers") and self._games_servers.current_job():
            text = f"  Join This Server ({count})"
        self._chart_join_btn.setText(text)
        if hasattr(self, "_chart_servers_btn"):
            self._chart_servers_btn.setText("  Discover" if on_servers else "  Servers")
        self._chart_join_btn.setEnabled(self._charts_game is not None and count > 0)

    def _on_charts_join(self) -> None:
        game = self._charts_game
        if game is None:
            return
        usernames = self._chart_checked_usernames()
        job = self._games_servers.current_job() if getattr(self, "_games_tab", "") == "servers" else ""
        if job:
            self._join_server(usernames, str(game["place_id"]), job)
            return
        if not usernames:
            _show_error(self, "No accounts selected", "Select at least one account in the list on the left.")
            return
        if not self._guard_invalid(usernames):
            return
        if not self._confirm_launch(f"Join {game['name']}", usernames):
            return
        self._dispatch_join_place(usernames, game["place_id"], "", game["place_id"])

    def _on_chart_context_menu(self, pos: QPoint) -> None:
        item = self._chart_list.itemAt(pos)
        if item is None or not isinstance(item.data(Qt.ItemDataRole.UserRole), dict):
            return
        self._chart_list.setCurrentItem(item)
        menu = QMenu(self)
        menu.addAction("Join", self._on_charts_join)
        menu.addAction("Pick a Server", lambda: self._show_games_tab("servers"))
        menu.addAction("Put in the Play box", self._on_chart_use_in_launch)
        menu.addSeparator()
        menu.addAction("Copy Place ID", self._on_chart_copy_place_id)
        menu.addAction("Add to favorites", self._on_chart_add_favorite)
        menu.addAction("Open on Roblox", self._on_chart_open_web)
        menu.exec(self._chart_list.viewport().mapToGlobal(pos))

    def _on_chart_use_in_launch(self) -> None:
        if self._charts_game is None:
            return
        # A private link from another game would send the join to the wrong server
        self._private_server_edit.setCurrentText("")
        self._place_id_edit.setCurrentText(self._charts_game["place_id"])
        self._show_home_pane("play")

    def _on_chart_copy_place_id(self) -> None:
        if self._charts_game is not None:
            QApplication.clipboard().setText(self._charts_game["place_id"])
            self._chart_status_lbl.setText("Place ID copied")

    def _on_chart_add_favorite(self) -> None:
        game = self._charts_game
        if game is None:
            return
        try:
            favorites_mod.add_favorite(game["place_id"], game["name"])
        except OSError as exc:
            _show_error(self, "Favorites", f"Could not save the favorite: {exc}")
            return
        self._refresh_favorites_dropdown()
        self._chart_status_lbl.setText("Saved to favorites")
        print(f"[INFO] Added {game['name']} ({game['place_id']}) to favorites")

    def _on_chart_open_web(self) -> None:
        if self._charts_game is not None:
            webbrowser.open(f"https://www.roblox.com/games/{self._charts_game['place_id']}")

    def _on_join_user(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select at least one account.")
            return

        target_user, ok = QInputDialog.getText(self, "Join User", "Enter the target username to join:")
        if not ok or not target_user.strip():
            return

        if not self._guard_invalid(usernames):
            return

        if not self._confirm_launch("Join User", usernames):
            return

        actions.join_user(
            self.manager,
            usernames,
            target_user.strip(),
            on_done=self._emit_launch_done
        )

    def _on_join_job_id(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select at least one account.")
            return

        place_id = self._place_id_edit.currentText().strip()
        if not place_id:
            _show_error(self, "Missing Info", "Please enter a Place ID first.")
            return

        job_id, ok = QInputDialog.getText(self, "Join by Job ID", "Enter the Job ID (Game ID):")
        if not ok or not job_id.strip():
            return

        if not self._guard_invalid(usernames):
            return

        if not self._confirm_launch("Join by Job ID", usernames):
            return

        actions.join_job_id(
            self.manager,
            usernames,
            place_id,
            job_id.strip(),
            on_done=self._emit_launch_done
        )

    def _on_join_small_server(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select at least one account.")
            return

        place_id = self._place_id_edit.currentText().strip()
        if not place_id:
            _show_error(self, "Missing Info", "Please enter a Place ID first.")
            return

        if not self._guard_invalid(usernames):
            return

        if not self._confirm_launch("Join Small Server", usernames):
            return

        actions.join_small_server(
            self.manager,
            usernames,
            place_id,
            on_done=self._emit_launch_done
        )

    def _on_join_same_server(self, mode: str):
        usernames = self._get_selected_usernames()
        if len(usernames) < 2:
            _show_error(self, "Select Accounts", "Select two or more accounts to put in one server.")
            return
        text = self._place_id_edit.currentText().strip()
        parsed = launch_target_mod.parse(text) if text else {"kind": "Invalid", "reason": launch_target_mod.EMPTY}
        if parsed["kind"] != "Place":
            _show_error(
                self, "Public Game Needed",
                "Same server works with a public game: enter its Place ID or game link.",
            )
            return
        if not self._guard_invalid(usernames):
            return
        if not self._confirm_launch("Join the Same Server", usernames):
            return
        actions.join_same_server(
            self.manager, usernames, str(parsed["place_id"]), mode,
            on_done=self._emit_launch_done,
        )

    # Edit Note
    def _on_edit_note(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select at least one account first.")
            return
        # Use first selected username as the dialog reference
        first = usernames[0]
        current = actions.get_note(self.manager, first) if len(usernames) == 1 else ""
        dlg = _EditNoteDialog(first if len(usernames) == 1 else f"{len(usernames)} accounts", current, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            for u in usernames:
                actions.set_note(self.manager, u, dlg.note_value)
            print(f"[INFO] Note updated for {len(usernames)} account(s)")
            self._refresh_account_list()

    # Launch Roblox Home
    def _on_launch_home(self):
        usernames = self._get_selected_usernames()
        if not usernames:
            _show_error(self, "No selection", "Please select an account first.")
            return
        if not self._guard_invalid(usernames):
            return
        if not self._confirm_launch("Launch Roblox Home", usernames):
            return
        if len(usernames) == 1:
            print(f"[INFO] Launching Roblox Home for {usernames[0]}")
            launch_accounts = usernames[0]
        else:
            print(
                f"[INFO] Launching Roblox Home for {len(usernames)} accounts"
            )
            launch_accounts = usernames
        actions.launch_home(
            self.manager, launch_accounts,
            on_done=self._emit_launch_done,
        )

    def _on_kill_all_roblox(self):
        if not actions.is_roblox_running():
            _show_info(
                self,
                "Roblox Processes",
                "No Roblox processes were found.",
            )
            return

        reply = QMessageBox.question(
            self,
            "Kill Roblox Processes",
            "Close every running Roblox process?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        result = actions.kill_roblox()
        if result:
            _show_info(
                self,
                "Roblox Processes Closed",
                result.message,
            )
        else:
            self._show_operation_error(result)

    def _emit_launch_done(self, success: bool, result):
        if isinstance(result, OperationResult):
            operation_result = result
        elif success:
            operation_result = OperationResult.success(str(result or ""))
        else:
            operation_result = OperationResult.failure(
                "ROBLOX_LAUNCH_FAILED",
                "Roblox Could Not Start",
                str(result or "Roblox could not be launched."),
            )
        self._bridge.launch_done.emit(operation_result)

    def _on_launch_and_refresh(self, result):
        self._refresh_recent_games()
        operation_result = ensure_result(
            result,
            failure_code="ROBLOX_LAUNCH_FAILED",
            failure_title="Roblox Could Not Start",
            failure_message="Roblox could not be launched.",
        )
        if not operation_result:
            self._show_operation_error(operation_result)
        elif operation_result.message:
            self._toast(operation_result.message)

    def _operation_error_message_text(self, result: OperationResult) -> str:
        lines = [
            result.title or "Operation Failed",
            result.message or "The operation could not be completed.",
        ]
        if result.code:
            lines.append(f"Error code: {result.code}")
        if result.detail:
            lines.extend([
                "",
                "Technical details:",
                diagnostics.redact(result.detail),
            ])
        return "\n".join(lines)

    @staticmethod
    def _session_log_copy_text() -> str:
        diagnostics.flush_session_log()
        session_log = diagnostics.get_session_log_path()
        if not session_log:
            return "The session log is unavailable."
        try:
            with open(session_log, "r", encoding="utf-8") as handle:
                return handle.read()
        except Exception as exc:
            return (
                f"Failed to read the session log.\n"
                f"Path: {session_log}\n"
                f"Error: {type(exc).__name__}: {exc}"
            )

    def _show_operation_error(self, result: OperationResult) -> None:
        now = time.monotonic()
        key = f"{result.code}|{result.title}|{result.message}"
        if self._last_operation_error[0] == key and now - self._last_operation_error[1] < 3:
            return
        self._last_operation_error = (key, now)

        dlg = QMessageBox(self)
        dlg.setWindowTitle(result.title or "Operation Failed")
        dlg.setText(result.message or "The operation could not be completed.")
        information = []
        if result.code:
            information.append(f"Error code: {result.code}")
        if result.code == "UNEXPECTED_ERROR":
            information.append(
                f"Session log: {diagnostics.get_session_log_path()}"
            )
        if information:
            dlg.setInformativeText("\n".join(information))
        if result.detail:
            dlg.setDetailedText(diagnostics.redact(result.detail))
        dlg.setIcon(QMessageBox.Icon.Critical)
        dlg.setStandardButtons(QMessageBox.StandardButton.Ok)
        dlg.setDefaultButton(QMessageBox.StandardButton.Ok)
        ok_button = dlg.button(QMessageBox.StandardButton.Ok)
        if ok_button:
            dlg.setEscapeButton(ok_button)

        error_text = self._operation_error_message_text(result)
        copy_error_button = dlg.addButton(
            "Copy Error Message",
            QMessageBox.ButtonRole.ActionRole,
        )
        copy_error_button.clicked.disconnect()
        copy_error_button.clicked.connect(
            lambda: QApplication.clipboard().setText(error_text)
        )

        copy_log_button = dlg.addButton(
            "Copy Full Log",
            QMessageBox.ButtonRole.ActionRole,
        )
        copy_log_button.clicked.disconnect()
        copy_log_button.clicked.connect(
            lambda: QApplication.clipboard().setText(
                self._session_log_copy_text()
            )
        )
        dlg.setStyleSheet(f"QMessageBox {{ background: {BG}; color: {TEXT}; }}")
        dlg.exec()

    # Right-click context menu on account list
    def _on_account_context_menu(self, pos):
        item = self._account_list.itemAt(pos)
        if item is None:
            return
        username = item.data(Qt.ItemDataRole.UserRole)
        if not username:
            return

        if username not in self._get_selected_usernames():
            self._account_list.setCurrentItem(item)

        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: {PANEL}; border: 1px solid {LINE};"
            f"  color: {TEXT}; font-size: 11px; }}"
            f"QMenu::item:selected {{ background: {SELECT}; }}"
            f"QMenu::item:disabled {{ color: {MUTED}; }}"
        )

        S = actions.load_ui_settings()
        multi_sel = self._get_selected_usernames()
        is_multi = len(multi_sel) > 1

        act_join = menu.addAction("Join Place ID")
        act_note = menu.addAction("Edit Note")
        menu.addSeparator()

        # Copy Contents submenu
        copy_menu = menu.addMenu("Copy Contents")
        copy_menu.setStyleSheet(
            f"QMenu {{ background: {PANEL}; border: 1px solid {LINE};"
            f"  color: {TEXT}; font-size: 11px; }}"
            f"QMenu::item:selected {{ background: {SELECT}; }}"
        )
        act_copy_user = copy_menu.addAction("Copy Username")
        act_copy_pass = copy_menu.addAction("Copy Password")
        act_copy_up = copy_menu.addAction("Copy User:Pass")
        copy_cookie_enabled = S.get("enable_copy_cookie", False)
        act_copy_cookie = copy_menu.addAction("Copy Cookie")
        act_copy_cookie.setEnabled(copy_cookie_enabled)

        menu.addSeparator()

        move_menu = menu.addMenu("Move to Group")
        move_menu.setStyleSheet(
            f"QMenu {{ background: {PANEL}; border: 1px solid {LINE};"
            f"  color: {TEXT}; font-size: 11px; }}"
            f"QMenu::item:selected {{ background: {SELECT}; }}"
        )
        group_list = groups.get_group_names()
        usernames = self._get_selected_usernames()

        if group_list:
            for gname in group_list:
                act_grp = move_menu.addAction(gname)
                act_grp.triggered.connect(
                    lambda _=False, users=list(usernames), g=gname:
                        self._on_assign_to_group(users, g)
                )
        move_menu.addSeparator()
        act_ungrp = move_menu.addAction("Remove from Group")
        usernames = self._get_selected_usernames()

        act_ungrp.triggered.connect(
            lambda _=False, users=list(usernames): self._on_remove_from_group(users)
        )

        menu.addSeparator()
        act_checkup = menu.addAction("Security Checkup")
        act_checkup.setEnabled(not is_multi)
        act_signout = menu.addAction("Sign Out Other Sessions...")
        act_signout.setEnabled(not is_multi)
        act_connect = menu.addAction("Connect Accounts...")
        menu.addSeparator()
        act_remove = menu.addAction("Remove Account")

        chosen = menu.exec(self._account_list.mapToGlobal(pos))
        if chosen == act_checkup:
            self._on_security_checkup(username)
        elif chosen == act_signout:
            self._on_sign_out_others(username)
        elif chosen == act_connect:
            self._show_connect_dialog(multi_sel if is_multi else None, "" if is_multi else username)
        elif chosen == act_join:
            self._on_join_place()
        elif chosen == act_note:
            self._on_edit_note()
        elif chosen == act_remove:
            self._on_remove_account()
        elif chosen in (act_copy_user, act_copy_pass, act_copy_up, act_copy_cookie):
            self._on_copy_contents(chosen, act_copy_user, act_copy_pass, act_copy_up, act_copy_cookie, username, is_multi, multi_sel)

    def _on_copy_contents(self, chosen, act_user, act_pass, act_up, act_cookie, username: str, is_multi: bool, multi_sel):
        def _get_data(u):
            d = self.manager.accounts.get(u, {})
            return {"username": u, "password": d.get("password", ""), "cookie": d.get("cookie", "")}
        targets = multi_sel if is_multi else [username]
        if chosen == act_user:
            field, fmt = "username", lambda d: d["username"]
        elif chosen == act_pass:
            field, fmt = "password", lambda d: d["password"]
        elif chosen == act_up:
            field, fmt = "user_pass", lambda d: d["username"] + ":" + d["password"]
        else:
            field, fmt = "cookie", lambda d: d["cookie"]
        lines = [fmt(_get_data(u)) for u in targets]
        if is_multi:
            filter_str = "Text Files (*.txt);;All Files (*)"
            default_name = "export_" + field + ".txt"
            path2, _ = QFileDialog.getSaveFileName(self, "Save Export", default_name, filter_str)
            if path2:
                try:
                    with open(path2, "w", encoding="utf-8") as fp:
                        fp.write("\n".join(lines))
                    print("[SUCCESS] Exported " + str(len(lines)) + " entries to " + os.path.basename(path2))
                    QMessageBox.information(self, "Export Done",
                        "Exported " + str(len(lines)) + " account(s) to:\n" + path2)
                except Exception as e:
                    print("[ERROR] Export failed: " + str(e))
        else:
            QApplication.clipboard().setText(lines[0] if lines else "")
            print("[INFO] Copied " + field + " for " + username + " to clipboard")

    def _drain_console_queue(self):
        q = getattr(self, "_console_queue", None)
        if not q:
            return
        widget = getattr(self, "_console_view", None)
        if widget is None:
            return
        batch: list[tuple[str, str | None]] = []
        for _ in range(50):
            try:
                batch.append(q.popleft())
            except IndexError:
                break
        if not batch:
            return
        cursor = widget.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        for text, color in batch:
            fmt = QTextCharFormat()
            if color:
                fmt.setForeground(QColor(color))
            else:
                fmt.clearForeground()
            cursor.setCharFormat(fmt)
            cursor.insertText(text + "\n")
        widget.setTextCursor(cursor)
        widget.ensureCursorVisible()
        if q:
            QTimer.singleShot(0, self._drain_console_queue)

    def _build_donations_panel(self) -> QFrame:
        """About: Night Manager on top, then NightHub's other products (Nighthub, Midnight)."""
        panel = QFrame()
        panel.setObjectName("settingsPanel")

        outer = QVBoxLayout(panel)
        outer.setContentsMargins(10, 4, 10, 10)
        outer.setSpacing(0)
        outer.addStretch(1)

        column = QWidget()
        column.setObjectName("aboutColumn")
        column.setStyleSheet(".QWidget#aboutColumn { background: transparent; }")
        column.setMaximumWidth(860)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(12)

        # Night Manager
        hero = QFrame()
        hero.setObjectName("card")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(24, 20, 24, 20)
        hero_lay.setSpacing(18)

        logo = QLabel()
        logo.setPixmap(_brand_pixmap(72))
        logo.setFixedSize(72, 72)
        hero_lay.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        name_lbl = QLabel("Night Manager")
        name_lbl.setStyleSheet(
            f"color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 22px; font-weight: 600;"
        )
        text_col.addWidget(name_lbl)
        ver_lbl = QLabel(f"Version {APP_VERSION}  \u00b7  by NightHub")
        ver_lbl.setStyleSheet(f"color: {FAINT}; font-size: 12px;")
        text_col.addWidget(ver_lbl)
        desc_lbl = QLabel(
            "Manage, launch and keep your Roblox accounts running from one place."
        )
        desc_lbl.setWordWrap(True)
        desc_lbl.setStyleSheet(f"font-size: 12px; color: {MUTED};")
        text_col.addSpacing(4)
        text_col.addWidget(desc_lbl)
        hero_lay.addLayout(text_col, 1)

        action_col = QVBoxLayout()
        action_col.setSpacing(4)
        discord_btn = QPushButton("  Join the NightHub Discord")
        discord_btn.setObjectName("primary")
        discord_btn.setIcon(_svg_icon("external", INK, size=14))
        discord_btn.setMinimumHeight(36)
        discord_btn.setMinimumWidth(210)
        discord_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        discord_btn.clicked.connect(lambda: webbrowser.open(NIGHTHUB_DISCORD))
        action_col.addWidget(discord_btn)

        licenses_btn = QPushButton("Licenses")
        licenses_btn.setObjectName("linkButton")
        licenses_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        licenses_btn.setToolTip("Open-source licenses and credits")
        licenses_btn.setStyleSheet(
            f"QPushButton#linkButton {{ background: transparent; border: 0; color: {MUTED};"
            f" font-size: 11px; padding: 2px; }}"
            f"QPushButton#linkButton:hover {{ color: {ACCENT_TEXT}; text-decoration: underline; }}"
        )
        licenses_btn.clicked.connect(self._show_licenses)
        action_col.addWidget(licenses_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        hero_lay.addLayout(action_col)
        col.addWidget(hero)

        # More from NightHub
        col.addSpacing(6)
        section = QLabel("MORE FROM NIGHTHUB")
        section.setStyleSheet(
            f"color: {FAINT}; font-size: 10px; font-weight: 700; letter-spacing: 1.2px;"
            f" padding-left: 2px;"
        )
        col.addWidget(section)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        cards.addWidget(self._about_product_card(
            "nighthub_mark.png",
            "Nighthub",
            "Roblox script hub",
            "One loader for every supported Roblox game. It recognises the game "
            "you're in and loads its hub.",
            (
                "Free keys every night, earned in a minute",
                "One key covers every supported game",
                "Up to 10 Roblox accounts on each key",
            ),
            ("Get a Free Key", NIGHTHUB_SITE + "/#free"),
            ("Copy Loader", None),
        ), 1)
        cards.addWidget(self._about_product_card(
            "midnight_mark.png",
            "Midnight",
            "Android cloner",
            "Run many Roblox accounts on one Android device, each in its own "
            "instance, and watch them all from one screen.",
            (
                "Auto-rejoin when an account drops out",
                "Live Grid, Wall, List or Focus view",
                "Auto tapper and auto-execute per instance",
            ),
            ("Get Midnight", NIGHTHUB_SITE + "/#midnight"),
            ("Buy a Key", NIGHTHUB_DISCORD),
        ), 1)
        col.addLayout(cards)

        note = QLabel(
            "Nighthub and Midnight use separate keys. Keys, help and updates are in the Discord."
        )
        note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        note.setWordWrap(True)
        note.setStyleSheet(f"color: {FAINT}; font-size: 11px; padding-top: 2px;")
        col.addWidget(note)

        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(column, 12)
        row.addStretch(1)
        outer.addLayout(row)

        outer.addStretch(1)
        return panel

    def _about_product_card(
        self,
        mark_file: str,
        title: str,
        kind: str,
        blurb: str,
        points: tuple[str, ...],
        primary: tuple[str, str],
        secondary: tuple[str, str | None],
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(12)
        mark = QLabel()
        mark.setFixedSize(44, 44)
        path = get_resource_path("assets", mark_file)
        if os.path.exists(path):
            with open(path, "rb") as f:
                mark.setPixmap(_rounded_pixmap(f.read(), 44, 11))
        head.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)

        names = QVBoxLayout()
        names.setSpacing(2)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f"color: {TEXT}; font-family: {DISPLAY_FONT}; font-size: 17px; font-weight: 600;"
        )
        names.addWidget(title_lbl)
        kind_lbl = QLabel(kind.upper())
        kind_lbl.setStyleSheet(
            f"color: {ACCENT_TEXT}; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        names.addWidget(kind_lbl)
        head.addLayout(names, 1)
        lay.addLayout(head)

        blurb_lbl = QLabel(blurb)
        blurb_lbl.setWordWrap(True)
        blurb_lbl.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        lay.addWidget(blurb_lbl)

        for point in points:
            line = QHBoxLayout()
            line.setSpacing(8)
            tick = QLabel()
            tick.setPixmap(_svg_icon("check", FG_ACCENT, size=13).pixmap(13, 13))
            tick.setFixedWidth(14)
            line.addWidget(tick, 0, Qt.AlignmentFlag.AlignVCenter)
            text = QLabel(point)
            text.setStyleSheet(f"color: {TEXT}; font-size: 12px;")
            line.addWidget(text, 1)
            lay.addLayout(line)

        lay.addStretch(1)
        lay.addSpacing(4)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        main_btn = QPushButton("  " + primary[0])
        main_btn.setObjectName("primary")
        main_btn.setIcon(_svg_icon("external", INK, size=13))
        main_btn.setMinimumHeight(34)
        main_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        main_btn.setToolTip(primary[1])
        main_btn.clicked.connect(lambda _=False, url=primary[1]: webbrowser.open(url))
        buttons.addWidget(main_btn, 1)

        other_btn = QPushButton("  " + secondary[0])
        other_btn.setObjectName("ghost")
        other_btn.setMinimumHeight(34)
        other_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if secondary[1] is None:
            # Nighthub's loader line, ready to paste into an executor.
            other_btn.setIcon(_svg_icon("copy", TEXT, size=13))
            other_btn.setToolTip(NIGHTHUB_LOADER)

            def _copy(_=False, button=other_btn, label=secondary[0]):
                QApplication.clipboard().setText(NIGHTHUB_LOADER)
                button.setText("  Copied")
                button.setIcon(_svg_icon("check", FG_ACCENT, size=13))

                def _reset():
                    button.setText("  " + label)
                    button.setIcon(_svg_icon("copy", TEXT, size=13))

                QTimer.singleShot(1600, _reset)

            other_btn.clicked.connect(_copy)
        else:
            other_btn.setIcon(_svg_icon("external", TEXT, size=13))
            other_btn.setToolTip(secondary[1])
            other_btn.clicked.connect(lambda _=False, url=secondary[1]: webbrowser.open(url))
        buttons.addWidget(other_btn, 1)
        lay.addLayout(buttons)
        return card

    def _show_licenses(self) -> None:
        """The notices GPL-3.0 (section 5(d)) and RoALT's MIT licence ask the app to show."""
        link = f"style='color: {ACCENT_TEXT};'"
        text = (
            f"<p><b>{APP_NAME}</b> {APP_VERSION} is a modified version of "
            f"<a href='{UPSTREAM_REPOSITORY}' {link}>Evanovar RAM</a> by evanovar.</p>"
            "<p>This program is free software: you can redistribute it and/or modify it under the "
            f"terms of the <a href='https://www.gnu.org/licenses/gpl-3.0.html' {link}>GNU General "
            "Public License v3</a>. It comes with ABSOLUTELY NO WARRANTY, to the extent permitted "
            "by law. The full licence is in the LICENSE file published with the source.</p>"
            "<p>Client tracking, recovery, limits and link parsing are adapted from "
            f"<a href='{ROALT_REPOSITORY}' {link}>RoALT</a> by inspectsoftware, MIT licence "
            "(see THIRD-PARTY-NOTICES.md).</p>"
        )
        box = QMessageBox(self)
        box.setWindowTitle("Licenses")
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Close)
        box.exec()

    def _build_console_panel(self) -> QFrame: # Console panel
        panel = QFrame()
        panel.setObjectName("card")

        lay = QVBoxLayout(panel)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        ttl = QLabel("Output")
        ttl.setObjectName("sectionTitle")
        hdr.addWidget(ttl)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        self._console_view = QTextEdit()
        self._console_view.setReadOnly(True)
        self._console_view.document().setMaximumBlockCount(3000)
        self._console_view.setStyleSheet(
            f"QTextEdit {{"
            f"  background: {INPUT};"
            f"  border: 1px solid {LINE}; border-radius: 8px;"
            f"  color: {TEXT};"
            f"  font-family: 'Cascadia Mono', Consolas, 'Courier New', monospace;"
            f"  font-size: 11px;"
            f"  padding: 8px 10px;"
            f"}}"
        )
        lay.addWidget(self._console_view, 1)

        # Small actions in the header, out of the way of the log.
        copy_btn = QPushButton("Copy")
        copy_btn.setObjectName("ghost")
        copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(
            self._console_view.toPlainText()
        ))
        hdr.addWidget(copy_btn)

        clr_btn = QPushButton("Clear")
        clr_btn.setObjectName("ghost")
        clr_btn.clicked.connect(self._console_view.clear)
        hdr.addWidget(clr_btn)

        return panel

# Dialogs
_DLG_STYLE = f"""
    QDialog   {{ background: {BG}; }}
    QLabel    {{ color: {TEXT}; font-size: 12px; }}
    QLineEdit {{ background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
                color: {TEXT}; padding: 5px 10px; min-height: 22px; }}
    QLineEdit:focus {{ border-color: {FG_ACCENT}; }}
    QTextEdit {{ background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
                color: {TEXT}; font-family: Consolas, monospace; font-size: 11px; }}
    QPushButton {{
        background: {INPUT}; border: 1px solid {LINE}; border-radius: 8px;
        color: {TEXT}; min-height: 30px; padding: 2px 14px; font-size: 12px;
    }}
    QPushButton:hover   {{ background: {SELECT}; }}
    QPushButton:pressed {{ background: {ACCENT_SOFT}; }}
"""


class _ConnectAccountsDialog(QDialog):
    """Connect Accounts: makes the picked accounts Roblox connections of each other, one main
    account with the others or everyone with everyone (features/friends.py does the work)."""

    _TONES = {
        friends_mod.CONNECTED: SUCCESS, friends_mod.WERE_CONNECTED: MUTED,
        friends_mod.WAITING: WARN, friends_mod.NEEDS_CHECK: WARN,
        friends_mod.FAILED: DANGER, friends_mod.SKIPPED: FAINT,
    }

    def __init__(self, main_window, picked: list[str] | None = None, main: str = ""):
        super().__init__(main_window)
        self._main = main_window
        self._job = None
        self._wanted_main = main
        self.setWindowTitle("Connect Accounts")
        self.setModal(True)
        self.resize(580, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        title = QLabel("Connect your accounts")
        title.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {TEXT};")
        lay.addWidget(title)
        sub = QLabel("Your accounts become Roblox connections of each other. Each request is accepted "
                     "by the other account straight away.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {MUTED};")
        lay.addWidget(sub)

        saved_mode = str(actions.get_ui_setting("connect_mode", friends_mod.MODE_MAIN) or friends_mod.MODE_MAIN)
        self._radio_main = QRadioButton("One main account with each of the others")
        self._radio_all = QRadioButton("Everyone with everyone")
        (self._radio_all if saved_mode == friends_mod.MODE_ALL else self._radio_main).setChecked(True)
        main_row = QHBoxLayout()
        main_row.addWidget(self._radio_main)
        main_row.addStretch(1)
        self._main_box = QComboBox()
        self._main_box.setMinimumWidth(180)
        main_row.addWidget(self._main_box)
        lay.addLayout(main_row)
        lay.addWidget(self._radio_all)

        list_head = QHBoxLayout()
        head = QLabel("ACCOUNTS")
        head.setStyleSheet(f"color: {FAINT}; font-size: 10px; font-weight: 600; letter-spacing: 1px;")
        list_head.addWidget(head)
        list_head.addStretch(1)
        for text, state in (("All", True), ("None", False)):
            link = QPushButton(text)
            link.setObjectName("linkButton")
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.clicked.connect(lambda _=False, on=state: self._check_all(on))
            list_head.addWidget(link)
        lay.addLayout(list_head)
        self._list = QListWidget()
        chosen = set(picked or self._main.manager.accounts)
        for name in self._main.manager.accounts:
            item = QListWidgetItem(self._main._display_name(name))
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if name in chosen else Qt.CheckState.Unchecked)
            problem = friends_mod.account_problem(self._main.manager.accounts.get(name))
            if problem:
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setToolTip(f"Left out: {problem}")
            self._list.addItem(item)
        lay.addWidget(self._list, 2)

        self._count = QLabel("")
        self._count.setWordWrap(True)
        self._count.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        lay.addWidget(self._count)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Accounts", "Result"])
        self._tree.setRootIsDecorated(False)
        self._tree.setColumnWidth(0, 250)
        self._tree.hide()
        lay.addWidget(self._tree, 3)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        lay.addWidget(self._status)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self._close_btn = QPushButton("Close")
        self._close_btn.setObjectName("ghost")
        self._close_btn.clicked.connect(self.reject)
        buttons.addWidget(self._close_btn)
        self._go = QPushButton("Connect")
        self._go.setObjectName("primary")
        self._go.setDefault(True)
        self._go.setMinimumWidth(120)
        self._go.clicked.connect(self._on_go)
        buttons.addWidget(self._go)
        lay.addLayout(buttons)

        self._list.itemChanged.connect(lambda _item: self._refresh())
        self._radio_main.toggled.connect(lambda _on: self._refresh())
        self._main_box.currentIndexChanged.connect(lambda _i: self._update_count())
        self._refresh()

    def _checked(self) -> list[str]:
        return [self._list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self._list.count())
                if self._list.item(i).checkState() == Qt.CheckState.Checked]

    def _check_all(self, on: bool) -> None:
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.flags() & Qt.ItemFlag.ItemIsEnabled:
                item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)

    def _mode(self) -> str:
        return friends_mod.MODE_MAIN if self._radio_main.isChecked() else friends_mod.MODE_ALL

    def _refresh(self) -> None:
        names = self._checked()
        current = self._main_box.currentData() or self._wanted_main
        if current not in names:
            mains = actions.get_ui_setting("full_quality_accounts", []) or []
            current = next((n for n in mains if n in names), names[0] if names else "")
        self._main_box.blockSignals(True)
        self._main_box.clear()
        for name in names:
            self._main_box.addItem(self._main._display_name(name), name)
        index = self._main_box.findData(current)
        self._main_box.setCurrentIndex(max(index, 0))
        self._main_box.blockSignals(False)
        self._main_box.setEnabled(self._radio_main.isChecked() and bool(names) and self._job is None)
        self._update_count()

    def _update_count(self) -> None:
        count = len(self._checked())
        pairs = friends_mod.pair_count(count, self._mode())
        if pairs == 0:
            self._count.setText("Pick at least two accounts.")
            self._go.setEnabled(self._job is not None)   # Stop stays usable
            return
        self._go.setEnabled(True)
        seconds = pairs * (friends_mod.SEND_GAP_SECONDS + friends_mod.ACCEPT_GAP_SECONDS + 1)
        text = (f"{count} accounts, {pairs} pair{'s' if pairs != 1 else ''}. "
                f"Up to {max(1, round(seconds / 60))} min; pairs already connected are skipped.")
        if pairs > 50:
            text += " Many requests in a row can make Roblox ask for human checks."
        self._count.setText(text)

    def _set_running(self, running: bool) -> None:
        for widget in (self._list, self._radio_main, self._radio_all):
            widget.setEnabled(not running)
        self._main_box.setEnabled(not running and self._radio_main.isChecked())
        self._go.setText("Stop" if running else "Connect")
        self._go.setEnabled(True)

    def _on_go(self) -> None:
        if self._job is not None:
            self._job.stop()
            self._go.setEnabled(False)
            self._status.setText("Stopping after this pair...")
            return
        names, mode = self._checked(), self._mode()
        main = self._main_box.currentData() or ""
        # The worker only holds a weak reference: a dialog closed mid-run is freed on the UI
        # thread, never by the worker dropping the last reference.
        bridge, me = self._main._bridge, weakref.ref(self)

        def _to_ui(call):
            def _run():
                dialog = me()
                if dialog is not None and isValid(dialog):
                    call(dialog)
            bridge.ui_call.emit(_run)

        job = friends_mod.ConnectJob(
            self._main.manager, names, mode, main,
            on_pair=lambda done, total, result: _to_ui(lambda d: d._on_pair(done, total, result)),
        )
        if not job.pairs:
            self._status.setText("Pick at least two accounts.")
            return
        actions.save_ui_setting("connect_mode", mode)
        self._job = job
        self._tree.clear()
        self._tree.show()
        self._set_running(True)
        self._status.setText(f"Reading where {len(names)} accounts stand...")
        print(f"[INFO] Connections: connecting {len(names)} accounts ({mode}), {len(job.pairs)} pairs")

        def _work():
            try:
                results = job.run()
            except Exception as exc:
                print(f"[ERROR] Connections: {type(exc).__name__}: {exc}")
                results = list(job.results)
            text = friends_mod.summary(results)
            if job.stopped and len(results) < len(job.pairs):
                text = f"Stopped after {len(results)} of {len(job.pairs)} pairs: {text}"
            activity_log_mod.record("connections", "", f"Connect: {text}")   # also when the dialog is gone
            _to_ui(lambda d: d._on_done(results, text))

        threading.Thread(target=_work, daemon=True, name="ConnectAccounts").start()

    def _on_pair(self, done: int, total: int, result) -> None:
        disp = self._main._display_name
        text = result.label + (f": {result.detail}" if result.detail else "")
        item = QTreeWidgetItem([f"{disp(result.first)} + {disp(result.second)}", text])
        item.setForeground(1, QColor(self._TONES.get(result.outcome, TEXT)))
        item.setToolTip(1, text)
        self._tree.addTopLevelItem(item)
        self._tree.scrollToItem(item)
        if self._job is not None and not self._job.stopped:
            self._status.setText(f"{done} of {total} pairs done...")

    def _on_done(self, results, text: str) -> None:
        self._job = None
        self._set_running(False)
        self._refresh()
        checks = sum(1 for r in results if r.outcome == friends_mod.NEEDS_CHECK)
        if checks:
            text += (f".\n\nRoblox wants a human check before {'these' if checks > 1 else 'this'} "
                     f"{checks} request{'s' if checks > 1 else ''} can go out. Send {'them' if checks > 1 else 'it'} yourself (in game, in "
                     "the Roblox app or on roblox.com) and turn on \"Accept requests between my accounts\" in "
                     "Settings > Data & Security, or run Connect again later.")
        self._status.setText(text[:1].upper() + text[1:])

    def reject(self) -> None:
        if self._job is not None:
            self._job.stop()
        super().reject()


class _AddedCard(QFrame):
    """A card at the top of the window after an account is added: its picture, what
    happened, and the next things to do. Goes away by itself, but not while hovered."""

    add_another = Signal()
    add_note = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("addedCard")
        self.setStyleSheet(
            f"QFrame#addedCard {{ background: {CARD}; border: 1px solid {LINE_STRONG};"
            f" border-left: 3px solid {SUCCESS}; border-radius: 10px; }}"
            f"QFrame#addedCard QLabel {{ background: transparent; }}"
        )
        self.setFixedWidth(400)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 12, 10, 12)
        lay.setSpacing(12)
        self.avatar = QLabel()
        self.avatar.setFixedSize(40, 40)
        lay.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(3)
        self.title = QLabel("")
        self.title.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 600;")
        words.addWidget(self.title)
        self.body = QLabel("")
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.PlainText)
        self.body.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        words.addWidget(self.body)
        links = QHBoxLayout()
        links.setSpacing(14)
        links.setContentsMargins(0, 4, 0, 0)
        self.note_btn = QPushButton("Add a note")
        another = QPushButton("Add another")
        for button, signal in ((self.note_btn, self.add_note), (another, self.add_another)):
            button.setObjectName("linkButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, s=signal: (self.hide(), s.emit()))
            links.addWidget(button)
        links.addStretch(1)
        words.addLayout(links)
        lay.addLayout(words, 1)
        close = QToolButton()
        close.setIcon(_svg_icon("close", MUTED, size=12))
        close.setAutoRaise(True)
        close.setToolTip("Dismiss")
        close.clicked.connect(self.hide)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(8000)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_for(self, title: str, body: str, avatar: QPixmap | None, note: bool) -> None:
        self.title.setText(title)
        self.body.setText(body)
        self.set_avatar(avatar)
        self.note_btn.setVisible(note)
        self.adjustSize()
        host = self.parentWidget()
        self.move((host.width() - self.width()) // 2, 62)
        self.show()
        self.raise_()
        self._timer.start()

    def set_avatar(self, avatar: QPixmap | None) -> None:
        has = avatar is not None and not avatar.isNull()
        if has:
            self.avatar.setPixmap(avatar)
        self.avatar.setVisible(has)

    def enterEvent(self, event):
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._timer.start(3000)
        super().leaveEvent(event)


class _SearchPill(QPushButton):
    """The title bar's way into the command palette: looks like a search field, with its
    shortcut on a keycap."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("searchPill")
        self.setFixedSize(220, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Pages, actions, settings, accounts and favourites")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 6, 0)
        lay.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(_svg_icon("search", FAINT, size=13).pixmap(13, 13))
        text = QLabel("Search")
        text.setObjectName("searchPillText")
        key = QLabel("Ctrl K")
        key.setObjectName("keycap")
        for widget in (icon, text, key):
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lay.addWidget(widget, 1 if widget is text else 0)


class _AddAccountDialog(QDialog):
    """Add Account: sign in with a browser or with the Roblox app, as the Account Creator
    offers both; the other ways sit under it."""

    METHODS = (
        ("browser", "external", "Browser",
         "Sign in on roblox.com in a browser window. Every sign-in Roblox offers works."),
        ("app", "play", "Roblox app",
         "Sign in inside the Roblox app. Your own app sign-in is put back afterwards."),
    )

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add Account")
        self.setModal(True)
        self.setFixedWidth(480)
        self.choice = str(actions.get_ui_setting("add_account_method", "browser") or "browser")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(10)
        title = QLabel("Add an account")
        title.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {TEXT};")
        lay.addWidget(title)
        sub = QLabel("Where do you want to sign in?")
        sub.setStyleSheet(f"color: {MUTED};")
        lay.addWidget(sub)
        lay.addSpacing(4)

        group = QButtonGroup(self)
        group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, icon_name, name, text in self.METHODS:
            button = QPushButton()
            button.setObjectName("addMethod")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            inner = QHBoxLayout(button)
            inner.setContentsMargins(14, 12, 14, 12)
            inner.setSpacing(14)
            icon = QLabel()
            icon.setPixmap(_svg_icon(icon_name, TEXT, size=20).pixmap(20, 20))
            icon.setFixedWidth(22)
            inner.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            words = QVBoxLayout()
            words.setSpacing(3)
            name_lbl = QLabel(name)
            name_lbl.setObjectName("addMethodTitle")
            text_lbl = QLabel(text)
            text_lbl.setObjectName("addMethodText")
            text_lbl.setWordWrap(True)
            words.addWidget(name_lbl)
            words.addWidget(text_lbl)
            inner.addLayout(words, 1)
            for widget in (icon, name_lbl, text_lbl):
                widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            button.clicked.connect(lambda _=False, k=key: self._pick(k))
            group.addButton(button)
            lay.addWidget(button)
            self._buttons[key] = button
        if self.choice not in self._buttons:
            self.choice = "browser"
        self._buttons[self.choice].setChecked(True)

        other = QHBoxLayout()
        other.setSpacing(6)
        other_lbl = QLabel("Other ways")
        other_lbl.setStyleSheet(f"color: {FAINT}; font-size: 11px;")
        other.addWidget(other_lbl)
        for index, (key, text) in enumerate((("cookie", "Import Cookie"), ("userpass", "User:Pass list"),
                                             ("creator", "Account Creator"))):
            dot = QLabel("·" if index else "")
            dot.setStyleSheet(f"color: {FAINT};")
            other.addWidget(dot)
            link = QPushButton(text)
            link.setObjectName("linkButton")
            link.setCursor(Qt.CursorShape.PointingHandCursor)
            link.clicked.connect(lambda _=False, k=key: (setattr(self, "choice", k), self.accept()))
            other.addWidget(link)
        other.addStretch(1)
        lay.addSpacing(2)
        lay.addLayout(other)
        lay.addSpacing(6)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("ghost")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        go = QPushButton("Continue")
        go.setObjectName("primary")
        go.setDefault(True)
        go.setMinimumWidth(120)
        go.clicked.connect(self.accept)
        buttons.addWidget(go)
        lay.addLayout(buttons)

    def _pick(self, key: str) -> None:
        self.choice = key
        self._buttons[key].setChecked(True)


class _ImportCookieDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.cookie_value = ""
        self.setWindowTitle("Import Cookie")
        self.setFixedSize(480, 200)
        self.setStyleSheet(_DLG_STYLE)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel("Import Account from Cookie"))
        lay.addWidget(QLabel("Paste one or more .ROBLOSECURITY cookie(s) below:"))

        self._text = QTextEdit()
        self._text.setPlaceholderText("_|WARNING:-Cookie1 _|WARNING:-Cookie2")
        self._text.setFixedHeight(70)
        lay.addWidget(self._text)

        btn_row = QHBoxLayout()
        ok_btn = QPushButton("Import")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._accept)
        cn_btn = QPushButton("Cancel")
        cn_btn.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cn_btn)
        lay.addLayout(btn_row)

    def _accept(self):
        self.cookie_value = self._text.toPlainText().strip()
        if self.cookie_value:
            self.accept()

class _AccountCreatorDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.amount = 1
        self.options: dict = {}
        self.setWindowTitle("Account Creator")
        self.setFixedSize(540, 380)
        self.setStyleSheet(_DLG_STYLE + f"""
            QTabWidget::pane {{
                background: {PANEL};
                border: 1px solid {LINE};
                border-radius: 8px;
            }}
            QTabBar::tab {{
                background: {INPUT};
                color: {MUTED};
                border: 1px solid {LINE};
                border-bottom: none;
                border-radius: 8px;
                min-width: 80px;
                min-height: 24px;
                padding: 2px 10px;
            }}
            QTabBar::tab:selected {{
                background: {SELECT};
                color: {TEXT};
            }}
            QSpinBox {{
                background: {INPUT};
                color: {TEXT};
                border: 1px solid {LINE};
                border-radius: 8px;
                min-height: 24px;
                padding: 2px 6px;
            }}
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        title = QLabel("Create Roblox Accounts")
        title.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: 700;")
        lay.addWidget(title)

        warning = QLabel(
            "CAPTCHAs must be completed manually. This program does not "
            "bypass Roblox CAPTCHA protection."
        )
        warning.setWordWrap(True)
        warning.setStyleSheet(f"color: {NOTE}; font-size: 10px;")
        lay.addWidget(warning)

        tabs = QTabWidget()

        basic_page = QWidget()
        basic_lay = QVBoxLayout(basic_page)
        basic_lay.setContentsMargins(12, 12, 12, 12)
        basic_lay.setSpacing(8)

        amount_row = QHBoxLayout()
        amount_label = QLabel("Amount of Accounts")
        amount_label.setToolTip(
            "Create between 1 and 100 accounts.\n"
            "No more than 5 browsers are open at the same time."
        )
        amount_row.addWidget(amount_label)
        amount_row.addStretch(1)
        self._amount_spin = QSpinBox()
        self._amount_spin.setRange(1, account_creator_mod.MAX_CREATOR_ACCOUNTS)
        self._amount_spin.setValue(1)
        self._amount_spin.setFixedWidth(70)
        self._amount_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        amount_row.addWidget(self._amount_spin)
        basic_lay.addLayout(amount_row)

        method_row = QHBoxLayout()
        method_label = QLabel("Create With")
        method_label.setToolTip(
            "Browser: up to 5 signup pages at once.\n"
            "Roblox app: the Roblox app's own signup, one account at a time.\n"
            "Keep the app window in front while it types."
        )
        method_row.addWidget(method_label)
        method_row.addStretch(1)
        self._method_combo = QComboBox()
        self._method_combo.addItem("Browser", "browser")
        self._method_combo.addItem("Roblox app", "app")
        saved_method = actions.get_ui_setting("account_creator_method", "browser")
        self._method_combo.setCurrentIndex(max(0, self._method_combo.findData(saved_method)))
        self._method_combo.setFixedWidth(130)
        method_row.addWidget(self._method_combo)
        basic_lay.addLayout(method_row)

        self._method_note = QLabel()
        self._method_note.setWordWrap(True)
        self._method_note.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        basic_lay.addWidget(self._method_note)
        self._method_combo.currentIndexChanged.connect(self._update_method_note)
        self._update_method_note()
        basic_lay.addStretch(1)
        tabs.addTab(basic_page, "Basic")

        advanced_page = QWidget()
        advanced_lay = QVBoxLayout(advanced_page)
        advanced_lay.setContentsMargins(12, 12, 12, 12)
        advanced_lay.setSpacing(8)

        advanced_desc = QLabel("Optionally add your own prefix and set one password for every created account. Max 14 characters.")
        advanced_desc.setWordWrap(True)
        advanced_desc.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        advanced_desc.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        advanced_desc.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        advanced_lay.addWidget(advanced_desc)

        self._enable_prefix_chk = QCheckBox("Enable Custom Prefix")
        self._enable_prefix_chk.setChecked(False)
        advanced_lay.addWidget(self._enable_prefix_chk)

        prefix_row = QHBoxLayout()
        prefix_label = QLabel("Custom Prefix")
        prefix_label.setFixedWidth(105)
        prefix_row.addWidget(prefix_label)
        self._username_prefix_edit = QLineEdit()
        self._username_prefix_edit.setPlaceholderText("Example: alts_")
        self._username_prefix_edit.setMaxLength(
            account_creator_mod.MAX_PREFIX_LENGTH
        )
        self._username_prefix_edit.setEnabled(False)
        prefix_row.addWidget(self._username_prefix_edit, 1)
        advanced_lay.addLayout(prefix_row)

        username_row = QHBoxLayout()
        username_label = QLabel("Set Username")
        username_label.setFixedWidth(105)
        username_row.addWidget(username_label)
        self._creator_username_edit = QLineEdit()
        self._creator_username_edit.setPlaceholderText(
            "Optional, first account only"
        )
        self._creator_username_edit.setMaxLength(
            account_creator_mod.MAX_USERNAME_LENGTH
        )
        username_row.addWidget(self._creator_username_edit, 1)
        advanced_lay.addLayout(username_row)

        password_row = QHBoxLayout()
        password_label = QLabel("Set Password")
        password_label.setFixedWidth(105)
        password_row.addWidget(password_label)
        self._creator_password_edit = QLineEdit()
        self._creator_password_edit.setPlaceholderText(
            "Leave blank to generate a password for each account"
        )
        self._creator_password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        password_row.addWidget(self._creator_password_edit, 1)
        advanced_lay.addLayout(password_row)
        advanced_lay.addStretch(1)

        self._enable_prefix_chk.toggled.connect(
            self._username_prefix_edit.setEnabled
        )
        tabs.addTab(advanced_page, "Advanced")

        lay.addWidget(tabs, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        create_btn = QPushButton("Create Accounts")
        create_btn.setDefault(True)
        create_btn.clicked.connect(self._accept)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(create_btn)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    def _update_method_note(self, *_):
        if self._method_combo.currentData() == "app":
            self._method_note.setText(
                "Opens the Roblox app signed out and fills in its signup form, one "
                "account at a time. Don't use the mouse or keyboard while it types. "
                "Your own Roblox app sign-in is put back afterwards."
            )
        else:
            self._method_note.setText("Opens signup pages in your browser, up to 5 at once.")

    def _accept(self):
        enable_custom_prefix = self._enable_prefix_chk.isChecked()
        prefix = self._username_prefix_edit.text().strip()
        if (
            enable_custom_prefix
            and not account_creator_mod.is_valid_prefix(prefix)
        ):
            _show_error(
                self,
                "Invalid Prefix",
                "The prefix must only contain letters, numbers, and _. "
                "It cannot start with _.\n\n"
                "Roblox account creation was not launched.",
            )
            return

        password = self._creator_password_edit.text()
        if password and len(password) < 8:
            _show_error(
                self,
                "Invalid Password",
                "The custom password must contain at least 8 characters.",
            )
            return

        username = self._creator_username_edit.text().strip()
        if username and not account_creator_mod.is_valid_username(username):
            _show_error(
                self,
                "Invalid Username",
                "Roblox usernames are 3-20 letters or numbers, with at most one _ "
                "that is not at the start or end. - and spaces are not allowed.",
            )
            return

        self.amount = self._amount_spin.value()
        method = self._method_combo.currentData() or "browser"
        actions.save_ui_setting("account_creator_method", method)
        self.options = {
            "enable_custom_prefix": enable_custom_prefix,
            "prefix": prefix,
            "password": password,
            "username": username,
            "method": method,
        }
        self.accept()


class _ImportUserPassDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.pairs: list[tuple[str, str]] = []
        self._row_widgets: list[tuple[QLineEdit, QLineEdit, QWidget]] = []
        self.setWindowTitle("Import User:Pass")
        self.setFixedSize(460, 380)
        self.setStyleSheet(_DLG_STYLE)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel("Import Accounts from Username:Password"))
        desc = QLabel("Enter one account per row, or import a .txt file of Username:Password lines.")
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {MUTED}; font-size: 10px;")
        lay.addWidget(desc)

        self._rows_scroll = QScrollArea()
        self._rows_scroll.setWidgetResizable(True)
        self._rows_scroll.setFrameShape(QFrame.Shape.NoFrame)
        rows_widget = QWidget()
        self._rows_lay = QVBoxLayout(rows_widget)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(6)
        self._rows_lay.addStretch(1)
        self._rows_scroll.setWidget(rows_widget)
        lay.addWidget(self._rows_scroll, 1)

        self._add_row()

        btn_row = QHBoxLayout()
        file_btn = QPushButton("Import from .txt")
        file_btn.clicked.connect(self._on_import_file)
        btn_row.addWidget(file_btn)
        btn_row.addStretch(1)
        ok_btn = QPushButton("Import")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._accept)
        cn_btn = QPushButton("Cancel")
        cn_btn.clicked.connect(self.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cn_btn)
        lay.addLayout(btn_row)

    def _add_row(self, username: str = "", password: str = ""):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        user_edit = QLineEdit()
        user_edit.setPlaceholderText("Username")
        user_edit.setText(username)
        pass_edit = QLineEdit()
        pass_edit.setPlaceholderText("Password")
        pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        pass_edit.setText(password)

        row.addWidget(user_edit, 1)
        row.addWidget(pass_edit, 1)

        row_widget = QWidget()
        row_widget.setLayout(row)
        self._rows_lay.insertWidget(self._rows_lay.count() - 1, row_widget)
        self._row_widgets.append((user_edit, pass_edit, row_widget))
        user_edit.textChanged.connect(lambda text, ue=user_edit: self._on_row_username_typed(ue, text))

    def _remove_row(self, index: int):
        _, _, row_widget = self._row_widgets.pop(index)
        self._rows_lay.removeWidget(row_widget)
        row_widget.setParent(None)
        row_widget.deleteLater()

    def _on_row_username_typed(self, user_edit: QLineEdit, text: str):
        idx = next((i for i, (u, _, _) in enumerate(self._row_widgets) if u is user_edit), None)
        if idx is None:
            return
        is_last = idx == len(self._row_widgets) - 1

        if text.strip():
            if is_last:
                self._add_row()
        else:
            if not is_last and idx == len(self._row_widgets) - 2:
                last_user, last_pass, _ = self._row_widgets[-1]
                if not last_user.text().strip() and not last_pass.text().strip():
                    self._remove_row(len(self._row_widgets) - 1)

    def _on_import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import User:Pass File", "", "Text Files (*.txt);;All Files (*)"
        )
        if not path:
            return
        pairs = actions.parse_user_pass_file(path)
        if not pairs:
            _show_error(self, "No accounts found", "No valid Username:Password lines were found in that file.")
            return
        for username, password in pairs:
            self._add_row(username, password)
        self._add_row()

    def _accept(self):
        pairs: list[tuple[str, str]] = []
        for user_edit, pass_edit, _ in self._row_widgets:
            username = user_edit.text().strip()
            password = pass_edit.text()
            if username and password:
                pairs.append((username, password))
        if not pairs:
            _show_error(self, "Missing Info", "Enter at least one Username:Password pair.")
            return
        self.pairs = pairs
        self.accept()


class _AddJavascriptDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.js_value = ""
        self.setWindowTitle("Add via Javascript")
        self.setFixedSize(480, 260)
        self.setStyleSheet(_DLG_STYLE)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel(
            "A browser will open for login.\n"
            "Optionally paste Javascript to execute after the page loads:"
        ))

        self._edit = QTextEdit()
        self._edit.setPlaceholderText("// optional JS\nconsole.log('hello');")
        lay.addWidget(self._edit, 1)

        btn_row = QHBoxLayout()
        ok_btn = QPushButton("Open Browser")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._accept)
        cn_btn = QPushButton("Cancel")
        cn_btn.clicked.connect(self.reject)
        btn_row.addStretch(1)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cn_btn)
        lay.addLayout(btn_row)

    def _accept(self):
        self.js_value = self._edit.toPlainText()
        self.accept()


class _EditNoteDialog(QDialog):
    def __init__(self, username: str, current_note: str, parent):
        super().__init__(parent)
        self.note_value = current_note
        self.setWindowTitle(f"Edit Note - {username}")
        self.setFixedSize(380, 150)
        self.setStyleSheet(_DLG_STYLE)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel(f"Note for {username}:"))

        self._entry = QLineEdit(current_note)
        self._entry.setPlaceholderText("Enter a note…")
        lay.addWidget(self._entry)

        btn_row = QHBoxLayout()
        clr_btn = QPushButton("Clear")
        clr_btn.clicked.connect(self._entry.clear)
        ok_btn = QPushButton("Save")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._accept)
        cn_btn = QPushButton("Cancel")
        cn_btn.clicked.connect(self.reject)
        btn_row.addWidget(clr_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cn_btn)
        lay.addLayout(btn_row)

    def _accept(self):
        self.note_value = self._entry.text()
        self.accept()


class _AutoRejoinAddWindow(QDialog):
    # Panel for adding accounts to auto rejoin and edit accounts
    # Left side: List of accounts
    # Right side: config form
    def __init__(self, manager, parent=None, edit_account=None, edit_config=None):
        super().__init__(parent)
        self.manager = manager
        self.result_configs: dict = {}
        self._edit_mode = edit_account is not None
        self._edit_account = edit_account
        self._edit_config = edit_config or {}

        self.setWindowTitle("Edit Auto-Rejoin" if self._edit_mode else "Add Account to Auto-Rejoin")
        # Size to tweak i keep forgetting
        # the 225 one is for edit
        # the other one is for add
        self.setFixedSize(225 if self._edit_mode else 550, 420)
        self.setSizeGripEnabled(False)
        self.setStyleSheet(_DLG_STYLE + f"""
            QListWidget {{
                background: {INPUT}; border: 1px solid {LINE};
                font-size: 11px; color: {TEXT};
            }}
            QListWidget::item:selected {{ background: {SELECT}; }}
            QPushButton#groupTab {{
                background: transparent; border: 1px solid {LINE};
                color: {MUTED}; font-size: 10px; padding: 2px 8px;
                min-height: 20px;
            }}
            QPushButton#groupTab:checked {{ background: {SELECT}; color: {TEXT}; }}
            QPushButton#groupTab:hover   {{ background: {SELECT}; }}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Title bar row
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel("Edit Auto-Rejoin" if self._edit_mode else "Add Account to Auto-Rejoin")
        lbl.setStyleSheet(f"color: {TEXT}; font-size: 13px; font-weight: bold;")
        title_row.addWidget(lbl)
        title_row.addStretch(1)
        close_btn = QPushButton("\u2715")
        close_btn.setFixedSize(22, 22)
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {MUTED}; font-size: 13px; }}"
            f"QPushButton:hover {{ color: {TEXT}; }}"
        )
        close_btn.clicked.connect(self.reject)
        title_row.addWidget(close_btn)
        root.addLayout(title_row)

        # Sub-title hint directly below the title
        self._hint_label = QLabel("Ctrl / Shift to select multiple accounts")
        self._hint_label.setStyleSheet(f"color: {MUTED}; font-size: 9px;")
        root.addWidget(self._hint_label)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(10)

        # Left side
        self._left_widget = QWidget()
        left = QVBoxLayout(self._left_widget)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)

        self._current_group: str | None = None

        # Group scroll bar
        self._gscroll = QScrollArea()
        self._gscroll.setWidgetResizable(True)
        self._gscroll.setFixedHeight(28)
        self._gscroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._gscroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._gscroll.setStyleSheet("background: transparent; border: none;")

        _gbar_widget = QWidget()
        _gbar_widget.setStyleSheet(".QWidget { background: transparent; }")
        self._gbar_lay = QHBoxLayout(_gbar_widget)
        self._gbar_lay.setContentsMargins(0, 0, 0, 0)
        self._gbar_lay.setSpacing(4)
        self._gscroll.setWidget(_gbar_widget)
        left.addWidget(self._gscroll)

        self._acc_list = QListWidget()
        self._acc_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        left.addWidget(self._acc_list, 1)

        body.addWidget(self._left_widget, 1)

        # Right side
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        right.setAlignment(Qt.AlignmentFlag.AlignTop)

        _LBL = f"color: {MUTED}; font-size: 10px;"
        _INP = (
            f"QLineEdit {{ background: {INPUT}; border: 1px solid {LINE};"
            f" color: {TEXT}; padding: 3px 5px; font-size: 11px; }}"
        )
        _SPN = (
            f"QSpinBox {{ background: {INPUT}; border: 1px solid {LINE};"
            f" color: {TEXT}; padding: 2px 4px; font-size: 11px; }}"
        )
        _CHK = (
            f"QCheckBox {{ color: {TEXT}; font-size: 11px; }}"
            f"QCheckBox::indicator {{ width: 13px; height: 13px; }}"
        )

        cfg_hdr = QLabel("Configuration")
        cfg_hdr.setStyleSheet(f"color: {TEXT}; font-size: 11px; font-weight: bold;")
        right.addWidget(cfg_hdr)

        # Account label for edit mode
        self._account_lbl = QLabel()
        self._account_lbl.setStyleSheet(f"color: {TEXT}; font-size: 11px; font-weight: bold;")
        right.addWidget(self._account_lbl)

        right.addWidget(QLabel("Place ID:", styleSheet=_LBL))
        self._place = QLineEdit()
        self._place.setPlaceholderText("e.g. 8562822414")
        self._place.setStyleSheet(_INP)
        self._place.setFixedWidth(200)
        right.addWidget(self._place)

        right.addWidget(QLabel("Private Server ID:", styleSheet=_LBL))
        self._ps = QLineEdit()
        self._ps.setPlaceholderText("optional")
        self._ps.setStyleSheet(_INP)
        self._ps.setFixedWidth(200)
        right.addWidget(self._ps)

        right.addWidget(QLabel("Job ID:", styleSheet=_LBL))
        self._job = QLineEdit()
        self._job.setPlaceholderText("optional")
        self._job.setStyleSheet(_INP)
        self._job.setFixedWidth(200)
        right.addWidget(self._job)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Interval:", styleSheet=_LBL))
        self._interval = QSpinBox()
        self._interval.setRange(5, 300)
        self._interval.setValue(10)
        self._interval.setSingleStep(5)
        self._interval.setSuffix(" s")
        self._interval.setStyleSheet(_SPN)
        self._interval.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row1.addWidget(self._interval)
        right.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Retries:", styleSheet=_LBL))
        self._retries = QSpinBox()
        self._retries.setRange(1, 50)
        self._retries.setValue(5)
        self._retries.setStyleSheet(_SPN)
        self._retries.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row2.addWidget(self._retries)
        right.addLayout(row2)

        self._presence_chk = QCheckBox("Check player presence")
        self._presence_chk.setChecked(True)
        self._presence_chk.setStyleSheet(_CHK)
        self._presence_chk.toggled.connect(self._update_presence_place_controls)
        right.addWidget(self._presence_chk)

        self._presence_place_chk = QCheckBox("Check if player is in PlaceID")
        self._presence_place_chk.setChecked(True)
        self._presence_place_chk.setStyleSheet(_CHK)
        right.addWidget(self._presence_place_chk)
        self._update_presence_place_controls()

        self._internet_chk = QCheckBox("Check internet before launch")
        self._internet_chk.setChecked(True)
        self._internet_chk.setStyleSheet(_CHK)
        right.addWidget(self._internet_chk)

        right.addStretch(1)

        # Save changes if edit mode
        # Add account if add mode
        self._add_btn = QPushButton("Save Changes" if self._edit_mode else "Add Account")
        self._add_btn.setFixedHeight(30)
        self._add_btn.setFixedWidth(200)
        self._add_btn.setStyleSheet(
            f"QPushButton {{ background: {SELECT}; border: 1px solid {LINE};"
            f"  min-height: 30px; font-weight: 700; text-align: center; color: {TEXT}; }}"
            f"QPushButton:hover   {{ background: #2E3038; }}"
            f"QPushButton:pressed {{ background: #16171C; }}"
        )
        self._add_btn.clicked.connect(self._on_add)
        right.addWidget(self._add_btn)

        body.addLayout(right)
        root.addLayout(body, 1)

        if self._edit_mode:
            self._apply_edit_mode()
        else:
            self._rebuild_group_bar()
            self._populate_list()

    def _apply_edit_mode(self):
        # Hide left panel for single account editing
        self._left_widget.hide()
        self._hint_label.hide()
        self._account_lbl.hide()

        # Pre-fill config values for the account being edited
        cfg = self._edit_config
        self._place.setText(cfg.get("place_id", ""))
        self._ps.setText(cfg.get("private_server", ""))
        self._job.setText(cfg.get("job_id", ""))
        self._interval.setValue(int(cfg.get("check_interval", 10)))
        self._retries.setValue(int(cfg.get("max_retries", 5)))
        self._presence_chk.setChecked(bool(cfg.get("check_presence", True)))
        self._presence_place_chk.setChecked(bool(cfg.get("check_place_id", True)))
        self._update_presence_place_controls()
        self._internet_chk.setChecked(bool(cfg.get("check_internet", True)))

    def _update_presence_place_controls(self):
        self._presence_place_chk.setEnabled(self._presence_chk.isChecked())

    def _rebuild_group_bar(self):
        while self._gbar_lay.count():
            child = self._gbar_lay.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
        for gval, glabel in [(None, "All")] + [(g, g) for g in groups.get_group_names()]:
            btn = QPushButton(glabel)
            btn.setObjectName("groupTab")
            btn.setCheckable(True)
            btn.setChecked(self._current_group == gval)
            btn.clicked.connect(lambda _=False, g=gval: self._set_group(g))
            self._gbar_lay.addWidget(btn)
        self._gbar_lay.addStretch(1)

    def _set_group(self, group_name):
        self._current_group = group_name
        self._rebuild_group_bar()
        self._populate_list()
    
    # Account list population
    def _populate_list(self):
        self._acc_list.clear()
        AV = avatars.AVATAR_SIZE
        ITEM_H = AV + 6

        items = list(self.manager.accounts.items())
        if self._current_group is not None:
            items = [(u, d) for u, d in items if groups.get_account_group(u) == self._current_group]

        for username, data in items:
            note = data.get("note", "") if isinstance(data, dict) else ""
            item = QListWidgetItem("")
            item.setSizeHint(QSize(0, ITEM_H))
            item.setData(Qt.ItemDataRole.UserRole, username)

            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(4, 0, 6, 0)
            rl.setSpacing(6)

            # Avatar
            av = QLabel()
            av.setFixedSize(AV, AV)
            av.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)

            # Use cached pixmap from main account list
            par = self.parent()
            cached_pix = None
            if par and hasattr(par, "_avatar_labels"):
                src_lbl = par._avatar_labels.get(username)
                if src_lbl:
                    cached_pix = src_lbl.pixmap()
            if cached_pix and not cached_pix.isNull():
                av.setPixmap(cached_pix)
            else:
                if par and hasattr(par, "_make_placeholder_pixmap"):
                    av.setPixmap(par._make_placeholder_pixmap(AV))
            rl.addWidget(av)

            name_lbl = QLabel(username)
            name_lbl.setObjectName("accountName")
            name_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            rl.addWidget(name_lbl)

            if note:
                sep = QLabel("|")
                sep.setObjectName("noteSep")
                sep.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                rl.addWidget(sep)
                note_lbl = QLabel(note)
                note_lbl.setObjectName("noteText")
                note_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter)
                rl.addWidget(note_lbl)

            rl.addStretch(1)
            row.setFixedHeight(ITEM_H)

            self._acc_list.addItem(item)
            self._acc_list.setItemWidget(item, row)

    def _on_add(self):
        place_id = self._place.text().strip()
        if not place_id:
            QMessageBox.warning(self, "Missing Place ID", "Enter a Place ID to monitor.")
            return
        if not place_id.isdigit():
            QMessageBox.critical(self, "Invalid Place ID", "Place ID must be a number.")
            return

        cfg = {
            "place_id": place_id,
            "private_server": self._ps.text().strip(),
            "job_id": self._job.text().strip(),
            "check_interval": self._interval.value(),
            "max_retries": self._retries.value(),
            "check_presence": self._presence_chk.isChecked(),
            "check_place_id": self._presence_place_chk.isChecked(),
            "check_internet": self._internet_chk.isChecked(),
        }

        if self._edit_mode:
            self.result_configs[self._edit_account] = cfg
        else:
            # In add mode, require account selection
            selected = [
                self._acc_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self._acc_list.count())
                if self._acc_list.item(i).isSelected()
            ]
            if not selected:
                QMessageBox.warning(self, "No Selection", "Select at least one account from the list.")
                return
            for account in selected:
                self.result_configs[account] = cfg.copy()
        self.accept()

# Tiny message helpers
def _show_error(parent, title: str, msg: str):
    if not msg:
        return
    dlg = QMessageBox(parent)
    dlg.setWindowTitle(title)
    dlg.setText(msg)
    dlg.setIcon(QMessageBox.Icon.Critical)
    dlg.setStyleSheet(f"QMessageBox {{ background: {BG}; color: {TEXT}; }}")
    dlg.exec()


def _show_info(parent, title: str, msg: str):
    dlg = QMessageBox(parent)
    dlg.setWindowTitle(title)
    dlg.setText(msg)
    dlg.setIcon(QMessageBox.Icon.Information)
    dlg.setStyleSheet(f"QMessageBox {{ background: {BG}; color: {TEXT}; }}")
    dlg.exec()


# Palette
def apply_palette(app: QApplication) -> None:
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor(BG))
    p.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    p.setColor(QPalette.ColorRole.Base, QColor(INPUT))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor(PANEL))
    p.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    p.setColor(QPalette.ColorRole.Button, QColor(INPUT))
    p.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor(PANEL))
    p.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    p.setColor(QPalette.ColorRole.Highlight, QColor(SELECT))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor(TEXT))
    app.setPalette(p)


class _PasswordDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.password_value = ""
        self.setWindowTitle("Password Required")
        self.setFixedSize(360, 130)
        self.setStyleSheet(_DLG_STYLE)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.MSWindowsFixedSizeDialogHint)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)

        lay.addWidget(QLabel("Enter your password to unlock:"))

        self._entry = QLineEdit()
        self._entry.setEchoMode(QLineEdit.EchoMode.Password)
        self._entry.setPlaceholderText("Password")
        self._entry.returnPressed.connect(self._on_accept)
        lay.addWidget(self._entry)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        ok_btn = QPushButton("Unlock")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_accept)
        cn_btn = QPushButton("Cancel")
        cn_btn.clicked.connect(self.reject)
        btn_row.addWidget(ok_btn)
        btn_row.addWidget(cn_btn)
        lay.addLayout(btn_row)

    def _on_accept(self):
        self.password_value = self._entry.text()
        self.accept()


RELAUNCH_ARG = "--relaunched"
_PASSWORD_ATTEMPTS = 5
_INSTANCE_MUTEX = None


def _instance_key() -> str:
    # One instance per data folder: two copies sharing saved_accounts.json each
    # overwrite the other's changes, and a second copy keeps the exe locked so
    # the updater cannot replace it. Separate installs still run side by side.
    data_dir = os.path.normcase(os.path.abspath(get_data_dir()))
    return "NightManager-" + hashlib.sha256(data_dir.encode("utf-8")).hexdigest()[:16]


def _claim_single_instance(wait_seconds: float) -> bool:
    """True when no other NIGHT MANAGER is using this data folder."""
    global _INSTANCE_MUTEX
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.CreateMutexW(None, False, "Local\\" + _instance_key())
    if not handle:
        # Access denied means an elevated copy owns it; any other failure lets us run.
        return ctypes.get_last_error() != 5
    # WAIT_OBJECT_0 or WAIT_ABANDONED (the previous owner exited) both hand us ownership.
    if kernel32.WaitForSingleObject(handle, int(wait_seconds * 1000)) in (0x0, 0x80):
        _INSTANCE_MUTEX = handle # held until the process exits
        return True
    kernel32.CloseHandle(handle)
    return False


def _signal_running_instance(data: bytes = b"show") -> bool:
    socket = QLocalSocket()
    socket.connectToServer(_instance_key())
    if not socket.waitForConnected(1500):
        return False
    socket.write(data)
    socket.flush()
    socket.waitForBytesWritten(500)
    socket.disconnectFromServer()
    return True


def _listen_for_other_instances(window) -> None:
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(_instance_key()):
        QLocalServer.removeServer(_instance_key())
        if not server.listen(_instance_key()):
            print(f"[WARNING] Single-instance listener unavailable: {server.errorString()}")
            return

    buffers: dict[int, bytearray] = {}

    def _read(socket) -> None:
        buffers.setdefault(id(socket), bytearray()).extend(bytes(socket.readAll()))

    def _on_message(socket) -> None:
        _read(socket)
        data = bytes(buffers.pop(id(socket), b""))
        socket.deleteLater()
        command = cli_mod.decode(data)
        if command is None:
            window._show_from_tray()
        else:
            window._run_cli_command(command)

    def _on_connection():
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            socket.readyRead.connect(lambda s=socket: _read(s))
            socket.disconnected.connect(lambda s=socket: _on_message(s))
            if socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
                _on_message(socket)

    server.newConnection.connect(_on_connection)


def _stop_app_signup() -> None:
    """Exit during an app signup: close the Roblox app and put the user's files back first."""
    from features import app_signup

    app_signup.shutdown()


def _recover_app_signup() -> None:
    """Start after a crash during an app signup: put the user's Roblox files back."""
    try:
        from features import app_signup

        app_signup.recover_interrupted_signup()
    except Exception as exc:
        print(f"[Account Creator] Restore check failed: {type(exc).__name__}: {exc}")


def _clean_obsolete() -> None:
    try:
        from features import obsolete

        obsolete.clean()
    except Exception as exc:
        print(f"[WARNING] Leftover cleanup: {type(exc).__name__}: {exc}")


def _sweep_stale_temp_files() -> None:
    try:
        updater_mod.cleanup_stale_update_dirs()
        cleanup_stale_login_profiles()
    except Exception as exc:
        print(f"[WARNING] Temp cleanup failed: {exc}")


def main(icon_path: str | None = None) -> int:
    # QApplication MUST exist before any QWidget / QDialog is created.
    # Create it first, before setup_encryption() and before _PasswordDialog.
    diagnostics.set_startup_stage("creating QApplication")
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Segoe UI", 10))
    apply_palette(app)
    diagnostics.set_startup_stage("QApplication ready")

    try:
        cli_command = cli_mod.parse(sys.argv[1:])
    except cli_mod.CliError as exc:
        QMessageBox.warning(None, APP_NAME, f"{exc}.\n\nUsage:\n{cli_mod.USAGE}")
        return 2

    # A relaunch (e.g. as administrator) starts before the old window has closed.
    if not _claim_single_instance(20.0 if RELAUNCH_ARG in sys.argv else 0.0):
        if not _signal_running_instance(cli_mod.encode(cli_command) if cli_command else b"show"):
            QMessageBox.information(
                None, APP_NAME,
                f"{APP_NAME} is already running. Look for it in the system tray.",
            )
        return 0
    threading.Thread(target=_sweep_stale_temp_files, daemon=True, name="TempSweep").start()
    threading.Thread(target=_clean_obsolete, daemon=True, name="ObsoleteSweep").start()

    password = None
    try:
        diagnostics.set_startup_stage("loading encryption settings")
        data_folder = get_data_dir()
        os.makedirs(data_folder, exist_ok=True)
        recover_interrupted_encryption_switch(data_folder)
        _recover_app_signup()
        enc_cfg = EncryptionConfig(os.path.join(data_folder, "encryption_config.json"))
        password_required = (
            enc_cfg.is_encryption_enabled()
            and enc_cfg.get_encryption_method() == "password"
        )
    except Exception as exc:
        crash_path = diagnostics.report_exception(
            "Loading encryption settings",
            exc,
            fatal=True,
        )
        _show_error(
            None,
            "Encryption Settings Error",
            "The encryption settings could not be loaded.\n\n"
            f"Details were saved to:\n{crash_path}",
        )
        return 1

    recovery_code = None
    for attempt in range(_PASSWORD_ATTEMPTS):
        if password_required:
            wait = vault_throttle_mod.wait_seconds()
            if wait:
                _show_error(
                    None, "Too Many Wrong Passwords",
                    f"Too many wrong passwords in a row. Try again in {wait} s.\n\n"
                    "Error code: ACCOUNT_PASSWORD_THROTTLED",
                )
                return 1
            dlg = _PasswordDialog()
            if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.password_value:
                _show_error(None, "Error", "Password is required.")
                return 1
            password = dlg.password_value
        try:
            diagnostics.set_startup_stage("initializing account manager")
            manager = RobloxAccountManager(password=password, recovery_code=recovery_code)
            if password_required:
                wrong = vault_throttle_mod.note_success()
                if wrong:
                    print(f"[WARNING] {wrong} wrong password tr{'y' if wrong == 1 else 'ies'} since the last unlock")
                    _show_info(
                        None, "Wrong Passwords Since Last Unlock",
                        f"Someone typed a wrong master password {wrong} time(s) since the last unlock.",
                    )
            break
        except VaultLockedError as exc:
            print(f"[WARNING] VAULT_LOCKED: {exc}")
            code, ok = QInputDialog.getText(
                None, "Recovery Code",
                "Windows couldn't open NIGHT MANAGER's vault on this Windows account\n"
                "(for example after Windows was reinstalled or the profile was reset).\n\n"
                "Enter the recovery code you saved when you turned the vault on:"
                + ("\n\nThat code didn't open the vault." if recovery_code else ""),
            )
            if not ok or not code.strip():
                _show_error(
                    None, "Vault Locked",
                    "The accounts stay locked without the recovery code. The files were not changed.\n\n"
                    "Error code: VAULT_LOCKED",
                )
                return 1
            recovery_code = code
            continue
        except AccountPasswordError as exc:
            print(f"[ERROR] ACCOUNT_PASSWORD_INVALID: {exc}")
            vault_throttle_mod.note_fail()
            if vault_throttle_mod.wait_seconds():
                _show_error(
                    None, "Invalid Password",
                    "The password could not unlock the encrypted account data.\n\n"
                    f"Too many wrong tries: wait {vault_throttle_mod.wait_seconds()} s before the next one.\n\n"
                    "Error code: ACCOUNT_PASSWORD_INVALID",
                )
                return 1
            remaining = _PASSWORD_ATTEMPTS - attempt - 1
            _show_error(
                None,
                "Invalid Password",
                "The password could not unlock the encrypted account data."
                + (f" {remaining} attempt(s) left." if remaining else "")
                + "\n\nError code: ACCOUNT_PASSWORD_INVALID",
            )
            if remaining:
                continue
            return 1
        except PasswordRequiredError as exc:
            print(f"[ERROR] ACCOUNT_PASSWORD_REQUIRED: {exc}")
            _show_error(
                None,
                "Password Required",
                "A password is required to open the encrypted account data.\n\n"
                "Error code: ACCOUNT_PASSWORD_REQUIRED",
            )
            return 1
        except HardwareAccountDecryptionError as exc:
            crash_path = diagnostics.report_exception(
                "Opening hardware-encrypted account data",
                exc,
                fatal=True,
            )
            _show_error(
                None,
                "Hardware Encryption Error",
                "The hardware-encrypted account data could not be opened on "
                "this computer. The original file was not changed.\n\n"
                "Error code: ACCOUNT_HARDWARE_DECRYPTION_FAILED\n\n"
                f"Details were saved to:\n{crash_path}",
            )
            return 1
        except AccountDataError as exc:
            crash_path = diagnostics.report_exception(
                "Loading saved account data",
                exc,
                fatal=True,
            )
            _show_error(
                None,
                "Account Data Error",
                "The saved account data could not be loaded. The original "
                "file was not changed.\n\n"
                "Error code: ACCOUNT_DATA_INVALID\n\n"
                f"Details were saved to:\n{crash_path}",
            )
            return 1
        except Exception as exc:
            crash_path = diagnostics.report_exception(
                "Initializing account manager",
                exc,
                fatal=True,
            )
            _show_error(
                None,
                "Account Manager Could Not Start",
                "The account data could not be loaded.\n\n"
                f"Details were saved to:\n{crash_path}",
            )
            return 1
    else:
        # Only recovery-code tries can run the loop out without returning.
        _show_error(
            None, "Vault Locked",
            "None of the recovery codes opened the vault. The files were not changed.\n\n"
            "Error code: VAULT_LOCKED",
        )
        return 1

    if not icon_path or not os.path.exists(icon_path):
        icon_path = os.path.join(get_data_dir(), "icon.ico")
        if not os.path.exists(icon_path):
            _alt = get_resource_path("assets", "icon.ico")
            icon_path = _alt if os.path.exists(_alt) else None

    if icon_path and os.path.exists(icon_path):
        try:
            app.setApplicationIcon(QIcon(icon_path))
            app.setWindowIcon(QIcon(icon_path))
        except Exception:
            pass

    try:
        diagnostics.set_startup_stage("creating main window")
        window = AccountManagerUIQt(manager, icon_path=icon_path)
        app.aboutToQuit.connect(window._perform_shutdown_cleanup)
    except Exception as exc:
        crash_path = diagnostics.report_exception(
            "Creating the main window",
            exc,
            fatal=True,
        )
        _show_error(
            None,
            f"{APP_NAME} Could Not Start",
            "The main window could not be created.\n\n"
            f"Details were saved to:\n{crash_path}",
        )
        return 1

    _listen_for_other_instances(window)
    window.show()
    diagnostics.mark_ui_ready()
    if cli_command and cli_command.get("cmd") != "show":
        window._pending_cli = cli_command
        QTimer.singleShot(2500, window._run_pending_cli)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
