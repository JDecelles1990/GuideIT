"""Shared reusable SkillActionBar and SkillEditorDialog with version history & diff.

Lives in ``guideit_master.ui`` so both ``guideit.ui`` and ``psstore.ui`` can import
it without any cross-module UI imports. Contains zero forbidden imports
(no sqlite3, subprocess, or hashlib).
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from guideit_master.services.skill_document_service import (
    SkillDocumentService,
    SkillVersionEntry,
)


def _copy_text_to_clipboard(text: str) -> None:
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)


def _format_version_timestamp(iso_ts: str) -> str:
    return (iso_ts or "").replace("T", " ").replace("Z", " UTC").strip()


class SkillEditorDialog(QDialog):
    """Modal SKILL.md editor with immutable version history, preview, diff, and restore."""

    skill_saved = Signal(str)

    def __init__(
        self,
        skill_id: str,
        skill_service: SkillDocumentService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.skill_id = skill_id
        self.skill_service = skill_service
        self.spec = self.skill_service.get_spec(skill_id)
        self.was_modified = False
        self._loading = False
        self._dirty = False

        self.setWindowTitle(f"Edit {self.spec.display_name} & Version History")
        self.setMinimumSize(960, 620)
        self.resize(1080, 700)
        self._build_ui()
        self._reload_state(load_editor=True)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel(f"📄 {self.spec.display_name}", self)
        title.setStyleSheet(
            "font-size: 16px; font-weight: 700; color: #f8fafc; background: transparent;"
        )
        header.addWidget(title)

        self.state_badge = QLabel("Bundled Default", self)
        self.state_badge.setStyleSheet(
            "background-color: #1f2937; color: #94a3b8; border: 1px solid #334155; "
            "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
        )
        header.addWidget(self.state_badge)

        self.dirty_label = QLabel("● Unsaved", self)
        self.dirty_label.setStyleSheet(
            "color: #fbbf24; font-size: 11px; font-weight: 700; background: transparent;"
        )
        self.dirty_label.setVisible(False)
        header.addWidget(self.dirty_label)
        header.addStretch(1)
        root.addLayout(header)

        desc = QLabel(self.spec.description, self)
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #94a3b8; font-size: 11.5px; background: transparent;")
        root.addWidget(desc)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        # Left pane: active editor
        left_frame = QFrame(splitter)
        left_layout = QVBoxLayout(left_frame)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(8)

        note_row = QHBoxLayout()
        note_lbl = QLabel("Version note:", left_frame)
        note_lbl.setStyleSheet("color: #cbd5e1; font-size: 11.5px; background: transparent;")
        note_row.addWidget(note_lbl)

        self.note_input = QLineEdit(left_frame)
        self.note_input.setPlaceholderText("Optional summary (e.g., Added fr-CA tone rules)...")
        note_row.addWidget(self.note_input, 1)
        left_layout.addLayout(note_row)

        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)

        self.editor = QPlainTextEdit(left_frame)
        self.editor.setFont(mono_font)
        self.editor.setPlaceholderText("Enter SKILL.md Markdown instructions...")
        self.editor.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #e2e8f0; "
            "border: 1px solid #334155; border-radius: 6px; padding: 8px; }"
        )
        self.editor.textChanged.connect(self._on_editor_changed)
        left_layout.addWidget(self.editor, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.save_btn = QPushButton("💾 Save New Version", left_frame)
        self.save_btn.setObjectName("SuccessButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(self._on_save_clicked)
        btn_row.addWidget(self.save_btn)

        self.copy_btn = QPushButton("📋 Copy", left_frame)
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.clicked.connect(self._on_copy_clicked)
        btn_row.addWidget(self.copy_btn)

        self.download_btn = QPushButton("⬇ Download", left_frame)
        self.download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_btn.clicked.connect(self._on_download_clicked)
        btn_row.addWidget(self.download_btn)

        self.revert_btn = QPushButton("↩ Revert to Bundled", left_frame)
        self.revert_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.revert_btn.clicked.connect(self._on_revert_clicked)
        btn_row.addWidget(self.revert_btn)

        btn_row.addStretch(1)

        self.close_btn = QPushButton("Close", left_frame)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.close_btn)
        left_layout.addLayout(btn_row)

        # Right pane: version history + preview / diff
        right_frame = QFrame(splitter)
        right_layout = QVBoxLayout(right_frame)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)

        hist_lbl = QLabel("VERSION HISTORY", right_frame)
        hist_lbl.setStyleSheet(
            "color: #38bdf8; font-size: 11px; font-weight: 700; letter-spacing: 0.6px; "
            "background: transparent;"
        )
        right_layout.addWidget(hist_lbl)

        self.history_list = QListWidget(right_frame)
        self.history_list.setMaximumHeight(190)
        self.history_list.setStyleSheet(
            "QListWidget { background-color: #0b1120; border: 1px solid #334155; "
            "border-radius: 6px; color: #e2e8f0; }"
        )
        self.history_list.currentItemChanged.connect(self._on_history_selection_changed)
        right_layout.addWidget(self.history_list)

        self.preview_tabs = QTabWidget(right_frame)
        self.preview_edit = QPlainTextEdit(self.preview_tabs)
        self.preview_edit.setFont(mono_font)
        self.preview_edit.setReadOnly(True)
        self.preview_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #cbd5e1; "
            "border: 1px solid #334155; border-radius: 4px; padding: 6px; }"
        )
        self.preview_tabs.addTab(self.preview_edit, "Preview")

        self.diff_edit = QPlainTextEdit(self.preview_tabs)
        self.diff_edit.setFont(mono_font)
        self.diff_edit.setReadOnly(True)
        self.diff_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #cbd5e1; "
            "border: 1px solid #334155; border-radius: 4px; padding: 6px; }"
        )
        self.preview_tabs.addTab(self.diff_edit, "Diff vs Active")
        right_layout.addWidget(self.preview_tabs, 1)

        self.restore_btn = QPushButton("↺ Restore Selected Version", right_frame)
        self.restore_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.restore_btn.setEnabled(False)
        self.restore_btn.clicked.connect(self._on_restore_clicked)
        right_layout.addWidget(self.restore_btn)

        splitter.addWidget(left_frame)
        splitter.addWidget(right_frame)
        splitter.setSizes([600, 440])
        root.addWidget(splitter, 1)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = bool(dirty)
        self.dirty_label.setVisible(self._dirty)

    def _on_editor_changed(self) -> None:
        if not self._loading:
            self._set_dirty(True)

    def _reload_state(self, *, load_editor: bool) -> None:
        state = self.skill_service.get_state(self.skill_id)
        if state.is_customized:
            count = len(state.versions)
            self.state_badge.setText(
                f"Customized ({count} version{'s' if count != 1 else ''})"
            )
            self.state_badge.setStyleSheet(
                "background-color: #0c4a6e; color: #38bdf8; border: 1px solid #0284c7; "
                "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
            )
        else:
            self.state_badge.setText("Bundled Default")
            self.state_badge.setStyleSheet(
                "background-color: #1f2937; color: #94a3b8; border: 1px solid #334155; "
                "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
            )
        self.revert_btn.setEnabled(state.is_customized)

        if load_editor:
            self._loading = True
            try:
                self.editor.setPlainText(state.content)
                self._set_dirty(False)
            finally:
                self._loading = False

        self.history_list.blockSignals(True)
        try:
            self.history_list.clear()
            for entry in state.versions:
                label = (
                    f"{entry.version_id} · {_format_version_timestamp(entry.timestamp)} · "
                    f"{entry.note}"
                )
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, entry.version_id)
                item.setToolTip(f"{entry.filename} ({entry.size_bytes} bytes)")
                self.history_list.addItem(item)

            bundled_item = QListWidgetItem("Bundled Default (Read-Only)")
            bundled_item.setData(Qt.ItemDataRole.UserRole, "bundled")
            bundled_item.setToolTip("Original SKILL.md shipped with GuideIT Master")
            self.history_list.addItem(bundled_item)

            if self.history_list.count() > 0:
                self.history_list.setCurrentRow(0)
        finally:
            self.history_list.blockSignals(False)

        self._on_history_selection_changed(self.history_list.currentItem(), None)

    def _on_history_selection_changed(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        if current is None:
            self.preview_edit.clear()
            self.diff_edit.clear()
            self.restore_btn.setEnabled(False)
            return

        version_id = str(current.data(Qt.ItemDataRole.UserRole) or "")
        try:
            selected_text = self.skill_service.read_version(self.skill_id, version_id)
            active_text = self.skill_service.get_active_content(self.skill_id)
        except Exception as exc:
            self.preview_edit.setPlainText(f"Could not read version '{version_id}': {exc}")
            self.diff_edit.clear()
            self.restore_btn.setEnabled(False)
            return

        self.preview_edit.setPlainText(selected_text)
        self.diff_edit.setPlainText(
            self.skill_service.compute_diff(
                active_text,
                selected_text,
                from_label="Active",
                to_label=version_id,
            )
        )
        self.restore_btn.setEnabled(True)

    def _on_save_clicked(self) -> SkillVersionEntry | None:
        text = self.editor.toPlainText()
        if not text.strip():
            QMessageBox.warning(self, "Empty SKILL.md", "SKILL.md content cannot be empty.")
            return None
        note = self.note_input.text().strip()
        try:
            entry = self.skill_service.save_content(self.skill_id, text, note=note)
        except Exception as exc:
            QMessageBox.critical(self, "Save Failed", f"Could not save SKILL.md:\n{exc}")
            return None
        self.note_input.clear()
        self.was_modified = True
        self._reload_state(load_editor=True)
        self.skill_saved.emit(self.skill_id)
        return entry

    def _on_copy_clicked(self) -> None:
        _copy_text_to_clipboard(self.editor.toPlainText())

    def _on_download_clicked(self) -> None:
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            f"Download {self.spec.display_name}",
            self.spec.download_filename,
            "Markdown Files (*.md);;All Files (*)",
        )
        if not dest_str:
            return
        try:
            self.skill_service.export_to_path(self.skill_id, Path(dest_str))
        except Exception as exc:
            QMessageBox.critical(self, "Download Failed", f"Could not save file:\n{exc}")

    def _on_revert_clicked(self) -> None:
        if not self.skill_service.is_customized(self.skill_id):
            return
        reply = QMessageBox.question(
            self,
            "Revert SKILL.md to Bundled Default",
            f"Revert {self.spec.display_name} back to the bundled default?\n\n"
            "Your saved version history will be preserved so you can restore any prior edit later.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.skill_service.revert_to_bundled(self.skill_id)
        self.was_modified = True
        self._reload_state(load_editor=True)
        self.skill_saved.emit(self.skill_id)

    def _on_restore_clicked(self) -> None:
        item = self.history_list.currentItem()
        if item is None:
            return
        version_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not version_id:
            return
        try:
            self.skill_service.restore_version(self.skill_id, version_id)
        except Exception as exc:
            QMessageBox.critical(self, "Restore Failed", f"Could not restore version:\n{exc}")
            return
        self.was_modified = True
        self._reload_state(load_editor=True)
        self.skill_saved.emit(self.skill_id)

    def reject(self) -> None:
        if self._dirty:
            reply = QMessageBox.question(
                self,
                "Unsaved Changes",
                f"Discard unsaved changes to {self.spec.display_name}?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Discard:
                return
        super().reject()


class SkillActionBar(QFrame):
    """Compact Copy / Download / Edit & History bar for a versioned SKILL.md."""

    skill_updated = Signal(str)
    status_message_requested = Signal(str, int)

    def __init__(
        self,
        skill_id: str,
        skill_service: SkillDocumentService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.skill_id = skill_id
        self.skill_service = skill_service
        self.spec = self.skill_service.get_spec(skill_id)
        self.setObjectName("skillActionBar")
        self.setStyleSheet(
            "QFrame#skillActionBar { background-color: rgba(15, 23, 42, 0.72); "
            "border-bottom: 1px solid rgba(56, 189, 248, 0.22); }"
        )
        self._build_ui()
        self.refresh_badge()

    def _build_ui(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 5, 12, 5)
        layout.setSpacing(6)

        self.title_label = QLabel(f"📄 {self.spec.display_name}", self)
        self.title_label.setStyleSheet(
            "color: #cbd5e1; font-size: 11px; font-weight: 700; background: transparent;"
        )
        self.title_label.setToolTip(self.spec.description)
        layout.addWidget(self.title_label)

        self.state_badge = QLabel("Default", self)
        self.state_badge.setStyleSheet(
            "background-color: #1f2937; color: #94a3b8; border: 1px solid #334155; "
            "border-radius: 999px; padding: 1px 8px; font-size: 10px; font-weight: 600;"
        )
        layout.addWidget(self.state_badge)

        self.copy_btn = QPushButton("📋 Copy SKILL.md", self)
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        self.copy_btn.setToolTip(f"Copy active {self.spec.display_name} to clipboard")
        self.copy_btn.clicked.connect(self.copy_skill)
        layout.addWidget(self.copy_btn)

        self.download_btn = QPushButton("⬇ Download SKILL.md", self)
        self.download_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.download_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        self.download_btn.setToolTip(f"Save active {self.spec.display_name} as a .md file")
        self.download_btn.clicked.connect(self.download_skill)
        layout.addWidget(self.download_btn)

        self.edit_btn = QPushButton("✏ Edit & History", self)
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        self.edit_btn.setToolTip(
            f"Edit {self.spec.display_name}, view version history, diff, or restore older versions"
        )
        self.edit_btn.clicked.connect(self.open_editor_dialog)
        layout.addWidget(self.edit_btn)

        layout.addStretch(1)

        self.extra_slot = QHBoxLayout()
        self.extra_slot.setContentsMargins(0, 0, 0, 0)
        self.extra_slot.setSpacing(6)
        layout.addLayout(self.extra_slot)

    def refresh_badge(self) -> None:
        state = self.skill_service.get_state(self.skill_id)
        if state.is_customized:
            n = len(state.versions)
            self.state_badge.setText(f"Customized ({n}v)")
            self.state_badge.setStyleSheet(
                "background-color: #0c4a6e; color: #38bdf8; border: 1px solid #0284c7; "
                "border-radius: 999px; padding: 1px 8px; font-size: 10px; font-weight: 600;"
            )
            self.state_badge.setToolTip(
                f"Using custom {self.spec.display_name} ({n} saved version{'s' if n != 1 else ''})"
            )
        else:
            self.state_badge.setText("Default")
            self.state_badge.setStyleSheet(
                "background-color: #1f2937; color: #94a3b8; border: 1px solid #334155; "
                "border-radius: 999px; padding: 1px 8px; font-size: 10px; font-weight: 600;"
            )
            self.state_badge.setToolTip(f"Using bundled default {self.spec.display_name}")

    def copy_skill(self) -> str:
        content = self.skill_service.get_active_content(self.skill_id)
        _copy_text_to_clipboard(content)
        self.status_message_requested.emit(
            f"📋 Copied {self.spec.display_name} to clipboard", 3500
        )
        return content

    def download_skill(self, destination: Path | None = None) -> Path | None:
        target = destination
        if target is None:
            dest_str, _ = QFileDialog.getSaveFileName(
                self,
                f"Download {self.spec.display_name}",
                self.spec.download_filename,
                "Markdown Files (*.md);;All Files (*)",
            )
            if not dest_str:
                return None
            target = Path(dest_str)
        saved = self.skill_service.export_to_path(self.skill_id, target)
        self.status_message_requested.emit(f"⬇ Downloaded {saved.name}", 4000)
        return saved

    def open_editor_dialog(self) -> bool:
        dlg = SkillEditorDialog(self.skill_id, self.skill_service, parent=self)
        dlg.exec()
        self.refresh_badge()
        if dlg.was_modified:
            self.skill_updated.emit(self.skill_id)
            self.status_message_requested.emit(
                f"Updated {self.spec.display_name} (history saved)", 4000
            )
        return dlg.was_modified
