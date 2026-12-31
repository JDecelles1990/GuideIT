"""Dark cyber-aurora side-by-side Split-View Diff dialog (Ctrl+Alt+Shift+D)."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from guideit_master.core.split_diff_engine import (
    AlignedDiffRow,
    SplitDiffResult,
    build_unified_diff,
    compute_split_diff,
)
from guideit_master.ui.widgets.pane_power_tools import attach_line_number_gutter

_LINE_INSERT_BG = QColor(16, 185, 129, 44)
_LINE_DELETE_BG = QColor(239, 68, 68, 48)
_LINE_REPLACE_LEFT_BG = QColor(245, 158, 11, 36)
_LINE_REPLACE_RIGHT_BG = QColor(0, 240, 255, 34)
_LINE_EMPTY_BG = QColor(30, 41, 59, 60)

_INLINE_DELETE_BG = QColor(239, 68, 68, 118)
_INLINE_INSERT_BG = QColor(16, 185, 129, 118)
_INLINE_REPLACE_LEFT_BG = QColor(245, 158, 11, 115)
_INLINE_REPLACE_RIGHT_BG = QColor(0, 240, 255, 108)


class SplitDiffDialog(QDialog):
    """Read-only synchronized side-by-side diff viewer with inline character highlights."""

    def __init__(
        self,
        *,
        left_text: str,
        right_text: str,
        left_label: str = "Bundled Baseline",
        right_label: str = "Local Override / Draft",
        baseline_choices: Sequence[tuple[str, str]] | None = None,
        initial_baseline_index: int = 0,
        window_title: str = "Split-View Diff — GuideIT Master",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._left_text = left_text
        self._right_text = right_text
        self._left_label = left_label
        self._right_label = right_label
        self._baseline_choices = list(baseline_choices) if baseline_choices else []
        self._syncing_scroll = False
        self._current_hunk_idx = -1
        self._result: SplitDiffResult = compute_split_diff(left_text, right_text)

        self.setObjectName("SplitDiffDialog")
        self.setWindowTitle(window_title)
        self.resize(1040, 620)
        self.setMinimumSize(780, 440)
        self.setMaximumHeight(680)
        self.setModal(True)
        self.setStyleSheet(
            """
            QDialog#SplitDiffDialog {
                background-color: #0b1120;
                border: 1px solid rgba(0, 240, 255, 0.36);
            }
            QFrame#DiffControlBar {
                background-color: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
            }
            QLabel#DiffPaneBadgeLeft {
                background-color: rgba(127, 29, 29, 0.55);
                color: #fecaca;
                border: 1px solid #ef4444;
                border-radius: 5px;
                padding: 3px 8px;
                font-size: 11px;
                font-weight: 700;
            }
            QLabel#DiffPaneBadgeRight {
                background-color: rgba(6, 78, 59, 0.55);
                color: #a7f3d0;
                border: 1px solid #10b981;
                border-radius: 5px;
                padding: 3px 8px;
                font-size: 11px;
                font-weight: 700;
            }
            QLabel#DiffDeltaPill {
                background-color: rgba(30, 41, 59, 0.85);
                color: #67e8f9;
                border: 1px solid rgba(0, 240, 255, 0.45);
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 11px;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-weight: 700;
            }
            QPushButton#DiffToggleBtn:checked {
                background-color: rgba(8, 51, 68, 0.92);
                border: 1px solid #00f0ff;
                color: #00f0ff;
            }
            QPlainTextEdit#DiffPaneEdit {
                background-color: #060b16;
                color: #e2e8f0;
                border: 1px solid rgba(148, 163, 184, 0.22);
                border-radius: 6px;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 12px;
            }
            """
        )

        self._build_ui(initial_baseline_index)
        self.recompute_diff()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(1040, 620)

    @property
    def diff_result(self) -> SplitDiffResult:
        return self._result

    @property
    def current_hunk_index(self) -> int:
        return self._current_hunk_idx

    def _build_ui(self, initial_baseline_index: int) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Control bar
        ctrl_bar = QFrame(self)
        ctrl_bar.setObjectName("DiffControlBar")
        ctrl_lay = QVBoxLayout(ctrl_bar)
        ctrl_lay.setContentsMargins(10, 8, 10, 8)
        ctrl_lay.setSpacing(6)

        row_top = QHBoxLayout()
        row_top.setSpacing(8)

        if self._baseline_choices:
            pick_lbl = QLabel("Compare against:", ctrl_bar)
            pick_lbl.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
            row_top.addWidget(pick_lbl)
            self.baseline_combo = QComboBox(ctrl_bar)
            for label, _content in self._baseline_choices:
                self.baseline_combo.addItem(label)
            safe_idx = max(0, min(initial_baseline_index, len(self._baseline_choices) - 1))
            self.baseline_combo.setCurrentIndex(safe_idx)
            self._left_label, self._left_text = self._baseline_choices[safe_idx]
            self.baseline_combo.currentIndexChanged.connect(self._on_baseline_choice_changed)
            row_top.addWidget(self.baseline_combo, 1)
        else:
            self.baseline_combo = None

        self.delta_pill = QLabel("", ctrl_bar)
        self.delta_pill.setObjectName("DiffDeltaPill")
        row_top.addWidget(self.delta_pill)
        row_top.addStretch(1)

        self.prev_hunk_btn = QPushButton("▲ Prev Hunk", ctrl_bar)
        self.prev_hunk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.prev_hunk_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self.prev_hunk_btn.clicked.connect(self.jump_prev_hunk)
        row_top.addWidget(self.prev_hunk_btn)

        self.next_hunk_btn = QPushButton("▼ Next Hunk", ctrl_bar)
        self.next_hunk_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.next_hunk_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self.next_hunk_btn.clicked.connect(self.jump_next_hunk)
        row_top.addWidget(self.next_hunk_btn)

        self.ignore_ws_btn = QPushButton("Space", ctrl_bar)
        self.ignore_ws_btn.setObjectName("DiffToggleBtn")
        self.ignore_ws_btn.setCheckable(True)
        self.ignore_ws_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ignore_ws_btn.setToolTip("Ignore whitespace differences")
        self.ignore_ws_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self.ignore_ws_btn.toggled.connect(lambda _c: self.recompute_diff())
        row_top.addWidget(self.ignore_ws_btn)

        self.ignore_case_btn = QPushButton("Aa", ctrl_bar)
        self.ignore_case_btn.setObjectName("DiffToggleBtn")
        self.ignore_case_btn.setCheckable(True)
        self.ignore_case_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ignore_case_btn.setToolTip("Ignore case differences")
        self.ignore_case_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self.ignore_case_btn.toggled.connect(lambda _c: self.recompute_diff())
        row_top.addWidget(self.ignore_case_btn)

        self.sync_scroll_btn = QPushButton("⇅ Sync Scroll", ctrl_bar)
        self.sync_scroll_btn.setObjectName("DiffToggleBtn")
        self.sync_scroll_btn.setCheckable(True)
        self.sync_scroll_btn.setChecked(True)
        self.sync_scroll_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sync_scroll_btn.setToolTip("Synchronize vertical & horizontal scrollbars")
        self.sync_scroll_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        row_top.addWidget(self.sync_scroll_btn)

        self.copy_unified_btn = QPushButton("📋 Copy Unified Diff", ctrl_bar)
        self.copy_unified_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_unified_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        self.copy_unified_btn.clicked.connect(self.copy_unified_diff)
        row_top.addWidget(self.copy_unified_btn)

        ctrl_lay.addLayout(row_top)

        badges_row = QHBoxLayout()
        badges_row.setSpacing(8)
        self.left_badge = QLabel(self._left_label, ctrl_bar)
        self.left_badge.setObjectName("DiffPaneBadgeLeft")
        badges_row.addWidget(self.left_badge, 1)
        self.right_badge = QLabel(self._right_label, ctrl_bar)
        self.right_badge.setObjectName("DiffPaneBadgeRight")
        badges_row.addWidget(self.right_badge, 1)
        ctrl_lay.addLayout(badges_row)

        root.addWidget(ctrl_bar)

        # Side-by-side read-only synchronized editors
        mono = QFont("Consolas", 10)
        mono.setStyleHint(QFont.StyleHint.Monospace)

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)

        self.left_edit = QPlainTextEdit(self.splitter)
        self.left_edit.setObjectName("DiffPaneEdit")
        self.left_edit.setReadOnly(True)
        self.left_edit.setFont(mono)
        self.left_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.left_gutter = attach_line_number_gutter(self.left_edit)

        self.right_edit = QPlainTextEdit(self.splitter)
        self.right_edit.setObjectName("DiffPaneEdit")
        self.right_edit.setReadOnly(True)
        self.right_edit.setFont(mono)
        self.right_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.right_gutter = attach_line_number_gutter(self.right_edit)

        self.splitter.addWidget(self.left_edit)
        self.splitter.addWidget(self.right_edit)
        self.splitter.setSizes([500, 500])
        root.addWidget(self.splitter, 1)

        # Loop-guarded synchronized scrolling
        self.left_edit.verticalScrollBar().valueChanged.connect(
            lambda val: self._sync_scroll("v", self.right_edit, val)
        )
        self.right_edit.verticalScrollBar().valueChanged.connect(
            lambda val: self._sync_scroll("v", self.left_edit, val)
        )
        self.left_edit.horizontalScrollBar().valueChanged.connect(
            lambda val: self._sync_scroll("h", self.right_edit, val)
        )
        self.right_edit.horizontalScrollBar().valueChanged.connect(
            lambda val: self._sync_scroll("h", self.left_edit, val)
        )

        footer = QHBoxLayout()
        self.status_label = QLabel("", self)
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        footer.addWidget(self.status_label, 1)
        close_btn = QPushButton("Close", self)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def _on_baseline_choice_changed(self, index: int) -> None:
        if 0 <= index < len(self._baseline_choices):
            self._left_label, self._left_text = self._baseline_choices[index]
            self.left_badge.setText(self._left_label)
            self.recompute_diff()

    def _sync_scroll(self, axis: str, target: QPlainTextEdit, value: int) -> None:
        if self._syncing_scroll or not self.sync_scroll_btn.isChecked():
            return
        self._syncing_scroll = True
        try:
            bar = target.verticalScrollBar() if axis == "v" else target.horizontalScrollBar()
            if bar.value() != value:
                bar.setValue(value)
        finally:
            self._syncing_scroll = False

    def recompute_diff(self) -> SplitDiffResult:
        """Recompute aligned rows and apply non-destructive ExtraSelection highlights."""
        self._result = compute_split_diff(
            self._left_text,
            self._right_text,
            ignore_whitespace=self.ignore_ws_btn.isChecked(),
            ignore_case=self.ignore_case_btn.isChecked(),
        )
        rows = self._result.rows
        summary = self._result.summary

        left_lines = [r.left_text for r in rows]
        right_lines = [r.right_text for r in rows]
        self.left_edit.setPlainText("\n".join(left_lines))
        self.right_edit.setPlainText("\n".join(right_lines))

        self._apply_diff_highlights(rows)

        if self._result.is_identical:
            self.delta_pill.setText("✓ Identical")
        else:
            self.delta_pill.setText(
                f"+{summary.added_lines} added · -{summary.removed_lines} removed · ~{summary.changed_lines} changed"
            )

        has_hunks = bool(summary.hunk_row_indices)
        self.prev_hunk_btn.setEnabled(has_hunks)
        self.next_hunk_btn.setEnabled(has_hunks)
        self._current_hunk_idx = 0 if has_hunks else -1
        if has_hunks:
            self.status_label.setText(f"{len(summary.hunk_row_indices)} hunk(s) found")
        else:
            self.status_label.setText("No differences detected")
        return self._result

    def _apply_diff_highlights(self, rows: tuple[AlignedDiffRow, ...]) -> None:
        left_selections: list[QTextEdit.ExtraSelection] = []
        right_selections: list[QTextEdit.ExtraSelection] = []

        left_doc = self.left_edit.document()
        right_doc = self.right_edit.document()

        for row_idx, row in enumerate(rows):
            if row.kind == "equal":
                continue

            l_block = left_doc.findBlockByNumber(row_idx)
            r_block = right_doc.findBlockByNumber(row_idx)

            if row.kind == "delete":
                if l_block.isValid():
                    left_selections.append(self._full_line_sel(self.left_edit, l_block.position(), _LINE_DELETE_BG))
                if r_block.isValid():
                    right_selections.append(self._full_line_sel(self.right_edit, r_block.position(), _LINE_EMPTY_BG))
            elif row.kind == "insert":
                if l_block.isValid():
                    left_selections.append(self._full_line_sel(self.left_edit, l_block.position(), _LINE_EMPTY_BG))
                if r_block.isValid():
                    right_selections.append(self._full_line_sel(self.right_edit, r_block.position(), _LINE_INSERT_BG))
            elif row.kind == "replace":
                if l_block.isValid():
                    base_pos = l_block.position()
                    left_selections.append(self._full_line_sel(self.left_edit, base_pos, _LINE_REPLACE_LEFT_BG))
                    for sp in row.left_spans:
                        bg = _INLINE_DELETE_BG if sp.kind == "delete" else _INLINE_REPLACE_LEFT_BG
                        left_selections.append(
                            self._span_sel(self.left_edit, base_pos + sp.start, base_pos + sp.end, bg)
                        )
                if r_block.isValid():
                    base_pos = r_block.position()
                    right_selections.append(self._full_line_sel(self.right_edit, base_pos, _LINE_REPLACE_RIGHT_BG))
                    for sp in row.right_spans:
                        bg = _INLINE_INSERT_BG if sp.kind == "insert" else _INLINE_REPLACE_RIGHT_BG
                        right_selections.append(
                            self._span_sel(self.right_edit, base_pos + sp.start, base_pos + sp.end, bg)
                        )

        self.left_edit.setExtraSelections(left_selections)
        self.right_edit.setExtraSelections(right_selections)

    def _full_line_sel(
        self,
        editor: QPlainTextEdit,
        pos: int,
        color: QColor,
    ) -> QTextEdit.ExtraSelection:
        sel = QTextEdit.ExtraSelection()
        cur = editor.textCursor()
        cur.setPosition(pos)
        sel.cursor = cur
        fmt = QTextCharFormat()
        fmt.setBackground(color)
        fmt.setProperty(QTextCharFormat.Property.FullWidthSelection, True)
        sel.format = fmt
        return sel

    def _span_sel(
        self,
        editor: QPlainTextEdit,
        start: int,
        end: int,
        color: QColor,
    ) -> QTextEdit.ExtraSelection:
        doc_len = max(0, editor.document().characterCount() - 1)
        s = max(0, min(start, doc_len))
        e = max(s, min(end, doc_len))
        sel = QTextEdit.ExtraSelection()
        cur = editor.textCursor()
        cur.setPosition(s)
        cur.setPosition(e, QTextCursor.MoveMode.KeepAnchor)
        sel.cursor = cur
        fmt = QTextCharFormat()
        fmt.setBackground(color)
        sel.format = fmt
        return sel

    def _scroll_to_row(self, row_idx: int) -> None:
        l_block = self.left_edit.document().findBlockByNumber(row_idx)
        r_block = self.right_edit.document().findBlockByNumber(row_idx)
        if l_block.isValid():
            cur = self.left_edit.textCursor()
            cur.setPosition(l_block.position())
            self.left_edit.setTextCursor(cur)
            self.left_edit.centerCursor()
        if r_block.isValid():
            cur = self.right_edit.textCursor()
            cur.setPosition(r_block.position())
            self.right_edit.setTextCursor(cur)
            self.right_edit.centerCursor()

    def jump_next_hunk(self) -> int:
        hunks = self._result.summary.hunk_row_indices
        if not hunks:
            return -1
        self._current_hunk_idx = (self._current_hunk_idx + 1) % len(hunks)
        row_idx = hunks[self._current_hunk_idx]
        self._scroll_to_row(row_idx)
        self.status_label.setText(f"Hunk {self._current_hunk_idx + 1} / {len(hunks)} (row {row_idx + 1})")
        return row_idx

    def jump_prev_hunk(self) -> int:
        hunks = self._result.summary.hunk_row_indices
        if not hunks:
            return -1
        self._current_hunk_idx = (self._current_hunk_idx - 1) % len(hunks)
        row_idx = hunks[self._current_hunk_idx]
        self._scroll_to_row(row_idx)
        self.status_label.setText(f"Hunk {self._current_hunk_idx + 1} / {len(hunks)} (row {row_idx + 1})")
        return row_idx

    def copy_unified_diff(self) -> str:
        text = build_unified_diff(
            self._left_text,
            self._right_text,
            left_label=self._left_label,
            right_label=self._right_label,
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        self.status_label.setText("📋 Copied unified diff to clipboard")
        return text
