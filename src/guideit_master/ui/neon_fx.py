"""Cohesive, lightweight QPainter-based Neon FX engine for GuideIT Master."""

from __future__ import annotations

import math
import os
import weakref
from dataclasses import dataclass

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QCursor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QScrollBar,
    QStyle,
    QStyleOptionSlider,
    QWidget,
)

FX_MODES: tuple[str, ...] = ("full", "subtle", "off")

FX_MODE_META: dict[str, tuple[str, str]] = {
    "full": ("✨", "Neon FX: Full (click for Subtle)"),
    "subtle": ("🌙", "Neon FX: Subtle (click for Off)"),
    "off": ("○", "Neon FX: Off (click for Full)"),
}


def normalize_fx_mode(mode: str | None) -> str:
    """Normalize arbitrary mode input to one of 'full', 'subtle', or 'off'."""
    val = str(mode or "").strip().lower()
    return val if val in FX_MODES else "full"


def is_fx_runtime_disabled() -> bool:
    """Return True when environment flags mandate zero live animation timers."""
    if os.environ.get("GUIDEIT_DISABLE_FX", "").strip() == "1":
        return True
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        return True
    return False


def _rebind_clock(
    current_clock: NeonFxClock | None,
    new_clock: NeonFxClock | None,
    on_tick,
    on_mode_changed,
) -> NeonFxClock | None:
    if current_clock is new_clock:
        return new_clock
    if current_clock is not None and shiboken6.isValid(current_clock):
        try:
            current_clock.tick.disconnect(on_tick)
            current_clock.mode_changed.disconnect(on_mode_changed)
        except (RuntimeError, TypeError):
            pass
    if new_clock is not None:
        new_clock.tick.connect(on_tick)
        new_clock.mode_changed.connect(on_mode_changed)
    return new_clock


def _mix_hex(hex_a: str, hex_b: str, t: float, alpha: int = 255) -> QColor:
    a = QColor(hex_a)
    b = QColor(hex_b)
    t = max(0.0, min(1.0, t))
    return QColor(
        int(a.red() + (b.red() - a.red()) * t),
        int(a.green() + (b.green() - a.green()) * t),
        int(a.blue() + (b.blue() - a.blue()) * t),
        max(0, min(255, alpha)),
    )


@dataclass(frozen=True)
class NeonPalette:
    """Color definition for an application workspace or chrome region."""

    name: str
    border_stops: tuple[str, str, str, str]
    text_stops: tuple[str, str, str, str]
    glow_rgba: tuple[int, int, int, int]
    bg_tint: str
    static_border: str = "#2A3648"
    static_text: str = "#F1F5F9"
    card_bg: str = "#121826"


# Cyber Aurora: Cyan -> Electric Blue -> Indigo-Violet
PLAYBOOKS_PALETTE = NeonPalette(
    name="playbooks",
    border_stops=("#00F5FF", "#3B82F6", "#8B5CF6", "#00F5FF"),
    text_stops=("#00F5FF", "#3B82F6", "#8B5CF6", "#E0F2FE"),
    glow_rgba=(0, 245, 255, 42),
    bg_tint="#0E1729",
)

# Plasma Volt: Solar Amber -> Neon Coral -> Electric Magenta
SCRIPTS_PALETTE = NeonPalette(
    name="scripts",
    border_stops=("#F59E0B", "#F43F5E", "#D946EF", "#F59E0B"),
    text_stops=("#F59E0B", "#F43F5E", "#D946EF", "#FFF7ED"),
    glow_rgba=(245, 158, 11, 44),
    bg_tint="#1A1220",
)

# Split View Left-Pane Scrollbars: Cyan -> Indigo -> Neon Pink
SPLIT_SCROLL_PALETTE = NeonPalette(
    name="split_scroll",
    border_stops=("#00F5FF", "#6366F1", "#EC4899", "#00F5FF"),
    text_stops=("#00F5FF", "#6366F1", "#EC4899", "#00F5FF"),
    glow_rgba=(34, 211, 238, 72),
    bg_tint="#0E1729",
)


