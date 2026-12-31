"""Frameless Cyber-Aurora Useful Tools window, custom top bar, and Add/Edit dialog."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDesktopServices,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from guideit_master.core.frameless_window_math import (
    ResizeEdge,
    clamp_window_rect_to_bounds,
    hit_test_resize_edge,
)
from guideit_master.core.resources_store import (
    ALL_CATEGORIES_LABEL,
    DEFAULT_CUSTOM_CATEGORY,
    ResourcesOverlayStore,
    SortMode,
    ToolResource,
    format_client_copy_text,
    has_query_placeholder,
    resolve_parameterized_url,
    suggest_title_from_url,
    validate_tool_url,
)

_RESIZE_MARGIN = 6
_MIN_WIN_W = 760
_MIN_WIN_H = 500
_TITLE_BAR_HEIGHT = 42

_TEXT_MUTED = "#93A4B8"
_TEXT_DIM = "#6E8096"
_AMBER_TEXT = "#FBBF24"
_AMBER_BG = "rgba(120, 53, 15, 0.28)"
_AMBER_BORDER = "rgba(245, 158, 11, 0.50)"

_SORT_OPTIONS: tuple[tuple[str, SortMode], ...] = (
    ("Pinned First", "pinned_default"),
    ("Most Used", "most_used"),
    ("Recently Used", "recently_used"),
    ("A\u2013Z", "alpha"),
)

_CATEGORY_PALETTES: tuple[tuple[str, str, str], ...] = (
    ("rgba(14, 116, 144, 0.26)", "#67E8F9", "rgba(34, 211, 238, 0.48)"),   # cyan
    ("rgba(67, 56, 202, 0.28)", "#A5B4FC", "rgba(129, 140, 248, 0.48)"),  # indigo
    ("rgba(15, 118, 110, 0.28)", "#5EEAD4", "rgba(45, 212, 191, 0.46)"),  # teal
    ("rgba(6, 95, 70, 0.30)", "#6EE7B7", "rgba(52, 211, 153, 0.45)"),     # emerald
    ("rgba(146, 64, 14, 0.28)", "#FCD34D", "rgba(251, 191, 36, 0.45)"),   # amber
    ("rgba(109, 40, 217, 0.26)", "#C4B5FD", "rgba(167, 139, 250, 0.46)"), # violet
    ("rgba(30, 64, 175, 0.28)", "#93C5FD", "rgba(96, 165, 250, 0.46)"),   # blue
)

_SLIM_SCROLLBAR_QSS = """
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: rgba(8, 13, 24, 0.50);
    width: 8px;
    margin: 2px 0px;
    border-radius: 4px;
}
QScrollBar::handle:vertical {
    background: rgba(56, 189, 248, 0.32);
    min-height: 24px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(34, 211, 238, 0.62);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}
"""

_GLASS_INPUT_QSS = """
QLineEdit, QPlainTextEdit, QComboBox {
    background-color: rgba(13, 21, 38, 0.88);
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 7px;
    padding: 5px 9px;
    color: #F1F5F9;
    font-size: 12.5px;
    selection-background-color: #0284C7;
    selection-color: #FFFFFF;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus {
    border: 1px solid #22D3EE;
    background-color: rgba(15, 25, 45, 0.96);
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background-color: #0E172A;
    border: 1px solid rgba(34, 211, 238, 0.38);
    selection-background-color: rgba(14, 116, 144, 0.65);
    selection-color: #F0F9FF;
    color: #E2E8F0;
    outline: 0px;
}
"""

_ICON_PILL_QSS = """
QPushButton#UsefulToolsIconPill {
    background-color: rgba(15, 23, 42, 0.62);
    border: 1px solid rgba(148, 163, 184, 0.20);
    border-radius: 8px;
    padding: 0px;
    font-size: 13px;
    color: #CBD5E1;
}
QPushButton#UsefulToolsIconPill:hover {
    background-color: rgba(14, 116, 144, 0.30);
    border-color: rgba(34, 211, 238, 0.65);
    color: #F0F9FF;
}
QPushButton#UsefulToolsIconPill:checked {
    background-color: rgba(8, 51, 68, 0.88);
    border: 1px solid #22D3EE;
    color: #67E8F9;
}
QPushButton#UsefulToolsIconPill::menu-indicator {
    image: none;
    width: 0px;
}
"""

_PINNED_PILL_QSS = """
QPushButton#UsefulToolsIconPill {
    background-color: rgba(15, 23, 42, 0.62);
    border: 1px solid rgba(148, 163, 184, 0.20);
    border-radius: 8px;
    padding: 0px;
    font-size: 13px;
    color: #CBD5E1;
}
QPushButton#UsefulToolsIconPill:hover {
    background-color: rgba(180, 83, 9, 0.28);
    border-color: rgba(251, 191, 36, 0.65);
    color: #FEF08A;
}
QPushButton#UsefulToolsIconPill:checked {
    background-color: rgba(120, 53, 15, 0.55);
    border: 1px solid #22D3EE;
    color: #FBBF24;
}
"""

_MENU_QSS = """
QMenu {
    background-color: #0D1526;
    color: #E2E8F0;
    border: 1px solid rgba(34, 211, 238, 0.38);
    border-radius: 8px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 16px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: rgba(14, 116, 144, 0.55);
    color: #FFFFFF;
}
QMenu::separator {
    height: 1px;
    background-color: rgba(148, 163, 184, 0.18);
    margin: 4px 6px;
}
"""


def _category_pill_colors(category: str) -> tuple[str, str, str]:
    total = sum(ord(ch) for ch in category.casefold())
    return _CATEGORY_PALETTES[total % len(_CATEGORY_PALETTES)]


def _pill_style(bg: str, fg: str, border: str) -> str:
    return (
        f"background-color: {bg}; color: {fg}; border: 1px solid {border}; "
        "border-radius: 5px; padding: 1px 7px; font-size: 10.5px; font-weight: 700;"
    )


def _action_pill_style(*, variant: str = "glass") -> str:
    if variant == "primary":
        return (
            "QPushButton { background-color: rgba(14, 116, 144, 0.34); color: #67E8F9; "
            "border: 1px solid rgba(34, 211, 238, 0.50); border-radius: 6px; "
            "padding: 3px 9px; font-size: 11px; font-weight: 700; } "
            "QPushButton:hover { background-color: rgba(8, 145, 178, 0.55); "
            "border-color: #22D3EE; color: #FFFFFF; }"
        )
    if variant == "danger":
        return (
            "QPushButton { background-color: rgba(127, 29, 29, 0.32); color: #FCA5A5; "
            "border: 1px solid rgba(244, 63, 94, 0.38); border-radius: 6px; "
            "padding: 3px 7px; font-size: 11px; font-weight: 600; } "
            "QPushButton:hover { background-color: rgba(190, 18, 60, 0.55); "
            "border-color: #FB7185; color: #FFFFFF; }"
        )
    if variant == "ghost":
        return (
            "QPushButton { background-color: rgba(30, 41, 59, 0.52); color: #CBD5E1; "
            "border: 1px solid rgba(148, 163, 184, 0.24); border-radius: 7px; "
            "padding: 6px 14px; font-size: 12px; font-weight: 600; } "
            "QPushButton:hover { background-color: rgba(51, 65, 85, 0.72); "
            "border-color: rgba(148, 163, 184, 0.45); color: #FFFFFF; }"
        )
    if variant == "save":
        return (
            "QPushButton { background-color: rgba(14, 116, 144, 0.72); color: #F0F9FF; "
            "border: 1px solid #22D3EE; border-radius: 7px; "
            "padding: 6px 16px; font-size: 12px; font-weight: 700; } "
            "QPushButton:hover { background-color: rgba(6, 182, 212, 0.85); "
            "border-color: #A5F3FC; color: #FFFFFF; }"
        )
    return (
        "QPushButton { background-color: rgba(15, 23, 42, 0.78); color: #CBD5E1; "
        "border: 1px solid rgba(148, 163, 184, 0.22); border-radius: 6px; "
        "padding: 3px 8px; font-size: 11px; font-weight: 600; } "
        "QPushButton:hover { background-color: rgba(30, 41, 59, 0.92); "
        "border-color: rgba(34, 211, 238, 0.55); color: #F8FAFC; }"
    )


def _edge_to_cursor(edge: ResizeEdge) -> Qt.CursorShape | None:
    if edge in ("top_left", "bottom_right"):
        return Qt.CursorShape.SizeFDiagCursor
    if edge in ("top_right", "bottom_left"):
        return Qt.CursorShape.SizeBDiagCursor
    if edge in ("left", "right"):
        return Qt.CursorShape.SizeHorCursor
    if edge in ("top", "bottom"):
        return Qt.CursorShape.SizeVerCursor
    return None


def _edge_to_qt_edges(edge: ResizeEdge) -> Qt.Edge:
    edges = Qt.Edge(0)
    if "left" in edge:
        edges |= Qt.Edge.LeftEdge
    if "right" in edge:
        edges |= Qt.Edge.RightEdge
    if "top" in edge:
        edges |= Qt.Edge.TopEdge
    if "bottom" in edge:
        edges |= Qt.Edge.BottomEdge
    return edges


def _paint_cyber_aurora_shell(
    widget: QWidget,
    painter: QPainter,
    *,
    is_maximized: bool = False,
) -> None:
    """Paint rounded dark obsidian shell with a crisp static neon cyan-to-violet border."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    radius = 0.0 if is_maximized else 12.0
    inset = 0.0 if is_maximized else 0.75
    rect = QRectF(widget.rect()).adjusted(inset, inset, -inset, -inset)
    if rect.width() <= 2.0 or rect.height() <= 2.0:
        return

    path = QPainterPath()
    if radius > 0.0:
        path.addRoundedRect(rect, radius, radius)
    else:
        path.addRect(rect)

    bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
    bg.setColorAt(0.0, QColor(8, 13, 24, 250))
    bg.setColorAt(0.5, QColor(13, 21, 38, 250))
    bg.setColorAt(1.0, QColor(9, 15, 29, 250))
    painter.fillPath(path, QBrush(bg))

    # Subtle static top aurora sheen (0% idle CPU)
    painter.save()
    painter.setClipPath(path)
    sheen_rect = QRectF(rect.left(), rect.top(), rect.width(), 52.0)
    sheen = QLinearGradient(sheen_rect.topLeft(), sheen_rect.topRight())
    sheen.setColorAt(0.0, QColor(34, 211, 238, 22))
    sheen.setColorAt(0.5, QColor(59, 130, 246, 16))
    sheen.setColorAt(1.0, QColor(139, 92, 246, 22))
    painter.fillRect(sheen_rect, QBrush(sheen))
    painter.restore()

    if not is_maximized:
        border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        border_grad.setColorAt(0.0, QColor("#22D3EE"))
        border_grad.setColorAt(0.5, QColor("#3B82F6"))
        border_grad.setColorAt(1.0, QColor("#8B5CF6"))
        painter.setPen(QPen(QBrush(border_grad), 1.5))
        painter.drawPath(path)


