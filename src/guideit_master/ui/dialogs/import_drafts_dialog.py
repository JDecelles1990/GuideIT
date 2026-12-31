"""Frosted-glass 2-pane modal for reviewing, validating, and promoting external drafts."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from guideit_master.ai.ollama_explain_service import OllamaExplainClient
from guideit_master.ai.ollama_explain_spec import ExplainRequest
from guideit_master.core.event_bus import AppEventBus
from guideit_master.core.spellcheck_engine import SpellCheckMode, get_custom_dictionary_path
from guideit_master.core.pii_scrubber import (
    PiiScrubOptions,
    PiiScrubResult,
    format_scrub_summary,
    scrub_plain_text,
)
from guideit_master.guideit.draft_bridge import (
    ImportedDraftItem,
    assign_next_canonical_playbook_id,
    collect_existing_playbook_ids,
    discard_draft,
    prepare_draft_for_editor,
    promote_draft_to_library,
    resolve_draft_inbox_dirs,
    rewrite_draft_frontmatter,
    scan_playbook_drafts,
    validate_draft_markdown,
)
from guideit_master.guideit.frontmatter import FrontmatterError, parse_frontmatter
from guideit_master.guideit.taxonomy import load_taxonomy
from guideit_master.guideit.validator import is_draft_playbook_id
from guideit_master.models.playbook_editor_schemas import DOMAIN_ID_PREFIX, DOMAIN_SUBJECT_MAP
from guideit_master.paths import get_draft_inbox_dir, get_playbooks_dir, is_frozen
from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.dialogs.split_diff_dialog import SplitDiffDialog
from guideit_master.ui.explain_context_helper import attach_explain_context_action
from guideit_master.ui.widgets.explain_technically_bubble import ExplainTechnicallyBubble
from guideit_master.ui.widgets.pane_power_tools import (
    LineNumberGutter,
    PaneFindBar,
    PaneHighlightController,
    attach_line_number_gutter,
)
from guideit_master.ui.widgets.synonyms_popup import EditorLanguageToolsController


def _format_relative_age(file_path: Path) -> str:
    try:
        mtime = file_path.stat().st_mtime
    except OSError:
        return ""
    now = datetime.now(timezone.utc).timestamp()
    delta = max(0, int(now - mtime))
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


class ImportPlaybookDraftsDialog(QDialog):
    """Two-pane inbox dialog enforcing strict validation before writable library promotion."""

    draft_promoted = Signal(str, str)            # (playbook_id, promoted_file_path)
    open_in_editor_requested = Signal(str, str, str)  # (prepared_markdown, domain_id, draft_path)
    drafts_changed = Signal()

    def __init__(
        self,
        root_dir: Path,
        user_playbooks_dir: Path,
        user_scripts_dir: Path | None = None,
        inbox_dirs: list[Path] | None = None,
        event_bus: AppEventBus | None = None,
        explain_client: OllamaExplainClient | None = None,
        user_state_service: UserStateService | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.root_dir = root_dir.resolve()
        self.user_playbooks_dir = user_playbooks_dir.resolve()
        self.user_scripts_dir = user_scripts_dir.resolve() if user_scripts_dir is not None else None
        self._explicit_inbox_dirs = [Path(p).resolve() for p in inbox_dirs] if inbox_dirs is not None else None
        self._event_bus = event_bus
        self._explain_client = explain_client
        self._user_state_service = user_state_service
        self._explain_bubble: ExplainTechnicallyBubble | None = None
        self.last_diff_dialog: SplitDiffDialog | None = None

        self._drafts: list[ImportedDraftItem] = []
        self._current_draft: ImportedDraftItem | None = None
        self._current_errors: tuple[str, ...] = ()
        self._current_warnings: tuple[str, ...] = ()
        self._loading_selection = False
        self._domain_specs = self._load_domain_list()

        self.setWindowTitle("Import Playbook Drafts — Strict Validation Inbox")
        self.resize(980, 620)
        self.setMinimumSize(780, 500)
        self.setModal(True)

        self._validate_timer = QTimer(self)
        self._validate_timer.setSingleShot(True)
        self._validate_timer.setInterval(150)
        self._validate_timer.timeout.connect(self.validate_current_now)

        self._build_ui()
        self.refresh_drafts()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(980, 620)

    def _load_domain_list(self) -> list[tuple[str, str]]:
        try:
            taxonomy = load_taxonomy(self.root_dir)
            items = sorted(taxonomy.domains_by_folder.items(), key=lambda kv: kv[0])
            return [(folder, spec.subject) for folder, spec in items]
        except Exception:
            return sorted(DOMAIN_SUBJECT_MAP.items(), key=lambda kv: kv[0])

    def _inbox_dirs(self) -> list[Path]:
        if self._explicit_inbox_dirs is not None:
            return list(self._explicit_inbox_dirs)
        return resolve_draft_inbox_dirs()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Compact header row
        header = QHBoxLayout()
        title_lbl = QLabel("📥 Import Playbook Drafts", self)
        title_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #67E8F9;")
        header.addWidget(title_lbl)

        self.inbox_summary_label = QLabel("", self)
        self.inbox_summary_label.setStyleSheet("color: #94A3B8; font-size: 12px;")
        header.addWidget(self.inbox_summary_label)
        header.addStretch(1)
        root.addLayout(header)

        # Two-pane splitter
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)

        # --- Left Pane: Pending Drafts List ---
        left_card = QFrame(self.splitter)
        left_card.setObjectName("draftPaneCard")
        left_lay = QVBoxLayout(left_card)
        left_lay.setContentsMargins(10, 10, 10, 10)
        left_lay.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.refresh_btn = QPushButton("↻ Refresh", left_card)
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.setToolTip("Rescan bridge/drafts/ for new Markdown drafts")
        self.refresh_btn.clicked.connect(self.refresh_drafts)
        toolbar.addWidget(self.refresh_btn)

        self.open_folder_btn = QPushButton("📂 Open Folder", left_card)
        self.open_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_folder_btn.setToolTip("Open the bridge/drafts/ inbox folder")
        self.open_folder_btn.clicked.connect(self._open_inbox_folder)
        toolbar.addWidget(self.open_folder_btn)

        self.dismiss_btn = QPushButton("🗑️ Dismiss", left_card)
        self.dismiss_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dismiss_btn.setToolTip("Soft-dismiss selected draft by moving it to processed/")
        self.dismiss_btn.setEnabled(False)
        self.dismiss_btn.clicked.connect(self.dismiss_current_draft)
        toolbar.addWidget(self.dismiss_btn)
        left_lay.addLayout(toolbar)

        self.drafts_list = QListWidget(left_card)
        self.drafts_list.setObjectName("draftsInboxList")
        self.drafts_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.drafts_list.currentRowChanged.connect(self._on_draft_row_changed)
        left_lay.addWidget(self.drafts_list, 1)

        self.splitter.addWidget(left_card)

        # --- Right Pane: Validation Banner + Editable Markdown ---
        right_card = QFrame(self.splitter)
        right_card.setObjectName("draftPaneCard")
        right_lay = QVBoxLayout(right_card)
        right_lay.setContentsMargins(10, 10, 10, 10)
        right_lay.setSpacing(8)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)

        dom_lbl = QLabel("Domain:", right_card)
        dom_lbl.setStyleSheet("color: #CBD5E1; font-size: 12px; font-weight: 600;")
        meta_row.addWidget(dom_lbl)

        self.domain_combo = QComboBox(right_card)
        for folder, subject in self._domain_specs:
            self.domain_combo.addItem(f"{folder} — {subject}", folder)
        self.domain_combo.currentIndexChanged.connect(self._on_domain_changed)
        meta_row.addWidget(self.domain_combo, 1)

        self.auto_id_checkbox = QCheckBox("Auto-Assign ID", right_card)
        self.auto_id_checkbox.setChecked(True)
        self.auto_id_checkbox.toggled.connect(self._on_auto_id_toggled)
        meta_row.addWidget(self.auto_id_checkbox)

        self.target_combo = QComboBox(right_card)
        self.target_combo.addItem("User Library (user_playbooks/)", "user")
        if not is_frozen():
            self.target_combo.addItem("Repo playbooks/", "repo")
        else:
            self.target_combo.setVisible(False)
        meta_row.addWidget(self.target_combo)

        self.scrub_pii_btn = QPushButton("🛡️ Scrub PII", right_card)
        self.scrub_pii_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scrub_pii_btn.setToolTip(
            "Replace real emails, public IPs, GUIDs, secrets, phones, and user paths "
            "with GuideIT-compliant placeholders (single Ctrl+Z undo step)"
        )
        self.scrub_pii_btn.clicked.connect(self.scrub_current_draft_pii)
        meta_row.addWidget(self.scrub_pii_btn)

        self.diff_vs_existing_btn = QPushButton("⇄ Diff vs Existing", right_card)
        self.diff_vs_existing_btn.setObjectName("DiffVsExistingButton")
        self.diff_vs_existing_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.diff_vs_existing_btn.setToolTip(
            "Compare this draft side-by-side against an existing playbook in the same domain"
        )
        self.diff_vs_existing_btn.setEnabled(False)
        self.diff_vs_existing_btn.clicked.connect(lambda: self.open_diff_vs_existing())
        meta_row.addWidget(self.diff_vs_existing_btn)
        right_lay.addLayout(meta_row)

        # Compact bilingual Spell-Check toolbar strip
        lang_row = QHBoxLayout()
        lang_row.setSpacing(6)
        initial_spell_on = (
            self._user_state_service.get_spellcheck_enabled()
            if self._user_state_service is not None
            else True
        )
        initial_spell_mode: SpellCheckMode = (
            self._user_state_service.get_spellcheck_mode()  # type: ignore[assignment]
            if self._user_state_service is not None
            else "bilingual"
        )
        self.spell_toggle_btn = QPushButton("🔤 Spell", right_card)
        self.spell_toggle_btn.setCheckable(True)
        self.spell_toggle_btn.setChecked(initial_spell_on)
        self.spell_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.spell_toggle_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self.spell_toggle_btn.setToolTip(
            "Toggle live IT-safe bilingual EN/FR spell-check underlines (never modifies text)"
        )
        self.spell_toggle_btn.toggled.connect(self._on_spell_toggled)
        lang_row.addWidget(self.spell_toggle_btn)

        self.spell_mode_combo = QComboBox(right_card)
        self.spell_mode_combo.addItem("EN+FR", "bilingual")
        self.spell_mode_combo.addItem("EN", "en")
        self.spell_mode_combo.addItem("FR", "fr")
        idx = self.spell_mode_combo.findData(initial_spell_mode)
        self.spell_mode_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.spell_mode_combo.setFixedWidth(74)
        self.spell_mode_combo.setToolTip("Spell-check & Synonyms preferred language (Shift+F7)")
        self.spell_mode_combo.currentIndexChanged.connect(self._on_spell_mode_changed)
        lang_row.addWidget(self.spell_mode_combo)

        syn_hint = QLabel("Shift+F7: Bilingual Synonyms", right_card)
        syn_hint.setStyleSheet("color: #64748b; font-size: 10.5px; background: transparent;")
        lang_row.addWidget(syn_hint)
        lang_row.addStretch(1)
        right_lay.addLayout(lang_row)

        # Top strict validation banner
        self.validation_banner = QFrame(right_card)
        self.validation_banner.setObjectName("draftValidationBanner")
        self.validation_banner.setProperty("status", "ok")
        banner_lay = QVBoxLayout(self.validation_banner)
        banner_lay.setContentsMargins(10, 7, 10, 7)
        banner_lay.setSpacing(4)

        self.validation_summary_label = QLabel("Select a pending draft to inspect.", self.validation_banner)
        self.validation_summary_label.setStyleSheet("font-size: 12.5px; font-weight: 700; background: transparent;")
        banner_lay.addWidget(self.validation_summary_label)

        self.validation_details_edit = QPlainTextEdit(self.validation_banner)
        self.validation_details_edit.setReadOnly(True)
        self.validation_details_edit.setMaximumHeight(92)
        self.validation_details_edit.setStyleSheet(
            "QPlainTextEdit { background-color: rgba(9, 14, 28, 0.72); color: #F8FAFC; "
            "border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 4px; "
            "font-family: Consolas, monospace; font-size: 11px; }"
        )
        self.validation_details_edit.setVisible(False)
        banner_lay.addWidget(self.validation_details_edit)
        right_lay.addWidget(self.validation_banner)

        # Editable Markdown preview (native Ctrl+C/V/X/A/Z preserved)
        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.markdown_edit = QPlainTextEdit(right_card)
        self.markdown_edit.setFont(mono_font)
        self.markdown_edit.setPlaceholderText("Pending draft Markdown appears here for review and editing...")
        self.markdown_edit.textChanged.connect(self._on_markdown_changed)
        self.markdown_gutter: LineNumberGutter = attach_line_number_gutter(self.markdown_edit)
        self.markdown_highlighter = PaneHighlightController(self.markdown_edit, parent=self)
        self.find_bar = PaneFindBar(
            editor=self.markdown_edit,
            highlight_controller=self.markdown_highlighter,
            parent=right_card,
        )
        self.find_bar.status_message_requested.connect(
            lambda msg, _ms: self.status_label.setText(msg)
        )
        attach_explain_context_action(
            self.markdown_edit,
            "draft_editor",
            self._on_explain_requested,
        )
        self.language_tools = EditorLanguageToolsController(
            enabled=self.spell_toggle_btn.isChecked(),
            mode=str(self.spell_mode_combo.currentData() or "bilingual"),  # type: ignore[arg-type]
            dictionary_path=get_custom_dictionary_path(self.user_playbooks_dir.parent),
            parent=self,
        )
        self.language_tools.status_message_requested.connect(
            lambda msg, _ms: self.status_label.setText(msg)
        )
        self.language_tools.attach_editor(self.markdown_edit, self.markdown_highlighter)
        right_lay.addWidget(self.find_bar)
        right_lay.addWidget(self.markdown_edit, 1)

        self._find_shortcut = QShortcut(QKeySequence("Ctrl+Shift+F"), self)
        self._find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._find_shortcut.activated.connect(self._open_find_bar)

        self.splitter.addWidget(right_card)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([320, 640])
        root.addWidget(self.splitter, 1)

        # Footer action bar
        footer = QHBoxLayout()
        footer.setSpacing(8)

        self.open_in_editor_btn = QPushButton("✏️ Open in Playbook Editor", self)
        self.open_in_editor_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_in_editor_btn.setToolTip(
            "Load this draft into the structured Playbook Editor for further editing and script linking"
        )
        self.open_in_editor_btn.setEnabled(False)
        self.open_in_editor_btn.clicked.connect(self.open_current_in_editor)
        footer.addWidget(self.open_in_editor_btn)

        self.status_label = QLabel("", self)
        self.status_label.setStyleSheet("color: #94A3B8; font-size: 11.5px;")
        footer.addWidget(self.status_label, 1)

        self.promote_btn = QPushButton("🚀 Validate & Promote to Library", self)
        self.promote_btn.setObjectName("SuccessButton")
        self.promote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.promote_btn.setToolTip(
            "Run strict schema & PII checks and promote atomically into the writable library"
        )
        self.promote_btn.setEnabled(False)
        self.promote_btn.clicked.connect(self.promote_current_draft)
        footer.addWidget(self.promote_btn)

        self.close_btn = QPushButton("Close", self)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

    def _build_draft_item_widget(self, item: ImportedDraftItem) -> QWidget:
        card = QWidget(self.drafts_list)
        card.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(3)

        title_lbl = QLabel(item.title, card)
        title_lbl.setStyleSheet(
            "font-size: 12.5px; font-weight: 700; color: #F1F5F9; background: transparent;"
        )
        title_lbl.setWordWrap(False)
        lay.addWidget(title_lbl)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)

        dom_pill = QLabel(item.domain_id.split("_", 1)[0], card)
        dom_pill.setToolTip(item.domain_id)
        dom_pill.setStyleSheet(
            "background-color: rgba(30, 58, 138, 0.55); color: #93C5FD; "
            "border: 1px solid #3B82F6; border-radius: 4px; padding: 0px 5px; font-size: 10px; font-weight: 700;"
        )
        meta_row.addWidget(dom_pill)

        age_lbl = QLabel(_format_relative_age(item.file_path), card)
        age_lbl.setStyleSheet("color: #94A3B8; font-size: 10.5px; background: transparent;")
        meta_row.addWidget(age_lbl)
        meta_row.addStretch(1)

        if item.is_valid:
            status_lbl = QLabel("✅ Valid", card)
            status_lbl.setStyleSheet(
                "background-color: rgba(6, 78, 59, 0.70); color: #6EE7B7; "
                "border: 1px solid #10B981; border-radius: 4px; padding: 0px 6px; font-size: 10px; font-weight: 700;"
            )
        else:
            err_n = len(item.validation_errors)
            status_lbl = QLabel(f"🛑 {err_n} Error{'s' if err_n != 1 else ''}", card)
            status_lbl.setStyleSheet(
                "background-color: rgba(127, 29, 29, 0.75); color: #FCA5A5; "
                "border: 1px solid #EF4444; border-radius: 4px; padding: 0px 6px; font-size: 10px; font-weight: 700;"
            )
        meta_row.addWidget(status_lbl)
        lay.addLayout(meta_row)
        return card

    def refresh_drafts(self, *, select_path: Path | None = None) -> list[ImportedDraftItem]:
        """Rescan inbox directories and repopulate the left-hand drafts list."""
        prev_path = select_path or (self._current_draft.file_path if self._current_draft else None)
        self._drafts = scan_playbook_drafts(
            dirs=self._inbox_dirs(),
            root_dir=self.root_dir,
            user_scripts_dir=self.user_scripts_dir,
        )

        self.drafts_list.blockSignals(True)
        self.drafts_list.clear()
        select_row = -1
        for idx, item in enumerate(self._drafts):
            lw_item = QListWidgetItem(self.drafts_list)
            lw_item.setData(Qt.ItemDataRole.UserRole, str(item.file_path))
            lw_item.setToolTip(f"{item.filename}\n{item.file_path}")
            widget = self._build_draft_item_widget(item)
            lw_item.setSizeHint(QSize(280, max(48, widget.sizeHint().height())))
            self.drafts_list.addItem(lw_item)
            self.drafts_list.setItemWidget(lw_item, widget)
            if prev_path is not None and item.file_path == prev_path:
                select_row = idx
        self.drafts_list.blockSignals(False)

        count = len(self._drafts)
        valid_count = sum(1 for d in self._drafts if d.is_valid)
        self.inbox_summary_label.setText(
            f"{count} pending draft{'s' if count != 1 else ''} ({valid_count} ready)"
        )

        if count == 0:
            self._current_draft = None
            self._loading_selection = True
            self.markdown_edit.clear()
            self.markdown_edit.setReadOnly(True)
            self._loading_selection = False
            self.dismiss_btn.setEnabled(False)
            self.open_in_editor_btn.setEnabled(False)
            self.promote_btn.setEnabled(False)
            self.diff_vs_existing_btn.setEnabled(False)
            self._set_validation_banner(
                "ok",
                "Inbox is empty — drop .md drafts into bridge/drafts/ to review.",
                (),
                (),
            )
            self._update_auto_id_label()
            return self._drafts

        if select_row < 0:
            select_row = 0
        self.drafts_list.setCurrentRow(select_row)
        self._on_draft_row_changed(select_row)
        return self._drafts

    def _on_draft_row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self._drafts):
            self._current_draft = None
            self.dismiss_btn.setEnabled(False)
            self.open_in_editor_btn.setEnabled(False)
            self.promote_btn.setEnabled(False)
            self.diff_vs_existing_btn.setEnabled(False)
            return

        draft = self._drafts[row]
        self._current_draft = draft
        self._loading_selection = True
        try:
            self.markdown_edit.setReadOnly(False)
            self.markdown_edit.setPlainText(draft.raw_markdown)
            dom_idx = self.domain_combo.findData(draft.domain_id)
            if dom_idx >= 0:
                self.domain_combo.setCurrentIndex(dom_idx)
            self.auto_id_checkbox.setChecked(is_draft_playbook_id(draft.draft_id))
        finally:
            self._loading_selection = False

        self.dismiss_btn.setEnabled(True)
        self.open_in_editor_btn.setEnabled(True)
        self.diff_vs_existing_btn.setEnabled(True)
        self._update_auto_id_label()
        self.validate_current_now()
        if self.language_tools.enabled:
            self.language_tools.scan_now(self.markdown_edit)

    def _selected_domain_id(self) -> str:
        val = self.domain_combo.currentData()
        return str(val) if val else "03_Windows_Endpoints"

    def _target_root(self) -> Path:
        if not is_frozen() and self.target_combo.currentData() == "repo":
            return get_playbooks_dir(self.root_dir)
        return self.user_playbooks_dir

    def _update_auto_id_label(self) -> None:
        domain_id = self._selected_domain_id()
        prefix = DOMAIN_ID_PREFIX.get(domain_id, "win")
        try:
            existing_ids = collect_existing_playbook_ids(
                root_dir=self.root_dir,
                user_playbooks_dir=self._target_root(),
            )
            next_id = assign_next_canonical_playbook_id(domain_id, existing_ids)
        except Exception:
            next_id = f"{prefix}-001"
        self.auto_id_checkbox.setText(f"Auto-Assign ID ({next_id})")

    def _on_domain_changed(self, _index: int) -> None:
        if self._loading_selection or self._current_draft is None:
            return
        domain_id = self._selected_domain_id()
        subject = DOMAIN_SUBJECT_MAP.get(domain_id, "")
        current_text = self.markdown_edit.toPlainText()
        try:
            parse_frontmatter(current_text)
            updated = rewrite_draft_frontmatter(
                current_text,
                new_domain=domain_id,
                new_subject=subject,
            )
        except FrontmatterError:
            updated = current_text
        if updated != current_text:
            self._loading_selection = True
            self.markdown_edit.setPlainText(updated)
            self._loading_selection = False
        self._update_auto_id_label()
        self.validate_current_now()

    def _on_auto_id_toggled(self, _checked: bool) -> None:
        if self._loading_selection:
            return
        self.validate_current_now()

    def _on_markdown_changed(self) -> None:
        if self._loading_selection or self._current_draft is None:
            return
        self._validate_timer.start()

    def _set_validation_banner(
        self,
        status: str,
        summary: str,
        errors: tuple[str, ...],
        warnings: tuple[str, ...],
    ) -> None:
        self.validation_banner.setProperty("status", status)
        self.validation_banner.style().unpolish(self.validation_banner)
        self.validation_banner.style().polish(self.validation_banner)
        self.validation_summary_label.setText(summary)
        lines: list[str] = []
        for err in errors:
            lines.append(f"🛑 ERROR: {err}")
        for warn in warnings:
            lines.append(f"⚠️ WARN: {warn}")
        if lines:
            self.validation_details_edit.setPlainText("\n".join(lines))
            self.validation_details_edit.setVisible(True)
        else:
            self.validation_details_edit.clear()
            self.validation_details_edit.setVisible(False)

    def validate_current_now(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Synchronously run strict validation on the current editor text."""
        self._validate_timer.stop()
        if self._current_draft is None:
            self._current_errors = ()
            self._current_warnings = ()
            self.promote_btn.setEnabled(False)
            return (), ()

        domain_id = self._selected_domain_id()
        errors, warnings = validate_draft_markdown(
            self.markdown_edit.toPlainText(),
            rel_path=self._current_draft.filename,
            domain_id=domain_id,
            allow_draft_id=self.auto_id_checkbox.isChecked(),
            root_dir=self.root_dir,
            user_scripts_dir=self.user_scripts_dir,
        )
        self._current_errors = errors
        self._current_warnings = warnings

        if errors:
            status = "err"
            summary = f"🛑 {len(errors)} strict validation error(s) — fix before promoting"
            self.promote_btn.setEnabled(False)
            self.promote_btn.setToolTip(
                f"Blocked by {len(errors)} error(s). Fix PII, schema, or broken linked_scripts."
            )
        elif warnings:
            status = "warn"
            summary = f"⚠️ Ready to Promote ({len(warnings)} non-blocking warning(s))"
            self.promote_btn.setEnabled(True)
            self.promote_btn.setToolTip("Promote this validated draft into the playbook library")
        else:
            status = "ok"
            summary = "✅ Ready to Promote — schema, sections, links, and PII checks passed"
            self.promote_btn.setEnabled(True)
            self.promote_btn.setToolTip("Promote this validated draft into the playbook library")

        self._set_validation_banner(status, summary, errors, warnings)
        return errors, warnings

    def promote_current_draft(self) -> Path | None:
        """Promote the selected draft atomically if strict validation passes."""
        if self._current_draft is None:
            return None
        errors, _ = self.validate_current_now()
        if errors:
            return None

        draft = self._current_draft
        domain_id = self._selected_domain_id()
        target_root = self._target_root()
        try:
            promoted_path = promote_draft_to_library(
                draft.file_path,
                self.markdown_edit.toPlainText(),
                domain_id,
                target_root=target_root,
                archive_source=True,
                auto_assign_id=self.auto_id_checkbox.isChecked(),
                root_dir=self.root_dir,
                user_scripts_dir=self.user_scripts_dir,
            )
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Promotion Blocked",
                f"Could not promote draft:\n{exc}",
            )
            return None

        promoted_id = ""
        try:
            meta, _, _ = parse_frontmatter(promoted_path.read_text(encoding="utf-8"))
            promoted_id = str(meta.get("id", "")).strip()
        except Exception:
            parts = promoted_path.stem.split("-", 2)
            promoted_id = "-".join(parts[:2]) if len(parts) >= 2 else promoted_path.stem

        self.status_label.setText(f"✅ Promoted [{promoted_id}] → {promoted_path.name}")
        self.draft_promoted.emit(promoted_id, str(promoted_path))
        self.drafts_changed.emit()
        self.refresh_drafts()
        return promoted_path

    def dismiss_current_draft(self) -> Path | None:
        """Soft-dismiss the selected draft by moving it into ``processed/``."""
        if self._current_draft is None:
            return None
        try:
            archived_path = discard_draft(self._current_draft.file_path)
        except Exception as exc:
            QMessageBox.warning(self, "Dismiss Failed", f"Could not dismiss draft:\n{exc}")
            return None
        self.status_label.setText(f"Archived draft to processed/{archived_path.name}")
        self.drafts_changed.emit()
        self.refresh_drafts()
        return archived_path

    def open_current_in_editor(self) -> bool:
        """Hand the prepared draft off to the structured PlaybookEditorForm."""
        if self._current_draft is None:
            return False
        domain_id = self._selected_domain_id()
        prepared = prepare_draft_for_editor(
            self.markdown_edit.toPlainText(),
            domain_id=domain_id,
            root_dir=self.root_dir,
            user_playbooks_dir=self.user_playbooks_dir,
        )
        self.open_in_editor_requested.emit(
            prepared,
            domain_id,
            str(self._current_draft.file_path),
        )
        self.accept()
        return True

    def scrub_current_draft_pii(self) -> PiiScrubResult | None:
        """Scrub PII into GuideIT-compliant placeholders inside one Ctrl+Z undo block."""
        if self.markdown_edit.isReadOnly():
            return None
        current = self.markdown_edit.toPlainText()
        if not current.strip():
            return None
        result = scrub_plain_text(current, PiiScrubOptions(use_doc_placeholders=True))
        if result.total_redactions > 0:
            cursor = self.markdown_edit.textCursor()
            cursor.beginEditBlock()
            cursor.select(QTextCursor.SelectionType.Document)
            cursor.insertText(result.text)
            cursor.endEditBlock()
            self.markdown_edit.setTextCursor(cursor)
        summary = format_scrub_summary(result.counts)
        self.status_label.setText(f"🛡️ Scrubbed draft ({summary})")
        self.validate_current_now()
        return result

    def _on_explain_requested(
        self,
        req: ExplainRequest,
        anchor_global_pos: QPoint,
    ) -> int:
        if self._explain_bubble is None:
            self._explain_bubble = ExplainTechnicallyBubble(
                client=self._explain_client,
                event_bus=self._event_bus,
                parent=self,
            )
        return self._explain_bubble.show_for_request(
            req,
            anchor_global_pos,
            bounds_widget=self,
        )

    def _shutdown_explain_bubble(self) -> None:
        if self._explain_bubble is not None:
            self._explain_bubble.shutdown()

    def done(self, result: int) -> None:  # noqa: N802
        self._shutdown_explain_bubble()
        super().done(result)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._shutdown_explain_bubble()
        super().closeEvent(event)

    def _on_spell_toggled(self, checked: bool) -> None:
        self.language_tools.set_enabled(bool(checked))
        if self._user_state_service is not None:
            self._user_state_service.set_spellcheck_enabled(bool(checked))

    def _on_spell_mode_changed(self, _index: int) -> None:
        mode = str(self.spell_mode_combo.currentData() or "bilingual")
        self.language_tools.set_mode(mode)  # type: ignore[arg-type]
        if self._user_state_service is not None:
            self._user_state_service.set_spellcheck_mode(mode)

    def _collect_domain_baseline_choices(self, domain_id: str) -> tuple[list[tuple[str, str]], int]:
        """Collect existing playbooks in the domain (plus user overrides) and pick closest match."""
        choices: list[tuple[str, str]] = []
        seen_names: set[str] = set()
        for base_label, root_dir in (
            ("user_playbooks", self.user_playbooks_dir),
            ("playbooks", get_playbooks_dir(self.root_dir)),
        ):
            dom_dir = root_dir / domain_id
            if not dom_dir.is_dir():
                continue
            for md_file in sorted(dom_dir.glob("*.md")):
                if md_file.name.lower() == "readme.md" or md_file.name in seen_names:
                    continue
                seen_names.add(md_file.name)
                try:
                    content = md_file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                choices.append((f"{base_label}/{domain_id}/{md_file.name}", content))

        if not choices or self._current_draft is None:
            return choices, 0
        draft_tokens = set(
            (self._current_draft.title + " " + self._current_draft.filename)
            .lower()
            .replace("-", " ")
            .replace("_", " ")
            .split()
        )
        best_idx = 0
        best_score = -1
        for idx, (label, _content) in enumerate(choices):
            stem = Path(label).stem.lower().replace("-", " ").replace("_", " ")
            score = len(draft_tokens & set(stem.split()))
            if score > best_score:
                best_score = score
                best_idx = idx
        return choices, best_idx

    def open_diff_vs_existing(self, *, exec_dialog: bool = True) -> SplitDiffDialog | None:
        """Open SplitDiffDialog comparing the incoming draft against an existing domain playbook."""
        if self._current_draft is None:
            return None
        domain_id = self._selected_domain_id()
        choices, best_idx = self._collect_domain_baseline_choices(domain_id)
        if not choices:
            self.status_label.setText(f"No existing playbooks found in {domain_id} to diff.")
            return None
        left_label, left_text = choices[best_idx]
        dlg = SplitDiffDialog(
            left_text=left_text,
            right_text=self.markdown_edit.toPlainText(),
            left_label=left_label,
            right_label=f"Draft: {self._current_draft.filename}",
            baseline_choices=choices,
            initial_baseline_index=best_idx,
            window_title=f"Diff Draft vs Existing — {self._current_draft.filename}",
            parent=self,
        )
        self.last_diff_dialog = dlg
        if exec_dialog:
            dlg.exec()
        return dlg

    def _open_find_bar(self) -> None:
        sel = ""
        cur = self.markdown_edit.textCursor()
        if cur.hasSelection():
            sel = cur.selectedText()
        self.find_bar.open_bar(prefill=sel or None)

    def _open_inbox_folder(self) -> None:
        dirs = self._inbox_dirs()
        target = dirs[0] if dirs else get_draft_inbox_dir(create=True)
        target.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(
                self,
                "Open Folder Failed",
                f"Could not open inbox folder:\n{target}",
            )