class NeonFxClock(QObject):
    """Single shared animation clock supporting Full / Subtle / Off intensity modes.

    Auto-pauses when the shell window is hidden/minimized to tray and auto-disables
    at runtime under GUIDEIT_DISABLE_FX=1 or QT_QPA_PLATFORM=offscreen without
    mutating the saved user preference.
    """

    tick = Signal(float)  # normalized phase [0.0, 1.0)
    mode_changed = Signal(str)  # effective mode: "full" | "subtle" | "off"

    def __init__(
        self,
        initial_mode: str = "full",
        fps: int = 30,
        speed: float = 0.008,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._phase: float = 0.0
        self._base_fps: int = max(1, int(fps))
        self._base_speed: float = float(speed)
        self._speed: float = self._base_speed
        self._fx_mode: str = normalize_fx_mode(initial_mode)
        self._paused: bool = False
        self._runtime_disabled: bool = is_fx_runtime_disabled()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance)
        self._apply_timer_state()

    @property
    def fx_mode(self) -> str:
        """Configured user mode ('full', 'subtle', or 'off')."""
        return self._fx_mode

    @property
    def effective_mode(self) -> str:
        """Active runtime mode ('off' when runtime-disabled via env)."""
        if self._runtime_disabled:
            return "off"
        return self._fx_mode

    @property
    def is_runtime_disabled(self) -> bool:
        return self._runtime_disabled

    @property
    def enabled(self) -> bool:
        return not self._runtime_disabled and self._fx_mode != "off"

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def phase(self) -> float:
        return self._phase

    @property
    def intensity(self) -> float:
        """Normalized intensity multiplier: 1.0 (full), 0.45 (subtle), 0.0 (off)."""
        eff = self.effective_mode
        if eff == "full":
            return 1.0
        if eff == "subtle":
            return 0.45
        return 0.0

    def is_running(self) -> bool:
        return self._timer.isActive()

    def set_fx_mode(self, mode: str) -> str:
        """Set mode to 'full', 'subtle', or 'off' and immediately update timer state."""
        normalized = normalize_fx_mode(mode)
        self._fx_mode = normalized
        self._apply_timer_state()
        self.mode_changed.emit(self.effective_mode)
        return self._fx_mode

    def cycle_fx_mode(self) -> str:
        """Cycle FX intensity: full -> subtle -> off -> full."""
        idx = FX_MODES.index(self._fx_mode)
        next_mode = FX_MODES[(idx + 1) % len(FX_MODES)]
        return self.set_fx_mode(next_mode)

    def set_paused(self, paused: bool) -> None:
        """Pause/resume shared timer (e.g., minimize to tray or window hide)."""
        self._paused = bool(paused)
        self._apply_timer_state()

    def _apply_timer_state(self) -> None:
        eff = self.effective_mode
        if eff == "off" or self._paused:
            if self._timer.isActive():
                self._timer.stop()
            return
        if eff == "subtle":
            self._speed = self._base_speed * 0.5
            self._timer.setInterval(50)  # 20 FPS
        else:
            self._speed = self._base_speed
            self._timer.setInterval(max(16, int(1000 / self._base_fps)))  # ~30 FPS
        if not self._timer.isActive():
            self._timer.start()

    def _advance(self) -> None:
        self._phase = (self._phase + self._speed) % 1.0
        self.tick.emit(self._phase)


class _PanelHoverRouter(QObject):
    """Single app-level filter routing child mouse/hover moves to ancestor NeonPanelFrames."""

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._panels: weakref.WeakSet[NeonPanelFrame] = weakref.WeakSet()

    def register(self, panel: "NeonPanelFrame") -> None:
        self._panels.add(panel)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not shiboken6.isValid(self) or not shiboken6.isValid(obj):
            return False
        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove, QEvent.Type.Enter):
            if isinstance(obj, QWidget) and hasattr(event, "globalPosition"):
                gpos = event.globalPosition().toPoint()
                for panel in list(self._panels):
                    if not shiboken6.isValid(panel) or not panel.isVisible():
                        continue
                    if obj is panel or panel.isAncestorOf(obj):
                        panel._on_tracked_global_pos(gpos)
        elif etype == QEvent.Type.Leave:
            if isinstance(obj, QWidget):
                gpos = QCursor.pos()
                for panel in list(self._panels):
                    if not shiboken6.isValid(panel) or not panel.isVisible():
                        continue
                    if obj is panel or panel.isAncestorOf(obj):
                        panel._on_tracked_leave(gpos)
        return False