class _FramelessEdgeResizeFilter(QObject):
    """Handles 8-direction cursor feedback and native startSystemResize for a frameless window."""

    def __init__(self, target_window: QWidget, margin: int = _RESIZE_MARGIN) -> None:
        super().__init__(target_window)
        self._window = target_window
        self._margin = margin
        self._active_cursor = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not shiboken6.isValid(self._window) or not self._window.isVisible():
            return False
        if not isinstance(obj, QWidget):
            return False
        if obj is not self._window and not self._window.isAncestorOf(obj):
            return False

        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            if hasattr(event, "globalPosition"):
                local = self._window.mapFromGlobal(event.globalPosition().toPoint())
                edge = hit_test_resize_edge(
                    local.x(),
                    local.y(),
                    self._window.width(),
                    self._window.height(),
                    margin=self._margin,
                    is_maximized=self._window.isMaximized(),
                )
                shape = _edge_to_cursor(edge)
                if shape is not None:
                    self._window.setCursor(shape)
                    self._active_cursor = True
                elif self._active_cursor:
                    self._window.unsetCursor()
                    self._active_cursor = False
        elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if hasattr(event, "globalPosition"):
                local = self._window.mapFromGlobal(event.globalPosition().toPoint())
                edge = hit_test_resize_edge(
                    local.x(),
                    local.y(),
                    self._window.width(),
                    self._window.height(),
                    margin=self._margin,
                    is_maximized=self._window.isMaximized(),
                )
                qt_edges = _edge_to_qt_edges(edge)
                if qt_edges:
                    handle = self._window.windowHandle()
                    if handle is not None and handle.startSystemResize(qt_edges):
                        return True
        return False


class _DragSpacerWidget(QWidget):
    """Center drag handle for frameless title bars supporting move & double-click maximize."""

    def __init__(self, bar: QWidget, *, allow_maximize: bool = True) -> None:
        super().__init__(bar)
        self._bar = bar
        self._allow_maximize = allow_maximize
        self._drag_offset: QPointF | None = None
        self.setMinimumWidth(40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet("background: transparent;")

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            if win is not None:
                handle = win.windowHandle()
                if handle is not None and not win.isMaximized() and handle.startSystemMove():
                    self._drag_offset = None
                    event.accept()
                    return
                if hasattr(event, "globalPosition"):
                    self._drag_offset = event.globalPosition() - QPointF(
                        win.frameGeometry().topLeft()
                    )
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_offset is not None:
            win = self.window()
            if win is not None and hasattr(event, "globalPosition"):
                if win.isMaximized() and self._allow_maximize:
                    ratio_x = max(0.1, min(0.9, event.globalPosition().x() / max(1, win.width())))
                    win.showNormal()
                    self._drag_offset = QPointF(win.width() * ratio_x, 18.0)
                win.move((event.globalPosition() - self._drag_offset).toPoint())
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self._allow_maximize and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            if hasattr(self._bar, "maximize_restore_requested"):
                self._bar.maximize_restore_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class UsefulToolsTitleBar(QFrame):
    """Slim Cyber-Aurora custom top bar matching GuideIT Master's shell header chrome."""

    minimize_requested = Signal()
    maximize_restore_requested = Signal()
    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("UsefulToolsTitleBar")
        self.setFixedHeight(_TITLE_BAR_HEIGHT)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("background: transparent;")

        self._init_ui()

    def _init_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 5, 8, 5)
        layout.setSpacing(6)

        self.brand_label = QLabel("🌐 Useful Tools", self)
        self.brand_label.setObjectName("UsefulToolsTitleBrand")
        self.brand_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.brand_label.setStyleSheet(
            "font-size: 14px; font-weight: 700; color: #F8FAFC; background: transparent;"
        )
        layout.addWidget(self.brand_label)
        layout.addSpacing(4)

        # 5 compact 30x30 dark-glass icon pills
        self.view_mode_btn = self._make_icon_pill("☰", "Toggle Compact / Detailed View", checkable=True)
        layout.addWidget(self.view_mode_btn)

        self.pinned_filter_btn = self._make_icon_pill(
            "⭐",
            "Filter Pinned Favorites",
            checkable=True,
            style_qss=_PINNED_PILL_QSS,
        )
        layout.addWidget(self.pinned_filter_btn)

        self.add_tool_btn = self._make_icon_pill("➕", "Add Custom Tool")
        layout.addWidget(self.add_tool_btn)

        self.pin_on_top_btn = self._make_icon_pill(
            "📌",
            "Pin Window Always on Top",
            checkable=True,
        )
        layout.addWidget(self.pin_on_top_btn)

        self.backup_btn = self._make_icon_pill("💾", "Export / Import Custom Tools JSON")
        self.backup_menu = QMenu(self.backup_btn)
        self.backup_menu.setStyleSheet(_MENU_QSS)
        self.action_export_json = QAction("Export Custom Tools (JSON)\u2026", self.backup_menu)
        self.backup_menu.addAction(self.action_export_json)
        self.action_import_json = QAction("Import Custom Tools (JSON)\u2026", self.backup_menu)
        self.backup_menu.addAction(self.action_import_json)
        self.backup_separator = self.backup_menu.addSeparator()
        self.action_reset_hidden = QAction("Reset Hidden Built-Ins", self.backup_menu)
        self.backup_menu.addAction(self.action_reset_hidden)
        self.backup_btn.setMenu(self.backup_menu)
        layout.addWidget(self.backup_btn)

        # Center expanding drag region
        self.drag_spacer = _DragSpacerWidget(self, allow_maximize=True)
        self.drag_spacer.setMinimumWidth(60)
        layout.addWidget(self.drag_spacer, 1)

        # Minimalist right window controls
        self.btn_minimize = QPushButton("\u2014", self)
        self.btn_minimize.setFixedSize(30, 26)
        self.btn_minimize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_minimize.setToolTip("Minimize")
        self.btn_minimize.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px; "
            "color: #8B7CF6; font-size: 14px; font-weight: 700; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(139, 124, 246, 0.20); color: #C4B5FD; }"
        )
        self.btn_minimize.clicked.connect(self.minimize_requested.emit)
        layout.addWidget(self.btn_minimize)

        self.btn_maximize = QPushButton("\u2610", self)
        self.btn_maximize.setFixedSize(30, 26)
        self.btn_maximize.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_maximize.setToolTip("Maximize")
        self.btn_maximize.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px; "
            "color: #E2E8F0; font-size: 13px; font-weight: 600; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(148, 163, 184, 0.22); color: #FFFFFF; }"
        )
        self.btn_maximize.clicked.connect(self.maximize_restore_requested.emit)
        layout.addWidget(self.btn_maximize)

        self.btn_close = QPushButton("\u2715", self)
        self.btn_close.setFixedSize(30, 26)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip("Close")
        self.btn_close.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px; "
            "color: #F43F5E; font-size: 13px; font-weight: 700; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(255, 77, 121, 0.22); color: #FF4D79; }"
        )
        self.btn_close.clicked.connect(self.close_requested.emit)
        layout.addWidget(self.btn_close)

    def _make_icon_pill(
        self,
        glyph: str,
        tooltip: str,
        *,
        checkable: bool = False,
        style_qss: str = _ICON_PILL_QSS,
    ) -> QPushButton:
        btn = QPushButton(glyph, self)
        btn.setObjectName("UsefulToolsIconPill")
        btn.setCheckable(checkable)
        btn.setFixedSize(30, 30)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        btn.setStyleSheet(style_qss)
        return btn

    def set_maximized(self, maximized: bool) -> None:
        if maximized:
            self.btn_maximize.setText("\u2750")
            self.btn_maximize.setToolTip("Restore")
        else:
            self.btn_maximize.setText("\u2610")
            self.btn_maximize.setToolTip("Maximize")

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            y = float(self.height()) - 0.5
            painter.setPen(QPen(QColor(56, 189, 248, 42), 1.0))
            painter.drawLine(QPointF(12.0, y), QPointF(float(self.width()) - 12.0, y))
        finally:
            painter.end()


