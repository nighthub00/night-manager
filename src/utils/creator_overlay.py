"""
utils/creator_overlay.py
Floating status card for the Account Creator's Roblox app mode.

While Night Manager moves the mouse and types into the Roblox app, the user must keep their
hands off; once Create Account is pressed it is the user's turn (any human check). The card
says which, all the time:

- left: which account of how many (a big numeral) and how long the run has taken
- right: a small state tag (a blinking square while hands are off), the title and one line
  of detail, then a four-part track (Open, Fill in, Your check, Save)
- when the run is done the track turns into a line that drains while the card waits to
  close itself; a click closes it straight away

Motion is kept to what carries meaning: the blinking tag, the working segment of the track,
the colour change between states and the drain line.

It is a frameless, always-on-top tool window that never takes focus, sits in the band above
(or below) the centred Roblox app so it never covers a spot the creator clicks, and lets clicks
pass straight through when no such band is free.
"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import (
    QEasingCurve, QPointF, QPropertyAnimation, QRectF, Qt, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

_CARD = QColor("#121318")
_LINE = QColor("#25272E")
_TEXT = QColor("#ECE6D8")
_MUTED = QColor("#8E8B84")
_FAINT = QColor("#5F5E5B")
_COBALT = QColor("#4F7FE0")
_AMBER = QColor("#E8B85C")
_GREEN = QColor("#57C38A")
_CORAL = QColor("#E5626A")

_MARGIN = 8                      # room for the drop shadow around the card
_WIDTH, _HEIGHT = 476, 158
_LEFT_COLUMN = 92
_APP_FRAME = (816, 669)          # the Roblox app at client 800 x 630, frame included (w, h)
_STEPS = ("Open", "Fill in", "Your check", "Save")
_AUTO_HIDE_MS = 4200

# stage -> (colour, step index, hands off?, tag)
_STAGES = {
    "ready": (_COBALT, 0, True, "Hands off"),
    "open": (_COBALT, 0, True, "Hands off"),
    "fill": (_COBALT, 1, True, "Hands off"),
    "check": (_AMBER, 2, False, "Your turn"),
    "saved": (_GREEN, 3, False, "Saved"),
    "failed": (_CORAL, -1, False, "Problem"),
    "stopping": (_FAINT, -1, False, "Stopping"),
    "done": (_GREEN, 4, False, "Done"),
}


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def _alpha(color: QColor, alpha: float) -> QColor:
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


_FAMILIES: set[str] | None = None
_FONT_CACHE: dict[tuple, QFont] = {}


def _family(*names: str) -> str:
    """The first installed font family of `names` (Bahnschrift ships with Windows 10+)."""
    global _FAMILIES
    if _FAMILIES is None:
        _FAMILIES = set(QFontDatabase.families())
    for name in names:
        if name in _FAMILIES:
            return name
    return "Segoe UI"


def _font(points: float, weight=QFont.Weight.Normal, *, family: str = "Segoe UI",
          spacing: float = 0.0) -> QFont:
    key = (points, weight, family, spacing)
    font = _FONT_CACHE.get(key)
    if font is None:
        font = QFont(family)
        font.setPointSizeF(points)
        font.setWeight(weight)
        if spacing:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        _FONT_CACHE[key] = font
    return font


def _clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class CreatorOverlay(QWidget):
    stop_requested = Signal()

    def __init__(self):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(_WIDTH, _HEIGHT)
        self.setMouseTracking(True)

        self._stage = "ready"
        self._color = QColor(_COBALT)
        self._from_color = QColor(_COBALT)
        self._color_t = 1.0
        self._title = ""
        self._detail = ""
        self._counter = ""
        self._step = 0
        self._stage_at = time.monotonic()
        self._run_at = time.monotonic()
        self._run_seconds: float | None = None
        self._hide_at = 0.0
        self._last_tick = time.monotonic()
        self._painted_second = -1
        self._stop_hover = False
        self._stop_enabled = True
        self._click_through = False

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._slide = QPropertyAnimation(self, b"pos", self)
        for anim in (self._fade, self._slide):
            anim.setDuration(320)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.dismiss)

    # Placement

    def _target_pos(self) -> tuple[int, int, bool]:
        """Top-left in the free band above or below the centred Roblox app, and whether the
        card has to let clicks through (no free band on a small screen)."""
        screen = QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        ratio = max(1.0, screen.devicePixelRatio())
        app_h = round(_APP_FRAME[1] / ratio)
        app_top = area.top() + max(0, (area.height() - app_h) // 2)
        app_bottom = app_top + app_h
        x = area.left() + (area.width() - _WIDTH) // 2
        gap = 14
        if app_top - area.top() >= _HEIGHT + gap * 2:
            return x, area.top() + max(gap, (app_top - area.top() - _HEIGHT) // 2), False
        if area.bottom() - app_bottom >= _HEIGHT + gap * 2:
            return x, app_bottom + max(gap, (area.bottom() - app_bottom - _HEIGHT) // 2), False
        return x, area.top() + gap, True

    def popup(self) -> None:
        if self._stage != "done":       # set_stage("done") starts the auto-hide: keep it
            self._hide_timer.stop()
        x, y, through = self._target_pos()
        if through != self._click_through or not self.isVisible():
            self._click_through = through
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, through)
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.move(x, y - 16)
            self.show()
            self._run(self._fade, 0.0, 1.0)
            self._run(self._slide, self.pos(), QPointF(x, y).toPoint())
        else:
            self.move(x, y)
            self._run(self._fade, self.windowOpacity(), 1.0)
        self._timer.start()

    def dismiss(self) -> None:
        self._hide_timer.stop()
        if not self.isVisible():
            return
        self._run(self._fade, self.windowOpacity(), 0.0)
        self._run(self._slide, self.pos(), self.pos() + QPointF(0, -12).toPoint())
        QTimer.singleShot(340, self._after_fade)

    def _after_fade(self) -> None:
        if self.windowOpacity() <= 0.05:
            self.hide()
            self._timer.stop()

    @staticmethod
    def _run(anim: QPropertyAnimation, start, end) -> None:
        anim.stop()
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.start()

    # State

    def set_stage(self, stage: str, title: str, detail: str = "", counter: str | None = None) -> None:
        color, step, _, _ = _STAGES.get(stage, _STAGES["open"])
        now = time.monotonic()
        if stage == "ready":
            self._run_at = now
            self._run_seconds = None
        elif stage == "done" and self._run_seconds is None:
            self._run_seconds = now - self._run_at
        if stage != self._stage:
            self._from_color = self._current_color()
            self._color_t = 0.0
            self._stage_at = now
        self._stage = stage
        self._color = QColor(color)
        if step >= 0:
            self._step = step
        self._title = title
        self._detail = detail
        if counter is not None:
            self._counter = counter
        self._stop_enabled = stage in ("ready", "open", "fill", "check")
        self._hide_timer.stop()
        if stage == "done":
            self._hide_at = now + _AUTO_HIDE_MS / 1000
            self._hide_timer.start(_AUTO_HIDE_MS)
        self.update()

    @property
    def stage(self) -> str:
        return self._stage

    def hands_off(self) -> bool:
        return _STAGES.get(self._stage, _STAGES["open"])[2]

    def _current_color(self) -> QColor:
        return _mix(self._from_color, self._color, self._color_t)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now
        # 60 fps while the track moves, 30 for the slow pulse and the drain line.
        self._timer.setInterval(16 if self.hands_off() else 33)
        if self._color_t < 1.0:
            self._color_t = min(1.0, self._color_t + dt / 0.3)
        elif (
            self._stage in ("saved", "failed", "stopping")
            and now - self._stage_at > 1.0
            and self._windows_settled()
        ):
            # Every animation of these stages has ended: only the clock still changes.
            second = int(now - self._run_at)
            if second == self._painted_second:
                return
        self._painted_second = int(now - self._run_at)
        self.update()

    def _windows_settled(self) -> bool:
        running = QPropertyAnimation.State.Running
        return self._fade.state() != running and self._slide.state() != running

    # Mouse: the Stop button while a run is going, a click anywhere once it is done

    def _card_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(_MARGIN, _MARGIN, -_MARGIN, -_MARGIN)

    def _stop_rect(self) -> QRectF:
        card = self._card_rect()
        return QRectF(card.right() - 14 - 52, card.top() + 11, 52, 22)

    def _closable(self) -> bool:
        return self._stage == "done" and not self._click_through

    def mouseMoveEvent(self, event):
        hover = self._stop_enabled and self._stop_rect().contains(event.position())
        if hover != self._stop_hover:
            self._stop_hover = hover
            self.update()
        pointing = hover or self._closable()
        self.setCursor(Qt.CursorShape.PointingHandCursor if pointing else Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, event):
        self._stop_hover = False
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._stop_enabled and self._stop_rect().contains(event.position()):
            self._stop_enabled = False
            self.stop_requested.emit()
            self.update()
        elif self._closable():
            self.dismiss()

    # Drawing

    def paintEvent(self, event):
        now = time.monotonic()
        color = self._current_color()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = self._card_rect()
        radius = 9.0

        # A soft drop shadow so the card reads on any wallpaper.
        p.setPen(Qt.PenStyle.NoPen)
        for grow, alpha in ((7.0, 0.05), (4.5, 0.08), (2.5, 0.14)):
            p.setBrush(QColor(0, 0, 0, round(255 * alpha)))
            p.drawRoundedRect(card.adjusted(-grow, -grow + 2, grow, grow + 2),
                              radius + grow, radius + grow)

        path = QPainterPath()
        path.addRoundedRect(card, radius, radius)
        p.fillPath(path, _CARD)
        p.setPen(QPen(_alpha(_TEXT, 0.09), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

        self._draw_numeral(p, card, now)

        divider_x = card.left() + _LEFT_COLUMN
        p.setPen(QPen(_alpha(_TEXT, 0.07), 1.0))
        p.drawLine(QPointF(divider_x, card.top() + 16), QPointF(divider_x, card.bottom() - 16))

        left = divider_x + 16
        right = card.right() - 16
        self._draw_tag(p, left, card.top() + 14, color, now)

        p.setFont(_font(12, QFont.Weight.DemiBold))
        p.setPen(_TEXT)
        title_right = (self._stop_rect().left() - 10) if self._stop_enabled else right
        title_rect = QRectF(left, card.top() + 34, title_right - left, 22)
        p.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight,
                                              int(title_rect.width())))

        p.setFont(_font(8.5))
        p.setPen(_MUTED)
        p.drawText(QRectF(left, card.top() + 57, right - left, 44),
                   Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop, self._detail)

        if self._stage == "done":
            self._draw_drain(p, left, right, card.bottom(), color, now)
        else:
            self._draw_track(p, left, right, card.bottom(), color, now)
        if self._stop_enabled:
            self._draw_stop(p)
        p.end()

    def _draw_numeral(self, p: QPainter, card: QRectF, now: float) -> None:
        """Which account of how many, big, with the run's running time under it."""
        current, total, label = self._numbers()
        numeral = _family("Bahnschrift SemiBold", "Bahnschrift")
        plain = _family("Bahnschrift", "Segoe UI")
        x = card.left() + 20
        baseline = card.top() + 62

        p.setFont(_font(30, QFont.Weight.DemiBold, family=numeral))
        p.setPen(_TEXT)
        p.drawText(QPointF(x, baseline), current)
        x += p.fontMetrics().horizontalAdvance(current) + 2
        if total:
            p.setFont(_font(13, family=plain))
            p.setPen(_FAINT)
            p.drawText(QPointF(x, baseline), f"/{total}")

        p.setFont(_font(7.5, QFont.Weight.DemiBold, family=plain, spacing=0.9))
        p.setPen(_FAINT)
        p.drawText(QPointF(card.left() + 21, baseline + 18), label.upper())

        seconds = self._run_seconds if self._run_seconds is not None else now - self._run_at
        p.setFont(_font(8, family=_family("Cascadia Mono", "Consolas")))
        p.setPen(_MUTED)
        p.drawText(QPointF(card.left() + 21, card.bottom() - 15), _clock(seconds))

    def _numbers(self) -> tuple[str, str, str]:
        """(big number, total, label) from the counter text the window gave."""
        words = self._counter.split()
        digits = [w for w in words if w.isdigit()]
        if len(digits) >= 2:
            label = "created" if self._stage == "done" else "account"
            return digits[0], digits[1], label
        return "-", "", "account"

    def _draw_tag(self, p: QPainter, left: float, top: float, color: QColor, now: float) -> None:
        tag = _STAGES.get(self._stage, _STAGES["open"])[3]
        level = 1.0
        if self.hands_off():
            level = 0.35 + 0.65 * (0.5 + 0.5 * math.cos(now * math.tau * 0.9))
        elif self._stage == "check":
            level = 0.55 + 0.45 * (0.5 + 0.5 * math.cos(now * math.tau * 0.5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(color, level))
        p.drawRect(QRectF(left, top + 5, 7, 7))
        p.setFont(_font(8.5, QFont.Weight.DemiBold,
                        family=_family("Bahnschrift SemiBold", "Bahnschrift"), spacing=0.3))
        p.setPen(color)
        p.drawText(QRectF(left + 13, top, 200, 17), Qt.AlignmentFlag.AlignVCenter, tag)

    def _draw_track(self, p: QPainter, left: float, right: float, bottom: float,
                    color: QColor, now: float) -> None:
        """Open / Fill in / Your check / Save: one segment each, the working one moving."""
        gap = 6.0
        width = (right - left - gap * (len(_STEPS) - 1)) / len(_STEPS)
        bar_y = bottom - 17
        label_font = _font(8, family=_family("Bahnschrift", "Segoe UI"))
        age = now - self._stage_at
        ended = self._stage in ("failed", "stopping")
        for index, name in enumerate(_STEPS):
            x = left + index * (width + gap)
            bar = QRectF(x, bar_y, width, 3)
            done = index < self._step or (self._stage == "saved" and index == self._step)
            current = index == self._step and not done

            p.setFont(label_font)
            p.setPen(_TEXT if current and not ended else (_MUTED if done else _FAINT))
            p.drawText(QRectF(x, bar_y - 18, width, 14),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_LINE)
            p.drawRect(bar)
            if done:
                fill = QRectF(bar)
                if self._stage == "saved" and index == self._step:
                    fill.setWidth(width * min(1.0, age / 0.4))
                p.setBrush(_alpha(color if self._stage == "saved" else _TEXT, 0.75))
                p.drawRect(fill)
            elif current and ended:
                p.setBrush(color)
                p.drawRect(bar)
            elif current and self.hands_off():
                # A short block that runs along the segment while Night Manager works.
                block = width * 0.3
                pos = ((now * 0.8) % 1.0) * (width + block) - block
                start, end = max(x, x + pos), min(x + width, x + pos + block)
                if end > start:
                    p.setBrush(color)
                    p.drawRect(QRectF(start, bar_y, end - start, 3))
            elif current:
                p.setBrush(_alpha(color, 0.45 + 0.35 * math.sin(now * 2.2)))
                p.drawRect(bar)

    def _draw_drain(self, p: QPainter, left: float, right: float, bottom: float,
                    color: QColor, now: float) -> None:
        """Once the run is done: a line that drains until the card closes itself."""
        remaining = max(0.0, self._hide_at - now)
        bar_y = bottom - 17
        p.setFont(_font(8, family=_family("Bahnschrift", "Segoe UI")))
        p.setPen(_FAINT)
        note = f"Closes in {math.ceil(remaining)} s" if remaining > 0 else "Closing"
        p.drawText(QRectF(left, bar_y - 18, right - left, 14),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, note)
        if not self._click_through:
            p.drawText(QRectF(left, bar_y - 18, right - left, 14),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       "Click to close")
        bar = QRectF(left, bar_y, right - left, 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_LINE)
        p.drawRect(bar)
        share = remaining / (_AUTO_HIDE_MS / 1000)
        grad = QLinearGradient(bar.left(), 0, bar.right(), 0)
        grad.setColorAt(0.0, color)
        grad.setColorAt(1.0, _alpha(color, 0.55))
        p.setBrush(grad)
        p.drawRect(QRectF(bar.left(), bar_y, bar.width() * share, 3))

    def _draw_stop(self, p: QPainter) -> None:
        r = self._stop_rect()
        p.setPen(QPen(_alpha(_TEXT, 0.40 if self._stop_hover else 0.14), 1.0))
        p.setBrush(_alpha(_CORAL, 0.16) if self._stop_hover else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.setFont(_font(8.5, QFont.Weight.DemiBold))
        p.setPen(_TEXT if self._stop_hover else _MUTED)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, "Stop")


def stage_text(event: dict) -> tuple[str, str, str]:
    """(stage, title, detail) for one progress event from features.app_signup."""
    stage = event.get("stage", "open")
    name = event.get("username") or ""
    if stage == "ready":
        return stage, "Getting ready", \
            "Hands off your mouse and keyboard until this card says it's your turn."
    if stage == "open" and event.get("retrying"):
        return stage, "Roblox is loading its settings", \
            f"It couldn't download them, so Night Manager pressed Retry ({event['retrying']}). " \
            "Keep your hands off."
    if stage == "open":
        return stage, "Opening the Roblox app", \
            "Hands off your mouse and keyboard until this card says it's your turn."
    if stage == "fill":
        return stage, "Filling in the signup form", \
            "Night Manager is moving the mouse and typing. Don't touch anything."
    if stage == "check":
        return stage, "Your turn in the Roblox app", \
            (f"Finish any check Roblox shows for {name}. " if name else
             "Finish any check Roblox shows. ") + "Night Manager saves the account when it's in."
    if stage == "saved":
        more = event.get("index", 0) + 1 < event.get("total", 1)
        return stage, f"Saved {name}", \
            "Starting the next account. Hands off again in a moment." if more else \
            "The account is in your list."
    if stage == "failed":
        more = event.get("index", 0) + 1 < event.get("total", 1)
        detail = str(event.get("message") or "")
        if more:
            detail = (detail + " " if detail else "") + "Moving on to the next one."
        return stage, f"Account {event.get('index', 0) + 1} wasn't created", detail
    if stage == "stopping":
        return stage, "Stopping", "Closing the Roblox app and putting your files back."
    created, total = event.get("created", 0), event.get("total", 0)
    failed = [n for n in event.get("failed") or [] if isinstance(n, int)]
    title = "Stopped" if event.get("stopped") else ("All done" if created else "Finished")
    detail = f"Created {created} of {total} account(s)."
    if failed:
        which = ", ".join(str(n) for n in failed)
        detail += f" Account{'s' if len(failed) > 1 else ''} {which} failed, see the log."
    return "done", title, detail + " You can use your PC again."


def counter_text(event: dict) -> str | None:
    if event.get("stage") == "done" and "created" in event and "total" in event:
        return f"{event['created']} of {event['total']} created"
    if "index" in event and "total" in event:
        return f"Account {event['index'] + 1} of {event['total']}"
    return None


__all__ = ["CreatorOverlay", "stage_text", "counter_text"]
