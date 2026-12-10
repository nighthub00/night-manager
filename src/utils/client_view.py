"""
utils/client_view.py
How the Clients page shows running clients: the view settings (sort, card size, what each
card shows), sorting and filtering, and the Customize dialog that edits them.

Pure helpers and one dialog; the page itself lives in ui. Colours come in as a dict, so
this module imports nothing from ui.
"""

from __future__ import annotations

import copy
from typing import Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QVBoxLayout,
)

SORTS = (("slot", "Slot"), ("attention", "Attention"), ("ram", "Most RAM"), ("name", "Name"))
SIZES = {"small": (216, 122), "medium": (272, 153), "large": (368, 207)}
SIZE_LABELS = (("small", "Small"), ("medium", "Medium"), ("large", "Large"))
FILTERS = (("all", "All"), ("game", "In game"), ("trouble", "Needs a look"))

# (group, ((key, label), ...)) in the order the dialog shows them
SHOW_GROUPS = (
    ("Identity", (("avatar", "Avatar"), ("account", "Account"), ("game", "Game"))),
    ("Performance", (("ram", "RAM"), ("cpu", "CPU"), ("fps", "FPS"))),
    ("Session", (("uptime", "Uptime"), ("rejoins", "Rejoins"), ("countdown", "Countdowns"))),
    ("Extras", (("limits", "Limits"), ("pictures", "Live pictures"))),
)

DEFAULTS = {
    "sort": "slot",
    "size": "medium",
    "show": {
        "avatar": True, "account": True, "game": True,
        "ram": True, "cpu": True, "fps": True,
        "uptime": True, "rejoins": False, "countdown": True,
        "limits": True, "pictures": True,
    },
}

_TROUBLE_STATES = ("disconnected",)
_BUSY_STATES = ("joining", "starting", "teleporting")


def normalize(raw) -> dict:
    """A complete, valid view from whatever was saved (missing or bad values fall back)."""
    view = copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        return view
    if raw.get("sort") in dict(SORTS):
        view["sort"] = raw["sort"]
    if raw.get("size") in SIZES:
        view["size"] = raw["size"]
    show = raw.get("show")
    if isinstance(show, dict):
        for key in view["show"]:
            if isinstance(show.get(key), bool):
                view["show"][key] = show[key]
    return view


def is_trouble(client: dict) -> bool:
    return bool(client.get("hung")) or client.get("state") in _TROUBLE_STATES


def attention(client: dict) -> int:
    """Lower needs a look sooner: frozen or dropped, then on the way in, then the rest."""
    if is_trouble(client):
        return 0
    if client.get("state") in _BUSY_STATES:
        return 1
    if not client.get("place_id"):
        return 2
    return 3


def sort_clients(clients: list[dict], mode: str) -> list[dict]:
    slot = lambda c: float(c.get("create_time") or 0)   # noqa: E731 - launch order
    if mode == "attention":
        return sorted(clients, key=lambda c: (attention(c), slot(c)))
    if mode == "ram":
        return sorted(clients, key=lambda c: (-float(c.get("rss_mb") or 0), slot(c)))
    if mode == "name":
        return sorted(clients, key=lambda c: (str(c.get("username") or "~").lower(), slot(c)))
    return sorted(clients, key=slot)


def matches(client: dict, game: str, query: str, filter_key: str) -> bool:
    if filter_key == "game" and client.get("state") != "in game":
        return False
    if filter_key == "trouble" and not is_trouble(client):
        return False
    query = query.strip().lower()
    if not query:
        return True
    haystack = " ".join((str(client.get("username") or ""), game or "", str(client.get("pid") or "")))
    return query in haystack.lower()


def filter_counts(clients: list[dict]) -> dict[str, int]:
    return {
        "all": len(clients),
        "game": sum(1 for c in clients if c.get("state") == "in game"),
        "trouble": sum(1 for c in clients if is_trouble(c)),
    }


def rejoin_counts(rows: list[dict]) -> dict[str, int]:
    """Rejoins per account in activity rows."""
    counts: dict[str, int] = {}
    for row in rows:
        if row.get("kind") == "rejoined" and row.get("account"):
            counts[row["account"]] = counts.get(row["account"], 0) + 1
    return counts


class FlowLayout(QLayout):
    """Lays its items left to right and wraps to a new line when the width runs out."""

    def __init__(self, parent=None, spacing: int = 4):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _arrange(self, rect: QRect, apply: bool) -> int:
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            if item.widget() is not None and item.widget().isHidden():
                continue
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line:
                x, y = rect.x(), y + line + self._spacing
                line = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing
            line = max(line, hint.height())
        return y + line - rect.y()