class AddEditToolDialog(QDialog):
    """Cohesive frameless Cyber-Aurora modal for adding or editing a custom Useful Tool."""

    def __init__(
        self,
        categories: list[str],
        *,
        tool: ToolResource | None = None,
        clipboard_text: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._editing_tool = tool
        self._is_edit = tool is not None
        self._validated_data: dict[str, Any] | None = None

        self.setWindowTitle("Edit Custom Tool" if self._is_edit else "Add Useful Tool")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(_GLASS_INPUT_QSS)

        self._build_ui(categories, tool=tool)
        if not self._is_edit:
            self._apply_clipboard_autofill(clipboard_text)
        self.adjustSize()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            _paint_cyber_aurora_shell(self, painter, is_maximized=False)
        finally:
            painter.end()

    def _build_ui(self, categories: list[str], *, tool: ToolResource | None) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(0)

        # Slim draggable header
        header = QFrame(self)
        header.setFixedHeight(38)
        header.setStyleSheet(
            "QFrame { background: transparent; "
            "border-bottom: 1px solid rgba(56, 189, 248, 0.20); }"
        )
        hlay = QHBoxLayout(header)
        hlay.setContentsMargins(14, 4, 8, 4)
        hlay.setSpacing(8)

        title_lbl = QLabel(
            "✏️ Edit Custom Tool" if self._is_edit else "➕ Add Useful Tool",
            header,
        )
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title_lbl.setStyleSheet(
            "font-size: 13.5px; font-weight: 700; color: #F8FAFC; "
            "background: transparent; border: none;"
        )
        hlay.addWidget(title_lbl)

        drag = _DragSpacerWidget(header, allow_maximize=False)
        hlay.addWidget(drag, 1)

        self.btn_close = QPushButton("\u2715", header)
        self.btn_close.setFixedSize(28, 24)
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip("Close")
        self.btn_close.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 6px; "
            "color: #F43F5E; font-size: 13px; font-weight: 700; padding: 0px; } "
            "QPushButton:hover { background-color: rgba(255, 77, 121, 0.22); color: #FF4D79; }"
        )
        self.btn_close.clicked.connect(self.reject)
        hlay.addWidget(self.btn_close)
        root.addWidget(header)

        # Body form
        body = QWidget(self)
        body.setStyleSheet("background: transparent;")
        blay = QVBoxLayout(body)
        blay.setContentsMargins(16, 12, 16, 14)
        blay.setSpacing(9)

        label_style = "color: #93A4B8; font-size: 12px; font-weight: 600; background: transparent;"

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(7)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def _lbl(text: str) -> QLabel:
            lab = QLabel(text, body)
            lab.setStyleSheet(label_style)
            return lab

        self.title_input = QLineEdit(body)
        self.title_input.setPlaceholderText("e.g., Microsoft Graph Explorer")
        form.addRow(_lbl("Title *:"), self.title_input)

        url_wrap = QWidget(body)
        url_wrap.setStyleSheet("background: transparent;")
        url_lay = QVBoxLayout(url_wrap)
        url_lay.setContentsMargins(0, 0, 0, 0)
        url_lay.setSpacing(2)
        self.url_input = QLineEdit(url_wrap)
        self.url_input.setPlaceholderText("https://example.com/lookup?q={query}")
        url_lay.addWidget(self.url_input)
        tip = QLabel("Tip: include {query} for 1-click clipboard lookup", url_wrap)
        tip.setStyleSheet(f"color: {_TEXT_DIM}; font-size: 10.5px; background: transparent;")
        url_lay.addWidget(tip)
        form.addRow(_lbl("URL *:"), url_wrap)

        self.category_combo = QComboBox(body)
        self.category_combo.setEditable(True)
        self.category_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        deduped: list[str] = []
        seen: set[str] = set()
        for cat in list(categories) + [DEFAULT_CUSTOM_CATEGORY]:
            clean = " ".join(str(cat or "").split())
            if not clean:
                continue
            key = clean.casefold()
            if key not in seen:
                seen.add(key)
                deduped.append(clean)
        deduped.sort(key=lambda s: s.casefold())
        for cat in deduped:
            self.category_combo.addItem(cat)
        if self.category_combo.lineEdit() is not None:
            self.category_combo.lineEdit().setPlaceholderText("Pick or type a new category...")
        form.addRow(_lbl("Category:"), self.category_combo)

        self.when_input = QLineEdit(body)
        self.when_input.setPlaceholderText("Short summary of when technicians should use this tool")
        form.addRow(_lbl("When to use:"), self.when_input)

        self.how_input = QPlainTextEdit(body)
        self.how_input.setPlaceholderText("Brief instructions or privacy reminders (optional)")
        self.how_input.setFixedHeight(56)
        self.how_input.setTabChangesFocus(True)
        form.addRow(_lbl("How to use:"), self.how_input)

        self.keywords_input = QLineEdit(body)
        self.keywords_input.setPlaceholderText("Comma-separated EN/FR keywords (e.g., dns, spf, courriel)")
        form.addRow(_lbl("Keywords:"), self.keywords_input)

        self.note_input = QLineEdit(body)
        self.note_input.setPlaceholderText("Optional personal reminder or tenant-safe tip")
        form.addRow(_lbl("Personal Note:"), self.note_input)

        self.pin_checkbox = QCheckBox("⭐ Pin to top", body)
        self.pin_checkbox.setStyleSheet(
            "QCheckBox { color: #E2E8F0; font-size: 12px; font-weight: 600; background: transparent; }"
        )
        form.addRow("", self.pin_checkbox)

        blay.addLayout(form)

        self.error_label = QLabel("", body)
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        self.error_label.setStyleSheet(
            "color: #FCA5A5; background-color: rgba(127, 29, 29, 0.45); "
            "border: 1px solid #F43F5E; border-radius: 6px; padding: 5px 8px; font-size: 11.5px;"
        )
        blay.addWidget(self.error_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("Cancel", body)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setStyleSheet(_action_pill_style(variant="ghost"))
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("Save Changes" if self._is_edit else "Save Tool", body)
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.setDefault(True)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setStyleSheet(_action_pill_style(variant="save"))
        self.save_btn.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self.save_btn)

        blay.addLayout(btn_row)
        root.addWidget(body, 1)

        if tool is not None:
            self.title_input.setText(tool.title)
            self.url_input.setText(tool.url)
            self._select_or_set_category(tool.category)
            self.when_input.setText(tool.when_to_use)
            self.how_input.setPlainText(tool.how_to_use)
            self.keywords_input.setText(", ".join(tool.keywords))
            self.note_input.setText(tool.personal_note)
            self.pin_checkbox.setChecked(tool.is_pinned)
        else:
            self._select_or_set_category(DEFAULT_CUSTOM_CATEGORY)

    def _select_or_set_category(self, category: str) -> None:
        clean = " ".join(str(category or "").split()) or DEFAULT_CUSTOM_CATEGORY
        for idx in range(self.category_combo.count()):
            if self.category_combo.itemText(idx).casefold() == clean.casefold():
                self.category_combo.setCurrentIndex(idx)
                return
        self.category_combo.setCurrentText(clean)

    def _apply_clipboard_autofill(self, clipboard_text: str | None) -> None:
        raw = clipboard_text
        if raw is None:
            clipboard = QApplication.clipboard()
            raw = clipboard.text() if clipboard is not None else ""
        cleaned = str(raw or "").strip()
        if not cleaned:
            return
        ok, _err = validate_tool_url(cleaned)
        if not ok:
            return
        self.url_input.setText(cleaned)
        suggested = suggest_title_from_url(cleaned)
        if suggested:
            self.title_input.setText(suggested)
        self.title_input.setFocus()
        self.title_input.selectAll()

    def _show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(True)

    def _validate_and_collect(self) -> dict[str, Any] | None:
        title = self.title_input.text().strip()
        if not title:
            self._show_error("Title is required.")
            self.title_input.setFocus()
            return None

        url = self.url_input.text().strip()
        ok, err = validate_tool_url(url)
        if not ok:
            self._show_error(err)
            self.url_input.setFocus()
            return None

        category = " ".join(self.category_combo.currentText().split()) or DEFAULT_CUSTOM_CATEGORY
        keywords = tuple(
            tok.strip() for tok in self.keywords_input.text().split(",") if tok.strip()
        )
        self.error_label.setVisible(False)
        return {
            "title": title,
            "url": url,
            "category": category,
            "when_to_use": self.when_input.text().strip(),
            "how_to_use": self.how_input.toPlainText().strip(),
            "keywords": keywords,
            "personal_note": self.note_input.text().strip(),
            "is_pinned": self.pin_checkbox.isChecked(),
        }

    def _on_save_clicked(self) -> None:
        data = self._validate_and_collect()
        if data is None:
            return
        self._validated_data = data
        self.accept()

    def get_form_data(self) -> dict[str, Any]:
        if self._validated_data is not None and self.result() == QDialog.DialogCode.Accepted:
            return dict(self._validated_data)
        data = self._validate_and_collect()
        if data is None:
            raise ValueError(self.error_label.text() or "Invalid tool fields.")
        return data


