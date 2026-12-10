"""
utils/servers_page.py
Servers pane of Home: the public servers of the game picked in Discover (players, room,
ping, frame rate), sorted and filtered. The game footer's Join button, or a double-click,
sends the accounts selected on the left to the picked server.

The pane asks the main window for what it needs through callbacks, so it doesn't import ui.
"""

from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

import features.server_list as server_list
from features import launch_target


class _Bridge(QObject):
    loaded = Signal(object, object)   # (request id, OperationResult)


class _NumberItem(QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn() if self.treeWidget() else 0
        mine = self.data(column, Qt.ItemDataRole.UserRole)
        theirs = other.data(column, Qt.ItemDataRole.UserRole)
        if mine is not None and theirs is not None:
            return mine < theirs
        return super().__lt__(other)


class ServersPage(QWidget):
    server_changed = Signal()

    def __init__(self, *, place_text: Callable[[], str], selected: Callable[[], list[str]],
                 cookie_for: Callable[[list[str]], str], join: Callable[[list[str], str, str], None],
                 game_name: Callable[[str, Callable[[str], None]], None], parent=None):
        super().__init__(parent)
        self._place_text = place_text
        self._selected = selected
        self._cookie_for = cookie_for
        self._join = join
        self._game_name = game_name
        self._bridge = _Bridge()
        self._bridge.loaded.connect(self._on_loaded)
        self._request = 0
        self._place = ""
        self._next = ""
        self._servers: list[dict] = []
        self.setStyleSheet(".QWidget { background: transparent; }")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.title = QLabel("Pick a game in Discover first.")
        self.title.setObjectName("sectionTitle")
        lay.addWidget(self.title)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("Most players", server_list.SORT_MOST)
        self.sort_combo.addItem("Fewest players", server_list.SORT_FEWEST)
        self.sort_combo.currentIndexChanged.connect(lambda _i: self.refresh())
        top.addWidget(self.sort_combo, 1)
        self.room_chk = QCheckBox("Room for all")
        self.room_chk.setToolTip("Hide servers too full for every selected account")
        self.room_chk.setChecked(True)
        self.room_chk.toggled.connect(lambda _on: self._show())
        top.addWidget(self.room_chk)
        refresh = QPushButton("Refresh")
        refresh.setObjectName("ghost")
        refresh.clicked.connect(self.refresh)
        top.addWidget(refresh)
        lay.addLayout(top)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Players", "Room", "Ping", "FPS", "Server"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSortingEnabled(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate((72, 54, 64, 46)):
            self.tree.setColumnWidth(column, width)
        self.tree.itemDoubleClicked.connect(lambda _item, _col: self.join_selected())
        self.tree.currentItemChanged.connect(lambda *_: self.server_changed.emit())
        lay.addWidget(self.tree, 1)

        bottom = QHBoxLayout()
        self.status = QLabel("")
        self.status.setObjectName("hint")
        bottom.addWidget(self.status, 1)
        self.more_btn = QPushButton("Load More")
        self.more_btn.setObjectName("ghost")
        self.more_btn.clicked.connect(lambda: self._load(more=True))
        self.more_btn.setEnabled(False)
        bottom.addWidget(self.more_btn)
        copy_btn = QPushButton("Copy Link")
        copy_btn.setObjectName("ghost")
        copy_btn.setToolTip("A roblox:// link that opens this exact server")
        copy_btn.clicked.connect(self._copy_link)
        bottom.addWidget(copy_btn)
        lay.addLayout(bottom)

    def _place_id(self) -> str:
        text = (self._place_text() or "").strip()
        if text.isdigit():
            return text
        parsed = launch_target.parse(text) if text else {"kind": "Invalid"}
        place = parsed.get("place_id") if isinstance(parsed, dict) else None
        return str(place) if place else ""

    def _set_title(self, text: str) -> None:
        self.title.setText(text)

    @property
    def place(self) -> str:
        return self._place

    def refresh(self) -> None:
        place = self._place_id()
        if not place:
            self._set_title("Pick a game in Discover first.")
            self.tree.clear()
            self._servers = []
            self.status.setText("")
            return
        self._place = place
        self._next = ""
        self._servers = []
        self.tree.clear()
        self._set_title(f"Place {place}")
        self._game_name(place, lambda name, p=place: self._named(p, name))
        self._load(more=False)

    def _named(self, place: str, name: str) -> None:
        if place == self._place and name:
            self._set_title(f"Servers of {name}")

    def _load(self, more: bool) -> None:
        if not self._place:
            return
        self._request += 1
        request, place = self._request, self._place
        cursor = self._next if more else ""
        sort = self.sort_combo.currentData()
        cookie = self._cookie_for(self._selected())
        self.status.setText("Loading servers...")
        self.more_btn.setEnabled(False)

        def _work():
            result = server_list.fetch(place, sort, cursor, cookie)
            self._bridge.loaded.emit(request, result)

        threading.Thread(target=_work, daemon=True, name="server-list").start()

    def _on_loaded(self, request: int, result) -> None:
        if request != self._request:
            return
        if not result:
            self.status.setText(result.message)
            return
        self._servers.extend(result.data["servers"])
        self._next = result.data["next"]
        self.more_btn.setEnabled(bool(self._next))
        self._show()

    def _show(self) -> None:
        need = max(1, len(self._selected())) if self.room_chk.isChecked() else 0
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        shown = 0
        for server in self._servers:
            room = server_list.room(server)
            if need and room < need:
                continue
            item = _NumberItem([
                f"{server['playing']}/{server['max']}", str(room),
                f"{server['ping']} ms" if server["ping"] else "-",
                f"{server['fps']:.0f}" if server["fps"] else "-",
                server["job_id"],
            ])
            for column, value in enumerate((server["playing"], room, server["ping"] or 9999, server["fps"])):
                item.setData(column, Qt.ItemDataRole.UserRole, value)
            item.setData(4, Qt.ItemDataRole.UserRole + 1, server["job_id"])
            self.tree.addTopLevelItem(item)
            shown += 1
        self.tree.setSortingEnabled(True)
        hidden = len(self._servers) - shown
        self.status.setText(
            f"{shown} server(s)" + (f", {hidden} without room for {need}" if hidden else "")
            + (" · more available" if self._next else "")
        )

    def current_job(self) -> str:
        return self._current_job()

    def _current_job(self) -> str:
        item = self.tree.currentItem()
        return item.data(4, Qt.ItemDataRole.UserRole + 1) if item else ""

    def join_selected(self) -> None:
        job = self._current_job()
        accounts = self._selected()
        if not job:
            self.status.setText("Pick a server first.")
            return
        if not accounts:
            self.status.setText("Select accounts in the list on the left first.")
            return
        self._join(accounts, self._place, job)

    def _copy_link(self) -> None:
        job = self._current_job()
        if job:
            QApplication.clipboard().setText(server_list.invite_link(self._place, job))
            self.status.setText("Join link copied.")
