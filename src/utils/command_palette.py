"""
utils/command_palette.py
Ctrl+K command palette: type a few letters of a page, an action, a favourite or an account
and press Enter. Styled by the app's stylesheet through object names.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QFrame, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout


@dataclass
class PaletteItem:
    title: str
    group: str
    run: Callable[[], None]
    keywords: str = ""


def score(query: str, text: str) -> int:
    """How well `query` matches `text` (0 = not at all): every letter in order, with
    bonuses for a word start and for letters next to each other."""
    query = query.lower().strip()
    if not query:
        return 1
    text = text.lower()
    if query in text:
        return 1000 - text.index(query) + (200 if text.startswith(query) else 0)
    total, last, position = 0, -2, 0
    for char in query:
        if char == " ":
            continue
        found = text.find(char, position)
        if found < 0:
            return 0
        bonus = 10
        if found == last + 1:
            bonus += 15
        if found == 0 or text[found - 1] in " -_:/.":
            bonus += 20
        total += bonus
        last, position = found, found + 1
    return total


def rank(query: str, items: list[PaletteItem], limit: int = 40) -> list[PaletteItem]:
    scored = []
    for order, item in enumerate(items):
        best = max(score(query, item.title), score(query, item.keywords) // 2 if item.keywords else 0)
        if best:
            scored.append((-best, order, item))
    scored.sort(key=lambda row: (row[0], row[1]))
    return [item for _, _, item in scored[:limit]]


class CommandPalette(QDialog):
    def __init__(self, parent, items: list[PaletteItem]):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Popup)
        self.items = items
        self.setObjectName("commandPalette")
        self.setFixedWidth(560)
        frame = QFrame(self)
        frame.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Go to a page, run an action, join a favourite...")
        self.search.textChanged.connect(self._fill)
        self.search.installEventFilter(self)
        lay.addWidget(self.search)
        self.list = QListWidget()
        self.list.setMinimumHeight(320)
        self.list.itemActivated.connect(lambda _item: self._run_current())
        lay.addWidget(self.list)
        hint = QLabel("Enter runs  ·  Up/Down picks  ·  Esc closes")
        hint.setObjectName("hint")
        lay.addWidget(hint)
        self._fill("")

    def _fill(self, text: str) -> None:
        self.list.clear()
        for item in rank(text, self.items):
            row = QListWidgetItem(f"{item.title}    ·  {item.group}")
            row.setData(Qt.ItemDataRole.UserRole, item)
            self.list.addItem(row)
        if self.list.count():
            self.list.setCurrentRow(0)

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == event.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if key == Qt.Key.Key_Down else -1
                count = self.list.count()
                if count:
                    self.list.setCurrentRow((self.list.currentRow() + step) % count)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._run_current()
                return True
        return super().eventFilter(watched, event)

    def _run_current(self) -> None:
        row = self.list.currentItem()
        if row is None:
            return
        item: PaletteItem = row.data(Qt.ItemDataRole.UserRole)
        self.accept()
        QTimer.singleShot(0, item.run)

    def show_over(self, window) -> None:
        geometry = window.geometry()
        self.adjustSize()
        self.move(geometry.x() + (geometry.width() - self.width()) // 2, geometry.y() + 70)
        self.search.setFocus()
        self.exec()