class CustomizeDialog(QDialog):
    """Sort, card size and what each card shows. Changes apply as they are clicked
    (`on_change(view)`), so the cards behind the dialog show the result straight away."""

    def __init__(self, view: dict, on_change: Callable[[dict], None], colors: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Customize Clients")
        self.setModal(True)
        self.setMinimumWidth(460)
        self.view = normalize(view)
        self.on_change = on_change
        c = colors
        self.setStyleSheet(
            f"QPushButton#viewChoice {{ background: {c['input']}; border: 1px solid {c['line']};"
            f" border-radius: 8px; color: {c['muted']}; min-height: 34px; font-size: 12px; padding: 0 10px; }}"
            f"QPushButton#viewChoice:hover {{ border-color: {c['line_strong']}; color: {c['text']}; }}"
            f"QPushButton#viewChoice:checked {{ background: {c['accent_soft']}; border-color: {c['accent']};"
            f" color: {c['text']}; font-weight: 600; }}"
            f"QLabel#viewSection {{ color: {c['faint']}; font-size: 10px; font-weight: 600; letter-spacing: 1px; }}"
            f"QLabel#viewGroup {{ color: {c['muted']}; font-size: 11px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(8)

        head = QHBoxLayout()
        title = QLabel("Customize")
        title.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {c['text']};")
        head.addWidget(title)
        head.addStretch(1)
        reset = QPushButton("Reset")
        reset.setObjectName("linkButton")
        reset.setCursor(Qt.CursorShape.PointingHandCursor)
        reset.clicked.connect(self._reset)
        head.addWidget(reset)
        lay.addLayout(head)

        self._choice_btns: dict[tuple[str, str], QPushButton] = {}
        lay.addWidget(self._section("Sort"))
        lay.addLayout(self._choices("sort", SORTS))
        lay.addWidget(self._section("Card size"))
        lay.addLayout(self._choices("size", SIZE_LABELS))

        lay.addWidget(self._section("Show on each client"))
        self._show_btns: dict[str, QPushButton] = {}
        for group, items in SHOW_GROUPS:
            label = QLabel(group)
            label.setObjectName("viewGroup")
            lay.addWidget(label)
            grid = QGridLayout()
            grid.setSpacing(8)
            for column, (key, text) in enumerate(items):
                button = QPushButton()
                button.setObjectName("viewChoice")
                button.setCheckable(True)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                button.setProperty("label", text)
                button.toggled.connect(lambda on, k=key: self._set_show(k, on))
                grid.addWidget(button, 0, column)
                self._show_btns[key] = button
            for column in range(3):
                grid.setColumnStretch(column, 1)
            lay.addLayout(grid)

        hint = QLabel("FPS shows once Frame timing is on (Settings > Performance). "
                      "Rejoins count the last 24 hours.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {c['faint']}; font-size: 11px;")
        lay.addWidget(hint)
        lay.addSpacing(6)
        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setMinimumHeight(38)
        done.setDefault(True)
        done.clicked.connect(self.accept)
        lay.addWidget(done)
        self._sync()

    def _section(self, text: str) -> QLabel:
        label = QLabel(text.upper())
        label.setObjectName("viewSection")
        label.setContentsMargins(0, 10, 0, 2)
        return label

    def _choices(self, field: str, options) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        for key, text in options:
            button = QPushButton(text)
            button.setObjectName("viewChoice")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(lambda _=False, f=field, k=key: self._set(f, k))
            row.addWidget(button)
            self._choice_btns[(field, key)] = button
        return row

    def _sync(self) -> None:
        for (field, key), button in self._choice_btns.items():
            button.setChecked(self.view[field] == key)
        for key, button in self._show_btns.items():
            on = self.view["show"][key]
            button.blockSignals(True)
            button.setChecked(on)
            button.setText(("✓  " if on else "") + button.property("label"))
            button.blockSignals(False)

    def _set(self, field: str, key: str) -> None:
        self.view[field] = key
        self._sync()
        self.on_change(copy.deepcopy(self.view))

    def _set_show(self, key: str, on: bool) -> None:
        self.view["show"][key] = on
        self._sync()
        self.on_change(copy.deepcopy(self.view))

    def _reset(self) -> None:
        self.view = copy.deepcopy(DEFAULTS)
        self._sync()
        self.on_change(copy.deepcopy(self.view))

