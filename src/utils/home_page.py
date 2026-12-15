"""
utils/home_page.py
Home: the one page for playing. A slim status strip (accounts, clients in game, Auto-Rejoin,
memory, CPU) and a banner when something needs you (an outage, a banned or locked account,
a client being restarted to free memory). Below it, the account list on the left and a dock on the right:
Play (the launch box), Discover (game charts), Servers (a game's public servers) and Live
(running clients, what happened lately, window actions).

The window builds the account list and the Play, Discover and Servers panes and hands them
in. It sends a snapshot (`HomeData`) every couple of seconds, and the page calls back for
actions, so it imports nothing from ui.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QSizePolicy, QSplitter, QStackedWidget, QVBoxLayout, QWidget,
)


@dataclass
class HomeData:
    accounts: int = 0
    flagged: list[str] = field(default_factory=list)      # "name (banned)" etc.
    clients: list[dict] = field(default_factory=list)      # tracker snapshots
    game_names: dict = field(default_factory=dict)
    rejoin_active: int = 0
    rejoin_configured: int = 0
    memory_percent: float = 0.0
    memory_used_gb: float = 0.0
    memory_total_gb: float = 0.0
    cpu_percent: float = 0.0
    outage: str = ""                                       # "" or what is going on
    memory_held: str = ""
    activity: list[dict] = field(default_factory=list)     # newest first
    activity_labels: dict = field(default_factory=dict)
    countdown: str = ""
    streamer: bool = False
    avatar_for: Callable | None = None                     # username -> QPixmap


def greeting(hour: int) -> str:
    if 5 <= hour < 12:
        return "Good morning"
    if 12 <= hour < 18:
        return "Good afternoon"
    if 18 <= hour < 23:
        return "Good evening"
    return "Up late"


def summary_line(data: HomeData) -> str:
    in_game = sum(1 for c in data.clients if c.get("state") == "in game")
    parts = []
    if data.clients:
        parts.append(f"{in_game} of {len(data.clients)} client(s) in game")
    else:
        parts.append("No clients running")
    if data.rejoin_active:
        parts.append(f"Auto-Rejoin watching {data.rejoin_active}")
    if data.outage:
        parts.append("Roblox is having trouble")
    elif not data.flagged and not data.memory_held:
        parts.append("all quiet")
    return "  ·  ".join(parts)


def _ago(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


def _uptime(seconds: float) -> str:
    minutes = int(max(0, seconds) // 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d}"


class _Stat(QWidget):
    """One figure in the status strip: value, caption, a faint line under it, and a thin
    bar for the ones that are a share of something."""

    def __init__(self, caption: str, on_click: Callable[[], None] | None, colors: dict, bar: bool = False):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("homeStat")
        self.on_click = on_click
        if on_click:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.value = QLabel("-")
        top.addWidget(self.value, 0, Qt.AlignmentFlag.AlignBottom)
        self.sub = QLabel("")
        self.sub.setStyleSheet(f"color: {colors['faint']}; font-size: 11px; padding-bottom: 3px;")
        top.addWidget(self.sub, 1, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(top)
        self.caption = QLabel(caption.upper())
        self.caption.setStyleSheet(f"color: {colors['muted']}; font-size: 10px; letter-spacing: 1px;")
        lay.addWidget(self.caption)
        self.bar = QFrame()
        self.bar.setFixedHeight(2)
        self.bar_fill = QFrame(self.bar)
        self.bar_fill.setFixedHeight(2)
        self.bar.setStyleSheet(f"background: {colors['line'] if bar else 'transparent'}; border-radius: 1px;")
        lay.addSpacing(4)
        lay.addWidget(self.bar)
        self._fraction = 0.0
        self._colors = colors
        self._tone = None             # restyling is costly in Qt: only when the tone changes
        self._bar_tone = None
        self._paint_value("")

    def _paint_value(self, tone: str) -> None:
        color = {"bad": self._colors["danger"], "warn": self._colors["warn"],
                 "ok": self._colors["ok"]}.get(tone, self._colors["text"])
        self.value.setStyleSheet(f"font-size: 20px; font-weight: 600; color: {color};")

    def set(self, value: str, sub: str = "", fraction: float | None = None, tone: str = "") -> None:
        if value != self.value.text():
            self.value.setText(value)
        if sub != self.sub.text():
            self.sub.setText(sub)
        if tone != self._tone:
            self._tone = tone
            self._paint_value(tone)
        if fraction is not None:
            if tone != self._bar_tone:
                self._bar_tone = tone
                fill = {"bad": self._colors["danger"], "warn": self._colors["warn"]}.get(tone, self._colors["accent"])
                self.bar_fill.setStyleSheet(f"background: {fill}; border-radius: 1px;")
            self._fraction = max(0.0, min(1.0, fraction))
            self._resize_fill()

    def _resize_fill(self) -> None:
        self.bar_fill.setFixedWidth(int(self.bar.width() * self._fraction))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_fill()

    def mouseReleaseEvent(self, event):
        if self.on_click and event.button() == Qt.MouseButton.LeftButton:
            self.on_click()
        super().mouseReleaseEvent(event)


class HomePage(QWidget):
    pane_changed = Signal(str)

    def __init__(self, *, colors: dict, actions: dict[str, Callable], accounts: QWidget,
                 panes: list[tuple[str, str, QWidget]], open_pane: Callable[[str], None] | None = None,
                 parent=None):
        """`accounts`: the account list card. `panes`: (key, label, widget) for the dock, in
        order; two keys may share a widget (Discover and Servers do). A Live pane is added
        last. `actions`: accounts(), clients(), rejoin(), performance(), tile(), minimize(),
        restore(), stop_all(), focus_client(key), activity(), split_changed(sizes).
        `open_pane(key)`: what Ctrl+1..4 call, so they open Home from any page."""
        super().__init__(parent)
        self.colors = colors
        self.actions = actions
        self._open_pane = open_pane or self.show_pane
        c = colors

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 10)
        lay.setSpacing(10)

        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        lay.addWidget(self.banner)

        strip = QFrame()
        strip.setObjectName("card")
        strip.setStyleSheet(
            f"QWidget#homeStat {{ background: transparent; border-radius: 8px; }}"
            f"QWidget#homeStat:hover {{ background: {c['hover']}; }}"
        )
        strip_lay = QHBoxLayout(strip)
        strip_lay.setContentsMargins(4, 4, 4, 4)
        strip_lay.setSpacing(0)
        self.t_accounts = _Stat("Accounts", lambda: self.actions["accounts"](), c)
        self.t_clients = _Stat("In game", lambda: self.actions["clients"](), c)
        self.t_rejoin = _Stat("Auto-Rejoin", lambda: self.actions["rejoin"](), c)
        self.t_memory = _Stat("Memory", lambda: self.actions["performance"](), c, bar=True)
        self.t_cpu = _Stat("CPU", lambda: self.actions["performance"](), c, bar=True)
        for index, stat in enumerate((self.t_accounts, self.t_clients, self.t_rejoin, self.t_memory, self.t_cpu)):
            if index:
                rule = QFrame()
                rule.setFixedWidth(1)
                rule.setStyleSheet(f"background: {c['line']}; margin: 10px 0;")
                strip_lay.addWidget(rule)
            strip_lay.addWidget(stat, 1)
        self.t_accounts.setToolTip("Search your accounts")
        self.t_clients.setToolTip("Open Clients")
        self.t_rejoin.setToolTip("Open Auto-Rejoin")
        self.t_memory.setToolTip("Performance settings")
        self.t_cpu.setToolTip("Performance settings")
        lay.addWidget(strip)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(12)
        self.splitter.setStyleSheet("QSplitter::handle { background: transparent; }")
        accounts.setMinimumWidth(300)
        self.splitter.addWidget(accounts)
        self.splitter.addWidget(self._dock(panes))
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.splitterMoved.connect(
            lambda *_: self.actions.get("split_changed", lambda _s: None)(self.splitter.sizes()))
        lay.addWidget(self.splitter, 1)

    # dock

    def _dock(self, panes: list[tuple[str, str, QWidget]]) -> QFrame:
        dock = QFrame()
        dock.setObjectName("card")
        dock.setMinimumWidth(360)
        lay = QVBoxLayout(dock)
        lay.setContentsMargins(14, 8, 14, 14)
        lay.setSpacing(10)

        tabs = QFrame()
        tabs.setObjectName("segmented")
        tabs.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        tabs_lay = QHBoxLayout(tabs)
        tabs_lay.setContentsMargins(0, 0, 0, 0)
        tabs_lay.setSpacing(2)
        group = QButtonGroup(tabs)
        group.setExclusive(True)
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget { background: transparent; }")
        self._pane_index: dict[str, int] = {}
        self._pane_btns: dict[str, QPushButton] = {}
        self._pane = ""
        for number, (key, label, widget) in enumerate([*panes, ("live", "Live", self._live_pane())], start=1):
            index = self.stack.indexOf(widget)
            if index < 0:
                index = self.stack.addWidget(widget)
            self._pane_index[key] = index
            button = QPushButton(label)
            button.setObjectName("segment")
            button.setCheckable(True)
            button.setMinimumHeight(30)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"Ctrl+{number}")
            button.clicked.connect(lambda _=False, k=key: self.show_pane(k))
            group.addButton(button)
            tabs_lay.addWidget(button)
            self._pane_btns[key] = button
            shortcut = QShortcut(QKeySequence(f"Ctrl+{number}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda k=key: self._open_pane(k))
        tabs_lay.addStretch(1)
        lay.addWidget(tabs)
        lay.addWidget(self.stack, 1)
        self.show_pane(panes[0][0] if panes else "live")
        return dock

    @property
    def pane(self) -> str:
        return self._pane

    def show_pane(self, key: str) -> None:
        if key not in self._pane_index:
            return
        changed = key != self._pane
        self._pane = key
        self._pane_btns[key].setChecked(True)
        self.stack.setCurrentIndex(self._pane_index[key])
        if changed:
            self.pane_changed.emit(key)

    def _section(self, title: str, link: str = "", on_link=None) -> QHBoxLayout:
        head = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("fieldLabel")
        head.addWidget(label)
        head.addStretch(1)
        if link:
            button = QPushButton(link)
            button.setObjectName("linkButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(on_link)
            head.addWidget(button)
        return head

    def _live_pane(self) -> QWidget:
        pane = QWidget()
        pane.setStyleSheet(".QWidget { background: transparent; }")
        lay = QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        lay.addLayout(self._section("Running now", "Open Clients", lambda: self.actions["clients"]()))
        self.client_list = QListWidget()
        self.client_list.setMinimumHeight(90)
        self.client_list.setFrameShape(QFrame.Shape.NoFrame)
        self.client_list.itemDoubleClicked.connect(self._focus_item)
        self.client_list.setToolTip("Double-click to bring a client to the front")
        self.client_list.setIconSize(QSize(28, 28))
        self.client_list.setSpacing(2)
        lay.addWidget(self.client_list, 3)
        self.countdown = QLabel("")
        self.countdown.setStyleSheet(f"color: {self.colors['accent_text']}; font-size: 11px;")
        self.countdown.setWordWrap(True)
        lay.addWidget(self.countdown)

        grid = QGridLayout()
        grid.setSpacing(6)
        for index, (label, key) in enumerate((("Tile windows", "tile"), ("Minimize all", "minimize"),
                                               ("Restore all", "restore"))):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, k=key: self.actions[k]())
            grid.addWidget(button, 0, index)
        lay.addLayout(grid)

        lay.addSpacing(6)
        lay.addLayout(self._section("Lately", "Full log", lambda: self.actions["activity"]()))
        self.activity_list = QListWidget()
        self.activity_list.setMinimumHeight(90)
        self.activity_list.setFrameShape(QFrame.Shape.NoFrame)
        self.activity_list.setWordWrap(True)
        lay.addWidget(self.activity_list, 2)

        stop = QPushButton("Stop All")
        stop.setObjectName("danger")
        stop.setCursor(Qt.CursorShape.PointingHandCursor)
        stop.setToolTip("Close every client and stop Auto-Rejoin")
        stop.clicked.connect(lambda: self.actions["stop_all"]())
        lay.addWidget(stop)
        return pane

    def _focus_item(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if key:
            self.actions["focus_client"](key)

    # data

    def update_data(self, data: HomeData) -> None:
        c = self.colors
        problems = []
        if data.outage:
            problems.append(("bad", data.outage))
        if data.flagged:
            shown = ", ".join(data.flagged[:4]) + (f" +{len(data.flagged) - 4}" if len(data.flagged) > 4 else "")
            problems.append(("warn", f"Needs a look: {shown}"))
        if data.memory_held:
            problems.append(("warn", data.memory_held))
        if problems:
            tone = "bad" if any(t == "bad" for t, _ in problems) else "warn"
            color = c["danger"] if tone == "bad" else c["warn"]
            style = (f"background: {c['card']}; border: 1px solid {color}; border-radius: 8px;"
                     f" padding: 10px 14px; color: {color};")
            if style != self.banner.styleSheet():
                self.banner.setStyleSheet(style)
            self.banner.setText("\n".join(text for _, text in problems))
            self.banner.setVisible(True)
        else:
            self.banner.setVisible(False)

        self.t_accounts.set(str(data.accounts),
                            f"{len(data.flagged)} need a look" if data.flagged else "all good",
                            tone="warn" if data.flagged else "")
        in_game = sum(1 for x in data.clients if x.get("state") == "in game")
        troubled = sum(1 for x in data.clients if x.get("state") == "disconnected" or x.get("hung"))
        self.t_clients.set(f"{in_game}/{len(data.clients)}" if data.clients else "0",
                           f"{troubled} in trouble" if troubled else ("all playing" if data.clients else "none running"),
                           tone="bad" if troubled else ("ok" if data.clients else ""))
        self.t_rejoin.set(str(data.rejoin_active),
                          f"of {data.rejoin_configured} set up" if data.rejoin_configured else "not set up",
                          tone="ok" if data.rejoin_active else "")
        mem_tone = "bad" if data.memory_percent >= 92 else ("warn" if data.memory_percent >= 80 else "")
        self.t_memory.set(f"{data.memory_percent:.0f}%", f"{data.memory_used_gb:.1f} of {data.memory_total_gb:.0f} GB",
                          data.memory_percent / 100.0, mem_tone)
        cpu_tone = "bad" if data.cpu_percent >= 95 else ("warn" if data.cpu_percent >= 85 else "")
        self.t_cpu.set(f"{data.cpu_percent:.0f}%", "whole PC", data.cpu_percent / 100.0, cpu_tone)

        live = f"Live  {len(data.clients)}" if data.clients else "Live"
        if self._pane_btns["live"].text() != live:
            self._pane_btns["live"].setText(live)
        self._fill_clients(data)
        self._fill_activity(data)
        self.countdown.setText(data.countdown)
        self.countdown.setVisible(bool(data.countdown))

    def _fill_clients(self, data: HomeData) -> None:
        # Refilled only when something shown changed: no flicker, no work most ticks.
        signature = (data.streamer, tuple(
            (c.get("pid"), c.get("state"), c.get("hung"), c.get("place_id"), int(c.get("uptime", 0) // 60),
             round(c.get("fps") or 0), data.game_names.get(str(c.get("place_id") or ""), ""))
            for c in data.clients))
        if signature == getattr(self, "_clients_signature", None):
            return
        self._clients_signature = signature
        current = self.client_list.currentItem()
        keep = current.data(Qt.ItemDataRole.UserRole) if current else None
        self.client_list.clear()
        if not data.clients:
            item = QListWidgetItem("Nothing running. Pick accounts on the left and press Join.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.client_list.addItem(item)
            return
        show_avatars = data.avatar_for is not None and not data.streamer
        marks = {"in game": "●", "joining": "◐", "starting": "○", "teleporting": "◐", "disconnected": "✕"}
        for index, client in enumerate(sorted(data.clients, key=lambda x: x.get("create_time", 0)), start=1):
            name = client.get("username") or f"PID {client.get('pid')}"
            if data.streamer and client.get("username"):
                name = f"Client {index}"
            game = data.game_names.get(str(client.get("place_id") or ""), "") or (
                f"Place {client['place_id']}" if client.get("place_id") else "not in a game yet")
            state = "not responding" if client.get("hung") else client.get("state", "")
            extra = f"  ·  {client['fps']:.0f} FPS" if client.get("fps") else ""
            mark = "" if show_avatars else f"{marks.get(client.get('state', ''), '○')}  "
            pad = "" if show_avatars else "     "
            item = QListWidgetItem(f"{mark}{name}  —  {game}\n{pad}{state}  ·  {_uptime(client.get('uptime', 0))}{extra}")
            if show_avatars and client.get("username"):
                pix = data.avatar_for(client["username"])
                if pix is not None and not pix.isNull():
                    item.setIcon(QIcon(pix))
            key = (client.get("pid"), client.get("create_time"))
            item.setData(Qt.ItemDataRole.UserRole, key)
            if client.get("hung") or client.get("state") == "disconnected":
                item.setForeground(Qt.GlobalColor.red)
            self.client_list.addItem(item)
            if keep == key:
                self.client_list.setCurrentItem(item)

    def _fill_activity(self, data: HomeData) -> None:
        newest = data.activity[0].get("at") if data.activity else None
        signature = (newest, len(data.activity), data.streamer, int(time.time() // 60))
        if signature == getattr(self, "_activity_signature", None):
            return
        self._activity_signature = signature
        self.activity_list.clear()
        if not data.activity:
            item = QListWidgetItem("Nothing yet. Drops, rejoins, outages and sign-in trouble show up here.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.activity_list.addItem(item)
            return
        now = time.time()
        for row in data.activity[:30]:
            label = data.activity_labels.get(row.get("kind", ""), row.get("kind", ""))
            who = row.get("account") or ""
            if data.streamer and who:
                who = "an account"
            detail = row.get("detail") or ""
            # "place 1234" reads better as the game's name when it is known.
            detail = re.sub(r"\bplace (\d+)",
                            lambda m: data.game_names.get(m.group(1)) or m.group(0), detail)
            text = f"{_ago(now - float(row.get('at', 0) or 0))}  ·  {label}" + (f"  ·  {who}" if who else "")
            if detail:
                text += f"\n     {detail}"
            item = QListWidgetItem(text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.activity_list.addItem(item)
