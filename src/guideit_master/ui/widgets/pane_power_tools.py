"""Reusable line number gutter, unified ExtraSelection overlay, and in-pane Find & Extract bar."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeAlias

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QWidget,
)

from guideit_master.core.pane_text_ops import (
    FindMatch,
    FindOptions,
    extract_lines,
    find_matches,
    find_occurrence_spans,
    is_single_occurrence_token,
)
from guideit_master.ui.widgets.neon_fx_widgets import create_glass_context_menu

TextPaneWidget: TypeAlias = QPlainTextEdit | QTextEdit

MAX_OCCURRENCE_BUFFER_CHARS = 500_000
OCCURRENCE_DEBOUNCE_MS = 80

_GUTTER_BG = QColor("#070d1b")
_GUTTER_BORDER = QColor(56, 189, 248, 56)
_GUTTER_LINE_FG = QColor("#64748b")
_GUTTER_ACTIVE_FG = QColor("#00f0ff")

_OCCURRENCE_BG = QColor(0, 240, 255, 44)
_SPELL_UNDERLINE_COLOR = QColor("#ff5370")
_TTS_PLAYING_BG = QColor(0, 240, 255, 96)
_TTS_PAUSED_BG = QColor(168, 85, 247, 104)
_FIND_MATCH_BG = QColor(245, 158, 11, 82)
_FIND_ACTIVE_BG = QColor(251, 191, 36, 215)
_FIND_ACTIVE_FG = QColor("#0b1120")

_MENU_QSS = """
QMenu {
    background-color: #0f172a;
    color: #f3f4f6;
    border: 1px solid rgba(148, 163, 184, 0.32);
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 20px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: #0284c7;
    color: #ffffff;
}
"""


class LineNumberGutter(QWidget):
    """Left-side 1-based line number gutter safe for QPlainTextEdit, QTextEdit, and QTextBrowser."""

    def __init__(self, editor: TextPaneWidget) -> None:
        super().__init__(editor)
        self._editor: TextPaneWidget = editor
        self._is_plain = isinstance(editor, QPlainTextEdit)
        self._gutter_width = 0
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setObjectName("LineNumberGutter")

        self._editor.installEventFilter(self)
        self._connect_editor_signals()
        self.update_width()
        self.sync_geometry()
        self.show()

    def _connect_editor_signals(self) -> None:
        if self._is_plain:
            plain = self._editor
            assert isinstance(plain, QPlainTextEdit)
            plain.blockCountChanged.connect(self._on_block_count_changed)
            plain.updateRequest.connect(self._on_plain_update_request)
            plain.cursorPositionChanged.connect(self.update)
        else:
            rich = self._editor
            assert isinstance(rich, QTextEdit)
            doc = rich.document()
            doc.blockCountChanged.connect(self._on_block_count_changed)
            layout = doc.documentLayout()
            if layout is not None:
                layout.update.connect(lambda _rect=None: self.update())
            vbar = rich.verticalScrollBar()
            if vbar is not None:
                vbar.valueChanged.connect(lambda _val: self.update())
            rich.cursorPositionChanged.connect(self.update)
            rich.textChanged.connect(self._on_rich_text_changed)

    def _on_block_count_changed(self, _count: int = 0) -> None:
        self.update_width()
        self.update()

    def _on_rich_text_changed(self) -> None:
        self.update_width()
        self.update()

    def _on_plain_update_request(self, rect: QRect, dy: int) -> None:
        if dy:
            self.scroll(0, dy)
        else:
            self.update(0, rect.y(), self.width(), rect.height())
        if rect.contains(self._editor.viewport().rect()):
            self.update_width()

    def calculate_width(self) -> int:
        block_count = max(1, self._editor.document().blockCount())
        digits = max(2, len(str(block_count)))
        digit_w = max(6, self._editor.fontMetrics().horizontalAdvance("9"))
        return 12 + digit_w * digits

    def update_width(self) -> int:
        new_w = self.calculate_width()
        if new_w != self._gutter_width:
            self._gutter_width = new_w
            self._editor.setViewportMargins(new_w, 0, 0, 0)
            self.sync_geometry()
        return self._gutter_width

    def sync_geometry(self) -> None:
        cr = self._editor.contentsRect()
        target = QRect(cr.left(), cr.top(), self._gutter_width, cr.height())
        if self.geometry() != target:
            self.setGeometry(target)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.calculate_width(), 0)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self._editor and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.FontChange,
        ):
            self.update_width()
            self.sync_geometry()
            self.update()
        return False

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        paint_rect = event.rect()
        painter.fillRect(paint_rect, _GUTTER_BG)

        # Crisp subtle divider separating line numbers from content
        painter.setPen(_GUTTER_BORDER)
        painter.drawLine(self.width() - 1, paint_rect.top(), self.width() - 1, paint_rect.bottom())

        base_font = QFont(self._editor.font())
        base_font.setPointSizeF(max(7.5, base_font.pointSizeF() - 0.5))
        bold_font = QFont(base_font)
        bold_font.setBold(True)
        painter.setFont(base_font)

        fm = painter.fontMetrics()
        line_h = max(12, fm.height())
        active_block_num = self._editor.textCursor().blockNumber()
        right_pad = 6

        if self._is_plain:
            plain = self._editor
            assert isinstance(plain, QPlainTextEdit)
            block = plain.firstVisibleBlock()
            block_num = block.blockNumber()
            top = round(
                plain.blockBoundingGeometry(block).translated(plain.contentOffset()).top()
            )
            bottom = top + round(plain.blockBoundingRect(block).height())

            while block.isValid() and top <= paint_rect.bottom():
                if block.isVisible() and bottom >= paint_rect.top():
                    is_active = block_num == active_block_num
                    painter.setFont(bold_font if is_active else base_font)
                    painter.setPen(_GUTTER_ACTIVE_FG if is_active else _GUTTER_LINE_FG)
                    painter.drawText(
                        0,
                        top,
                        self.width() - right_pad,
                        line_h,
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        str(block_num + 1),
                    )
                block = block.next()
                top = bottom
                bottom = top + round(plain.blockBoundingRect(block).height())
                block_num += 1
        else:
            rich = self._editor
            assert isinstance(rich, QTextEdit)
            layout = rich.document().documentLayout()
            if layout is None:
                painter.end()
                return
            v_scroll = rich.verticalScrollBar().value() if rich.verticalScrollBar() is not None else 0
            doc_margin = rich.document().documentMargin()
            block = rich.cursorForPosition(QPoint(0, 0)).block()
            if not block.isValid():
                block = rich.document().firstBlock()

            while block.isValid():
                brect = layout.blockBoundingRect(block)
                top = round(brect.top() - v_scroll + doc_margin)
                bottom = round(brect.bottom() - v_scroll + doc_margin)
                if top > paint_rect.bottom():
                    break
                if block.isVisible() and bottom >= paint_rect.top():
                    block_num = block.blockNumber()
                    is_active = block_num == active_block_num
                    painter.setFont(bold_font if is_active else base_font)
                    painter.setPen(_GUTTER_ACTIVE_FG if is_active else _GUTTER_LINE_FG)
                    painter.drawText(
                        0,
                        top,
                        self.width() - right_pad,
                        line_h,
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        str(block_num + 1),
                    )
                block = block.next()

        painter.end()


def attach_line_number_gutter(editor: TextPaneWidget) -> LineNumberGutter:
    """Attach a LineNumberGutter to a QPlainTextEdit, QTextEdit, or QTextBrowser once."""
    existing = editor.findChild(
        LineNumberGutter,
        "LineNumberGutter",
        Qt.FindChildOption.FindDirectChildrenOnly,
    )
    if existing is not None:
        return existing
    return LineNumberGutter(editor)


class PaneHighlightController(QObject):
    """Manages merged non-destructive ExtraSelection overlays for occurrences and find hits."""

    def __init__(
        self,
        editor: TextPaneWidget,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent if parent is not None else editor)
        self._editor: TextPaneWidget = editor
        self._occurrence_spans: list[tuple[int, int]] = []
        self._spell_spans: list[tuple[int, int]] = []
        self._find_spans: list[tuple[int, int]] = []
        self._active_find_span: tuple[int, int] | None = None
        self._tts_span: tuple[int, int] | None = None
        self._tts_paused: bool = False

        self._occurrence_timer = QTimer(self)
        self._occurrence_timer.setSingleShot(True)
        self._occurrence_timer.setInterval(OCCURRENCE_DEBOUNCE_MS)
        self._occurrence_timer.timeout.connect(self._scan_occurrences)

        self._editor.selectionChanged.connect(self._on_selection_changed)
        self._editor.textChanged.connect(self._on_text_changed)

    @property
    def occurrence_spans(self) -> tuple[tuple[int, int], ...]:
        return tuple(self._occurrence_spans)

    @property
    def spell_spans(self) -> tuple[tuple[int, int], ...]:
        return tuple(self._spell_spans)

    @property
    def find_spans(self) -> tuple[tuple[int, int], ...]:
        return tuple(self._find_spans)

    @property
    def active_find_span(self) -> tuple[int, int] | None:
        return self._active_find_span

    @property
    def tts_span(self) -> tuple[int, int] | None:
        return self._tts_span

    @property
    def tts_paused(self) -> bool:
        return self._tts_paused

    def _on_selection_changed(self) -> None:
        cursor = self._editor.textCursor()
        if not cursor.hasSelection():
            self._occurrence_timer.stop()
            if self._occurrence_spans:
                self._occurrence_spans = []
                self._refresh_extra_selections()
            return
        self._occurrence_timer.start()

    def _on_text_changed(self) -> None:
        if self._occurrence_spans:
            self._occurrence_spans = []
            self._refresh_extra_selections()

    def refresh_occurrences_now(self) -> None:
        """Synchronously evaluate the active selection for smart occurrence highlighting."""
        self._occurrence_timer.stop()
        self._scan_occurrences()

    def _scan_occurrences(self) -> None:
        if self._editor.document().characterCount() > MAX_OCCURRENCE_BUFFER_CHARS:
            if self._occurrence_spans:
                self._occurrence_spans = []
                self._refresh_extra_selections()
            return

        cursor = self._editor.textCursor()
        if not cursor.hasSelection():
            if self._occurrence_spans:
                self._occurrence_spans = []
                self._refresh_extra_selections()
            return

        selected = cursor.selectedText().replace("\u2029", "\n")
        if not is_single_occurrence_token(selected):
            if self._occurrence_spans:
                self._occurrence_spans = []
                self._refresh_extra_selections()
            return

        full_text = self._editor.toPlainText()
        if len(full_text) > MAX_OCCURRENCE_BUFFER_CHARS:
            self._occurrence_spans = []
        else:
            self._occurrence_spans = list(find_occurrence_spans(full_text, selected))
        self._refresh_extra_selections()

    def set_spell_highlights(self, spans: list[tuple[int, int]]) -> None:
        """Update wavy coral-red spell-check underlines without overwriting Find/Occurrences."""
        self._spell_spans = list(spans)
        self._refresh_extra_selections()

    def clear_spell_highlights(self) -> None:
        """Clear spell-check underlines while keeping Find and Occurrence highlights."""
        if not self._spell_spans:
            return
        self._spell_spans = []
        self._refresh_extra_selections()

    def set_find_highlights(
        self,
        spans: list[tuple[int, int]],
        active_span: tuple[int, int] | None = None,
    ) -> None:
        """Update Find highlight spans while preserving Smart Occurrence highlights."""
        self._find_spans = list(spans)
        self._active_find_span = active_span
        self._refresh_extra_selections()

    def clear_find_highlights(self) -> None:
        """Clear Find highlight spans while preserving Smart Occurrence highlights."""
        if not self._find_spans and self._active_find_span is None:
            return
        self._find_spans = []
        self._active_find_span = None
        self._refresh_extra_selections()

    def set_tts_highlight(
        self,
        start: int,
        end: int,
        *,
        paused: bool = False,
    ) -> None:
        """Highlight the active TTS spoken word without wiping Find/Occurrence/Spell layers."""
        self._tts_span = (start, end)
        self._tts_paused = bool(paused)
        self._refresh_extra_selections()

    def clear_tts_highlight(self) -> None:
        """Clear active TTS highlight while preserving all other layers."""
        if self._tts_span is None:
            return
        self._tts_span = None
        self._tts_paused = False
        self._refresh_extra_selections()

    def _make_selection(
        self,
        start: int,
        end: int,
        doc_len: int,
        fmt: QTextCharFormat,
    ) -> QTextEdit.ExtraSelection | None:
        if start < 0 or end <= start or start >= doc_len:
            return None
        safe_end = min(end, doc_len)
        sel = QTextEdit.ExtraSelection()
        cursor = self._editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(safe_end, QTextCursor.MoveMode.KeepAnchor)
        sel.cursor = cursor
        sel.format = fmt
        return sel

    def _refresh_extra_selections(self) -> None:
        """Merge layers in deterministic order: Occurrence -> Find -> Spell-Check -> TTS."""
        doc_len = max(0, self._editor.document().characterCount() - 1)
        selections: list[QTextEdit.ExtraSelection] = []

        if self._occurrence_spans:
            occ_fmt = QTextCharFormat()
            occ_fmt.setBackground(_OCCURRENCE_BG)
            for start, end in self._occurrence_spans:
                item = self._make_selection(start, end, doc_len, occ_fmt)
                if item is not None:
                    selections.append(item)

        if self._find_spans:
            find_fmt = QTextCharFormat()
            find_fmt.setBackground(_FIND_MATCH_BG)
            for start, end in self._find_spans:
                if self._active_find_span is not None and (start, end) == self._active_find_span:
                    continue
                item = self._make_selection(start, end, doc_len, find_fmt)
                if item is not None:
                    selections.append(item)

        if self._active_find_span is not None:
            active_fmt = QTextCharFormat()
            active_fmt.setBackground(_FIND_ACTIVE_BG)
            active_fmt.setForeground(_FIND_ACTIVE_FG)
            item = self._make_selection(
                self._active_find_span[0],
                self._active_find_span[1],
                doc_len,
                active_fmt,
            )
            if item is not None:
                selections.append(item)

        if self._spell_spans:
            spell_fmt = QTextCharFormat()
            spell_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.WaveUnderline)
            spell_fmt.setUnderlineColor(_SPELL_UNDERLINE_COLOR)
            for start, end in self._spell_spans:
                item = self._make_selection(start, end, doc_len, spell_fmt)
                if item is not None:
                    selections.append(item)

        if self._tts_span is not None:
            tts_fmt = QTextCharFormat()
            tts_fmt.setBackground(_TTS_PAUSED_BG if self._tts_paused else _TTS_PLAYING_BG)
            item = self._make_selection(
                self._tts_span[0],
                self._tts_span[1],
                doc_len,
                tts_fmt,
            )
            if item is not None:
                selections.append(item)

        self._editor.setExtraSelections(selections)


TargetPair: TypeAlias = tuple[TextPaneWidget, PaneHighlightController]


class PaneFindBar(QFrame):
    """Collapsible cyber-aurora in-pane Regex Find & Line Extract toolbar (Ctrl+Shift+F)."""

    status_message_requested = Signal(str, int)
    closed = Signal()

    def __init__(
        self,
        *,
        editor: TextPaneWidget | None = None,
        highlight_controller: PaneHighlightController | None = None,
        targets_provider: Callable[[], list[TargetPair]] | None = None,
        scroll_area: QScrollArea | None = None,
        extract_text_provider: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("PaneFindBar")
        self._editor = editor
        self._highlight_controller = highlight_controller
        self._targets_provider = targets_provider
        self._scroll_area = scroll_area
        self._extract_text_provider = extract_text_provider

        self._match_entries: list[tuple[int, FindMatch]] = []  # (target_idx, FindMatch)
        self._active_index: int = -1
        self._last_error: str | None = None
        self._last_targets: list[TargetPair] = []

        self._build_ui()
        self.setVisible(False)

    @property
    def total_matches(self) -> int:
        return len(self._match_entries)

    @property
    def current_match_index(self) -> int:
        return self._active_index

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(6)

        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("PaneFindInput")
        self.search_input.setPlaceholderText(
            "Find in pane… (Enter: Next, Shift+Enter: Prev, Esc: Close)"
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(lambda _text: self.refresh_matches(reset_index=True))
        self.search_input.installEventFilter(self)
        layout.addWidget(self.search_input, 1)

        self.match_count_label = QLabel("0 / 0", self)
        self.match_count_label.setObjectName("PaneFindCount")
        self.match_count_label.setProperty("status", "empty")
        self.match_count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.match_count_label.setMinimumWidth(68)
        layout.addWidget(self.match_count_label)

        self.case_btn = QPushButton("Aa", self)
        self.case_btn.setObjectName("PaneFindToggle")
        self.case_btn.setCheckable(True)
        self.case_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.case_btn.setToolTip("Match Case")
        self.case_btn.setFixedWidth(30)
        self.case_btn.toggled.connect(lambda _c: self.refresh_matches(reset_index=True))
        layout.addWidget(self.case_btn)

        self.whole_word_btn = QPushButton("W", self)
        self.whole_word_btn.setObjectName("PaneFindToggle")
        self.whole_word_btn.setCheckable(True)
        self.whole_word_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.whole_word_btn.setToolTip("Whole Word")
        self.whole_word_btn.setFixedWidth(28)
        self.whole_word_btn.toggled.connect(lambda _c: self.refresh_matches(reset_index=True))
        layout.addWidget(self.whole_word_btn)

        self.regex_btn = QPushButton(".*", self)
        self.regex_btn.setObjectName("PaneFindToggle")
        self.regex_btn.setCheckable(True)
        self.regex_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.regex_btn.setToolTip("Use Regular Expression")
        self.regex_btn.setFixedWidth(28)
        self.regex_btn.toggled.connect(lambda _c: self.refresh_matches(reset_index=True))
        layout.addWidget(self.regex_btn)

        self.prev_btn = QPushButton("▲", self)
        self.prev_btn.setObjectName("PaneFindNavBtn")
        self.prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_btn.setToolTip("Previous Match (Shift+Enter)")
        self.prev_btn.setFixedWidth(26)
        self.prev_btn.clicked.connect(self.find_previous)
        layout.addWidget(self.prev_btn)

        self.next_btn = QPushButton("▼", self)
        self.next_btn.setObjectName("PaneFindNavBtn")
        self.next_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_btn.setToolTip("Next Match (Enter)")
        self.next_btn.setFixedWidth(26)
        self.next_btn.clicked.connect(self.find_next)
        layout.addWidget(self.next_btn)

        self.extract_btn = QPushButton("📋 Extract ▾", self)
        self.extract_btn.setObjectName("PaneFindExtractBtn")
        self.extract_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.extract_btn.setToolTip("Extract matching or non-matching lines to clipboard")
        self.extract_menu = create_glass_context_menu(self.extract_btn)
        self.action_extract_matching = self.extract_menu.addAction("Copy Matching Lines")
        self.action_extract_matching.triggered.connect(
            lambda: self.extract_to_clipboard(invert=False, include_line_numbers=False)
        )
        self.action_extract_numbered = self.extract_menu.addAction("Copy Matching w/ Line #")
        self.action_extract_numbered.triggered.connect(
            lambda: self.extract_to_clipboard(invert=False, include_line_numbers=True)
        )
        self.action_extract_invert = self.extract_menu.addAction("Copy Non-Matching / Invert")
        self.action_extract_invert.triggered.connect(
            lambda: self.extract_to_clipboard(invert=True, include_line_numbers=False)
        )
        self.extract_btn.setMenu(self.extract_menu)
        layout.addWidget(self.extract_btn)

        self.close_btn = QPushButton("✕", self)
        self.close_btn.setObjectName("PaneFindCloseBtn")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Close Find bar (Esc)")
        self.close_btn.setFixedWidth(26)
        self.close_btn.clicked.connect(self.close_bar)
        layout.addWidget(self.close_btn)

    def _resolve_targets(self) -> list[TargetPair]:
        if self._targets_provider is not None:
            return list(self._targets_provider())
        if self._editor is not None and self._highlight_controller is not None:
            return [(self._editor, self._highlight_controller)]
        return []

    def current_options(self) -> FindOptions:
        return FindOptions(
            query=self.search_input.text(),
            case_sensitive=self.case_btn.isChecked(),
            whole_word=self.whole_word_btn.isChecked(),
            use_regex=self.regex_btn.isChecked(),
        )

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.search_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                mods = event.modifiers()
                if mods & Qt.KeyboardModifier.ShiftModifier:
                    self.find_previous()
                else:
                    self.find_next()
                return True
            if key == Qt.Key.Key_Escape:
                self.close_bar()
                return True
        return super().eventFilter(obj, event)

    def open_bar(self, prefill: str | None = None) -> None:
        """Show the find bar, optionally pre-fill the query, and focus its input."""
        if prefill is not None:
            clean = prefill.replace("\u2029", "\n").splitlines()[0].strip() if prefill.strip() else ""
            if clean:
                self.search_input.blockSignals(True)
                self.search_input.setText(clean)
                self.search_input.blockSignals(False)
        self.setVisible(True)
        self.refresh_matches(reset_index=True)
        self.search_input.setFocus()
        self.search_input.selectAll()

    def close_bar(self) -> None:
        """Hide the find bar and clear Find highlights while keeping Smart Occurrence highlights."""
        targets = self._resolve_targets() or self._last_targets
        for _widget, controller in targets:
            try:
                controller.clear_find_highlights()
            except RuntimeError:
                pass
        self._match_entries = []
        self._active_index = -1
        self._last_error = None
        self.setVisible(False)
        if self._editor is not None:
            self._editor.setFocus()
        self.closed.emit()

    def _set_count_badge(self, text: str, status: str, tooltip: str = "") -> None:
        self.match_count_label.setText(text)
        self.match_count_label.setProperty("status", status)
        self.match_count_label.setToolTip(tooltip)
        style = self.match_count_label.style()
        if style is not None:
            style.unpolish(self.match_count_label)
            style.polish(self.match_count_label)

    def refresh_matches(self, *, reset_index: bool = False) -> int:
        """Recompute matches across target pane(s) and update ExtraSelection overlays."""
        targets = self._resolve_targets()
        self._last_targets = list(targets)
        options = self.current_options()

        if not options.query:
            self._match_entries = []
            self._active_index = -1
            self._last_error = None
            for _widget, controller in targets:
                controller.clear_find_highlights()
            self._set_count_badge("0 / 0", "empty", "")
            return 0

        entries: list[tuple[int, FindMatch]] = []
        error_msg: str | None = None
        for t_idx, (widget, _controller) in enumerate(targets):
            result = find_matches(widget.toPlainText(), options)
            if result.error is not None:
                error_msg = result.error
                break
            for match in result.matches:
                entries.append((t_idx, match))

        if error_msg is not None:
            self._match_entries = []
            self._active_index = -1
            self._last_error = error_msg
            for _widget, controller in targets:
                controller.clear_find_highlights()
            self._set_count_badge("Invalid regex", "error", f"Regex error: {error_msg}")
            return 0

        self._last_error = None
        self._match_entries = entries
        if not entries:
            self._active_index = -1
            for _widget, controller in targets:
                controller.clear_find_highlights()
            self._set_count_badge("0 / 0", "empty", "No matches found")
            return 0

        if reset_index or self._active_index < 0 or self._active_index >= len(entries):
            self._active_index = 0

        self._apply_highlights(targets, scroll_to_active=True)
        return len(entries)

    def _apply_highlights(
        self,
        targets: list[TargetPair],
        *,
        scroll_to_active: bool,
    ) -> None:
        spans_by_target: dict[int, list[tuple[int, int]]] = {}
        for t_idx, match in self._match_entries:
            spans_by_target.setdefault(t_idx, []).append((match.start, match.end))

        active_target_idx = -1
        active_span: tuple[int, int] | None = None
        if 0 <= self._active_index < len(self._match_entries):
            active_target_idx, active_match = self._match_entries[self._active_index]
            active_span = (active_match.start, active_match.end)

        for t_idx, (widget, controller) in enumerate(targets):
            spans = spans_by_target.get(t_idx, [])
            active = active_span if t_idx == active_target_idx else None
            if spans:
                controller.set_find_highlights(spans, active)
            else:
                controller.clear_find_highlights()

            if scroll_to_active and t_idx == active_target_idx and active is not None:
                doc_len = max(0, widget.document().characterCount() - 1)
                safe_start = max(0, min(active[0], doc_len))
                safe_end = max(safe_start, min(active[1], doc_len))
                cur = widget.textCursor()
                cur.setPosition(safe_start)
                cur.setPosition(safe_end, QTextCursor.MoveMode.KeepAnchor)
                widget.setTextCursor(cur)
                widget.ensureCursorVisible()
                if self._scroll_area is not None:
                    self._scroll_area.ensureWidgetVisible(widget, 16, 48)

        total = len(self._match_entries)
        display_idx = self._active_index + 1 if total > 0 else 0
        self._set_count_badge(f"{display_idx} / {total}", "ok", "")

    def find_next(self) -> bool:
        if not self._match_entries:
            self.refresh_matches(reset_index=True)
            return bool(self._match_entries)
        self._active_index = (self._active_index + 1) % len(self._match_entries)
        self._apply_highlights(self._resolve_targets(), scroll_to_active=True)
        return True

    def find_previous(self) -> bool:
        if not self._match_entries:
            self.refresh_matches(reset_index=True)
            return bool(self._match_entries)
        self._active_index = (self._active_index - 1) % len(self._match_entries)
        self._apply_highlights(self._resolve_targets(), scroll_to_active=True)
        return True

    def _get_extract_source_text(self) -> str:
        if self._extract_text_provider is not None:
            return self._extract_text_provider()
        if self._editor is not None:
            return self._editor.toPlainText()
        targets = self._resolve_targets()
        return "\n".join(w.toPlainText() for w, _c in targets)

    def extract_to_clipboard(
        self,
        *,
        invert: bool = False,
        include_line_numbers: bool = False,
    ) -> tuple[str, int]:
        """Extract matching or non-matching lines using current options and copy to clipboard."""
        options = self.current_options()
        if not options.query:
            self.status_message_requested.emit("Enter a search query before extracting lines.", 3000)
            return "", 0
        if self._last_error is not None:
            self.status_message_requested.emit(f"Cannot extract — invalid regex: {self._last_error}", 4000)
            return "", 0

        source_text = self._get_extract_source_text()
        extracted, count = extract_lines(
            source_text,
            options,
            invert=invert,
            include_line_numbers=include_line_numbers,
        )
        clipboard = QApplication.clipboard()
        if clipboard is not None and extracted:
            clipboard.setText(extracted)

        mode_label = (
            "non-matching"
            if invert
            else ("matching (numbered)" if include_line_numbers else "matching")
        )
        if count > 0:
            self.status_message_requested.emit(
                f"📋 Copied {count} {mode_label} line(s) to clipboard", 4000
            )
        else:
            self.status_message_requested.emit(
                f"No {mode_label} lines found to copy.", 3000
            )
        return extracted, count
