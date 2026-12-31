"""Shared right-click context menu helper for '✨ Explain Technically' actions.

Coordinates cleanly with OllamaContextMenuController so widgets never attach
duplicate customContextMenuRequested handlers.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtGui import QAction, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from guideit_master.ai.ollama_explain_spec import (
    MIN_EXPLAIN_SELECTION_CHARS,
    ExplainRequest,
    ExplainSourcePane,
    build_bounded_context,
    normalize_qt_text,
)

EXPLAIN_ACTION_LABEL = "✨ Explain Technically"
EXPLAIN_ACTION_ID = "explain_technically"
_BINDING_OBJECT_NAME = "_guideit_explain_context_binding"
_OLLAMA_HOOKED_PROP = "_ollama_menu_hooked"

_CONTEXT_MENU_QSS = """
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
    background-color: #2563eb;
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

ExplainCallback = Callable[[ExplainRequest, QPoint], None]


class _ExplainContextBinding(QObject):
    """Child QObject storing Explain callback metadata without Python QObject properties."""

    def __init__(
        self,
        source_pane: ExplainSourcePane,
        on_explain_requested: ExplainCallback,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(_BINDING_OBJECT_NAME)
        self.source_pane: ExplainSourcePane = source_pane
        self.on_explain_requested: ExplainCallback = on_explain_requested
        self.standalone_connected: bool = False
        self.standalone_enabled: bool = False


def get_explain_binding(widget: QWidget | None) -> _ExplainContextBinding | None:
    """Return the _ExplainContextBinding attached directly to widget, if any."""
    if widget is None:
        return None
    return widget.findChild(
        _ExplainContextBinding,
        _BINDING_OBJECT_NAME,
        Qt.FindChildOption.FindDirectChildrenOnly,
    )


def disable_standalone_explain_slot(widget: QWidget | None) -> None:
    """Yield context menu ownership to OllamaContextMenuController without duplicates."""
    binding = get_explain_binding(widget)
    if binding is not None:
        binding.standalone_enabled = False


def _label_plain_text(label: QLabel) -> str:
    raw = label.text() or ""
    if not raw:
        return ""
    if label.textFormat() == Qt.TextFormat.PlainText:
        return raw
    doc = QTextDocument()
    doc.setHtml(raw)
    return doc.toPlainText()


def _extract_from_single_widget(
    widget: QWidget,
    *,
    fallback_full_text: str = "",
    max_radius: int = 200,
) -> tuple[str, str]:
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        cursor = widget.textCursor()
        if not cursor.hasSelection():
            return "", ""
        selected = normalize_qt_text(cursor.selectedText())
        if len(selected) < MIN_EXPLAIN_SELECTION_CHARS:
            return "", ""
        full_text = widget.toPlainText() or fallback_full_text
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        context = build_bounded_context(full_text, start, end, max_radius=max_radius)
        return selected, context

    if isinstance(widget, QLabel):
        if not widget.hasSelectedText():
            return "", ""
        selected = normalize_qt_text(widget.selectedText())
        if len(selected) < MIN_EXPLAIN_SELECTION_CHARS:
            return "", ""
        plain = _label_plain_text(widget)
        start = widget.selectionStart()
        if start >= 0 and plain:
            end = min(len(plain), start + len(selected))
            context = build_bounded_context(plain, start, end, max_radius=max_radius)
        elif fallback_full_text:
            idx = fallback_full_text.find(selected)
            if idx >= 0:
                context = build_bounded_context(
                    fallback_full_text,
                    idx,
                    idx + len(selected),
                    max_radius=max_radius,
                )
            else:
                context = build_bounded_context(
                    fallback_full_text, 0, min(len(fallback_full_text), 1), max_radius=max_radius
                )
        else:
            context = selected
        return selected, context

    return "", ""


def extract_widget_selection_and_context(
    widget: QWidget | None,
    *,
    fallback_full_text: str = "",
    max_radius: int = 200,
) -> tuple[str, str]:
    """Extract normalized selection (>= 2 chars) and bounded context from widget."""
    if widget is None:
        return "", ""

    selected, context = _extract_from_single_widget(
        widget,
        fallback_full_text=fallback_full_text,
        max_radius=max_radius,
    )
    if selected:
        return selected, context

    # Support container widgets such as PlaybookViewer that host scrollable children.
    scroll_area = getattr(widget, "scroll_area", None)
    container = scroll_area.widget() if scroll_area is not None else None
    if container is not None:
        record = getattr(widget, "current_record", None)
        body_fallback = fallback_full_text
        if not body_fallback and isinstance(record, dict):
            body_fallback = str(record.get("body_markdown", "") or "")
        for editor in container.findChildren(QPlainTextEdit):
            sel, ctx = _extract_from_single_widget(
                editor,
                fallback_full_text=body_fallback,
                max_radius=max_radius,
            )
            if sel:
                return sel, ctx
        for browser in container.findChildren(QTextEdit):
            sel, ctx = _extract_from_single_widget(
                browser,
                fallback_full_text=body_fallback,
                max_radius=max_radius,
            )
            if sel:
                return sel, ctx
        for label in container.findChildren(QLabel):
            if bool(label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse):
                sel, ctx = _extract_from_single_widget(
                    label,
                    fallback_full_text=body_fallback,
                    max_radius=max_radius,
                )
                if sel:
                    return sel, ctx

    return "", ""


def compute_widget_anchor_global_pos(
    widget: QWidget,
    local_pos: QPoint | None = None,
) -> QPoint:
    """Resolve a global screen anchor near the right-click point or active selection."""
    if local_pos is not None:
        return widget.mapToGlobal(local_pos)
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        return widget.viewport().mapToGlobal(widget.cursorRect().bottomLeft())
    return widget.mapToGlobal(widget.rect().center())


def append_explain_action_to_menu(
    menu: QMenu,
    widget: QWidget,
    source_pane: ExplainSourcePane,
    on_explain_requested: ExplainCallback,
    *,
    local_pos: QPoint | None = None,
    fallback_full_text: str = "",
) -> QAction | None:
    """Append separator + '✨ Explain Technically' ONLY when >= 2 chars are selected."""
    selected_text, bounded_context = extract_widget_selection_and_context(
        widget,
        fallback_full_text=fallback_full_text,
    )
    if len(selected_text) < MIN_EXPLAIN_SELECTION_CHARS:
        return None

    anchor_global = compute_widget_anchor_global_pos(widget, local_pos)
    existing = menu.actions()
    if existing and not existing[-1].isSeparator():
        menu.addSeparator()

    action = menu.addAction(EXPLAIN_ACTION_LABEL)
    action.setData(EXPLAIN_ACTION_ID)

    def _on_triggered(_checked: bool = False) -> None:
        req = ExplainRequest(
            selected_text=selected_text,
            surrounding_context=bounded_context,
            source_pane=source_pane,
        )
        on_explain_requested(req, anchor_global)

    action.triggered.connect(_on_triggered)
    return action


def _select_all_label(label: QLabel) -> None:
    length = len(_label_plain_text(label))
    if length > 0:
        label.setSelection(0, length)


def build_explain_context_menu(
    widget: QWidget,
    source_pane: ExplainSourcePane,
    on_explain_requested: ExplainCallback,
    *,
    local_pos: QPoint | None = None,
    fallback_full_text: str = "",
) -> QMenu:
    """Build standard context menu (Copy / Select All / etc.) plus Explain if selected."""
    if isinstance(widget, (QPlainTextEdit, QTextEdit)):
        menu = widget.createStandardContextMenu()
    elif isinstance(widget, QLabel):
        menu = QMenu(widget)
        copy_action = menu.addAction("&Copy\tCtrl+C")
        copy_action.setEnabled(widget.hasSelectedText())
        copy_action.triggered.connect(
            lambda _checked=False, lbl=widget: (
                QApplication.clipboard().setText(normalize_qt_text(lbl.selectedText()))
                if QApplication.clipboard() is not None and lbl.hasSelectedText()
                else None
            )
        )
        select_all_action = menu.addAction("Select All\tCtrl+A")
        select_all_action.setEnabled(bool(widget.text()))
        select_all_action.triggered.connect(
            lambda _checked=False, lbl=widget: _select_all_label(lbl)
        )
    else:
        menu = QMenu(widget)

    menu.setStyleSheet(_CONTEXT_MENU_QSS)
    append_explain_action_to_menu(
        menu,
        widget,
        source_pane,
        on_explain_requested,
        local_pos=local_pos,
        fallback_full_text=fallback_full_text,
    )
    return menu


def attach_explain_context_action(
    widget: QWidget,
    source_pane: ExplainSourcePane,
    on_explain_requested: ExplainCallback,
) -> None:
    """Attach '✨ Explain Technically' to widget's context menu without duplicating slots."""
    binding = get_explain_binding(widget)
    if binding is None:
        binding = _ExplainContextBinding(source_pane, on_explain_requested, widget)
    else:
        binding.source_pane = source_pane
        binding.on_explain_requested = on_explain_requested

    # If OllamaContextMenuController already owns this widget's menu, let it include our action.
    if bool(widget.property(_OLLAMA_HOOKED_PROP)):
        binding.standalone_enabled = False
        return

    binding.standalone_enabled = True
    if binding.standalone_connected:
        return

    binding.standalone_connected = True
    widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def _on_custom_menu(local_pos: QPoint, w: QWidget = widget, b: _ExplainContextBinding = binding) -> None:
        if not b.standalone_enabled:
            return
        menu = build_explain_context_menu(
            w,
            b.source_pane,
            b.on_explain_requested,
            local_pos=local_pos,
        )
        try:
            menu.exec(w.mapToGlobal(local_pos))
        finally:
            menu.deleteLater()

    widget.customContextMenuRequested.connect(_on_custom_menu)
