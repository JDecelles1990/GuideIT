"""Frameless Cyber-Aurora frosted-glass CustomTitleBar for GuideIT Master."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from guideit_master.ui.neon_fx import PLAYBOOKS_PALETTE, NeonFxClock, is_fx_runtime_disabled

TITLE_BAR_HEIGHT = 36


class _TitleBarDragSpacer(QWidget):
    """Expanding center drag target initiating native window move & double-click maximize."""

    def __init__(self, bar: "CustomTitleBar") -> None:
        super().__init__(bar)
        self._bar = bar
        self.setObjectName("TitleBarDragSpacer")
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setStyleSheet("background: transparent;")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._bar._begin_window_drag(event):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._bar._continue_fallback_drag(event):
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._bar._end_fallback_drag()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._bar._end_fallback_drag()
            self._bar.maximize_restore_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CustomTitleBar(QFrame):
    """Three-zone Cyber-Aurora frameless title bar replacing the OS title bar & QMenuBar."""

    mode_requested = Signal(int)
    minimize_requested = Signal()
    maximize_restore_requested = Signal()
    close_requested = Signal()

    def __init__(
        self,
        neon_clock: NeonFxClock | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._clock = neon_clock
        self._drag_offset: QPointF | None = None

        self.setObjectName("CustomTitleBar")
        self.setFixedHeight(TITLE_BAR_HEIGHT)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        if self._clock is not None:
            self._clock.tick.connect(self._on_tick)
            self._clock.mode_changed.connect(self._on_mode_changed)

        self._init_ui()

    def _init_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 6, 4)
        layout.setSpacing(6)

        # Left zone: click-through brand + compact emoji mode buttons
        self.brand_label = QLabel("🛡️ GuideIT Master", self)
        self.brand_label.setObjectName("TitleBarBrand")
        self.brand_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.brand_label.setStyleSheet(
            "font-size: 13px; font-weight: 700; color: #f8fafc; background: transparent;"
        )
        layout.addWidget(self.brand_label)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)

        mode_specs = (
            ("btn_mode_playbooks", "📖", 0, "Playbooks (Alt+1)"),
            ("btn_mode_scripts", "⚡", 1, "PowerShell Scripts (Alt+2)"),
            ("btn_mode_split", "◫", 2, "Split View (Alt+3)"),
        )
        for attr, emoji, mode_id, tip in mode_specs:
            btn = QPushButton(emoji, self)
            btn.setObjectName("TitleBarModeBtn")
            btn.setCheckable(True)
            btn.setFixedSize(28, 26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _checked=False, m=mode_id: self.mode_requested.emit(m))
            self.mode_group.addButton(btn, mode_id)
            setattr(self, attr, btn)
            layout.addWidget(btn)

        # Center zone: expanding drag spacer (minimum 60px)
        self.drag_spacer = _TitleBarDragSpacer(self)
        layout.addWidget(self.drag_spacer, 1)

        # Right zone: emoji-only window controls
        self.btn_minimize = QPushButton("➖", self)
        self.btn_minimize.setObjectName("TitleBarControlBtn")
        self.btn_minimize.setFixedSize(32, 26)
        self.btn_minimize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_minimize.setToolTip("Minimize")
        self.btn_minimize.clicked.connect(self.minimize_requested.emit)
        layout.addWidget(self.btn_minimize)

        self.btn_maximize = QPushButton("⬜", self)
        self.btn_maximize.setObjectName("TitleBarControlBtn")
        self.btn_maximize.setFixedSize(32, 26)
        self.btn_maximize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_maximize.setToolTip("Maximize")
        self.btn_maximize.clicked.connect(self.maximize_restore_requested.emit)
        layout.addWidget(self.btn_maximize)

        self.btn_close = QPushButton("❌", self)
        self.btn_close.setObjectName("TitleBarCloseBtn")
        self.btn_close.setFixedSize(32, 26)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip("Close (Minimize to Tray)")
        self.btn_close.clicked.connect(self.close_requested.emit)
        layout.addWidget(self.btn_close)

    def set_active_mode(self, mode: int) -> None:
        """Sync compact mode indicator button cleanly without re-emitting mode_requested."""
        btn = self.mode_group.button(mode)
        if btn is not None:
            with QSignalBlocker(self.mode_group):
                btn.setChecked(True)

    def set_maximized(self, maximized: bool) -> None:
        """Toggle maximize/restore button glyph and tooltip."""
        if maximized:
            self.btn_maximize.setText("❐")
            self.btn_maximize.setToolTip("Restore")
        else:
            self.btn_maximize.setText("⬜")
            self.btn_maximize.setToolTip("Maximize")

    def _begin_window_drag(self, event) -> bool:
        win = self.window()
        if win is None:
            return False
        handle = win.windowHandle()
        if handle is not None and handle.startSystemMove():
            self._drag_offset = None
            return True
        if not win.isMaximized() and hasattr(event, "globalPosition"):
            self._drag_offset = event.globalPosition() - QPointF(win.frameGeometry().topLeft())
            return True
        return False

    def _continue_fallback_drag(self, event) -> bool:
        if self._drag_offset is None:
            return False
        win = self.window()
        if win is None or win.isMaximized() or not hasattr(event, "globalPosition"):
            return False
        target = (event.globalPosition() - self._drag_offset).toPoint()
        win.move(target)
        return True

    def _end_fallback_drag(self) -> None:
        self._drag_offset = None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._begin_window_drag(event):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._continue_fallback_drag(event):
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._end_fallback_drag()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_fallback_drag()
            self.maximize_restore_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _intensity(self) -> float:
        if self._clock is not None:
            return self._clock.intensity
        return 0.0 if is_fx_runtime_disabled() else 1.0

    def _phase(self) -> float:
        return self._clock.phase if self._clock is not None else 0.0

    def _on_tick(self, _phase: float) -> None:
        if self.isVisible() and self._intensity() > 0.0:
            self.update()

    def _on_mode_changed(self, _mode: str) -> None:
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            if rect.width() <= 2.0 or rect.height() <= 2.0:
                return

            path = QPainterPath()
            path.addRoundedRect(rect, 9.0, 9.0)

            bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
            bg.setColorAt(0.0, QColor(11, 18, 34, 238))
            bg.setColorAt(0.5, QColor(15, 25, 46, 232))
            bg.setColorAt(1.0, QColor(12, 18, 36, 238))
            painter.fillPath(path, QBrush(bg))

            intensity = self._intensity()
            if intensity <= 0.0:
                painter.setPen(QPen(QColor("#2A3648"), 1.0))
                painter.drawLine(
                    QPointF(rect.left() + 6.0, rect.bottom()),
                    QPointF(rect.right() - 6.0, rect.bottom()),
                )
                return

            w = max(1.0, rect.width())
            shift = self._phase() * w * 2.0
            aurora = QLinearGradient(
                rect.left() - shift,
                rect.top(),
                rect.left() + w * 2.0 - shift,
                rect.top(),
            )
            aurora.setSpread(QLinearGradient.Spread.RepeatSpread)
            c0, c1, c2, c3 = PLAYBOOKS_PALETTE.border_stops

            wash_alpha = max(14, int(34 * intensity))
            for pos, hex_c in ((0.0, c0), (0.33, c1), (0.66, c2), (1.0, c3)):
                qc = QColor(hex_c)
                qc.setAlpha(wash_alpha)
                aurora.setColorAt(pos, qc)
            painter.fillPath(path, QBrush(aurora))

            # Glowing cyber-aurora top perimeter accent & bottom hairline
            edge_grad = QLinearGradient(
                rect.left() - shift,
                rect.bottom(),
                rect.left() + w * 2.0 - shift,
                rect.bottom(),
            )
            edge_grad.setSpread(QLinearGradient.Spread.RepeatSpread)
            line_alpha = max(65, int(195 * intensity))
            for pos, hex_c in ((0.0, c0), (0.33, c1), (0.66, c2), (1.0, c3)):
                qc = QColor(hex_c)
                qc.setAlpha(line_alpha)
                edge_grad.setColorAt(pos, qc)

            painter.setPen(QPen(QBrush(edge_grad), 1.25))
            painter.drawPath(path)
        finally:
            painter.end()
