"""
utils/creator_overlay.py
Floating status card for the Account Creator's Roblox app mode.

While Night Manager moves the mouse and types into the Roblox app, the user must keep their
hands off; once Create Account is pressed it is the user's turn (any human check). The card
says which, all the time, with motion that matches the state:

- hands off (opening, filling): coral, a spinning arc around a crossed-out mouse, a sweeping
  shimmer along the bottom and a slowly turning glow along the border
- your turn (human check): amber, a pulsing ring around a plain mouse, a breathing bar
- saved: green, a check mark that draws itself and a short burst
- failed or stopped: red cross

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
    QColor, QConicalGradient, QFont, QGuiApplication, QLinearGradient, QPainter, QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

_CARD = QColor("#131419")
_LINE = QColor("#26282F")
_TEXT = QColor("#ECE6D8")
_MUTED = QColor("#8E8B84")
_FAINT = QColor("#5F5E5B")
_CORAL = QColor("#E5626A")
_AMBER = QColor("#E8B85C")
_GREEN = QColor("#57C38A")

_WIDTH, _HEIGHT = 480, 150
_APP_FRAME = (816, 669)          # the Roblox app at client 800 x 630, frame included (w, h)
_STEPS = ("Open", "Fill in", "Your check", "Save")

# stage -> (colour, step index, hands off?)
_STAGES = {
    "ready": (_CORAL, 0, True),
    "open": (_CORAL, 0, True),
    "fill": (_CORAL, 1, True),
    "check": (_AMBER, 2, False),
    "saved": (_GREEN, 3, False),
    "failed": (_CORAL, -1, False),
    "stopping": (_FAINT, -1, False),
    "done": (_GREEN, 4, False),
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
        self._color = QColor(_CORAL)
        self._from_color = QColor(_CORAL)
        self._color_t = 1.0
        self._title = ""
        self._detail = ""
        self._counter = ""
        self._step = 0
        self._stage_at = time.monotonic()
        self._spin = 0.0
        self._last_tick = time.monotonic()
        self._stop_hover = False
        self._stop_enabled = True
        self._click_through = False

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._slide = QPropertyAnimation(self, b"pos", self)
        for anim in (self._fade, self._slide):
            anim.setDuration(380)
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
        self._hide_timer.stop()
        x, y, through = self._target_pos()
        if through != self._click_through or not self.isVisible():
            self._click_through = through
            self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, through)
        if not self.isVisible():
            self.setWindowOpacity(0.0)
            self.move(x, y - 24)
            self.show()
            self._run(self._fade, 0.0, 1.0)
            self._run(self._slide, self.pos(), QPointF(x, y).toPoint())
        else:
            self.move(x, y)
            self._run(self._fade, self.windowOpacity(), 1.0)
        self._timer.start()

    def dismiss(self) -> None:
        if not self.isVisible():
            return
        self._run(self._fade, self.windowOpacity(), 0.0)
        self._run(self._slide, self.pos(), self.pos() + QPointF(0, -18).toPoint())
        QTimer.singleShot(400, self._after_fade)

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
        color, step, _ = _STAGES.get(stage, _STAGES["open"])
        if stage != self._stage:
            self._from_color = self._current_color()
            self._color_t = 0.0
            self._stage_at = time.monotonic()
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
            self._hide_timer.start(4200)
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
        dt = min(0.05, now - self._last_tick)
        self._last_tick = now
        speed = 360.0 if self.hands_off() else 120.0
        self._spin = (self._spin + speed * dt) % 360.0
        if self._color_t < 1.0:
            self._color_t = min(1.0, self._color_t + dt / 0.35)
        elif (
            self._stage in ("saved", "failed", "stopping", "done")
            and now - self._stage_at > 1.0
            and self._windows_settled()
        ):
            return      # every animation of these stages has ended: nothing to repaint
        self.update()

    def _windows_settled(self) -> bool:
        running = QPropertyAnimation.State.Running
        return self._fade.state() != running and self._slide.state() != running

    # Stop button

    def _stop_rect(self) -> QRectF:
        return QRectF(self.width() - 76, 17, 54, 20)

    def mouseMoveEvent(self, event):
        hover = self._stop_enabled and self._stop_rect().contains(event.position())
        if hover != self._stop_hover:
            self._stop_hover = hover
            self.setCursor(Qt.CursorShape.PointingHandCursor if hover else Qt.CursorShape.ArrowCursor)
            self.update()

    def leaveEvent(self, event):
        self._stop_hover = False
        self.update()

    def mousePressEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._stop_enabled
            and self._stop_rect().contains(event.position())
        ):
            self._stop_enabled = False
            self.stop_requested.emit()
            self.update()

    # Drawing

    def paintEvent(self, event):
        now = time.monotonic()
        stage_age = now - self._stage_at
        color = self._current_color()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        radius = 16.0

        # Soft outer glow in the stage colour.
        glow = 0.10 + (0.06 * math.sin(now * 3.0) if self.hands_off() else 0.0)
        for i, spread in enumerate((5.0, 3.0, 1.5)):
            p.setPen(QPen(_alpha(color, glow * (i + 1) / 3), spread))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), radius + 1, radius + 1)

        card = QPainterPath()
        card.addRoundedRect(rect, radius, radius)
        p.fillPath(card, _alpha(_CARD, 0.97))

        # Border: a turning sweep while hands are off, a still hairline otherwise.
        if self.hands_off() or self._stage == "check":
            cone = QConicalGradient(rect.center(), -self._spin)
            cone.setColorAt(0.0, _alpha(color, 0.95))
            cone.setColorAt(0.18, _alpha(color, 0.10))
            cone.setColorAt(0.5, _alpha(_LINE, 1.0))
            cone.setColorAt(0.82, _alpha(color, 0.10))
            cone.setColorAt(1.0, _alpha(color, 0.95))
            p.setPen(QPen(cone, 1.4))
        else:
            p.setPen(QPen(_alpha(color, 0.55), 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, radius, radius)

        self._draw_emblem(p, QPointF(rect.left() + 46, rect.top() + 52), color, now, stage_age)

        # Text
        left = rect.left() + 92
        right = rect.right() - 18
        eyebrow = "HANDS OFF" if self.hands_off() else {
            "check": "YOUR TURN", "saved": "SAVED", "done": "FINISHED",
            "failed": "PROBLEM", "stopping": "STOPPING",
        }.get(self._stage, "")
        p.setFont(self._font(8, QFont.Weight.Bold, spacing=1.6))
        p.setPen(color)
        p.drawText(QRectF(left, rect.top() + 14, 200, 14), Qt.AlignmentFlag.AlignVCenter, eyebrow)
        if self._counter:
            offset = p.fontMetrics().horizontalAdvance(eyebrow) + 8 if eyebrow else 0
            p.setPen(_FAINT)
            p.drawText(
                QRectF(left + offset, rect.top() + 14, 220, 14), Qt.AlignmentFlag.AlignVCenter,
                ("·  " if eyebrow else "") + self._counter.upper(),
            )

        p.setFont(self._font(13, QFont.Weight.DemiBold))
        p.setPen(_TEXT)
        title_rect = QRectF(left, rect.top() + 31, right - left, 22)
        p.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter,
                   p.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, int(title_rect.width())))

        p.setFont(self._font(9))
        p.setPen(_MUTED)
        p.drawText(QRectF(left, rect.top() + 54, right - left, 34),
                   Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop, self._detail)

        self._draw_steps(p, left, rect.top() + 96, right, color)
        self._draw_bar(p, rect, color, now, stage_age)
        if self._stop_enabled:
            self._draw_stop(p)
        p.end()

    @staticmethod
    def _font(points: float, weight=QFont.Weight.Normal, spacing: float = 0.0) -> QFont:
        font = QFont("Segoe UI")
        font.setPointSizeF(points)
        font.setWeight(weight)
        if spacing:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return font

    def _draw_emblem(self, p: QPainter, c: QPointF, color: QColor, now: float, age: float) -> None:
        stage = self._stage
        # Halo
        pulse = 0.5 + 0.5 * math.sin(now * (6.0 if self.hands_off() else 3.2))
        halo = 25.0 + 3.0 * pulse
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(color, 0.10 + 0.08 * pulse))
        p.drawEllipse(c, halo, halo)
        p.setBrush(_alpha(color, 0.16))
        p.drawEllipse(c, 21.0, 21.0)

        ring = QRectF(c.x() - 27, c.y() - 27, 54, 54)
        if stage in ("ready", "open", "fill"):
            cone = QConicalGradient(c, -self._spin)
            cone.setColorAt(0.0, color)
            cone.setColorAt(0.75, _alpha(color, 0.0))
            cone.setColorAt(1.0, _alpha(color, 0.0))
            p.setPen(QPen(cone, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(ring, int(-self._spin * 16), int(-270 * 16))
        elif stage == "check":
            for k in range(2):
                t = ((now * 0.8) + k * 0.5) % 1.0
                p.setPen(QPen(_alpha(color, 0.6 * (1.0 - t)), 2.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(c, 22.0 + 12.0 * t, 22.0 + 12.0 * t)

        if stage in ("saved", "done"):
            self._draw_check(p, c, color, min(1.0, age / 0.45), age)
        elif stage in ("failed", "stopping"):
            self._draw_cross(p, c, color, min(1.0, age / 0.3))
        else:
            self._draw_mouse(p, c, color, crossed=self.hands_off(), now=now)

    def _draw_mouse(self, p: QPainter, c: QPointF, color: QColor, crossed: bool, now: float) -> None:
        body = QRectF(c.x() - 8, c.y() - 12, 16, 24)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(_TEXT, 1.8))
        p.drawRoundedRect(body, 8, 8)
        wheel_y = c.y() - 7 + (0 if crossed else 2.0 * math.sin(now * 5))
        p.drawLine(QPointF(c.x(), wheel_y), QPointF(c.x(), wheel_y + 4))
        if crossed:
            p.setPen(QPen(color, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(c.x() - 13, c.y() - 13), QPointF(c.x() + 13, c.y() + 13))

    @staticmethod
    def _draw_check(p: QPainter, c: QPointF, color: QColor, t: float, age: float) -> None:
        # A burst of sparks, then the mark draws itself.
        if age < 0.9:
            burst = age / 0.9
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_alpha(color, 0.8 * (1.0 - burst)))
            for i in range(10):
                angle = i * math.tau / 10
                r = 20.0 + 16.0 * burst
                p.drawEllipse(QPointF(c.x() + math.cos(angle) * r, c.y() + math.sin(angle) * r), 1.8, 1.8)
        p.setBrush(_alpha(color, 0.9))
        p.setPen(Qt.PenStyle.NoPen)
        scale = 1.0 + 0.12 * math.sin(min(1.0, age / 0.35) * math.pi)
        p.drawEllipse(c, 17.0 * scale, 17.0 * scale)
        pts = [QPointF(c.x() - 7, c.y() + 0.5), QPointF(c.x() - 2, c.y() + 5.5), QPointF(c.x() + 8, c.y() - 5.5)]
        first = math.dist((pts[0].x(), pts[0].y()), (pts[1].x(), pts[1].y()))
        second = math.dist((pts[1].x(), pts[1].y()), (pts[2].x(), pts[2].y()))
        length = (first + second) * t
        path = QPainterPath(pts[0])
        if length <= first:
            f = length / first
            path.lineTo(pts[0] + (pts[1] - pts[0]) * f)
        else:
            path.lineTo(pts[1])
            f = (length - first) / second
            path.lineTo(pts[1] + (pts[2] - pts[1]) * f)
        p.setPen(QPen(QColor("#0B0C0F"), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                      Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    @staticmethod
    def _draw_cross(p: QPainter, c: QPointF, color: QColor, t: float) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(color, 0.85))
        p.drawEllipse(c, 17.0, 17.0)
        p.setPen(QPen(QColor("#0B0C0F"), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        d = 6.0 * t
        p.drawLine(QPointF(c.x() - d, c.y() - d), QPointF(c.x() + d, c.y() + d))
        p.drawLine(QPointF(c.x() + d, c.y() - d), QPointF(c.x() - d, c.y() + d))

    def _draw_steps(self, p: QPainter, left: float, top: float, right: float, color: QColor) -> None:
        p.setFont(self._font(8, QFont.Weight.DemiBold))
        fm = p.fontMetrics()
        x = left
        for index, name in enumerate(_STEPS):
            done = index < self._step or self._stage in ("saved", "done") and index <= self._step
            current = index == self._step and self._stage not in ("saved", "done", "failed", "stopping")
            width = fm.horizontalAdvance(name) + 22
            pill = QRectF(x, top, width, 20)
            if current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_alpha(color, 0.18))
                p.drawRoundedRect(pill, 10, 10)
            dot = QPointF(x + 9, top + 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color if (current or done) else _alpha(_FAINT, 0.6))
            p.drawEllipse(dot, 3.0, 3.0)
            p.setPen(_TEXT if current else (_MUTED if done else _FAINT))
            p.drawText(QRectF(x + 15, top, width - 15, 20), Qt.AlignmentFlag.AlignVCenter, name)
            x += width + 4
            if x > right:
                break

    def _draw_bar(self, p: QPainter, rect: QRectF, color: QColor, now: float, age: float) -> None:
        bar = QRectF(rect.left() + 18, rect.bottom() - 9, rect.width() - 36, 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_alpha(_LINE, 1.0))
        p.drawRoundedRect(bar, 1.5, 1.5)
        if self.hands_off():
            span = bar.width() * 0.35
            pos = ((now * 0.9) % 1.0) * (bar.width() + span) - span
            grad = QLinearGradient(bar.left() + pos, 0, bar.left() + pos + span, 0)
            grad.setColorAt(0.0, _alpha(color, 0.0))
            grad.setColorAt(0.5, _alpha(color, 1.0))
            grad.setColorAt(1.0, _alpha(color, 0.0))
            p.setBrush(grad)
            p.drawRoundedRect(bar, 1.5, 1.5)
        elif self._stage == "check":
            p.setBrush(_alpha(color, 0.35 + 0.35 * math.sin(now * 2.4)))
            p.drawRoundedRect(bar, 1.5, 1.5)
        elif self._stage in ("saved", "done"):
            fill = QRectF(bar)
            fill.setWidth(bar.width() * min(1.0, age / 0.5))
            p.setBrush(color)
            p.drawRoundedRect(fill, 1.5, 1.5)

    def _draw_stop(self, p: QPainter) -> None:
        r = self._stop_rect()
        p.setPen(QPen(_alpha(_TEXT, 0.35 if self._stop_hover else 0.16), 1.0))
        p.setBrush(_alpha(_TEXT, 0.08) if self._stop_hover else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(r, 7, 7)
        p.setFont(self._font(8, QFont.Weight.DemiBold))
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
        return stage, "This account wasn't created", str(event.get("message") or "")
    if stage == "stopping":
        return stage, "Stopping", "Closing the Roblox app and putting your files back."
    created, total = event.get("created", 0), event.get("total", 0)
    title = "Stopped" if event.get("stopped") else ("All done" if created else "Finished")
    return "done", title, f"Created {created} of {total} account(s). You can use your PC again."


def counter_text(event: dict) -> str | None:
    if "index" in event and "total" in event:
        return f"Account {event['index'] + 1} of {event['total']}"
    return None


__all__ = ["CreatorOverlay", "stage_text", "counter_text"]
