"""Cyber-aurora dark frosted-glass preview dialog for local Ollama responses."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def format_markdown_quote(text: str) -> str:
    """Format multi-line text as a Markdown blockquote preserving blank lines."""
    lines = text.splitlines()
    if not lines:
        return ">"
    return "\n".join(f"> {line}" if line.strip() else ">" for line in lines)


class OllamaPreviewDialog(QDialog):
    """Read-only-safe preview dialog letting technicians edit and copy Ollama output."""

    copied = Signal(str)

    def __init__(
        self,
        action_label: str,
        pane_name: str,
        response_text: str,
        *,
        model_name: str = "qwen3.5:4b",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.action_label = action_label
        self.pane_name = pane_name
        self.model_name = model_name

        self.setObjectName("OllamaPreviewDialog")
        self.setWindowTitle(f"Local Ollama — {action_label}")
        self.resize(740, 480)
        self.setMinimumSize(520, 320)
        self.setStyleSheet(
            """
            QDialog#OllamaPreviewDialog {
                background-color: #0b1120;
                border: 1px solid rgba(56, 189, 248, 0.35);
            }
            QFrame#OllamaHeaderCard {
                background-color: rgba(15, 23, 42, 0.78);
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
            }
            QPlainTextEdit#OllamaOutputEdit {
                background-color: rgba(9, 14, 28, 0.90);
                border: 1px solid rgba(56, 189, 248, 0.28);
                border-radius: 8px;
                padding: 10px;
                color: #f1f5f9;
                selection-background-color: #2563eb;
                selection-color: #ffffff;
            }
            QPlainTextEdit#OllamaOutputEdit:focus {
                border: 1px solid #38bdf8;
            }
            """
        )

        self._init_ui(response_text)

    def _init_ui(self, response_text: str) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        header_card = QFrame(self)
        header_card.setObjectName("OllamaHeaderCard")
        header_layout = QHBoxLayout(header_card)
        header_layout.setContentsMargins(12, 10, 12, 10)
        header_layout.setSpacing(10)

        title_box = QVBoxLayout()
        title_box.setContentsMargins(0, 0, 0, 0)
        title_box.setSpacing(2)

        title_lbl = QLabel(f"✨ {self.action_label}", header_card)
        title_lbl.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #f8fafc; background: transparent;"
        )
        title_box.addWidget(title_lbl)

        sub_lbl = QLabel(
            f"Source: {self.pane_name}  •  Read-only preview — edit freely before copying.",
            header_card,
        )
        sub_lbl.setStyleSheet(
            "font-size: 11.5px; color: #94a3b8; background: transparent;"
        )
        title_box.addWidget(sub_lbl)
        header_layout.addLayout(title_box, 1)

        model_badge = QLabel(self.model_name, header_card)
        model_badge.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.14); color: #7dd3fc; "
            "border: 1px solid rgba(56, 189, 248, 0.40); border-radius: 5px; "
            "padding: 3px 9px; font-family: 'Cascadia Mono', 'Consolas', monospace; "
            "font-size: 11px; font-weight: 700;"
        )
        header_layout.addWidget(model_badge)
        layout.addWidget(header_card)

        self.output_edit = QPlainTextEdit(self)
        self.output_edit.setObjectName("OllamaOutputEdit")
        self.output_edit.setReadOnly(False)
        self.output_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        font = QFont("Consolas", 10)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.output_edit.setFont(font)
        self.output_edit.setPlainText(response_text)
        layout.addWidget(self.output_edit, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)

        hint_lbl = QLabel("Source panes and files on disk are never modified.", self)
        hint_lbl.setStyleSheet(
            "color: #64748b; font-size: 11px; background: transparent;"
        )
        footer.addWidget(hint_lbl)
        footer.addStretch(1)

        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)

        self.copy_quote_btn = QPushButton("❝ Copy as Markdown Quote", self)
        self.copy_quote_btn.setObjectName("ReportButton")
        self.copy_quote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_quote_btn.setToolTip(
            "Format the response as a Markdown blockquote and copy to clipboard"
        )
        self.copy_quote_btn.clicked.connect(self.copy_as_markdown_quote)
        footer.addWidget(self.copy_quote_btn)

        self.copy_btn = QPushButton("📋 Copy to Clipboard", self)
        self.copy_btn.setObjectName("PrimaryButton")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setToolTip("Copy the response text to the Windows Clipboard")
        self.copy_btn.setDefault(True)
        self.copy_btn.clicked.connect(self.copy_to_clipboard)
        footer.addWidget(self.copy_btn)

        layout.addLayout(footer)

    def copy_to_clipboard(self) -> str:
        """Copy the current editable response text to the clipboard and close."""
        text = self.output_edit.toPlainText()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.copied.emit(f"Copied Ollama '{self.action_label}' result to clipboard.")
        self.accept()
        return text

    def copy_as_markdown_quote(self) -> str:
        """Copy the current response text formatted as a Markdown blockquote and close."""
        quoted = format_markdown_quote(self.output_edit.toPlainText())
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(quoted)
        self.copied.emit(
            f"Copied Ollama '{self.action_label}' result as Markdown quote."
        )
        self.accept()
        return quoted
