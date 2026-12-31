"""Right-pane PowerShell 5.1 Script Creator & Editor widget with live contract lint.

Zero forbidden imports (no sqlite3, subprocess, or hashlib) and zero cross-imports
from ``guideit_master.guideit``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from guideit_master.paths import is_frozen
from guideit_master.psstore.repositories.catalog_repo import ScriptRecord
from guideit_master.psstore.services.script_authoring_service import (
    build_starter_script_template,
    extract_script_from_ai_output,
    list_script_categories,
    validate_script_content,
    validate_script_filename,
)
from guideit_master.services.skill_document_service import (
    SKILL_POWERSHELL_SCRIPT,
    SkillDocumentService,
)
from guideit_master.ui.neon_fx import SCRIPTS_PALETTE, NeonFxClock, NeonPanelFrame
from guideit_master.ui.skill_editor_dialog import SkillActionBar
from guideit_master.ui.widgets.pane_power_tools import (
    LineNumberGutter,
    PaneFindBar,
    PaneHighlightController,
    attach_line_number_gutter,
)


class PastePowerShellScriptDialog(QDialog):
    """Modal dialog for pasting AI-generated PowerShell script output."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pasted_code: str = ""
        self.setWindowTitle("Paste AI PowerShell Script")
        self.setMinimumSize(680, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        hint = QLabel(
            "Paste the PowerShell 5.1 script generated using PowerShell SKILL.md. "
            "Outer ```powershell fences are stripped automatically and contract lint runs immediately.",
            self,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11.5px; background: transparent;")
        root.addWidget(hint)

        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.code_edit = QPlainTextEdit(self)
        self.code_edit.setFont(mono_font)
        self.code_edit.setPlaceholderText("<#\n.SYNOPSIS\n    ...\n.PSSTORE_META\n    { ... }\n#>")
        self.code_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #e2e8f0; "
            "border: 1px solid #334155; border-radius: 6px; padding: 8px; }"
        )
        root.addWidget(self.code_edit, 1)

        btn_row = QHBoxLayout()
        paste_btn = QPushButton("📋 Paste from Clipboard", self)
        paste_btn.clicked.connect(self._paste_from_clipboard)
        btn_row.addWidget(paste_btn)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        apply_btn = QPushButton("✨ Load into Editor", self)
        apply_btn.setObjectName("SuccessButton")
        apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(apply_btn)
        root.addLayout(btn_row)

    def _paste_from_clipboard(self) -> None:
        clip = QApplication.clipboard()
        if clip is not None:
            self.code_edit.setPlainText(clip.text() or "")

    def _on_apply(self) -> None:
        raw = self.code_edit.toPlainText().strip()
        if not raw:
            QMessageBox.warning(self, "Empty Script", "Paste a PowerShell script first.")
            return
        self.pasted_code = raw
        self.accept()


class ScriptEditorWidget(NeonPanelFrame):
    """Interactive creator/editor for PowerShellStore scripts with contract linting."""

    save_requested = Signal(str, str, str, str)  # (category_folder, filename, content, target)
    revert_requested = Signal(str)  # (relative_path)
    cancel_requested = Signal()
    dirty_changed = Signal(bool)
    status_message_requested = Signal(str, int)

    def __init__(
        self,
        *,
        root_dir: Path | None = None,
        user_scripts_dir: Path | None = None,
        skill_service: SkillDocumentService | None = None,
        neon_clock: NeonFxClock | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(SCRIPTS_PALETTE, neon_clock, parent=parent)
        self._neon_clock = neon_clock if neon_clock is not None else NeonFxClock(parent=self)
        if neon_clock is None:
            self.set_clock(self._neon_clock)
        self.setObjectName("ScriptEditorFrame")

        self.root_dir = root_dir.resolve() if root_dir is not None else None
        self.user_scripts_dir = (
            user_scripts_dir.resolve() if user_scripts_dir is not None else None
        )
        if skill_service is not None:
            self.skill_service = skill_service
        else:
            derived_skills = (
                (self.user_scripts_dir.parent / "user_skills")
                if self.user_scripts_dir is not None
                else None
            )
            self.skill_service = SkillDocumentService(
                root_dir=self.root_dir,
                user_skills_dir=derived_skills,
            )

        self._mode: str = "new"  # "new" | "edit"
        self._loading: bool = False
        self._dirty: bool = False
        self._source_rel_path: str | None = None
        self._source_kind: str = "new"  # "new" | "user" | "bundled"
        self._bundled_exists: bool = False
        self._has_blocking_errors: bool = False
        self._issues_expanded: bool = False
        self._last_errors: list[str] = []
        self._last_warnings: list[str] = []

        self._validation_timer = QTimer(self)
        self._validation_timer.setSingleShot(True)
        self._validation_timer.setInterval(400)
        self._validation_timer.timeout.connect(lambda: self.run_validation_now(run_ast=False))

        self._build_ui()
        self._setup_shortcuts()

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    @property
    def has_blocking_errors(self) -> bool:
        return self._has_blocking_errors

    @property
    def current_target(self) -> str:
        if is_frozen():
            return "user"
        data = self.target_combo.currentData()
        return str(data) if data in ("user", "repo") else "user"

    @property
    def last_errors(self) -> list[str]:
        return list(self._last_errors)

    @property
    def last_warnings(self) -> list[str]:
        return list(self._last_warnings)

    def _setup_shortcuts(self) -> None:
        self.save_shortcut = QShortcut(QKeySequence("Ctrl+Shift+S"), self)
        self.save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.save_shortcut.activated.connect(self._on_save_clicked)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_top_bar())

        self.skill_action_bar = SkillActionBar(
            SKILL_POWERSHELL_SCRIPT, self.skill_service, parent=self
        )
        self.skill_action_bar.status_message_requested.connect(
            self.status_message_requested.emit
        )
        self.paste_ai_script_btn = QPushButton("📥 Paste AI Script", self.skill_action_bar)
        self.paste_ai_script_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.paste_ai_script_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        self.paste_ai_script_btn.setToolTip(
            "Paste a PowerShell 5.1 script generated using PowerShell SKILL.md and lint it immediately"
        )
        self.paste_ai_script_btn.clicked.connect(self.open_paste_script_dialog)
        self.skill_action_bar.extra_slot.addWidget(self.paste_ai_script_btn)
        root.addWidget(self.skill_action_bar)

        body = QWidget(self)
        body.setStyleSheet("background: transparent;")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 10, 12, 8)
        body_layout.setSpacing(8)

        body_layout.addWidget(self._build_metadata_card())

        code_hdr = QHBoxLayout()
        code_lbl = QLabel("POWERSHELL 5.1 SCRIPT SOURCE (.PSSTORE_META + BATCH-SAFE)", body)
        code_lbl.setStyleSheet(
            "color: #c084fc; font-size: 11px; font-weight: 700; letter-spacing: 0.5px; "
            "background: transparent;"
        )
        code_hdr.addWidget(code_lbl)
        code_hdr.addStretch(1)
        body_layout.addLayout(code_hdr)

        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.code_edit = QPlainTextEdit(body)
        self.code_edit.setObjectName("ScriptSourceEditor")
        self.code_edit.setFont(mono_font)
        self.code_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #e2e8f0; "
            "border: 1px solid #334155; border-radius: 6px; padding: 8px; }"
        )
        self.code_edit.textChanged.connect(self._on_field_edited)
        self.code_edit_gutter: LineNumberGutter = attach_line_number_gutter(self.code_edit)
        self.code_edit_highlighter = PaneHighlightController(self.code_edit, parent=self)
        self.find_bar = PaneFindBar(
            editor=self.code_edit,
            highlight_controller=self.code_edit_highlighter,
            parent=self,
        )
        self.find_bar.status_message_requested.connect(self.status_message_requested.emit)
        body_layout.addWidget(self.find_bar)
        body_layout.addWidget(self.code_edit, 1)

        root.addWidget(body, 1)
        root.addWidget(self._build_compliance_footer())

    def _build_top_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("scriptEditorTopBar")
        bar.setStyleSheet(
            "QFrame#scriptEditorTopBar { background-color: rgba(15, 23, 42, 0.85); "
            "border-bottom: 1px solid rgba(192, 132, 252, 0.25); }"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(6)

        self.mode_badge = QLabel("New PowerShell Script", bar)
        self.mode_badge.setStyleSheet(
            "background-color: #3b0764; color: #e9d5ff; border: 1px solid #9333ea; "
            "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 700;"
        )
        layout.addWidget(self.mode_badge)

        self.dirty_label = QLabel("*", bar)
        self.dirty_label.setStyleSheet(
            "color: #fbbf24; font-size: 16px; font-weight: 800; background: transparent;"
        )
        self.dirty_label.setToolTip("Unsaved changes")
        self.dirty_label.setVisible(False)
        layout.addWidget(self.dirty_label)

        self.target_combo = QComboBox(bar)
        self.target_combo.addItem("User Overlay", "user")
        self.target_combo.addItem("Repo (powershell_scripts/)", "repo")
        self.target_combo.setToolTip(
            "Save destination: User Overlay (user_scripts/) or Repo (powershell_scripts/)"
        )
        self.target_combo.setFixedWidth(182)
        self.target_combo.currentIndexChanged.connect(self._update_mode_badge)
        if is_frozen():
            self.target_combo.setCurrentIndex(0)
            self.target_combo.setVisible(False)
        layout.addWidget(self.target_combo)

        layout.addStretch(1)

        self.generate_skeleton_btn = QPushButton("🧩 Generate Skeleton", bar)
        self.generate_skeleton_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_skeleton_btn.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.generate_skeleton_btn.setToolTip(
            "Generate a contract-compliant PowerShell 5.1 skeleton from the metadata fields below"
        )
        self.generate_skeleton_btn.clicked.connect(self._on_generate_skeleton_clicked)
        layout.addWidget(self.generate_skeleton_btn)

        self.check_ast_btn = QPushButton("✓ Check PS 5.1 AST", bar)
        self.check_ast_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_ast_btn.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.check_ast_btn.setToolTip(
            "Run full static contract lint + Windows PowerShell 5.1 AST syntax check"
        )
        self.check_ast_btn.clicked.connect(self._on_check_ast_clicked)
        layout.addWidget(self.check_ast_btn)

        self.revert_btn = QPushButton("↩ Revert to Bundled", bar)
        self.revert_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.revert_btn.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.revert_btn.setToolTip("Delete user script override and restore the bundled script")
        self.revert_btn.clicked.connect(self._on_revert_clicked)
        self.revert_btn.setVisible(False)
        layout.addWidget(self.revert_btn)

        self.cancel_btn = QPushButton("✕ Cancel", bar)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setStyleSheet("font-size: 11px; padding: 3px 8px;")
        self.cancel_btn.setToolTip("Close script editor (Esc)")
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)
        layout.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("💾 Save Script", bar)
        self.save_btn.setObjectName("SuccessButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setStyleSheet("font-size: 11px; padding: 3px 10px;")
        self.save_btn.setToolTip("Save script and sync catalog (Ctrl+Shift+S)")
        self.save_btn.clicked.connect(self._on_save_clicked)
        layout.addWidget(self.save_btn)

        return bar

    def _build_metadata_card(self) -> QFrame:
        card = QFrame(self)
        card.setStyleSheet(
            "QFrame { background-color: rgba(15, 23, 42, 0.55); "
            "border: 1px solid rgba(148, 163, 184, 0.18); border-radius: 8px; }"
        )
        grid = QGridLayout(card)
        grid.setContentsMargins(10, 8, 10, 8)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        lbl_style = "color: #94a3b8; font-size: 11px; border: none; background: transparent;"

        lbl_cat = QLabel("Category", card)
        lbl_cat.setStyleSheet(lbl_style)
        self.category_combo = QComboBox(card)
        self.category_combo.currentIndexChanged.connect(self._on_field_edited)

        lbl_file = QLabel("Filename", card)
        lbl_file.setStyleSheet(lbl_style)
        self.filename_input = QLineEdit(card)
        self.filename_input.setPlaceholderText("Get-ServiceHealth.ps1")
        self.filename_input.textChanged.connect(self._on_field_edited)

        lbl_title = QLabel("Title", card)
        lbl_title.setStyleSheet(lbl_style)
        self.title_input = QLineEdit(card)
        self.title_input.setPlaceholderText("Human-readable script title...")
        self.title_input.textChanged.connect(self._on_field_edited)

        lbl_risk = QLabel("Risk", card)
        lbl_risk.setStyleSheet(lbl_style)
        self.risk_combo = QComboBox(card)
        self.risk_combo.addItems(["read_only", "remediation"])
        self.risk_combo.currentIndexChanged.connect(self._on_field_edited)

        lbl_edition = QLabel("Edition", card)
        lbl_edition.setStyleSheet(lbl_style)
        self.edition_combo = QComboBox(card)
        self.edition_combo.addItems(["Desktop", "Core"])
        self.edition_combo.currentIndexChanged.connect(self._on_field_edited)

        self.admin_cb = QCheckBox("Requires Admin", card)
        self.admin_cb.setStyleSheet("color: #e2e8f0; font-size: 11px; border: none; background: transparent;")
        self.admin_cb.toggled.connect(self._on_field_edited)

        lbl_timeout = QLabel("Timeout (s)", card)
        lbl_timeout.setStyleSheet(lbl_style)
        self.timeout_spin = QSpinBox(card)
        self.timeout_spin.setRange(5, 600)
        self.timeout_spin.setValue(30)
        self.timeout_spin.valueChanged.connect(self._on_field_edited)

        lbl_out = QLabel("Output", card)
        lbl_out.setStyleSheet(lbl_style)
        self.output_mode_combo = QComboBox(card)
        self.output_mode_combo.addItems(["json", "text"])
        self.output_mode_combo.currentIndexChanged.connect(self._on_field_edited)

        grid.addWidget(lbl_cat, 0, 0)
        grid.addWidget(self.category_combo, 0, 1)
        grid.addWidget(lbl_file, 0, 2)
        grid.addWidget(self.filename_input, 0, 3)

        grid.addWidget(lbl_title, 1, 0)
        grid.addWidget(self.title_input, 1, 1, 1, 3)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(8)
        opts_row.addWidget(lbl_risk)
        opts_row.addWidget(self.risk_combo)
        opts_row.addWidget(lbl_edition)
        opts_row.addWidget(self.edition_combo)
        opts_row.addWidget(lbl_timeout)
        opts_row.addWidget(self.timeout_spin)
        opts_row.addWidget(lbl_out)
        opts_row.addWidget(self.output_mode_combo)
        opts_row.addWidget(self.admin_cb)
        opts_row.addStretch(1)
        grid.addLayout(opts_row, 2, 0, 1, 4)

        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 2)
        return card

    def _build_compliance_footer(self) -> QFrame:
        footer = QFrame(self)
        footer.setObjectName("scriptComplianceFooter")
        footer.setStyleSheet(
            "QFrame#scriptComplianceFooter { background-color: rgba(15, 23, 42, 0.9); "
            "border-top: 1px solid rgba(148, 163, 184, 0.25); }"
        )
        vbox = QVBoxLayout(footer)
        vbox.setContentsMargins(12, 6, 12, 6)
        vbox.setSpacing(4)

        row = QHBoxLayout()
        self.compliance_btn = QPushButton("Checking contract...", footer)
        self.compliance_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.compliance_btn.setStyleSheet(
            "background-color: #1f2937; color: #94a3b8; border: 1px solid #334155; "
            "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
        )
        self.compliance_btn.clicked.connect(self._toggle_issues_panel)
        row.addWidget(self.compliance_btn)

        self.compliance_hint = QLabel("", footer)
        self.compliance_hint.setStyleSheet(
            "color: #94a3b8; font-size: 11px; background: transparent;"
        )
        row.addWidget(self.compliance_hint, 1)
        vbox.addLayout(row)

        self.issues_panel = QPlainTextEdit(footer)
        self.issues_panel.setReadOnly(True)
        self.issues_panel.setFixedHeight(105)
        self.issues_panel.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #fca5a5; "
            "border: 1px solid #7f1d1d; border-radius: 4px; font-family: Consolas, monospace; "
            "font-size: 11px; padding: 4px; }"
        )
        self.issues_panel.setVisible(False)
        vbox.addWidget(self.issues_panel)
        return footer

    def _populate_categories(self, selected: str | None = None) -> None:
        cats = list_script_categories(
            root_dir=self.root_dir,
            user_scripts_dir=self.user_scripts_dir,
        )
        self.category_combo.blockSignals(True)
        try:
            self.category_combo.clear()
            for cat in cats:
                self.category_combo.addItem(cat, cat)
            if selected:
                idx = self.category_combo.findData(selected)
                if idx < 0:
                    self.category_combo.addItem(selected, selected)
                    idx = self.category_combo.count() - 1
                self.category_combo.setCurrentIndex(idx)
            else:
                idx = self.category_combo.findData("99_Custom")
                if idx >= 0:
                    self.category_combo.setCurrentIndex(idx)
        finally:
            self.category_combo.blockSignals(False)

    def _set_dirty(self, dirty: bool) -> None:
        changed = self._dirty != bool(dirty)
        self._dirty = bool(dirty)
        self.dirty_label.setVisible(self._dirty)
        if changed:
            self.dirty_changed.emit(self._dirty)

    def _update_mode_badge(self) -> None:
        frozen = is_frozen()
        if self._mode == "new":
            self.mode_badge.setText("New PowerShell Script")
        elif self._source_kind == "bundled" or self._bundled_exists:
            if not frozen and self.current_target == "repo":
                self.mode_badge.setText("Editing Repo Script")
            elif self._source_kind == "user":
                self.mode_badge.setText("Editing Override")
            else:
                self.mode_badge.setText("Editing Bundled → Override")
        else:
            self.mode_badge.setText("Editing User Script")

    def _on_field_edited(self) -> None:
        if self._loading:
            return
        self._set_dirty(True)
        self._validation_timer.start()

    def _toggle_issues_panel(self) -> None:
        if not self._last_errors and not self._last_warnings:
            self._issues_expanded = False
            self.issues_panel.setVisible(False)
            return
        self._issues_expanded = not self._issues_expanded
        self.issues_panel.setVisible(self._issues_expanded)

    def _sync_metadata_from_parsed(self, meta: dict[str, Any]) -> None:
        if not meta:
            return
        self._loading = True
        try:
            if isinstance(meta.get("title"), str) and meta["title"].strip():
                self.title_input.setText(meta["title"].strip())
            if meta.get("risk_level") in ("read_only", "remediation"):
                self.risk_combo.setCurrentText(str(meta["risk_level"]))
            if meta.get("ps_edition") in ("Desktop", "Core"):
                self.edition_combo.setCurrentText(str(meta["ps_edition"]))
            if isinstance(meta.get("requires_admin"), bool):
                self.admin_cb.setChecked(meta["requires_admin"])
            timeout = meta.get("timeout_seconds")
            if isinstance(timeout, int) and not isinstance(timeout, bool) and timeout >= 5:
                self.timeout_spin.setValue(min(600, timeout))
            if meta.get("output_mode") in ("json", "text"):
                self.output_mode_combo.setCurrentText(str(meta["output_mode"]))
        finally:
            self._loading = False

    def load_new_script(self, initial_category: str | None = None) -> None:
        """Reset editor to create a brand-new PowerShell 5.1 script."""
        self._loading = True
        try:
            self._mode = "new"
            self._source_rel_path = None
            self._source_kind = "new"
            self._bundled_exists = False
            self.target_combo.setCurrentIndex(0)
            self.target_combo.setVisible(not is_frozen())
            self._populate_categories(initial_category or "99_Custom")
            self.filename_input.setText("Get-NewCheck.ps1")
            self.title_input.setText("New Diagnostic Script")
            self.risk_combo.setCurrentText("read_only")
            self.edition_combo.setCurrentText("Desktop")
            self.admin_cb.setChecked(False)
            self.timeout_spin.setValue(30)
            self.output_mode_combo.setCurrentText("json")
            self.code_edit.setPlainText(
                build_starter_script_template(
                    title="New Diagnostic Script",
                    synopsis="Checks target status and outputs dual table/JSON evidence.",
                )
            )
            self.revert_btn.setVisible(False)
            self._issues_expanded = False
            self.issues_panel.setVisible(False)
            self._set_dirty(False)
            self._update_mode_badge()
            self.skill_action_bar.refresh_badge()
        finally:
            self._loading = False
        self.run_validation_now(run_ast=False)

    def load_existing_script(
        self,
        record: ScriptRecord,
        raw_code: str,
        *,
        bundled_exists: bool = False,
    ) -> None:
        """Populate editor from an existing ``ScriptRecord`` and its source code."""
        self._loading = True
        try:
            self._mode = "edit"
            self._source_rel_path = record.relative_path
            self._source_kind = record.source or "bundled"
            self._bundled_exists = bool(bundled_exists)
            self.target_combo.setCurrentIndex(0)
            self.target_combo.setVisible(not is_frozen())

            rel_parts = record.relative_path.replace("\\", "/").split("/")
            cat_folder = rel_parts[0] if len(rel_parts) >= 2 else "99_Custom"
            fname = rel_parts[-1]
            self._populate_categories(cat_folder)
            self.filename_input.setText(fname)
            self.title_input.setText(record.title)
            self.risk_combo.setCurrentText(record.risk_level)
            self.edition_combo.setCurrentText(record.ps_edition)
            self.admin_cb.setChecked(bool(record.requires_admin))
            self.timeout_spin.setValue(max(5, min(600, int(record.timeout_seconds or 30))))
            self.output_mode_combo.setCurrentText(record.output_mode)
            self.code_edit.setPlainText(raw_code)
            self.revert_btn.setVisible(self._source_kind == "user" and self._bundled_exists)
            self._issues_expanded = False
            self.issues_panel.setVisible(False)
            self._set_dirty(False)
            self._update_mode_badge()
            self.skill_action_bar.refresh_badge()
        finally:
            self._loading = False
        self.run_validation_now(run_ast=False)

    def _on_generate_skeleton_clicked(self) -> None:
        if self._dirty:
            choice = QMessageBox.question(
                self,
                "Replace Script Source?",
                "Replace the current editor text with a fresh contract-compliant PowerShell 5.1 skeleton?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
        skeleton = build_starter_script_template(
            title=self.title_input.text().strip() or "New Diagnostic Script",
            synopsis=f"{self.title_input.text().strip() or 'Checks target'} and emits structured output.",
            risk_level=self.risk_combo.currentText(),
            ps_edition=self.edition_combo.currentText(),
            requires_admin=self.admin_cb.isChecked(),
            timeout_seconds=self.timeout_spin.value(),
            output_mode=self.output_mode_combo.currentText(),
        )
        self.code_edit.setPlainText(skeleton)
        self._set_dirty(True)
        self.run_validation_now(run_ast=False)

    def open_paste_script_dialog(self) -> bool:
        dlg = PastePowerShellScriptDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.pasted_code:
            return self.apply_pasted_script(dlg.pasted_code)
        return False

    def apply_pasted_script(self, raw_text: str, *, confirm_if_dirty: bool = True) -> bool:
        """Strip outer fences, load AI-generated PowerShell script, sync meta, and lint."""
        cleaned = extract_script_from_ai_output(raw_text)
        if not cleaned.strip():
            return False
        if confirm_if_dirty and self._dirty:
            choice = QMessageBox.question(
                self,
                "Replace Script Source?",
                "Replace the current unsaved script edits with the pasted AI script?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return False

        self.code_edit.setPlainText(cleaned)
        res = self.run_validation_now(run_ast=False)
        self._sync_metadata_from_parsed(res.meta)
        self._set_dirty(True)
        return True

    def _on_check_ast_clicked(self) -> None:
        res = self.run_validation_now(run_ast=True)
        if res.passed and not self._last_errors:
            self.status_message_requested.emit(
                "✓ PowerShell 5.1 AST & contract check passed (batch-safe)", 4000
            )
        else:
            self._issues_expanded = True
            self.issues_panel.setVisible(True)
            self.status_message_requested.emit(
                f"✗ Found {len(self._last_errors)} contract/AST error(s)", 4000
            )

    def run_validation_now(self, *, run_ast: bool = False):
        self._validation_timer.stop()
        errors: list[str] = []
        warnings: list[str] = []

        ok_name, name_msg = validate_script_filename(self.filename_input.text())
        if not ok_name:
            errors.append(f"[FILENAME] {name_msg}")
        elif name_msg:
            warnings.append(f"[FILENAME] {name_msg}")

        res = validate_script_content(self.code_edit.toPlainText(), run_ast=run_ast)
        errors.extend(res.errors)
        warnings.extend(res.warnings)

        self._last_errors = errors
        self._last_warnings = warnings
        self._has_blocking_errors = len(errors) > 0
        self.save_btn.setEnabled(not self._has_blocking_errors)

        if errors:
            self.compliance_btn.setText(
                f"✗ {len(errors)} error{'s' if len(errors) != 1 else ''}"
                + (f" · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}" if warnings else "")
            )
            self.compliance_btn.setStyleSheet(
                "background-color: #450a0a; color: #fca5a5; border: 1px solid #dc2626; "
                "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 700;"
            )
            self.compliance_hint.setText("Save blocked until contract errors are fixed.")
            lines = [f"ERROR: {e}" for e in errors] + [f"WARN:  {w}" for w in warnings]
            self.issues_panel.setPlainText("\n".join(lines))
            self.issues_panel.setStyleSheet(
                "QPlainTextEdit { background-color: #0b1120; color: #fca5a5; "
                "border: 1px solid #7f1d1d; border-radius: 4px; font-family: Consolas, monospace; "
                "font-size: 11px; padding: 4px; }"
            )
        elif warnings:
            self.compliance_btn.setText(
                f"⚠ Contract OK · {len(warnings)} warning{'s' if len(warnings) != 1 else ''}"
            )
            self.compliance_btn.setStyleSheet(
                "background-color: #451a03; color: #fcd34d; border: 1px solid #d97706; "
                "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
            )
            self.compliance_hint.setText("Click badge to view non-blocking warnings.")
            self.issues_panel.setPlainText("\n".join(f"WARN: {w}" for w in warnings))
            self.issues_panel.setStyleSheet(
                "QPlainTextEdit { background-color: #0b1120; color: #fde68a; "
                "border: 1px solid #92400e; border-radius: 4px; font-family: Consolas, monospace; "
                "font-size: 11px; padding: 4px; }"
            )
        else:
            self.compliance_btn.setText("✓ PowerShell Contract OK (Batch-Safe)")
            self.compliance_btn.setStyleSheet(
                "background-color: #064e3b; color: #6ee7b7; border: 1px solid #059669; "
                "border-radius: 999px; padding: 2px 10px; font-size: 11px; font-weight: 600;"
            )
            self.compliance_hint.setText("Ready for single execution, RMM injection & batch bundles.")
            self.issues_panel.clear()
            self._issues_expanded = False
            self.issues_panel.setVisible(False)
        return res

    def _on_save_clicked(self) -> None:
        self.run_validation_now(run_ast=False)
        if self._has_blocking_errors:
            self._issues_expanded = True
            self.issues_panel.setVisible(True)
            return
        cat = str(self.category_combo.currentData() or self.category_combo.currentText() or "99_Custom")
        fname = self.filename_input.text().strip()
        content = self.code_edit.toPlainText()
        target = self.current_target
        self.save_requested.emit(cat, fname, content, target)

    def _on_revert_clicked(self) -> None:
        if self._source_rel_path:
            self.revert_requested.emit(self._source_rel_path)
