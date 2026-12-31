"""Non-focus-stealing bilingual EN/FR SynonymsPopup (Shift+F7) & EditorLanguageToolsController."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from guideit_master.core.spellcheck_engine import (
    SpellCheckMode,
    SpellErrorSpan,
    add_custom_dictionary_word,
    find_misspelled_spans,
    get_custom_dictionary_path,
    load_custom_dictionary,
    suggest_corrections,
)
from guideit_master.core.synonyms_engine import (
    BilingualSynonymsEngine,
    SynonymEntry,
)
from guideit_master.ui.explain_context_helper import (
    append_explain_action_to_menu,
    disable_standalone_explain_slot,
    get_explain_binding,
)
from guideit_master.ui.widgets.neon_fx_widgets import wrap_standard_context_menu
from guideit_master.ui.widgets.pane_power_tools import PaneHighlightController

_CONTEXT_MENU_QSS = """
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
QMenu::separator {
    height: 1px;
    background-color: rgba(148, 163, 184, 0.22);
    margin: 4px 8px;
}
"""


class SynonymsPopup(QFrame):
    """Non-focus-stealing ToolTip popup for bilingual EN/FR synonym replacement (Shift+F7)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint,
        )
        self.setObjectName("SynonymsPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(280)
        self.setMaximumHeight(280)
        self.setStyleSheet(
            """
            QFrame#SynonymsPopup {
                background-color: #0b1120;
                border: 1px solid #00f0ff;
                border-radius: 8px;
            }
            QPushButton#SynFilterPill {
                background-color: rgba(30, 41, 59, 0.80);
                color: #cbd5e1;
                border: 1px solid rgba(148, 163, 184, 0.25);
                border-radius: 8px;
                padding: 1px 8px;
                font-size: 10.5px;
                font-weight: 600;
            }
            QPushButton#SynFilterPill:checked {
                background-color: rgba(8, 51, 68, 0.92);
                border: 1px solid #00f0ff;
                color: #00f0ff;
            }
            QListWidget#SynList {
                background-color: rgba(15, 23, 42, 0.72);
                border: 1px solid rgba(148, 163, 184, 0.20);
                border-radius: 5px;
                outline: none;
            }
            QListWidget#SynList::item {
                padding: 4px 8px;
                border-radius: 4px;
                color: #f1f5f9;
                font-size: 12px;
            }
            QListWidget#SynList::item:selected {
                background-color: rgba(2, 132, 199, 0.85);
                color: #ffffff;
            }
            """
        )

        self._all_entries: list[SynonymEntry] = []
        self._active_filter: str = "all"
        self._on_selected: Callable[[str], None] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        self.header_label = QLabel("📚 Synonyms", self)
        self.header_label.setStyleSheet(
            "color: #67e8f9; font-size: 12px; font-weight: 700; background: transparent;"
        )
        lay.addWidget(self.header_label)

        pill_row = QHBoxLayout()
        pill_row.setSpacing(4)
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        for key, label in (("all", "All"), ("en", "EN"), ("fr", "FR")):
            btn = QPushButton(label, self)
            btn.setObjectName("SynFilterPill")
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self.set_filter(k))
            self._filter_group.addButton(btn)
            self.filter_buttons[key] = btn
            pill_row.addWidget(btn)
        pill_row.addStretch(1)
        lay.addLayout(pill_row)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("SynList")
        self.list_widget.itemClicked.connect(lambda _it: self.accept_current())
        lay.addWidget(self.list_widget, 1)

        hint = QLabel("↑/↓ navigate · Enter/Tab replace · Esc close", self)
        hint.setStyleSheet("color: #64748b; font-size: 10px; background: transparent;")
        lay.addWidget(hint)

    def set_filter(self, lang_filter: str) -> None:
        self._active_filter = lang_filter if lang_filter in ("all", "en", "fr") else "all"
        btn = self.filter_buttons.get(self._active_filter)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self._populate_list()

    def _populate_list(self) -> None:
        self.list_widget.clear()
        for entry in self._all_entries:
            if self._active_filter != "all" and entry.lang != self._active_filter:
                continue
            item = QListWidgetItem(f"[{entry.lang.upper()}]  {entry.word}")
            item.setData(Qt.ItemDataRole.UserRole, entry.word)
            self.list_widget.addItem(item)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def show_for_word(
        self,
        word: str,
        entries: list[SynonymEntry],
        anchor_global: QPoint,
        bounds_widget: QWidget | None,
        on_selected: Callable[[str], None],
    ) -> None:
        self._all_entries = list(entries)
        self._on_selected = on_selected
        self.header_label.setText(f"📚 Synonyms: {word}")
        self.set_filter("all")

        h = min(280, max(130, 86 + self.list_widget.count() * 26))
        self.resize(self.width(), h)

        x = anchor_global.x()
        y = anchor_global.y() + 6
        if bounds_widget is not None:
            top_left = bounds_widget.mapToGlobal(QPoint(0, 0))
            bounds = QRect(top_left, bounds_widget.size())
        else:
            screen = QApplication.primaryScreen()
            bounds = screen.availableGeometry() if screen is not None else QRect(0, 0, 1280, 720)

        if x + self.width() > bounds.right() - 8:
            x = max(bounds.left() + 8, bounds.right() - self.width() - 8)
        if y + self.height() > bounds.bottom() - 8:
            y = max(bounds.top() + 8, anchor_global.y() - self.height() - 24)
        self.move(max(bounds.left() + 4, x), max(bounds.top() + 4, y))
        self.show()
        self.raise_()

    def move_selection(self, delta: int) -> None:
        count = self.list_widget.count()
        if count <= 0:
            return
        cur = self.list_widget.currentRow()
        nxt = (cur + delta) % count
        self.list_widget.setCurrentRow(nxt)

    def accept_current(self) -> bool:
        item = self.list_widget.currentItem()
        if item is None or self._on_selected is None:
            self.dismiss()
            return False
        word = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        cb = self._on_selected
        self.dismiss()
        if word:
            cb(word)
            return True
        return False

    def dismiss(self) -> None:
        self._on_selected = None
        self.hide()