_panel_hover_router: _PanelHoverRouter | None = None


def _ensure_panel_hover_router(panel: "NeonPanelFrame") -> None:
    global _panel_hover_router
    app = QApplication.instance()
    if app is None:
        return
    if _panel_hover_router is None or not shiboken6.isValid(_panel_hover_router):
        _panel_hover_router = _PanelHoverRouter(app)
        app.installEventFilter(_panel_hover_router)
    _panel_hover_router.register(panel)


class NeonPanelFrame(QFrame):
    """Section frame with rotating conical neon border & child-tracking radial glow."""

    def __init__(
        self,
        palette: NeonPalette = PLAYBOOKS_PALETTE,
        clock: NeonFxClock | None = None,
        radius: int = 10,
        border_width: float = 1.6,
        glow_radius: float = 210.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._clock = None
        self._radius = int(radius)
        self._border_width = float(border_width)
        self._glow_radius = float(glow_radius)
        self._hovered = False
        self._cursor_pos = QPointF(-1000.0, -1000.0)

        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._clock = _rebind_clock(None, clock, self._on_tick, self._on_mode_changed)
        _ensure_panel_hover_router(self)

    @property
    def neon_palette(self) -> NeonPalette:
        return self._palette

    def set_clock(self, clock: NeonFxClock | None) -> None:
        self._clock = _rebind_clock(self._clock, clock, self._on_tick, self._on_mode_changed)
        self.update()

    def set_neon_palette(self, palette: NeonPalette) -> None:
        self._palette = palette
        self.update()

    def _intensity(self) -> float:
        if self._clock is not None:
            return self._clock.intensity
        return 0.0 if is_fx_runtime_disabled() else 1.0

    def _phase(self) -> float:
        return self._clock.phase if self._clock is not None else 0.0

    def _on_tick(self, _phase: float) -> None:
        if not shiboken6.isValid(self):
            return
        if self.isVisible() and self._intensity() > 0.0:
            self.update()

    def _on_mode_changed(self, _mode: str) -> None:
        if shiboken6.isValid(self):
            self.update()

    def _on_tracked_global_pos(self, global_pos) -> None:
        local = self.mapFromGlobal(global_pos)
        self._cursor_pos = QPointF(local)
        self._hovered = self.rect().contains(local)
        if self._intensity() > 0.0:
            self.update()

    def _on_tracked_leave(self, global_pos) -> None:
        local = self.mapFromGlobal(global_pos)
        if not self.rect().contains(local):
            self._hovered = False
            self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        for child in self.findChildren(QWidget):
            child.setMouseTracking(True)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        self._cursor_pos = event.position()
        self._hovered = True
        if self._intensity() > 0.0:
            self.update()
        super().mouseMoveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
            if rect.width() <= 2.0 or rect.height() <= 2.0:
                return

            path = QPainterPath()
            path.addRoundedRect(rect, self._radius, self._radius)

            intensity = self._intensity()
            phase = self._phase()

            # Dark-glass backdrop subtly tinted toward workspace palette
            tint = QColor(self._palette.bg_tint)
            base_top = _mix_hex("#0E1525", tint.name(), 0.25 if intensity > 0 else 0.08, 224)
            base_bot = _mix_hex("#0B101D", tint.name(), 0.35 if intensity > 0 else 0.12, 232)
            bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
            bg.setColorAt(0.0, base_top)
            bg.setColorAt(1.0, base_bot)
            painter.fillPath(path, QBrush(bg))

            if intensity <= 0.0:
                painter.setPen(QPen(QColor(self._palette.static_border), 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
                return

            # Subtle breathing glow + cursor-tracking radial spotlight
            r, g, b, a = self._palette.glow_rgba
            if self._hovered:
                radius = max(self._glow_radius, max(rect.width(), rect.height()) * 0.42)
                spot = QRadialGradient(self._cursor_pos, radius)
                spot.setColorAt(0.0, QColor(r, g, b, min(255, int((a + 28) * intensity))))
                spot.setColorAt(0.5, QColor(r, g, b, int(a * 0.45 * intensity)))
                spot.setColorAt(1.0, QColor(r, g, b, 0))
                painter.fillPath(path, QBrush(spot))
            else:
                pulse = 0.5 + 0.5 * math.sin(phase * math.tau)
                ambient_alpha = int(12 * pulse * intensity)
                if ambient_alpha > 0:
                    painter.fillPath(path, QColor(r, g, b, ambient_alpha))

            # Rotating conical neon border
            angle = (phase * 360.0) % 360.0
            conical = QConicalGradient(rect.center(), angle)
            c0, c1, c2, c3 = self._palette.border_stops
            base_alpha = 235 if self._hovered else 150
            alpha = max(35, int(base_alpha * (0.45 + 0.55 * intensity)))
            for pos, hex_c in ((0.0, c0), (0.33, c1), (0.66, c2), (1.0, c3)):
                qc = QColor(hex_c)
                qc.setAlpha(alpha)
                conical.setColorAt(pos, qc)

            pen_w = (self._border_width + (0.6 if self._hovered else 0.0)) * (
                0.75 + 0.25 * intensity
            )
            painter.setPen(QPen(QBrush(conical), pen_w))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        finally:
            painter.end()


class NeonCardWidget(QWidget):
    """Playbook result card with idle neon rim and full sweep + cursor glow on hover/select."""

    def __init__(
        self,
        palette: NeonPalette = PLAYBOOKS_PALETTE,
        clock: NeonFxClock | None = None,
        radius: int = 8,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._palette = palette
        self._clock = clock
        self._radius = int(radius)
        self._hovered = False
        self._selected = False
        self._cursor_pos = QPointF(-1000.0, -1000.0)

        if self._clock is not None:
            self._clock.tick.connect(self._on_tick)
            self._clock.mode_changed.connect(self._on_mode_changed)

    def set_hovered(self, hovered: bool, local_pos: QPointF | None = None) -> None:
        changed = self._hovered != hovered
        self._hovered = bool(hovered)
        if local_pos is not None:
            self._cursor_pos = QPointF(local_pos)
            changed = True
        if changed:
            self.update()

    def set_selected(self, selected: bool) -> None:
        selected_b = bool(selected)
        if self._selected != selected_b:
            self._selected = selected_b
            self.update()

    def set_clock(self, clock: NeonFxClock | None) -> None:
        self._clock = _rebind_clock(self._clock, clock, self._on_tick, self._on_mode_changed)
        self.update()

    def _intensity(self) -> float:
        if self._clock is not None:
            return self._clock.intensity
        return 0.0 if is_fx_runtime_disabled() else 1.0

    def _phase(self) -> float:
        return self._clock.phase if self._clock is not None else 0.0

    def _on_tick(self, _phase: float) -> None:
        if not shiboken6.isValid(self):
            return
        if self.isVisible() and self._intensity() > 0.0:
            self.update()

    def _on_mode_changed(self, _mode: str) -> None:
        if shiboken6.isValid(self):
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
            if rect.width() <= 2.0 or rect.height() <= 2.0:
                return

            path = QPainterPath()
            path.addRoundedRect(rect, self._radius, self._radius)

            intensity = self._intensity()
            phase = self._phase()

            # Card surface background
            if self._selected:
                bg_color = QColor("#152336")
            elif self._hovered:
                bg_color = QColor("#182232")
            else:
                bg_color = QColor(18, 25, 38, 224)
            painter.fillPath(path, bg_color)

            if intensity <= 0.0:
                border_col = QColor("#38BDF8" if self._selected else "#2A3648")
                painter.setPen(QPen(border_col, 1.4 if self._selected else 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPath(path)
                return

            r, g, b, a = self._palette.glow_rgba
            if self._hovered:
                radius = max(120.0, rect.width() * 0.72)
                center = (
                    self._cursor_pos
                    if self.rect().contains(self._cursor_pos.toPoint())
                    else rect.center()
                )
                spot = QRadialGradient(center, radius)
                spot.setColorAt(0.0, QColor(r, g, b, min(255, int((a + 32) * intensity))))
                spot.setColorAt(0.6, QColor(r, g, b, int(a * 0.4 * intensity)))
                spot.setColorAt(1.0, QColor(r, g, b, 0))
                painter.fillPath(path, QBrush(spot))
            elif self._selected:
                painter.fillPath(path, QColor(r, g, b, int(20 * intensity)))

            # Idle subtle glow vs hover/selected rotating sweep
            angle = (phase * 360.0) % 360.0
            conical = QConicalGradient(rect.center(), angle)
            c0, c1, c2, c3 = self._palette.border_stops
            active = self._hovered or self._selected
            alpha = int((230 if active else 92) * (0.45 + 0.55 * intensity))
            for pos, hex_c in ((0.0, c0), (0.33, c1), (0.66, c2), (1.0, c3)):
                qc = QColor(hex_c)
                qc.setAlpha(alpha)
                conical.setColorAt(pos, qc)

            pen_w = 1.8 if active else 1.0
            painter.setPen(QPen(QBrush(conical), pen_w))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        finally:
            painter.end()


class AnimatedGradientLabel(QLabel):
    """Anti-aliased QLabel painting horizontally sweeping neon gradient text."""

    def __init__(
        self,
        text: str = "",
        palette: NeonPalette = PLAYBOOKS_PALETTE,
        clock: NeonFxClock | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._palette = palette
        self._clock = None
        self.setStyleSheet("background: transparent;")
        self._clock = _rebind_clock(None, clock, self._on_tick, self._on_mode_changed)

    @property
    def neon_palette(self) -> NeonPalette:
        return self._palette

    def set_clock(self, clock: NeonFxClock | None) -> None:
        self._clock = _rebind_clock(self._clock, clock, self._on_tick, self._on_mode_changed)
        self.update()

    def _intensity(self) -> float:
        if self._clock is not None:
            return self._clock.intensity
        return 0.0 if is_fx_runtime_disabled() else 1.0

    def _phase(self) -> float:
        return self._clock.phase if self._clock is not None else 0.0

    def _on_tick(self, _phase: float) -> None:
        if not shiboken6.isValid(self):
            return
        if self.isVisible() and self._intensity() > 0.0:
            self.update()

    def _on_mode_changed(self, _mode: str) -> None:
        if shiboken6.isValid(self):
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        intensity = self._intensity()
        if intensity <= 0.0:
            super().paintEvent(event)
            return

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

            rect = QRectF(self.contentsRect())
            if rect.width() <= 1.0 or rect.height() <= 1.0:
                return

            w = max(1.0, rect.width())
            offset = self._phase() * w * 2.0
            grad = QLinearGradient(
                rect.left() - offset,
                rect.top(),
                rect.left() + w * 2.0 - offset,
                rect.top(),
            )
            grad.setSpread(QLinearGradient.Spread.RepeatSpread)

            t0, t1, t2, t3 = self._palette.text_stops
            # In subtle mode, soften saturation slightly toward crisp white-slate
            soft_mix = 0.35 if intensity < 0.99 else 0.0
            grad.setColorAt(0.00, _mix_hex(t0, self._palette.static_text, soft_mix))
            grad.setColorAt(0.30, _mix_hex(t1, self._palette.static_text, soft_mix))
            grad.setColorAt(0.60, _mix_hex(t2, self._palette.static_text, soft_mix))
            grad.setColorAt(0.82, _mix_hex(t3, self._palette.static_text, soft_mix))
            grad.setColorAt(1.00, _mix_hex(t0, self._palette.static_text, soft_mix))

            painter.setFont(self.font())
            painter.setPen(QPen(QBrush(grad), 1.0))

            flags = int(self.alignment())
            if self.wordWrap():
                flags |= int(Qt.TextFlag.TextWordWrap)
            painter.drawText(rect, flags, self.text())
        finally:
            painter.end()


class NeonAnimatedScrollBar(QScrollBar):
    """Horizontal/vertical scrollbar with flowing axis-aligned neon gradient thumb."""

    def __init__(
        self,
        orientation: Qt.Orientation,
        palette: NeonPalette = SPLIT_SCROLL_PALETTE,
        clock: NeonFxClock | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(orientation, parent)
        self._palette = palette
        self._clock = clock
        self._hovered = False
        self._dragging = False
        self._split_active = False

        self.setMouseTracking(True)
        if self._clock is not None:
            self._clock.tick.connect(self._on_tick)
            self._clock.mode_changed.connect(self._on_mode_changed)

    @property
    def is_split_active(self) -> bool:
        return self._split_active

    @property
    def neon_palette(self) -> NeonPalette:
        return self._palette

    def set_split_active(self, active: bool) -> None:
        active_b = bool(active)
        if self._split_active != active_b:
            self._split_active = active_b
            self.update()

    def set_clock(self, clock: NeonFxClock | None) -> None:
        self._clock = _rebind_clock(self._clock, clock, self._on_tick, self._on_mode_changed)
        self.update()

    def _intensity(self) -> float:
        if self._clock is not None:
            return self._clock.intensity
        return 0.0 if is_fx_runtime_disabled() else 1.0

    def _phase(self) -> float:
        return self._clock.phase if self._clock is not None else 0.0

    def _on_tick(self, _phase: float) -> None:
        if not shiboken6.isValid(self):
            return
        if (
            self.isVisible()
            and self._intensity() > 0.0
            and (self._split_active or self._hovered or self._dragging)
        ):
            self.update()

    def _on_mode_changed(self, _mode: str) -> None:
        if shiboken6.isValid(self):
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._dragging = True
        self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._dragging = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            track = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 23, 42, 140))
            painter.drawRoundedRect(track, 5, 5)

            handle_rect = QRectF(
                self.style().subControlRect(
                    QStyle.ComplexControl.CC_ScrollBar,
                    opt,
                    QStyle.SubControl.SC_ScrollBarSlider,
                    self,
                )
            )
            if handle_rect.isEmpty():
                return

            inset = 1.5 if (self._hovered or self._dragging or self._split_active) else 2.5
            pill = handle_rect.adjusted(inset, inset, -inset, -inset)
            if pill.width() <= 1.0 or pill.height() <= 1.0:
                return

            intensity = self._intensity()
            if intensity <= 0.0:
                static_color = QColor("#475569" if (self._hovered or self._dragging) else "#334155")
                painter.setBrush(static_color)
                painter.drawRoundedRect(pill, 4, 4)
                return

            phase = self._phase()
            c0, c1, c2, c3 = self._palette.border_stops

            if self.orientation() == Qt.Orientation.Vertical:
                span = max(24.0, pill.height())
                shift = phase * span * 2.0
                grad = QLinearGradient(
                    pill.left(),
                    pill.top() - shift,
                    pill.left(),
                    pill.top() + span * 2.0 - shift,
                )
            else:
                span = max(24.0, pill.width())
                shift = phase * span * 2.0
                grad = QLinearGradient(
                    pill.left() - shift,
                    pill.top(),
                    pill.left() + span * 2.0 - shift,
                    pill.top(),
                )

            grad.setSpread(QLinearGradient.Spread.RepeatSpread)
            base_alpha = (
                255
                if self._dragging
                else (235 if (self._hovered or self._split_active) else 160)
            )
            alpha = max(60, int(base_alpha * (0.45 + 0.55 * intensity)))
            for pos, hex_c in ((0.0, c0), (0.33, c1), (0.66, c2), (1.0, c3)):
                qc = QColor(hex_c)
                qc.setAlpha(alpha)
                grad.setColorAt(pos, qc)

            if self._hovered or self._dragging or self._split_active:
                r, g, b, a = self._palette.glow_rgba
                aura_alpha = min(155, int((a + (45 if self._dragging else 20)) * intensity))
                painter.setBrush(QColor(r, g, b, aura_alpha))
                painter.drawRoundedRect(pill.adjusted(-1.5, -1.5, 1.5, 1.5), 6, 6)

            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(pill, 5, 5)
        finally:
            painter.end()
