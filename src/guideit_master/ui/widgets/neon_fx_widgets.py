"""Zero-blur QPainter Cyber Neon FX widgets: IridescentGlassMenu and BackdropClickRippleOverlay.

Every animation QTimer stops unconditionally when hidden or idle (0% idle CPU).
"""

from __future__ import annotations

import os

import shiboken6
from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QWidget

from guideit_master.core.neon_fx_engine import (
    GlassMenuFxState,
    MenuFxTheme,
    RippleKind,
    RippleWave,
    append_or_upgrade_ripple,
    compute_ripple_dirty_rect,
    prune_expired_ripples,
)

_glass_context_menu_enabled: bool = True

_GLASS_MENU_STYLE_QSS = """
QMenu {
    background-color: transparent;
    color: #f3f4f6;
    border: none;
    padding: 6px;
}
QMenu::item {
    padding: 6px 22px 6px 12px;
    border-radius: 5px;
    background: transparent;
}
QMenu::item:selected {
    background-color: rgba(2, 132, 199, 0.72);
    color: #ffffff;
}
QMenu::item:disabled {
    color: #64748b;
}
QMenu::separator {
    height: 1px;
    background-color: rgba(148, 163, 184, 0.24);
    margin: 4px 10px;
}
"""

_FLAT_MENU_STYLE_QSS = """
QMenu {
    background-color: #0f172a;
    color: #f3f4f6;
    border: 1px solid rgba(148, 163, 184, 0.32);
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 22px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: #0284c7;
    color: #ffffff;
}
QMenu::item:disabled {
    color: #64748b;
}
QMenu::separator {
    height: 1px;
    background-color: rgba(148, 163, 184, 0.22);
    margin: 4px 8px;
}
"""


def set_glass_context_menu_enabled(enabled: bool) -> None:
    """Update the process-wide default for IridescentGlassMenu live with zero restart."""
    global _glass_context_menu_enabled
    _glass_context_menu_enabled = bool(enabled)


def is_glass_context_menu_enabled() -> bool:
    return _glass_context_menu_enabled


def _is_offscreen() -> bool:
    return os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"


class IridescentGlassMenu(QMenu):
    """Animated translucent obsidian QMenu with aurora orbs and rotating iridescent rim."""

    def __init__(
        self,
        title: str = "",
        parent: QWidget | None = None,
        *,
        glass_enabled: bool | None = None,
        theme: MenuFxTheme = "dark",
        allow_offscreen_timer: bool = False,
    ) -> None:
        super().__init__(title, parent)
        self._glass_enabled = (
            _glass_context_menu_enabled if glass_enabled is None else bool(glass_enabled)
        )
        self._theme: MenuFxTheme = theme
        self._allow_offscreen_timer = bool(allow_offscreen_timer)
        self._fx_state = GlassMenuFxState(theme=theme)
        self._clock = QElapsedTimer()
        self._last_ms = 0

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

        if self._glass_enabled:
            self.setWindowFlags(
                self.windowFlags()
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            self.setStyleSheet(_GLASS_MENU_STYLE_QSS)
        else:
            self.setStyleSheet(_FLAT_MENU_STYLE_QSS)

    @property
    def animation_timer(self) -> QTimer:
        return self._timer

    @property
    def glass_enabled(self) -> bool:
        return self._glass_enabled

    def addMenu(self, *args):  # noqa: N802
        """Ensure nested submenus automatically inherit IridescentGlassMenu styling."""
        if len(args) == 1 and isinstance(args[0], QMenu):
            return super().addMenu(args[0])
        if len(args) == 1 and isinstance(args[0], str):
            sub = IridescentGlassMenu(
                args[0],
                self,
                glass_enabled=self._glass_enabled,
                theme=self._theme,
                allow_offscreen_timer=self._allow_offscreen_timer,
            )
            super().addMenu(sub)
            return sub
        if len(args) == 2 and isinstance(args[1], str):
            sub = IridescentGlassMenu(
                args[1],
                self,
                glass_enabled=self._glass_enabled,
                theme=self._theme,
                allow_offscreen_timer=self._allow_offscreen_timer,
            )
            sub.setIcon(args[0])
            super().addMenu(sub)
            return sub
        return super().addMenu(*args)

    def _can_animate(self) -> bool:
        if not self._glass_enabled:
            return False
        if _is_offscreen() and not self._allow_offscreen_timer:
            return False
        return True

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._can_animate():
            self._clock.restart()
            self._last_ms = 0
            if not self._timer.isActive():
                self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def _on_tick(self) -> None:
        if not self.isVisible() or not self._glass_enabled:
            self._timer.stop()
            return
        now = self._clock.elapsed()
        dt = max(0, min(80, now - self._last_ms))
        self._last_ms = now
        self._fx_state.advance(dt)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._glass_enabled:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
            path = QPainterPath()
            path.addRoundedRect(rect, 9.0, 9.0)

            painter.save()
            painter.setClipPath(path)

            if self._theme == "light":
                painter.fillRect(rect, QColor(248, 250, 252, 236))
            else:
                painter.fillRect(rect, QColor(11, 16, 32, 232))

            (ax, ay), (bx, by) = self._fx_state.orb_positions()
            max_dim = max(80.0, rect.width(), rect.height())

            orb_a = QRadialGradient(
                QPointF(rect.left() + rect.width() * ax, rect.top() + rect.height() * ay),
                max_dim * 0.65,
            )
            orb_a.setColorAt(0.0, QColor(0, 240, 255, 36))
            orb_a.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.fillRect(rect, orb_a)

            orb_b = QRadialGradient(
                QPointF(rect.left() + rect.width() * bx, rect.top() + rect.height() * by),
                max_dim * 0.62,
            )
            orb_b.setColorAt(0.0, QColor(168, 85, 247, 36))
            orb_b.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.fillRect(rect, orb_b)
            painter.restore()

            # Rotating iridescent cyan-violet-magenta rim
            rim = QConicalGradient(rect.center(), self._fx_state.phase)
            rim.setColorAt(0.00, QColor(0, 240, 255, 210))
            rim.setColorAt(0.33, QColor(139, 92, 246, 195))
            rim.setColorAt(0.66, QColor(236, 72, 153, 185))
            rim.setColorAt(1.00, QColor(0, 240, 255, 210))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(rim, 1.4))
            painter.drawPath(path)
            painter.end()

        super().paintEvent(event)


