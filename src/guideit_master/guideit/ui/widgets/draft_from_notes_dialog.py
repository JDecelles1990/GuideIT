"""Modal dialog for drafting a structured GuideIT playbook from raw ticket notes."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from guideit_master.guideit.ui.theme import ACCENT, TEXT_DIM, TEXT_MUTED
from guideit_master.models.playbook_editor_schemas import DraftFromNotesResponse
from guideit_master.ui.playbook_ollama_worker import OllamaWorkerManager


class DraftFromNotesDialog(QDialog):
    """Frosted-glass modal calling local Ollama to convert raw ticket notes into a draft."""

    def __init__(
        self,
        worker_manager: OllamaWorkerManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._worker = worker_manager
        self._pending_task_id: str | None = None
        self.result_response: DraftFromNotesResponse | None = None

        self.setWindowTitle("Draft Playbook from Raw Ticket Notes")
        self.resize(680, 480)
        self.setModal(True)

        self._build_ui()
        self._worker.status_changed.connect(self._on_status_changed)
        self._worker.task_finished.connect(self._on_task_finished)
        self._worker.task_failed.connect(self._on_task_failed)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        title = QLabel("📋 Draft from Raw Ticket Notes (Local Ollama)", self)
        title.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {ACCENT};")
        layout.addWidget(title)

        info_box = QFrame(self)
        info_box.setObjectName("editorCard")
        info_lay = QVBoxLayout(info_box)
        info_lay.setContentsMargins(10, 8, 10, 8)
        info_lbl = QLabel(
            "Notes are processed strictly on your local Ollama instance (never sent to the cloud). "
            "Accidental client emails, public IPs, or GUIDs are requested to be replaced with safe "
            "placeholders (user@contoso.com, 198.51.100.10, 00000000-0000-0000-0000-000000000000), "
            "and a deterministic PII scan flags any remaining issues before you save.",
            info_box,
        )
        info_lbl.setWordWrap(True)
        info_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11.5px; background: transparent;")
        info_lay.addWidget(info_lbl)
        layout.addWidget(info_box)

        self.notes_edit = QPlainTextEdit(self)
        self.notes_edit.setObjectName("editorSectionEdit")
        self.notes_edit.setPlaceholderText(
            "Paste anonymized ticket symptoms, logs, commands tried, and final resolution..."
        )
        layout.addWidget(self.notes_edit, stretch=1)

        self.status_label = QLabel("", self)
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 11.5px;")
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        self.generate_btn = QPushButton("✨ Generate Draft", self)
        self.generate_btn.setObjectName("SuccessButton")
        self.generate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_btn.clicked.connect(self.trigger_generate)
        btn_row.addWidget(self.generate_btn)
        layout.addLayout(btn_row)

    def trigger_generate(self) -> str | None:
        raw_notes = self.notes_edit.toPlainText().strip()
        if not raw_notes:
            self.status_label.setText("Paste troubleshooting notes before generating a draft.")
            self.status_label.setStyleSheet("color: #FBBF24; font-size: 11.5px;")
            return None
        self.generate_btn.setEnabled(False)
        self.notes_edit.setReadOnly(True)
        self.status_label.setStyleSheet(f"color: {ACCENT}; font-size: 11.5px;")
        self.status_label.setText("Generating structured playbook draft...")
        try:
            self._pending_task_id = self._worker.run_draft_from_notes(raw_notes)
        except Exception as exc:
            self.generate_btn.setEnabled(True)
            self.notes_edit.setReadOnly(False)
            self.status_label.setStyleSheet("color: #F87171; font-size: 11.5px;")
            self.status_label.setText(f"Could not start draft generation: {exc}")
            return None
        return self._pending_task_id

    def _disconnect_worker(self) -> None:
        for sig, slot in (
            (self._worker.status_changed, self._on_status_changed),
            (self._worker.task_finished, self._on_task_finished),
            (self._worker.task_failed, self._on_task_failed),
        ):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass

    def _on_status_changed(self, task_id: str, message: str) -> None:
        if task_id == self._pending_task_id:
            self.status_label.setText(message)

    def _on_task_finished(self, task_id: str, result: object) -> None:
        if task_id != self._pending_task_id:
            return
        self._pending_task_id = None
        if isinstance(result, DraftFromNotesResponse):
            self.result_response = result
            self._disconnect_worker()
            self.accept()
        else:
            self.generate_btn.setEnabled(True)
            self.notes_edit.setReadOnly(False)
            self.status_label.setStyleSheet("color: #F87171; font-size: 11.5px;")
            self.status_label.setText("Unexpected response type from Ollama.")

    def _on_task_failed(self, task_id: str, error_message: str) -> None:
        if task_id != self._pending_task_id:
            return
        self._pending_task_id = None
        self.generate_btn.setEnabled(True)
        self.notes_edit.setReadOnly(False)
        self.status_label.setStyleSheet("color: #F87171; font-size: 11.5px;")
        self.status_label.setText(f"Generation failed: {error_message}")

    def reject(self) -> None:
        if self._pending_task_id is not None:
            self._pending_task_id = None
            self._worker.cancel_active()
        self._disconnect_worker()
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._pending_task_id is not None:
            self._pending_task_id = None
            self._worker.cancel_active()
        self._disconnect_worker()
        super().closeEvent(event)