class ResourcesDialog(QDialog):
    """Frameless, modeless Cyber-Aurora Useful Tools window backed by ``ResourcesOverlayStore``."""

    status_message_requested = Signal(str, int)

    def __init__(
        self,
        root_dir: Path | None = None,
        parent: QWidget | None = None,
        *,
        data_dir: Path | None = None,
        store: ResourcesOverlayStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.root_dir = root_dir
        self.store = (
            store
            if store is not None
            else ResourcesOverlayStore(bundle_dir=root_dir, user_data_dir=data_dir)
        )

        self._has_been_shown = False
        self._init_window_flags(always_on_top=bool(self.store.get_view_prefs().always_on_top))
        self.setWindowTitle("GuideIT \u2014 Useful Websites & External Tools (Ctrl+T)")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setModal(False)
        self.setMinimumSize(_MIN_WIN_W, _MIN_WIN_H)

        self.copy_buttons: dict[str, QPushButton] = {}
        self.open_buttons: dict[str, QPushButton] = {}
        self.client_copy_buttons: dict[str, QPushButton] = {}
        self.clipboard_launch_buttons: dict[str, QPushButton] = {}
        self.pin_buttons: dict[str, QPushButton] = {}
        self.edit_buttons: dict[str, QPushButton] = {}
        self.delete_buttons: dict[str, QPushButton] = {}
        self.note_buttons: dict[str, QPushButton] = {}
        self.hide_buttons: dict[str, QPushButton] = {}
        self._visible_names: list[str] = []
        self._visible_tools: list[ToolResource] = []

        prefs = self.store.get_view_prefs()
        self._compact_mode = bool(prefs.compact_mode)
        self._sort_mode: SortMode = prefs.sort_mode

        self._restore_initial_geometry(prefs.window_geometry)
        self._build_ui()
        self._sync_prefs_controls()
        self._refresh_category_combo()
        self._update_action_strip_state()
        self._render_cards()

        self._resize_filter = _FramelessEdgeResizeFilter(self, margin=_RESIZE_MARGIN)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._resize_filter)
        self.destroyed.connect(lambda _obj=None: self._cleanup_event_filter())

    def _init_window_flags(self, *, always_on_top: bool) -> None:
        flags = (
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def _cleanup_event_filter(self) -> None:
        app = QApplication.instance()
        filt = getattr(self, "_resize_filter", None)
        if app is not None and filt is not None:
            try:
                app.removeEventFilter(filt)
            except RuntimeError:
                pass

    def _restore_initial_geometry(self, saved: tuple[int, int, int, int] | None) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None and screen.availableGeometry().isValid():
            avail = screen.availableGeometry()
            if saved is not None:
                x, y, w, h = clamp_window_rect_to_bounds(
                    saved[0],
                    saved[1],
                    saved[2],
                    saved[3],
                    avail.x(),
                    avail.y(),
                    avail.width(),
                    avail.height(),
                    min_w=_MIN_WIN_W,
                    min_h=_MIN_WIN_H,
                )
                self.setGeometry(x, y, w, h)
                return
            default_w = min(1020, max(_MIN_WIN_W, avail.width() - 60))
            default_h = min(680, max(_MIN_WIN_H, avail.height() - 60))
            self.resize(default_w, default_h)
            return

        if saved is not None:
            self.setGeometry(saved[0], saved[1], max(_MIN_WIN_W, saved[2]), max(_MIN_WIN_H, saved[3]))
        else:
            self.resize(1020, 680)

    def _persist_geometry(self) -> None:
        if not self._has_been_shown or self.isMaximized() or self.isFullScreen():
            return
        g = self.geometry()
        if g.width() > 0 and g.height() > 0:
            self.store.save_view_prefs(window_geometry=(g.x(), g.y(), g.width(), g.height()))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            _paint_cyber_aurora_shell(self, painter, is_maximized=self.isMaximized())
        finally:
            painter.end()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._has_been_shown = True
        self._sync_maximized_chrome()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._persist_geometry()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._persist_geometry()
        super().closeEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_maximized_chrome()
        super().changeEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            if self.search_input.text():
                self.search_input.clear()
                event.accept()
                return
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def _sync_maximized_chrome(self) -> None:
        maximized = self.isMaximized()
        if hasattr(self, "_root_layout"):
            m = 0 if maximized else 2
            self._root_layout.setContentsMargins(m, m, m, m)
        if hasattr(self, "title_bar"):
            self.title_bar.set_maximized(maximized)
        self.update()

    def toggle_maximize_restore(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_maximized_chrome()

    def is_always_on_top(self) -> bool:
        return bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def set_always_on_top(self, enabled: bool, *, persist: bool = True) -> bool:
        flag = bool(enabled)
        was_visible = self.isVisible()
        was_max = self.isMaximized()
        saved_geom = self.geometry()

        if self.is_always_on_top() != flag:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, flag)
            self.setWindowModality(Qt.WindowModality.NonModal)
            self.setModal(False)
            if was_visible:
                if was_max:
                    self.showMaximized()
                else:
                    self.show()
                    if saved_geom.isValid():
                        self.setGeometry(saved_geom)
                self.raise_()
                self.activateWindow()

        self.pin_on_top_btn.blockSignals(True)
        self.pin_on_top_btn.setChecked(flag)
        self.pin_on_top_btn.setToolTip(
            "Unpin Always on Top" if flag else "Pin Window Always on Top"
        )
        self.pin_on_top_btn.blockSignals(False)

        if persist:
            self.store.save_view_prefs(always_on_top=flag)
        self._emit_status(
            "Useful Tools pinned Always on Top." if flag else "Useful Tools Always-on-Top disabled.",
            2200,
        )
        return flag

    def hit_test_edge(self, local_pos: QPoint) -> ResizeEdge:
        return hit_test_resize_edge(
            local_pos.x(),
            local_pos.y(),
            self.width(),
            self.height(),
            margin=_RESIZE_MARGIN,
            is_maximized=self.isMaximized(),
        )

    def _build_ui(self) -> None:
        self._root_layout = QVBoxLayout(self)
        self._root_layout.setContentsMargins(2, 2, 2, 2)
        self._root_layout.setSpacing(0)

        # Custom Cyber-Aurora Top Bar
        self.title_bar = UsefulToolsTitleBar(self)
        self.title_bar.minimize_requested.connect(self.showMinimized)
        self.title_bar.maximize_restore_requested.connect(self.toggle_maximize_restore)
        self.title_bar.close_requested.connect(self.close)
        self._root_layout.addWidget(self.title_bar)

        # Alias top-bar controls directly on ResourcesDialog for clean API parity
        self.view_mode_btn = self.title_bar.view_mode_btn
        self.pinned_filter_btn = self.title_bar.pinned_filter_btn
        self.add_tool_btn = self.title_bar.add_tool_btn
        self.pin_on_top_btn = self.title_bar.pin_on_top_btn
        self.backup_btn = self.title_bar.backup_btn
        self.backup_menu = self.title_bar.backup_menu
        self.action_export_json = self.title_bar.action_export_json
        self.action_import_json = self.title_bar.action_import_json
        self.action_reset_hidden = self.title_bar.action_reset_hidden

        self.view_mode_btn.toggled.connect(self._on_view_mode_toggled)
        self.pinned_filter_btn.toggled.connect(lambda _c: self._render_cards())
        self.add_tool_btn.clicked.connect(lambda: self.open_add_tool_dialog(exec_dialog=True))
        self.pin_on_top_btn.clicked.connect(lambda checked: self.set_always_on_top(bool(checked)))
        self.action_export_json.triggered.connect(self._on_export_clicked)
        self.action_import_json.triggered.connect(self._on_import_clicked)
        self.action_reset_hidden.triggered.connect(self._on_reset_hidden_clicked)

        # Main inner content container
        content = QWidget(self)
        content.setStyleSheet("background: transparent;")
        cl = QVBoxLayout(content)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(8)

        # Unified single-row dark-glass filter strip
        filter_bar = QFrame(content)
        filter_bar.setObjectName("UsefulToolsFilterBar")
        filter_bar.setStyleSheet(
            "QFrame#UsefulToolsFilterBar { "
            "background-color: rgba(13, 21, 38, 0.72); "
            "border: 1px solid rgba(148, 163, 184, 0.16); "
            "border-radius: 10px; }" + _GLASS_INPUT_QSS
        )
        fl = QHBoxLayout(filter_bar)
        fl.setContentsMargins(8, 6, 8, 6)
        fl.setSpacing(7)

        self.search_input = QLineEdit(filter_bar)
        self.search_input.setObjectName("searchInput")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("🔍 Filter tools in EN or FR...")
        self.search_input.textChanged.connect(lambda _txt: self._render_cards())
        fl.addWidget(self.search_input, stretch=1)

        self.category_combo = QComboBox(filter_bar)
        self.category_combo.setMinimumWidth(185)
        self.category_combo.setMaximumWidth(235)
        self.category_combo.setToolTip("Filter tools by category")
        self.category_combo.currentIndexChanged.connect(lambda _idx: self._render_cards())
        fl.addWidget(self.category_combo)

        self.sort_combo = QComboBox(filter_bar)
        self.sort_combo.setMinimumWidth(120)
        self.sort_combo.setToolTip("Sort order (persisted)")
        for label, mode in _SORT_OPTIONS:
            self.sort_combo.addItem(label, mode)
        self.sort_combo.currentIndexChanged.connect(self._on_sort_changed)
        fl.addWidget(self.sort_combo)

        self.show_hidden_btn = QPushButton("👁️ 0 hidden", filter_bar)
        self.show_hidden_btn.setCheckable(True)
        self.show_hidden_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_hidden_btn.setToolTip("Show hidden built-in or custom tools")
        self.show_hidden_btn.setStyleSheet(_action_pill_style(variant="glass"))
        self.show_hidden_btn.toggled.connect(lambda _c: self._render_cards())
        fl.addWidget(self.show_hidden_btn)

        self.reset_hidden_btn = QPushButton("Reset", filter_bar)
        self.reset_hidden_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_hidden_btn.setToolTip("Restore all hidden built-in tools")
        self.reset_hidden_btn.setStyleSheet(_action_pill_style(variant="glass"))
        self.reset_hidden_btn.clicked.connect(self._on_reset_hidden_clicked)
        fl.addWidget(self.reset_hidden_btn)

        self.count_label = QLabel("", filter_bar)
        self.count_label.setStyleSheet(
            "color: #93A4B8; background-color: rgba(15, 23, 42, 0.72); "
            "border: 1px solid rgba(148, 163, 184, 0.16); border-radius: 6px; "
            "padding: 3px 8px; font-size: 11px; font-weight: 600;"
        )
        fl.addWidget(self.count_label)
        cl.addWidget(filter_bar)

        # Scroll area with slim neon scrollbar (no bottom Close row for max height on 720p)
        self.scroll_area = QScrollArea(content)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setStyleSheet(_SLIM_SCROLLBAR_QSS)
        cl.addWidget(self.scroll_area, stretch=1)

        self._root_layout.addWidget(content, 1)

    def _emit_status(self, message: str, timeout_ms: int = 3000) -> None:
        self.status_message_requested.emit(message, timeout_ms)

    def _sync_prefs_controls(self) -> None:
        prefs = self.store.get_view_prefs()
        self._compact_mode = bool(prefs.compact_mode)
        self._sort_mode = prefs.sort_mode

        self.view_mode_btn.blockSignals(True)
        self.view_mode_btn.setChecked(self._compact_mode)
        self.view_mode_btn.setText("▦" if self._compact_mode else "☰")
        self.view_mode_btn.setToolTip(
            "Switch to Detailed Cards" if self._compact_mode else "Switch to Compact Rows"
        )
        self.view_mode_btn.blockSignals(False)

        self.pin_on_top_btn.blockSignals(True)
        self.pin_on_top_btn.setChecked(bool(prefs.always_on_top))
        self.pin_on_top_btn.setToolTip(
            "Unpin Always on Top" if prefs.always_on_top else "Pin Window Always on Top"
        )
        self.pin_on_top_btn.blockSignals(False)

        self.sort_combo.blockSignals(True)
        target_idx = 0
        for idx in range(self.sort_combo.count()):
            if self.sort_combo.itemData(idx) == self._sort_mode:
                target_idx = idx
                break
        self.sort_combo.setCurrentIndex(target_idx)
        self.sort_combo.blockSignals(False)

    def _refresh_category_combo(self, preserve: str | None = None) -> None:
        current = preserve if preserve is not None else self.category_combo.currentData()
        categories = self.store.get_all_categories(include_custom_default=False)

        self.category_combo.blockSignals(True)
        try:
            self.category_combo.clear()
            self.category_combo.addItem(ALL_CATEGORIES_LABEL, None)
            restore_idx = 0
            for cat in categories:
                self.category_combo.addItem(cat, cat)
                if current and str(current).casefold() == cat.casefold():
                    restore_idx = self.category_combo.count() - 1
            self.category_combo.setCurrentIndex(restore_idx)
        finally:
            self.category_combo.blockSignals(False)

    def _update_action_strip_state(self) -> None:
        pin_count = self.store.pinned_count(include_hidden=self.show_hidden_btn.isChecked())
        hidden_count = self.store.hidden_count()

        self.pinned_filter_btn.setToolTip(f"Filter Pinned Favorites ({pin_count} pinned)")
        self.show_hidden_btn.setText(f"👁️ {hidden_count} hidden")
        show_hidden_controls = hidden_count > 0 or self.show_hidden_btn.isChecked()
        self.show_hidden_btn.setVisible(show_hidden_controls)
        self.reset_hidden_btn.setVisible(hidden_count > 0)
        self.title_bar.backup_separator.setVisible(hidden_count > 0)
        self.action_reset_hidden.setVisible(hidden_count > 0)

    def refresh_from_store(self) -> None:
        self.store.reload()
        self._sync_prefs_controls()
        self._refresh_category_combo()
        self._update_action_strip_state()
        self._render_cards()

    def _on_sort_changed(self, _index: int) -> None:
        mode = self.sort_combo.currentData() or "pinned_default"
        self._sort_mode = mode
        self.store.save_view_prefs(sort_mode=mode)
        self._render_cards()

    def _on_view_mode_toggled(self, checked: bool) -> None:
        self._compact_mode = bool(checked)
        self.view_mode_btn.setText("▦" if self._compact_mode else "☰")
        self.view_mode_btn.setToolTip(
            "Switch to Detailed Cards" if self._compact_mode else "Switch to Compact Rows"
        )
        self.store.save_view_prefs(compact_mode=self._compact_mode)
        self._render_cards()

    def _on_reset_hidden_clicked(self) -> None:
        restored = self.store.reset_hidden_builtins()
        if restored:
            self._emit_status(f"Restored {restored} hidden built-in tool(s).", 3000)
        self.show_hidden_btn.setChecked(False)
        self._update_action_strip_state()
        self._render_cards()

    def _render_cards(self) -> None:
        self._update_action_strip_state()
        query = self.search_input.text().strip()
        cat_filter = self.category_combo.currentData()
        pinned_only = self.pinned_filter_btn.isChecked()
        show_hidden = self.show_hidden_btn.isChecked()

        filtered = self.store.query_tools(
            query=query,
            category=cat_filter,
            pinned_only=pinned_only,
            show_hidden=show_hidden,
            sort_mode=self._sort_mode,
        )
        all_tools = self.store.get_all_tools()
        total_active = sum(1 for t in all_tools if not t.is_hidden)
        pin_count = self.store.pinned_count(include_hidden=show_hidden)

        self._visible_tools = filtered
        self._visible_names = [t.title for t in filtered]
        self.copy_buttons.clear()
        self.open_buttons.clear()
        self.client_copy_buttons.clear()
        self.clipboard_launch_buttons.clear()
        self.pin_buttons.clear()
        self.edit_buttons.clear()
        self.delete_buttons.clear()
        self.note_buttons.clear()
        self.hide_buttons.clear()

        if len(filtered) == total_active:
            self.count_label.setText(f"{total_active} tools \u00b7 {pin_count} ⭐")
        else:
            self.count_label.setText(f"{len(filtered)}/{total_active} tools \u00b7 {pin_count} ⭐")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(0, 0, 6, 4)
        vbox.setSpacing(4 if self._compact_mode else 7)

        if not filtered:
            empty = QFrame(container)
            empty.setStyleSheet(
                "QFrame { background-color: rgba(13, 21, 38, 0.78); "
                "border: 1px solid rgba(148, 163, 184, 0.16); border-radius: 10px; }"
            )
            el = QVBoxLayout(empty)
            el.setContentsMargins(16, 18, 16, 18)
            lbl = QLabel("No matching external tools or websites found.", empty)
            lbl.setStyleSheet(f"color: {_TEXT_MUTED}; background: transparent; border: none;")
            el.addWidget(lbl)
            vbox.addWidget(empty)
        else:
            for tool in filtered:
                if self._compact_mode:
                    vbox.addWidget(self._build_compact_row(tool, container))
                else:
                    vbox.addWidget(self._build_detailed_card(tool, container))

        vbox.addStretch(1)
        self.scroll_area.setWidget(container)

    def _card_frame_qss(self, *, pinned: bool) -> str:
        left_border = (
            "border-left: 3px solid #F59E0B;"
            if pinned
            else "border-left: 1px solid rgba(148, 163, 184, 0.16);"
        )
        return (
            "QFrame#UsefulToolCard { "
            "background-color: #0D1526; "
            "border: 1px solid rgba(148, 163, 184, 0.16); "
            f"{left_border} "
            "border-radius: 10px; } "
            "QFrame#UsefulToolCard:hover { "
            "background-color: #101B31; "
            "border: 1px solid rgba(34, 211, 238, 0.55); "
            f"{'border-left: 3px solid #FBBF24;' if pinned else ''}"
            "}"
        )

    def _build_rich_tooltip(self, tool: ToolResource) -> str:
        parts = [f"<b>{html.escape(tool.title)}</b>"]
        parts.append(
            f"<div style='font-family:Consolas,monospace;color:#67E8F9;'>"
            f"{html.escape(tool.url)}</div>"
        )
        if tool.when_to_use:
            parts.append(f"<b>When:</b> {html.escape(tool.when_to_use)}")
        if tool.how_to_use:
            parts.append(f"<b>How:</b> {html.escape(tool.how_to_use)}")
        if tool.personal_note:
            parts.append(
                f"<span style='color:#FBBF24;'><b>Note:</b> "
                f"{html.escape(tool.personal_note)}</span>"
            )
        if tool.use_count > 0:
            parts.append(
                f"<span style='color:#93A4B8;'>Used {tool.use_count}\u00d7"
                + (f" \u00b7 Last: {html.escape(tool.last_used_at)}" if tool.last_used_at else "")
                + "</span>"
            )
        return "<br/>".join(parts)

    def _make_pin_button(self, tool: ToolResource, parent: QWidget) -> QPushButton:
        btn = QPushButton("⭐" if tool.is_pinned else "☆", parent)
        btn.setFixedSize(24, 24)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Unpin tool" if tool.is_pinned else "Pin tool to top")
        btn.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid transparent; "
            f"border-radius: 5px; padding: 0px; font-size: 13px; "
            f"color: {'#FBBF24' if tool.is_pinned else '#64748B'}; }} "
            "QPushButton:hover { background-color: rgba(251, 191, 36, 0.14); "
            "border-color: rgba(251, 191, 36, 0.45); color: #FEF08A; }"
        )
        btn.clicked.connect(lambda _c=False, tid=tool.id: self._on_toggle_pin(tid))
        self.pin_buttons[tool.id] = btn
        return btn

    def _make_copy_button(
        self,
        label: str,
        copy_text: str,
        tooltip: str,
        parent: QWidget,
    ) -> QPushButton:
        btn = QPushButton(label, parent)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        btn.setStyleSheet(_action_pill_style(variant="glass"))
        timer = QTimer(btn)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda b=btn, orig=label: b.setText(orig))
        btn.clicked.connect(
            lambda _c=False, txt=copy_text, b=btn, t=timer: self._copy_text_feedback(txt, b, t)
        )
        return btn

    def _build_detailed_card(self, tool: ToolResource, parent: QWidget) -> QFrame:
        card = QFrame(parent)
        card.setObjectName("UsefulToolCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        card.setStyleSheet(self._card_frame_qss(pinned=tool.is_pinned))
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self._make_pin_button(tool, card))

        title_lbl = QLabel(tool.title, card)
        title_lbl.setStyleSheet(
            "font-size: 13.5px; font-weight: 700; color: #F8FAFC; background: transparent; border: none;"
        )
        top.addWidget(title_lbl)

        c_bg, c_fg, c_bd = _category_pill_colors(tool.category)
        cat_lbl = QLabel(tool.category, card)
        cat_lbl.setStyleSheet(_pill_style(c_bg, c_fg, c_bd))
        top.addWidget(cat_lbl)

        if not tool.is_builtin:
            custom_badge = QLabel("Custom", card)
            custom_badge.setStyleSheet(
                _pill_style("rgba(109,40,217,0.28)", "#C4B5FD", "rgba(167,139,250,0.48)")
            )
            top.addWidget(custom_badge)

        if tool.use_count > 0:
            usage_badge = QLabel(f"{tool.use_count}\u00d7", card)
            usage_badge.setStyleSheet(
                _pill_style("rgba(15,23,42,0.85)", "#94A3B8", "rgba(148,163,184,0.26)")
            )
            top.addWidget(usage_badge)

        if tool.is_hidden:
            hidden_badge = QLabel("Hidden", card)
            hidden_badge.setStyleSheet(
                _pill_style("rgba(127,29,29,0.38)", "#FCA5A5", "rgba(244,63,94,0.48)")
            )
            top.addWidget(hidden_badge)

        top.addStretch(1)

        if has_query_placeholder(tool.url):
            clip_btn = QPushButton("⚡ Clip", card)
            clip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            clip_btn.setToolTip("Launch URL substituting {query} with current clipboard text")
            clip_btn.setStyleSheet(_action_pill_style(variant="primary"))
            clip_btn.clicked.connect(lambda _c=False, t=tool: self.launch_clipboard_query(t))
            self.clipboard_launch_buttons[tool.id] = clip_btn
            top.addWidget(clip_btn)

        copy_btn = self._make_copy_button(
            "📋 URL",
            tool.url,
            "Copy raw tool URL to clipboard",
            card,
        )
        self.copy_buttons[tool.title] = copy_btn
        top.addWidget(copy_btn)

        client_btn = self._make_copy_button(
            "👤 Client",
            format_client_copy_text(tool),
            'Copy "Title \u2014 URL" for HaloPSA, Teams, or client emails',
            card,
        )
        self.client_copy_buttons[tool.id] = client_btn
        top.addWidget(client_btn)

        open_btn = QPushButton("↗ Open", card)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet(_action_pill_style(variant="primary"))
        open_btn.setToolTip("Open tool in default browser and record usage")
        open_btn.clicked.connect(lambda _c=False, t=tool: self._open_tool_url(t))
        self.open_buttons[tool.title] = open_btn
        top.addWidget(open_btn)

        if not tool.is_builtin:
            edit_btn = QPushButton("✏️", card)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.setToolTip("Edit custom tool")
            edit_btn.setStyleSheet(_action_pill_style(variant="glass"))
            edit_btn.clicked.connect(
                lambda _c=False, tid=tool.id: self.open_edit_tool_dialog(tid, exec_dialog=True)
            )
            self.edit_buttons[tool.id] = edit_btn
            top.addWidget(edit_btn)

            del_btn = QPushButton("🗑️", card)
            del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            del_btn.setToolTip("Delete custom tool")
            del_btn.setStyleSheet(_action_pill_style(variant="danger"))
            del_btn.clicked.connect(lambda _c=False, t=tool: self._on_delete_custom_tool(t))
            self.delete_buttons[tool.id] = del_btn
            top.addWidget(del_btn)
        else:
            note_btn = QPushButton("📝", card)
            note_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            note_btn.setToolTip("Add or edit personal note")
            note_btn.setStyleSheet(_action_pill_style(variant="glass"))
            note_btn.clicked.connect(lambda _c=False, t=tool: self._on_edit_personal_note(t))
            self.note_buttons[tool.id] = note_btn
            top.addWidget(note_btn)

            hide_btn = QPushButton("👁️", card)
            hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            hide_btn.setToolTip("Unhide built-in tool" if tool.is_hidden else "Hide built-in tool")
            hide_btn.setStyleSheet(_action_pill_style(variant="glass"))
            hide_btn.clicked.connect(
                lambda _c=False, tid=tool.id, h=tool.is_hidden: self._on_toggle_hidden(tid, not h)
            )
            self.hide_buttons[tool.id] = hide_btn
            top.addWidget(hide_btn)

        lay.addLayout(top)

        escaped_url = html.escape(tool.url)
        url_lbl = QLabel(
            f'<a href="{escaped_url}" style="color:#38BDF8;text-decoration:none;">'
            f"{escaped_url}</a>",
            card,
        )
        url_lbl.setOpenExternalLinks(False)
        url_lbl.linkActivated.connect(lambda _link, t=tool: self._open_tool_url(t))
        url_lbl.setStyleSheet(
            "font-family: 'Cascadia Mono', 'Consolas', monospace; "
            "font-size: 11px; background: transparent; border: none;"
        )
        lay.addWidget(url_lbl)

        if tool.when_to_use:
            when_lbl = QLabel(
                f"<span style='color:#6E8096;font-weight:700;'>When:</span> {html.escape(tool.when_to_use)}",
                card,
            )
            when_lbl.setWordWrap(True)
            when_lbl.setStyleSheet(
                "color: #DCE4EE; font-size: 12px; background: transparent; border: none;"
            )
            lay.addWidget(when_lbl)

        if tool.how_to_use:
            inst_lbl = QLabel(
                f"<span style='color:#6E8096;font-weight:700;'>How:</span> {html.escape(tool.how_to_use)}",
                card,
            )
            inst_lbl.setWordWrap(True)
            inst_lbl.setStyleSheet(
                f"color: {_TEXT_MUTED}; font-size: 11.5px; background: transparent; border: none;"
            )
            lay.addWidget(inst_lbl)

        if tool.personal_note:
            note_lbl = QLabel(
                f"<b>Note:</b> {html.escape(tool.personal_note)}",
                card,
            )
            note_lbl.setWordWrap(True)
            note_lbl.setStyleSheet(
                f"color: {_AMBER_TEXT}; background-color: {_AMBER_BG}; "
                f"border: 1px solid {_AMBER_BORDER}; border-radius: 5px; "
                "padding: 3px 8px; font-size: 11.5px;"
            )
            lay.addWidget(note_lbl)

        return card

    def _build_compact_row(self, tool: ToolResource, parent: QWidget) -> QFrame:
        row = QFrame(parent)
        row.setObjectName("UsefulToolCard")
        row.setFixedHeight(38)
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row.setStyleSheet(self._card_frame_qss(pinned=tool.is_pinned))
        tooltip = self._build_rich_tooltip(tool)
        row.setToolTip(tooltip)

        lay = QHBoxLayout(row)
        lay.setContentsMargins(8, 3, 8, 3)
        lay.setSpacing(6)

        lay.addWidget(self._make_pin_button(tool, row))

        title_lbl = QLabel(tool.title, row)
        title_lbl.setStyleSheet(
            "font-size: 12.5px; font-weight: 600; color: #F8FAFC; background: transparent; border: none;"
        )
        title_lbl.setToolTip(tooltip)
        lay.addWidget(title_lbl)

        c_bg, c_fg, c_bd = _category_pill_colors(tool.category)
        cat_lbl = QLabel(tool.category, row)
        cat_lbl.setStyleSheet(_pill_style(c_bg, c_fg, c_bd))
        lay.addWidget(cat_lbl)

        if not tool.is_builtin:
            custom_badge = QLabel("Custom", row)
            custom_badge.setStyleSheet(
                _pill_style("rgba(109,40,217,0.28)", "#C4B5FD", "rgba(167,139,250,0.48)")
            )
            lay.addWidget(custom_badge)

        if tool.use_count > 0:
            usage_badge = QLabel(f"{tool.use_count}\u00d7", row)
            usage_badge.setStyleSheet(
                _pill_style("rgba(15,23,42,0.85)", "#94A3B8", "rgba(148,163,184,0.26)")
            )
            lay.addWidget(usage_badge)

        lay.addStretch(1)

        if has_query_placeholder(tool.url):
            clip_btn = QPushButton("⚡ Clip", row)
            clip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            clip_btn.setToolTip("Launch URL substituting {query} with current clipboard text")
            clip_btn.setStyleSheet(_action_pill_style(variant="primary"))
            clip_btn.clicked.connect(lambda _c=False, t=tool: self.launch_clipboard_query(t))
            self.clipboard_launch_buttons[tool.id] = clip_btn
            lay.addWidget(clip_btn)

        copy_btn = self._make_copy_button("📋 URL", tool.url, "Copy raw tool URL", row)
        self.copy_buttons[tool.title] = copy_btn
        lay.addWidget(copy_btn)

        client_btn = self._make_copy_button(
            "👤 Client",
            format_client_copy_text(tool),
            'Copy "Title \u2014 URL" for tickets or client emails',
            row,
        )
        self.client_copy_buttons[tool.id] = client_btn
        lay.addWidget(client_btn)

        open_btn = QPushButton("↗ Open", row)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet(_action_pill_style(variant="primary"))
        open_btn.clicked.connect(lambda _c=False, t=tool: self._open_tool_url(t))
        self.open_buttons[tool.title] = open_btn
        lay.addWidget(open_btn)

        if not tool.is_builtin:
            edit_btn = QPushButton("✏️", row)
            edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            edit_btn.setToolTip("Edit custom tool")
            edit_btn.setStyleSheet(_action_pill_style(variant="glass"))
            edit_btn.clicked.connect(
                lambda _c=False, tid=tool.id: self.open_edit_tool_dialog(tid, exec_dialog=True)
            )
            self.edit_buttons[tool.id] = edit_btn
            lay.addWidget(edit_btn)
        else:
            note_btn = QPushButton("📝", row)
            note_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            note_btn.setToolTip("Add or edit personal note")
            note_btn.setStyleSheet(_action_pill_style(variant="glass"))
            note_btn.clicked.connect(lambda _c=False, t=tool: self._on_edit_personal_note(t))
            self.note_buttons[tool.id] = note_btn
            lay.addWidget(note_btn)

        return row

    def _copy_text_feedback(self, text: str, button: QPushButton, timer: QTimer) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        button.setText("✓")
        timer.start(1300)

    def _open_tool_url(self, tool: ToolResource) -> None:
        self.store.record_usage(tool.id)
        QDesktopServices.openUrl(QUrl(tool.url))
        self._render_cards()

    def launch_clipboard_query(self, tool: ToolResource) -> str:
        clipboard = QApplication.clipboard()
        clip_text = clipboard.text() if clipboard is not None else ""
        resolved = resolve_parameterized_url(tool.url, clip_text)
        self.store.record_usage(tool.id)
        QDesktopServices.openUrl(QUrl(resolved))
        self._emit_status(f"Opened {tool.title} with clipboard query.", 3000)
        self._render_cards()
        return resolved

    def _on_toggle_pin(self, tool_id: str) -> None:
        pinned = self.store.toggle_pin(tool_id)
        self._emit_status("Pinned tool." if pinned else "Unpinned tool.", 2000)
        self._render_cards()

    def _on_toggle_hidden(self, tool_id: str, hidden: bool) -> None:
        self.store.set_hidden(tool_id, hidden)
        self._emit_status("Hidden built-in tool." if hidden else "Restored built-in tool.", 2500)
        self._render_cards()

    def _on_edit_personal_note(self, tool: ToolResource) -> None:
        text, ok = QInputDialog.getText(
            self,
            "Personal Note",
            f"Personal note for {tool.title}:",
            QLineEdit.EchoMode.Normal,
            tool.personal_note,
        )
        if not ok:
            return
        self.store.set_personal_note(tool.id, text)
        self._emit_status(f"Saved personal note for {tool.title}.", 2500)
        self._render_cards()

    def _on_delete_custom_tool(self, tool: ToolResource) -> None:
        reply = QMessageBox.question(
            self,
            "Delete Custom Tool",
            f"Delete custom tool '{tool.title}'?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if self.store.delete_custom_tool(tool.id):
            self._refresh_category_combo()
            self._emit_status(f"Deleted custom tool: {tool.title}", 3000)
            self._render_cards()

    def open_add_tool_dialog(self, *, exec_dialog: bool = True) -> AddEditToolDialog:
        categories = self.store.get_all_categories(include_custom_default=True)
        dlg = AddEditToolDialog(categories, parent=self)
        if exec_dialog and dlg.exec() == QDialog.DialogCode.Accepted:
            self.apply_add_tool_dialog(dlg)
        return dlg

    def apply_add_tool_dialog(self, dlg: AddEditToolDialog) -> ToolResource:
        data = dlg.get_form_data()
        created = self.store.add_custom_tool(
            data["title"],
            data["url"],
            data["category"],
            when_to_use=data["when_to_use"],
            how_to_use=data["how_to_use"],
            keywords=data["keywords"],
            personal_note=data["personal_note"],
            is_pinned=data["is_pinned"],
        )
        self._refresh_category_combo()
        self._emit_status(f"Added custom tool: {created.title}", 3000)
        self._render_cards()
        return created

    def open_edit_tool_dialog(
        self,
        tool_id: str,
        *,
        exec_dialog: bool = True,
    ) -> AddEditToolDialog:
        tool = self.store.get_tool(tool_id)
        if tool is None or tool.is_builtin:
            raise ValueError(f"Tool is not an editable custom tool: {tool_id}")
        categories = self.store.get_all_categories(include_custom_default=True)
        dlg = AddEditToolDialog(categories, tool=tool, parent=self)
        if exec_dialog and dlg.exec() == QDialog.DialogCode.Accepted:
            self.apply_edit_tool_dialog(tool_id, dlg)
        return dlg

    def apply_edit_tool_dialog(self, tool_id: str, dlg: AddEditToolDialog) -> ToolResource:
        data = dlg.get_form_data()
        updated = self.store.update_custom_tool(
            tool_id,
            title=data["title"],
            url=data["url"],
            category=data["category"],
            when_to_use=data["when_to_use"],
            how_to_use=data["how_to_use"],
            keywords=data["keywords"],
            personal_note=data["personal_note"],
            is_pinned=data["is_pinned"],
        )
        self._refresh_category_combo()
        self._emit_status(f"Updated custom tool: {updated.title}", 3000)
        self._render_cards()
        return updated

    def export_backup_to_path(self, dest_path: Path) -> Path:
        out = self.store.export_user_bundle(dest_path)
        self._emit_status(f"Exported Useful Tools backup to {out.name}", 3500)
        return out

    def import_backup_from_path(self, src_path: Path) -> tuple[int, int]:
        imported, skipped = self.store.import_user_bundle(src_path)
        self._refresh_category_combo()
        self._update_action_strip_state()
        self._render_cards()
        self._emit_status(
            f"Imported {imported} custom tool(s) ({skipped} skipped).",
            4000,
        )
        return imported, skipped

    def _on_export_clicked(self) -> None:
        dest, _flt = QFileDialog.getSaveFileName(
            self,
            "Export Custom Tools Backup",
            "guideit_useful_tools_backup.json",
            "JSON Files (*.json)",
        )
        if not dest:
            return
        try:
            self.export_backup_to_path(Path(dest))
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", f"Could not export backup:\n{exc}")

    def _on_import_clicked(self) -> None:
        src, _flt = QFileDialog.getOpenFileName(
            self,
            "Import Custom Tools Backup",
            "",
            "JSON Files (*.json)",
        )
        if not src:
            return
        try:
            imported, skipped = self.import_backup_from_path(Path(src))
            QMessageBox.information(
                self,
                "Import Complete",
                f"Imported {imported} custom tool(s).\nSkipped {skipped} duplicate or invalid entry(ies).",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", f"Could not import backup:\n{exc}")

    def visible_resource_names(self) -> list[str]:
        return list(self._visible_names)

    def visible_tools(self) -> list[ToolResource]:
        return list(self._visible_tools)