def create_glass_context_menu(
    parent: QWidget | None = None,
    *,
    title: str = "",
    enabled: bool | None = None,
    allow_offscreen_timer: bool = False,
) -> QMenu:
    """Create an IridescentGlassMenu (or flat styled QMenu when disabled)."""
    use_glass = _glass_context_menu_enabled if enabled is None else bool(enabled)
    if use_glass:
        return IridescentGlassMenu(
            title,
            parent,
            glass_enabled=True,
            allow_offscreen_timer=allow_offscreen_timer,
        )
    menu = QMenu(title, parent)
    menu.setStyleSheet(_FLAT_MENU_STYLE_QSS)
    return menu


def wrap_standard_context_menu(
    widget: QWidget,
    *,
    enabled: bool | None = None,
) -> QMenu:
    """Build a standard text edit context menu wrapped in IridescentGlassMenu when enabled."""
    use_glass = _glass_context_menu_enabled if enabled is None else bool(enabled)
    std_menu = widget.createStandardContextMenu()
    if not use_glass:
        std_menu.setStyleSheet(_FLAT_MENU_STYLE_QSS)
        return std_menu

    glass_menu = IridescentGlassMenu("", widget, glass_enabled=True)
    for action in list(std_menu.actions()):
        glass_menu.addAction(action)
    # Keep std_menu alive as action owner under glass_menu so triggered slots stay valid.
    std_menu.setParent(glass_menu)
    return glass_menu


