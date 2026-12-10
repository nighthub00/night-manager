"""
utils/home_page.py
Home: everything at a glance. Tiles for accounts, clients in game, Auto-Rejoin, memory and
CPU; a banner when something needs you (an outage, a banned or locked account, memory
held by the guard); the running clients; what happened lately; and quick actions.

The window hands the page a snapshot (`HomeData`) every couple of seconds, and the page
calls back for actions, so it imports nothing from ui.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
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
    favourites: list[dict] = field(default_factory=list)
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


class _Tile(QFrame):
    def __init__(self, caption: str, on_click: Callable[[], None] | None, colors: dict):
        super().__init__()
        self.setObjectName("card")
        self.on_click = on_click
        if on_click:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(2)
        self.value = QLabel("-")
        self.value.setStyleSheet(f"font-size: 26px; font-weight: 600; color: {colors['text']};")
        lay.addWidget(self.value)
        self.caption = QLabel(caption.upper())
        self.caption.setStyleSheet(f"color: {colors['muted']}; font-size: 10px; letter-spacing: 1px;")
        lay.addWidget(self.caption)
        self.sub = QLabel("")
        self.sub.setStyleSheet(f"color: {colors['faint']}; font-size: 11px;")
        lay.addWidget(self.sub)
        self.bar = QFrame()
        self.bar.setFixedHeight(3)
        self.bar_fill = QFrame(self.bar)
        self.bar_fill.setFixedHeight(3)
        self.bar.setStyleSheet("background: transparent;")
        lay.addWidget(self.bar)
        self._fraction = 0.0
        self._colors = colors
        self._tone = None             # restyling is costly in Qt: only when the tone changes
        self._bar_tone = None

    def set(self, value: str, sub: str = "", fraction: float | None = None, tone: str = "") -> None:
        if value != self.value.text():
            self.value.setText(value)
        if sub != self.sub.text():
            self.sub.setText(sub)
        if tone != self._tone:
            self._tone = tone
            color = {"bad": self._colors["danger"], "warn": self._colors["warn"],
                     "ok": self._colors["ok"]}.get(tone, self._colors["text"])
            self.value.setStyleSheet(f"font-size: 26px; font-weight: 600; color: {color};")
        if fraction is not None:
            if self._bar_tone is None:
                self.bar.setStyleSheet(f"background: {self._colors['line']}; border-radius: 1px;")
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
    def __init__(self, *, colors: dict, actions: dict[str, Callable], parent=None):
        """`actions`: go(page), settings(category), join_favourite(fav), palette(), tile(),
        minimize(), restore(), stop_all(), focus_client(key), activity()."""
        super().__init__(parent)
        self.colors = colors
        self.actions = actions
        self._favourites: list[dict] = []

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        body = QWidget()
        body.setStyleSheet(".QWidget { background: transparent; }")
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(10, 4, 10, 10)
        lay.setSpacing(12)

        hello = QHBoxLayout()
        words = QVBoxLayout()
        words.setSpacing(2)
        self.greeting = QLabel("")
        self.greeting.setStyleSheet(f"font-size: 22px; font-weight: 600; color: {colors['text']};")
        words.addWidget(self.greeting)
        self.summary = QLabel("")
        self.summary.setStyleSheet(f"color: {colors['muted']};")
        words.addWidget(self.summary)
        hello.addLayout(words, 1)
        palette_btn = QPushButton("  Search anything   Ctrl+K")
        palette_btn.setObjectName("ghost")
        palette_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        palette_btn.clicked.connect(lambda: self.actions["palette"]())
        hello.addWidget(palette_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(hello)

        self.banner = QLabel("")
        self.banner.setWordWrap(True)
        self.banner.setVisible(False)
        lay.addWidget(self.banner)

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.t_accounts = _Tile("Accounts", lambda: self.actions["go"](0), colors)
        self.t_clients = _Tile("In game", lambda: self.actions["go"](9), colors)
        self.t_rejoin = _Tile("Auto-Rejoin", lambda: self.actions["go"](1), colors)
        self.t_memory = _Tile("Memory", lambda: self.actions["settings"](6), colors)
        self.t_cpu = _Tile("CPU", lambda: self.actions["settings"](6), colors)
        for tile in (self.t_accounts, self.t_clients, self.t_rejoin, self.t_memory, self.t_cpu):
            tiles.addWidget(tile)
        lay.addLayout(tiles)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        grid.addWidget(self._clients_card(), 0, 0)
        grid.addWidget(self._activity_card(), 0, 1)
        grid.setColumnStretch(0, 3)
        grid.setColumnStretch(1, 2)
        lay.addLayout(grid, 1)
        lay.addWidget(self._actions_card())

    # cards

    def _card(self, title: str, link: str = "", on_link=None) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("card")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)
        head = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("sectionTitle")
        head.addWidget(label)
        head.addStretch(1)
        if link:
            button = QPushButton(link)
            button.setObjectName("linkButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(on_link)
            head.addWidget(button)
        lay.addLayout(head)
        return card, lay

    def _clients_card(self) -> QFrame:
        card, lay = self._card("Running now", "Open Clients", lambda: self.actions["go"](9))
        self.client_list = QListWidget()
        self.client_list.setMinimumHeight(110)
        self.client_list.setFrameShape(QFrame.Shape.NoFrame)
        self.client_list.itemDoubleClicked.connect(self._focus_item)
        self.client_list.setToolTip("Double-click to bring a client to the front")
        self.client_list.setIconSize(QSize(28, 28))
        self.client_list.setSpacing(2)
        lay.addWidget(self.client_list, 1)
        self.countdown = QLabel("")
        self.countdown.setStyleSheet(f"color: {self.colors['accent_text']}; font-size: 11px;")
        lay.addWidget(self.countdown)
        return card

    def _activity_card(self) -> QFrame:
        card, lay = self._card("Lately", "Full log", lambda: self.actions["activity"]())
        self.activity_list = QListWidget()
        self.activity_list.setMinimumHeight(110)
        self.activity_list.setFrameShape(QFrame.Shape.NoFrame)
        self.activity_list.setWordWrap(True)
        lay.addWidget(self.activity_list, 1)
        return card

    def _actions_card(self) -> QFrame:
        card, lay = self._card("Quick actions")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.fav_btn = QPushButton("Join a favourite")
        self.fav_btn.setObjectName("primary")
        self.fav_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fav_btn.clicked.connect(self._favourite_menu)
        row.addWidget(self.fav_btn)
        for label, key in (("Find a game", "games"), ("Tile windows", "tile"), ("Minimize all", "minimize"),
                           ("Restore all", "restore")):
            button = QPushButton(label)
            button.setObjectName("ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, k=key: self.actions[k]())
            row.addWidget(button)
        row.addStretch(1)
        stop = QPushButton("Stop All")
        stop.setObjectName("danger")
        stop.clicked.connect(lambda: self.actions["stop_all"]())
        row.addWidget(stop)
        lay.addLayout(row)
        return card

    def _favourite_menu(self) -> None:
        menu = QMenu(self)
        if not self._favourites:
            action = menu.addAction("No favourites yet: save one from the Play box")
            action.setEnabled(False)
        for favourite in self._favourites[:20]:
            name = favourite.get("name") or str(favourite.get("place_id", ""))
            menu.addAction(name, lambda f=favourite: self.actions["join_favourite"](f))
        menu.exec(self.fav_btn.mapToGlobal(self.fav_btn.rect().bottomLeft()))

    def _focus_item(self, item: QListWidgetItem) -> None:
        key = item.data(Qt.ItemDataRole.UserRole)
        if key:
            self.actions["focus_client"](key)

    # data

    def update_data(self, data: HomeData) -> None:
        self._favourites = data.favourites
        self.greeting.setText(greeting(time.localtime().tm_hour))
        self.summary.setText(summary_line(data))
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
            self.banner.setStyleSheet(
                f"background: {c['card']}; border: 1px solid {color}; border-radius: 8px;"
                f" padding: 10px 14px; color: {color};"
            )
            self.banner.setText("\n".join(text for _, text in problems))
            self.banner.setVisible(True)
        else:
            self.banner.setVisible(False)

        self.t_accounts.set(str(data.accounts),
                            f"{len(data.flagged)} need a look" if data.flagged else "all in good standing",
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
            item = QListWidgetItem("Nothing running. Join a favourite below, or find a game.")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.client_list.addItem(item)
            return
        marks = {"in game": "●", "joining": "◐", "starting": "○", "teleporting": "◐", "disconnected": "✕"}
        if data.avatar_for and not data.streamer:
            marks = {}
        for index, client in enumerate(sorted(data.clients, key=lambda x: x.get("create_time", 0)), start=1):
            name = client.get("username") or f"PID {client.get('pid')}"
            if data.streamer and client.get("username"):
                name = f"Client {index}"
            game = data.game_names.get(str(client.get("place_id") or ""), "") or (
                f"Place {client['place_id']}" if client.get("place_id") else "not in a game yet")
            state = "not responding" if client.get("hung") else client.get("state", "")
            extra = f"  ·  {client['fps']:.0f} FPS" if client.get("fps") else ""
            mark = f"{marks.get(client.get('state', ''), '○')}  " if marks else ""
            pad = "     " if marks else ""
            text = f"{mark}{name}  —  {game}\n{pad}{state}  ·  {_uptime(client.get('uptime', 0))}{extra}"
            item = QListWidgetItem(text)
            if data.avatar_for and client.get("username") and not data.streamer:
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