class EditorLanguageToolsController(QObject):
    """Attaches debounced EN/FR spell-check and Shift+F7 synonyms strictly to editable panes."""

    status_message_requested = Signal(str, int)

    def __init__(
        self,
        *,
        enabled: bool = True,
        mode: SpellCheckMode = "bilingual",
        dictionary_path: Path | None = None,
        synonyms_engine: BilingualSynonymsEngine | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._enabled = bool(enabled)
        self._mode: SpellCheckMode = mode if mode in ("bilingual", "en", "fr") else "bilingual"
        self._dictionary_path = dictionary_path
        self._custom_words: frozenset[str] = load_custom_dictionary(self._resolved_dict_path())
        self._session_ignored: set[str] = set()
        self._synonyms_engine = (
            synonyms_engine if synonyms_engine is not None else BilingualSynonymsEngine()
        )
        self._editors: list[tuple[QPlainTextEdit, PaneHighlightController]] = []
        self._error_spans_by_editor: dict[int, list[SpellErrorSpan]] = {}
        self._pending_editors: set[int] = set()
        self._shortcuts: list[QShortcut] = []
        self._active_popup_editor: QPlainTextEdit | None = None
        self._active_replace_span: tuple[int, int] | None = None

        self.synonyms_popup = SynonymsPopup(parent=parent)

        self._scan_timer = QTimer(self)
        self._scan_timer.setSingleShot(True)
        self._scan_timer.setInterval(400)
        self._scan_timer.timeout.connect(self._flush_pending_scans)

    def _resolved_dict_path(self) -> Path:
        return (
            self._dictionary_path.resolve()
            if self._dictionary_path is not None
            else get_custom_dictionary_path()
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def mode(self) -> SpellCheckMode:
        return self._mode

    @property
    def custom_words(self) -> frozenset[str]:
        return self._custom_words

    def error_spans_for(self, editor: QPlainTextEdit) -> list[SpellErrorSpan]:
        return list(self._error_spans_by_editor.get(id(editor), ()))

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._scan_timer.stop()
            self._pending_editors.clear()
            for editor, ctrl in self._editors:
                self._error_spans_by_editor[id(editor)] = []
                ctrl.clear_spell_highlights()
        else:
            self.scan_now()

    def set_mode(self, mode: SpellCheckMode) -> None:
        if mode not in ("bilingual", "en", "fr"):
            mode = "bilingual"
        self._mode = mode
        if self._enabled:
            self.scan_now()

    def attach_editor(
        self,
        editor: QPlainTextEdit,
        highlight_controller: PaneHighlightController,
    ) -> None:
        if any(e is editor for e, _c in self._editors):
            return
        self._editors.append((editor, highlight_controller))
        self._error_spans_by_editor[id(editor)] = []

        disable_standalone_explain_slot(editor)
        editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        editor.customContextMenuRequested.connect(
            lambda pos, ed=editor: self._show_context_menu(ed, pos)
        )
        editor.textChanged.connect(lambda ed=editor: self._schedule_scan(ed))
        editor.installEventFilter(self)

        sc = QShortcut(QKeySequence("Shift+F7"), editor)
        sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc.activated.connect(lambda ed=editor: self.trigger_synonyms_popup(ed))
        self._shortcuts.append(sc)

        if self._enabled:
            self._schedule_scan(editor)

    def _schedule_scan(self, editor: QPlainTextEdit) -> None:
        if not self._enabled:
            return
        self._pending_editors.add(id(editor))
        self._scan_timer.start()

    def _flush_pending_scans(self) -> None:
        pending = set(self._pending_editors)
        self._pending_editors.clear()
        for editor, ctrl in self._editors:
            if id(editor) in pending:
                self._scan_single(editor, ctrl)

    def scan_now(self, editor: QPlainTextEdit | None = None) -> None:
        """Synchronously run spell-check scan without touching document().isModified()."""
        self._scan_timer.stop()
        if not self._enabled:
            return
        for ed, ctrl in self._editors:
            if editor is None or ed is editor:
                self._scan_single(ed, ctrl)

    def _scan_single(
        self,
        editor: QPlainTextEdit,
        ctrl: PaneHighlightController,
    ) -> None:
        if editor.isReadOnly():
            self._error_spans_by_editor[id(editor)] = []
            ctrl.clear_spell_highlights()
            return
        text = editor.toPlainText()
        errors = find_misspelled_spans(
            text,
            mode=self._mode,
            custom_words=self._custom_words,
            session_ignored=frozenset(self._session_ignored),
        )
        self._error_spans_by_editor[id(editor)] = errors
        ctrl.set_spell_highlights([(err.start, err.end) for err in errors])

    def replace_span_single_undo(
        self,
        editor: QPlainTextEdit,
        start: int,
        end: int,
        replacement: str,
    ) -> None:
        """Replace [start, end) inside one QTextCursor edit block so Ctrl+Z reverts in 1 step."""
        doc_len = max(0, editor.document().characterCount() - 1)
        safe_start = max(0, min(start, doc_len))
        safe_end = max(safe_start, min(end, doc_len))
        cur = editor.textCursor()
        cur.beginEditBlock()
        cur.setPosition(safe_start)
        cur.setPosition(safe_end, QTextCursor.MoveMode.KeepAnchor)
        cur.insertText(replacement)
        cur.endEditBlock()
        editor.setTextCursor(cur)
        self.scan_now(editor)

    def add_to_custom_dictionary(self, word: str) -> None:
        clean = (word or "").strip().lower()
        if not clean:
            return
        self._custom_words = add_custom_dictionary_word(clean, self._resolved_dict_path())
        self.status_message_requested.emit(f"➕ Added '{clean}' to custom dictionary", 3000)
        self.scan_now()

    def ignore_for_session(self, word: str) -> None:
        clean = (word or "").strip().lower()
        if not clean:
            return
        self._session_ignored.add(clean)
        self.status_message_requested.emit(f"🙈 Ignored '{clean}' for this session", 2500)
        self.scan_now()

    def _find_error_at_offset(
        self,
        editor: QPlainTextEdit,
        offset: int,
    ) -> SpellErrorSpan | None:
        for err in self._error_spans_by_editor.get(id(editor), ()):
            if err.start <= offset <= err.end:
                return err
        return None

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if self.synonyms_popup.isVisible() and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self.synonyms_popup.move_selection(1)
                return True
            if key == Qt.Key.Key_Up:
                self.synonyms_popup.move_selection(-1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
                self.synonyms_popup.accept_current()
                return True
            if key == Qt.Key.Key_Escape:
                self.synonyms_popup.dismiss()
                return True
        return super().eventFilter(obj, event)

    def trigger_synonyms_popup(self, editor: QPlainTextEdit | None = None) -> bool:
        """Open the non-focus-stealing bilingual SynonymsPopup for the word at cursor."""
        target_editor = editor
        if target_editor is None:
            focus = QApplication.focusWidget()
            target_editor = next((ed for ed, _c in self._editors if ed is focus), None)
        if target_editor is None and self._editors:
            target_editor = self._editors[0][0]
        if target_editor is None or target_editor.isReadOnly():
            return False

        text = target_editor.toPlainText()
        offset = target_editor.textCursor().position()
        target = self._synonyms_engine.extract_target(text, offset)
        if target is None:
            self.status_message_requested.emit("Place cursor on a prose word for synonyms.", 2500)
            return False

        start, end, root_word, _prefix = target
        entries = self._synonyms_engine.lookup_synonyms(
            root_word,
            preferred_lang=self._mode,
            max_results=10,
        )
        if not entries:
            self.status_message_requested.emit(f"No synonyms found for '{root_word}'.", 2500)
            return False

        self._active_popup_editor = target_editor
        self._active_replace_span = (start, end)
        anchor = target_editor.viewport().mapToGlobal(target_editor.cursorRect().bottomLeft())
        bounds = target_editor.window()
        self.synonyms_popup.show_for_word(
            root_word,
            entries,
            anchor,
            bounds,
            lambda chosen, ed=target_editor, s=start, e=end: self.replace_span_single_undo(
                ed, s, e, chosen
            ),
        )
        return True

    def build_context_menu(
        self,
        editor: QPlainTextEdit,
        local_pos: QPoint | None = None,
    ) -> QMenu:
        """Extend standard context menu with spell corrections, synonyms, and Explain."""
        menu = wrap_standard_context_menu(editor)

        if local_pos is not None:
            cursor = editor.cursorForPosition(local_pos)
            offset = cursor.position()
        else:
            offset = editor.textCursor().position()

        first_action = menu.actions()[0] if menu.actions() else None
        inserted_spell = False

        if self._enabled and not editor.isReadOnly():
            err = self._find_error_at_offset(editor, offset)
            if err is not None:
                suggestions = suggest_corrections(err.word, mode=self._mode, limit=5)
                if suggestions:
                    for sugg in suggestions:
                        act = menu.addAction(sugg)
                        act.setData(("spell_replace", sugg))
                        act.triggered.connect(
                            lambda _c=False, ed=editor, s=err.start, e=err.end, r=sugg: (
                                self.replace_span_single_undo(ed, s, e, r)
                            )
                        )
                        if first_action is not None:
                            menu.removeAction(act)
                            menu.insertAction(first_action, act)
                add_act = menu.addAction(f"➕ Add '{err.word}' to Custom Dictionary")
                add_act.setData("add_custom_dict")
                add_act.triggered.connect(
                    lambda _c=False, w=err.word: self.add_to_custom_dictionary(w)
                )
                ign_act = menu.addAction(f"🙈 Ignore '{err.word}' (Session)")
                ign_act.setData("ignore_session")
                ign_act.triggered.connect(
                    lambda _c=False, w=err.word: self.ignore_for_session(w)
                )
                if first_action is not None:
                    for act in (add_act, ign_act):
                        menu.removeAction(act)
                        menu.insertAction(first_action, act)
                    menu.insertSeparator(first_action)
                inserted_spell = True

        # Synonyms submenu for non-code prose words
        if not editor.isReadOnly():
            target = self._synonyms_engine.extract_target(editor.toPlainText(), offset)
            if target is not None:
                start, end, root_word, _prefix = target
                entries = self._synonyms_engine.lookup_synonyms(
                    root_word,
                    preferred_lang=self._mode,
                    max_results=10,
                )
                if entries:
                    if not inserted_spell and menu.actions() and not menu.actions()[-1].isSeparator():
                        menu.addSeparator()
                    syn_menu = menu.addMenu(f'📚 Synonyms ("{root_word}")')
                    syn_menu.setObjectName("SynonymsContextMenu")
                    for entry in entries:
                        act = syn_menu.addAction(f"[{entry.lang.upper()}] {entry.word}")
                        act.setData(("synonym_replace", entry.word))
                        act.triggered.connect(
                            lambda _c=False, ed=editor, s=start, e=end, r=entry.word: (
                                self.replace_span_single_undo(ed, s, e, r)
                            )
                        )

        explain_binding = get_explain_binding(editor)
        if explain_binding is not None:
            append_explain_action_to_menu(
                menu,
                editor,
                explain_binding.source_pane,
                explain_binding.on_explain_requested,
                local_pos=local_pos,
            )

        return menu

    def _show_context_menu(self, editor: QPlainTextEdit, local_pos: QPoint) -> None:
        menu = self.build_context_menu(editor, local_pos)
        try:
            menu.exec(editor.mapToGlobal(local_pos))
        finally:
            menu.deleteLater()