class BackdropClickRippleOverlay(QWidget):
    """Transparent mouse-pass-through overlay painting dirty-rect chromatic click ripples."""

    def __init__(
        self,
        window: QMainWindow,
        *,
        enabled: bool = True,
    ) -> None:
        central = window.centralWidget()
        if central is None:
            raise RuntimeError("BackdropClickRippleOverlay requires centralWidget()")
        super().__init__(central)
        self._window = window
        self._central = central
        self._enabled = bool(enabled)
        self._ripples: list[RippleWave] = []
        self._clock = QElapsedTimer()
        self._clock.start()

        self.setObjectName("BackdropClickRippleOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(central.rect())
        self.raise_()
        self.show()

        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._on_tick)

        self._app = QApplication.instance()
        self._central.installEventFilter(self)
        if self._app is not None:
            self._app.installEventFilter(self)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def animation_timer(self) -> QTimer:
        return self._timer

    @property
    def active_ripples(self) -> tuple[RippleWave, ...]:
        return tuple(self._ripples)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._ripples.clear()
            self._timer.stop()
            self.update()

    def cleanup(self) -> None:
        self._timer.stop()
        self._ripples.clear()
        if shiboken6.isValid(self._central):
            try:
                self._central.removeEventFilter(self)
            except RuntimeError:
                pass
        if self._app is not None:
            try:
                self._app.removeEventFilter(self)
            except RuntimeError:
                pass

    def trigger_ripple(
        self,
        cx: float,
        cy: float,
        kind: RippleKind,
        *,
        now_ms: int | None = None,
        force: bool = False,
    ) -> list[RippleWave]:
        """Spawn or upgrade a chromatic ripple wave and start the animation timer."""
        if not self._enabled:
            return []
        if _is_offscreen() and not force:
            return []
        ts = self._clock.elapsed() if now_ms is None else int(now_ms)
        self._ripples = append_or_upgrade_ripple(self._ripples, cx, cy, kind, ts)
        for wave in self._ripples:
            x, y, w, h = compute_ripple_dirty_rect(wave)
            self.update(QRect(x, y, w, h))
        if self._ripples and not self._timer.isActive():
            self._timer.start()
        return list(self._ripples)

    def _on_tick(self, *, now_ms: int | None = None) -> None:
        if not self._enabled or not shiboken6.isValid(self._central):
            self._ripples.clear()
            self._timer.stop()
            return
        ts = self._clock.elapsed() if now_ms is None else int(now_ms)
        prev_waves = self._ripples
        self._ripples = prune_expired_ripples(prev_waves, ts)
        # Repaint union of previous + current bounds so fading rings clear cleanly.
        for wave in prev_waves:
            x, y, w, h = compute_ripple_dirty_rect(wave)
            self.update(QRect(x, y, w, h))
        if not self._ripples:
            self._timer.stop()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not shiboken6.isValid(self._window) or not shiboken6.isValid(self._central):
            self._timer.stop()
            return False

        etype = event.type()
        if obj is self._central and etype in (QEvent.Type.Resize, QEvent.Type.Show):
            self.setGeometry(self._central.rect())
            self.raise_()
            return False

        if not self._enabled or _is_offscreen():
            return False

        if etype in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if isinstance(obj, QWidget) and obj.window() is self._window:
                if hasattr(event, "globalPosition"):
                    local = self._central.mapFromGlobal(event.globalPosition().toPoint())
                else:
                    return False
                if not self._central.rect().contains(local):
                    return False
                if etype == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                    self.trigger_ripple(local.x(), local.y(), "double")
                elif event.button() == Qt.MouseButton.LeftButton:
                    self.trigger_ripple(local.x(), local.y(), "left")
                elif event.button() == Qt.MouseButton.RightButton:
                    self.trigger_ripple(local.x(), local.y(), "right")

        return False

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._ripples:
            return
        now_ms = self._clock.elapsed()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        for wave in self._ripples:
            prog = wave.progress(now_ms)
            if prog >= 1.0:
                continue
            center = QPointF(wave.cx, wave.cy)
            if wave.kind == "left":
                colors = (QColor(0, 240, 255), QColor(59, 130, 246), QColor(139, 92, 246))
            elif wave.kind == "right":
                colors = (QColor(168, 85, 247), QColor(245, 158, 11))
            else:
                colors = (
                    QColor(224, 242, 254),
                    QColor(0, 240, 255),
                    QColor(168, 85, 247),
                    QColor(236, 72, 153),
                )

            for ring_idx in range(wave.ring_count):
                delay = ring_idx * 0.12
                local_p = (prog - delay) / max(0.01, 1.0 - delay)
                if local_p <= 0.0 or local_p >= 1.0:
                    continue
                eased = 1.0 - (1.0 - local_p) ** 2.4
                radius = 4.0 + wave.max_radius * eased
                alpha = int(170 * (1.0 - local_p) ** 1.6)
                color = QColor(colors[ring_idx % len(colors)])
                color.setAlpha(max(0, min(255, alpha)))
                pen_w = max(0.8, 2.2 * (1.0 - local_p * 0.6))
                painter.setPen(QPen(color, pen_w))
                painter.drawEllipse(center, radius, radius)

        painter.end()
