"""Right-pane interactive Playbook Creator & Editor widget with live PII & schema checks."""

from __future__ import annotations

from datetime import date
import difflib
import html
from pathlib import Path
import re
from typing import Callable
from urllib.parse import urlencode

from PySide6.QtCore import QStringListModel, Qt, QTimer, Signal
from PySide6.QtGui import QFocusEvent, QFont, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from guideit_master.guideit.models import ValidationIssue
from guideit_master.guideit.playbook_serializer import (
    compute_next_playbook_id,
    format_client_update_snippets,
    parse_playbook_md,
    resolve_draft_rel_path,
    serialize_playbook_md,
    split_client_update_snippets,
)
from guideit_master.guideit.search import get_playbook_titles, list_facets
from guideit_master.guideit.taxonomy import DomainSpec, load_taxonomy
from guideit_master.guideit.ui.theme import ACCENT, BG_ELEVATED, BORDER, TEXT_DIM, TEXT_MUTED
from guideit_master.guideit.ui.widgets.draft_from_notes_dialog import DraftFromNotesDialog
from guideit_master.guideit.ui.widgets.playbook_viewer import PlaybookViewer
from guideit_master.guideit.validator import validate_draft
from guideit_master.models.playbook_editor_schemas import (
    CANONICAL_SECTIONS,
    DOMAIN_SUBJECT_MAP,
    OPTIONAL_SECTIONS,
    REQUIRED_SECTIONS,
    BilingualClientUpdateResponse,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookDraft,
    PlaybookFrontmatter,
    PlaybookLinkSuggestion,
    ScriptLinkSuggestion,
    SuggestMetadataAndLinksResponse,
)
from guideit_master.core.spellcheck_engine import SpellCheckMode, get_custom_dictionary_path
from guideit_master.paths import get_bundle_dir, get_playbooks_dir, is_frozen
from guideit_master.services.catalog_context_builder import CatalogContextBuilder
from guideit_master.services.cross_link_service import CrossLinkService, LinkedScriptSummary
from guideit_master.services.playbook_ollama_service import (
    OllamaHealthStatus,
    PlaybookOllamaService,
)
from guideit_master.services.skill_document_service import (
    SKILL_PLAYBOOK_FORM,
    SkillDocumentService,
)
from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.flow_layout import FlowLayout
from guideit_master.ui.neon_fx import (
    PLAYBOOKS_PALETTE,
    SPLIT_SCROLL_PALETTE,
    NeonAnimatedScrollBar,
    NeonFxClock,
    NeonPanelFrame,
)
from guideit_master.ui.playbook_ollama_worker import OllamaWorkerManager
from guideit_master.ui.skill_editor_dialog import SkillActionBar
from guideit_master.ui.widgets.pane_power_tools import (
    LineNumberGutter,
    PaneHighlightController,
    attach_line_number_gutter,
)
from guideit_master.ui.widgets.synonyms_popup import EditorLanguageToolsController

_CLIENT_SNIPPETS_HEADING = "Client Update Snippets (EN / FR)"
_DEFAULT_OS_OPTIONS = ["windows", "macos", "linux", "ios", "android", "cross_platform"]
_DEFAULT_ENV_OPTIONS = [
    "hybrid_ad",
    "on_prem_ad",
    "entra_id",
    "m365",
    "google_workspace",
    "intune",
    "network",
    "cloud_infra",
    "azure",
    "datacenter",
    "local_endpoint",
    "saas",
]

_SECTION_LABELS: dict[str, tuple[str, str, bool]] = {
    "Fast Triage (Under 2 Minutes)": (
        "Fast Triage (Under 2 Minutes)",
        "Scoping questions and initial classification...",
        True,
    ),
    "Read-Only Diagnostics (L1-L2)": (
        "Read-Only Diagnostics (L1-L2)",
        "Non-destructive L1 GUI checks and L2 inspection commands...",
        True,
    ),
    "Deep-Dive Investigation (L3)": (
        "Deep-Dive Investigation (L3)",
        "Advanced logs, Event IDs, traces, or protocol checks...",
        True,
    ),
    "Remediation (Confirm Before Running)": (
        "Remediation (Confirm Before Running)",
        "Prefix state-changing steps with [REMEDIATION — CONFIRM BEFORE RUNNING]...",
        True,
    ),
    "Verification & Post-Fix Checks": (
        "Verification & Post-Fix Checks",
        "Confirm recovery and end-user sign-off steps...",
        True,
    ),
    "Cross-Subject Escalation & Pivot Links": (
        "Cross-Subject Escalation & Pivot Links",
        "Optional escalation criteria and relative pivot links...",
        False,
    ),
    "Useful Links & External Tools": (
        "Useful Links & External Tools",
        "Optional vendor status pages, portals, and lookup utilities...",
        False,
    ),
}


class _SectionTextEdit(QPlainTextEdit):
    """QPlainTextEdit emitting ``focused(section_key)`` while preserving native edit keys."""

    focused = Signal(str)

    def __init__(self, section_key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.section_key = section_key
        self.setTabChangesFocus(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        self.setObjectName("editorSectionEdit")

    def focusInEvent(self, event: QFocusEvent) -> None:  # noqa: N802
        self.focused.emit(self.section_key)
        super().focusInEvent(event)


def _split_csv(text: str) -> list[str]:
    return [part.strip() for part in (text or "").replace("\n", ",").split(",") if part.strip()]


class _RemovablePill(QFrame):
    """Compact pill badge with a clickable × remove button."""

    removed = Signal(str)

    def __init__(
        self,
        value: str,
        display_text: str | None = None,
        *,
        badges: list[tuple[str, str, str, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.value = value
        self.setObjectName("editorPill")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(7, 2, 4, 2)
        layout.setSpacing(4)

        lbl = QLabel(display_text or value, self)
        lbl.setStyleSheet(
            "color: #E2E8F0; font-size: 11px; font-weight: 600; background: transparent;"
        )
        layout.addWidget(lbl)

        for badge_txt, bg, border, fg in badges or ():
            b = QLabel(badge_txt, self)
            b.setStyleSheet(
                f"background-color: {bg}; color: {fg}; border: 1px solid {border}; "
                "border-radius: 3px; padding: 0px 4px; font-size: 9.5px; font-weight: 700;"
            )
            layout.addWidget(b)

        rm_btn = QPushButton("×", self)
        rm_btn.setObjectName("editorPillRemove")
        rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        rm_btn.setFixedSize(16, 16)
        rm_btn.setToolTip(f"Remove {value}")
        rm_btn.clicked.connect(lambda: self.removed.emit(self.value))
        layout.addWidget(rm_btn)


_FENCE_STRIP_RE = re.compile(
    r"^\s*```(?:markdown|md|yaml)?\s*\r?\n(.*?)\r?\n```\s*$",
    re.DOTALL | re.IGNORECASE,
)


def _strip_markdown_fence(raw_text: str) -> str:
    text = (raw_text or "").strip()
    m = _FENCE_STRIP_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


class PastePlaybookMarkdownDialog(QDialog):
    """Modal for pasting Canonical GuideIT Markdown generated with SKILL.md."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.pasted_markdown: str = ""
        self.setWindowTitle("Paste AI Output → Fill Playbook Form")
        self.setMinimumSize(680, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        hint = QLabel(
            "Paste the Canonical GuideIT Markdown (YAML frontmatter + exact ## headings) "
            "generated using Playbook SKILL.md. Outer ```markdown fences are stripped automatically.",
            self,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11.5px; background: transparent;")
        root.addWidget(hint)

        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.text_edit = QPlainTextEdit(self)
        self.text_edit.setFont(mono_font)
        self.text_edit.setPlaceholderText("---\nid: \"prt-101\"\ndomain: \"05_Printers_Devices\"\n...")
        self.text_edit.setStyleSheet(
            "QPlainTextEdit { background-color: #0b1120; color: #e2e8f0; "
            "border: 1px solid #334155; border-radius: 6px; padding: 8px; }"
        )
        root.addWidget(self.text_edit, 1)

        btn_row = QHBoxLayout()
        paste_clip_btn = QPushButton("📋 Paste from Clipboard", self)
        paste_clip_btn.clicked.connect(self._paste_from_clipboard)
        btn_row.addWidget(paste_clip_btn)
        btn_row.addStretch(1)

        cancel_btn = QPushButton("Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        apply_btn = QPushButton("✨ Parse & Fill Form", self)
        apply_btn.setObjectName("SuccessButton")
        apply_btn.clicked.connect(self._on_apply)
        btn_row.addWidget(apply_btn)
        root.addLayout(btn_row)

    def _paste_from_clipboard(self) -> None:
        clip = QApplication.clipboard()
        if clip is not None:
            self.text_edit.setPlainText(clip.text() or "")

    def _on_apply(self) -> None:
        text = self.text_edit.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "Empty Output", "Paste Canonical GuideIT Markdown first.")
            return
        self.pasted_markdown = text
        self.accept()


class PlaybookEditorForm(NeonPanelFrame):
    """Structured interactive creator/editor for GuideIT Markdown playbooks."""

    save_requested = Signal(object, str)  # (PlaybookDraft, "user" | "repo")
    revert_requested = Signal(str, str)  # (playbook_id, rel_path)
    cancel_requested = Signal()
    dirty_changed = Signal(bool)
    focused_section_changed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        root_dir: Path | None = None,
        db_path: Path | None = None,
        user_playbooks_dir: Path | None = None,
        user_state_service: UserStateService | None = None,
        cross_link_service: CrossLinkService | None = None,
        ollama_service: PlaybookOllamaService | None = None,
        ollama_worker: OllamaWorkerManager | None = None,
        skill_service: SkillDocumentService | None = None,
        neon_clock: NeonFxClock | None = None,
    ) -> None:
        super().__init__(PLAYBOOKS_PALETTE, neon_clock, parent=parent)
        self._neon_clock = neon_clock if neon_clock is not None else NeonFxClock(parent=self)
        if neon_clock is None:
            self.set_clock(self._neon_clock)
        self.setObjectName("editorPane")

        self.root_dir = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
        self.db_path = db_path.resolve() if db_path is not None else None
        self.user_playbooks_dir = (
            user_playbooks_dir.resolve() if user_playbooks_dir is not None else None
        )
        self._user_state_service = user_state_service
        self.cross_link_service = cross_link_service

        if skill_service is not None:
            self.skill_service = skill_service
        else:
            derived_user_skills = (
                (self.user_playbooks_dir.parent / "user_skills")
                if self.user_playbooks_dir is not None
                else None
            )
            self.skill_service = SkillDocumentService(
                root_dir=self.root_dir,
                user_skills_dir=derived_user_skills,
            )

        if ollama_service is not None:
            self.ollama_service = ollama_service
        else:
            ps_db = (
                self.cross_link_service.psstore_db_path
                if self.cross_link_service is not None
                else None
            )
            builder = CatalogContextBuilder(
                guideit_db_path=self.db_path,
                psstore_db_path=ps_db,
                root_dir=self.root_dir,
            )
            self.ollama_service = PlaybookOllamaService(
                context_builder=builder,
                skill_service=self.skill_service,
            )
        self._owns_ollama_service = ollama_service is None
        self.ollama_worker = (
            ollama_worker
            if ollama_worker is not None
            else OllamaWorkerManager(service=self.ollama_service, parent=self)
        )

        self._domain_specs: dict[str, DomainSpec] = {}
        self._os_options: list[str] = list(_DEFAULT_OS_OPTIONS)
        self._env_options: list[str] = list(_DEFAULT_ENV_OPTIONS)
        self._load_taxonomy_meta()

        self._mode: str = "new"  # "new" | "edit"
        self._dirty: bool = False
        self._loading: bool = False
        self._id_manually_edited: bool = False
        self._source_rel_path: str | None = None
        self._source_kind: str = "new"  # "bundled" | "user" | "new"
        self._is_override: bool = False
        self._bundled_exists: bool = False
        self._extra_frontmatter: dict[str, object] = {}
        self._last_issues: list[ValidationIssue] = []
        self._has_blocking_errors: bool = False

        self._tags: list[str] = []
        self._related_ids: list[str] = []
        self._linked_scripts: list[str] = []
        self._titles_by_id: dict[str, str] = {}
        self._script_summaries_by_path: dict[str, LinkedScriptSummary] = {}
        self._os_checkboxes: dict[str, QCheckBox] = {}
        self._env_checkboxes: dict[str, QCheckBox] = {}
        self.section_edits: dict[str, _SectionTextEdit] = {}
        self.section_gutters: dict[str, LineNumberGutter] = {}
        self.section_highlighters: dict[str, PaneHighlightController] = {}
        self.section_ai_slots: dict[str, QHBoxLayout] = {}
        self.section_enhance_buttons: dict[str, QPushButton] = {}
        self._focused_section: str = REQUIRED_SECTIONS[0]
        self._extra_md_expanded = False
        self._issues_expanded = False

        # AI state (Pass 4)
        self._ollama_ready = False
        self._ollama_task_meta: dict[str, tuple[str, str]] = {}  # task_id -> (kind, section_key)
        self._pending_ai_kind: str = ""  # "enhance" | "bilingual" | ""
        self._pending_enhance_section: str = ""
        self._pending_enhance_resp: EnhanceSectionResponse | None = None
        self._pending_bilingual_resp: BilingualClientUpdateResponse | None = None
        self._current_suggestions: SuggestMetadataAndLinksResponse | None = None
        self._chip_playbook_links: list[PlaybookLinkSuggestion] = []
        self._chip_script_links: list[ScriptLinkSuggestion] = []
        self._chip_tags: list[str] = []
        self.queued_reciprocal_ids: list[str] = []

        self._validation_timer = QTimer(self)
        self._validation_timer.setSingleShot(True)
        self._validation_timer.setInterval(500)
        self._validation_timer.timeout.connect(self.run_validation_now)

        self._build_ui()
        self._attach_language_tools()
        self._connect_ollama_worker()
        self._setup_shortcuts()
        self.refresh_picker_sources()
        self._apply_ollama_health_state(
            OllamaHealthStatus(available=False, model_installed=False, installed_models=[], error=None),
            initial=True,
        )

    # ------------------------------------------------------------------
    # Properties & Helpers
    # ------------------------------------------------------------------

    @property
    def is_dirty(self) -> bool:
        return self._dirty

    def explainable_text_widgets(self) -> list[QPlainTextEdit]:
        """Return editable Markdown/prose text widgets eligible for ✨ Explain Technically."""
        widgets: list[QPlainTextEdit] = list(self.section_edits.values())
        for name in ("client_en_edit", "client_fr_edit", "extra_md_edit"):
            w = getattr(self, name, None)
            if isinstance(w, QPlainTextEdit):
                widgets.append(w)
        return widgets

    @property
    def last_issues(self) -> list[ValidationIssue]:
        return list(self._last_issues)

    @property
    def has_blocking_errors(self) -> bool:
        return self._has_blocking_errors

    @property
    def current_target(self) -> str:
        if is_frozen():
            return "user"
        data = self.target_combo.currentData()
        return str(data) if data in ("user", "repo") else "user"

    def set_cross_link_service(self, service: CrossLinkService | None) -> None:
        self.cross_link_service = service
        if self._owns_ollama_service and service is not None:
            builder = CatalogContextBuilder(
                guideit_db_path=self.db_path,
                psstore_db_path=service.psstore_db_path,
                root_dir=self.root_dir,
            )
            self.ollama_service.context_builder = builder
        self.refresh_picker_sources()

    def set_ollama_service(
        self,
        service: PlaybookOllamaService,
        worker: OllamaWorkerManager | None = None,
    ) -> None:
        """Replace injected Ollama service (used by tests and custom shell wiring)."""
        self.ollama_service = service
        self._owns_ollama_service = False
        if worker is not None:
            self.ollama_worker = worker
            self._connect_ollama_worker()
        else:
            self.ollama_worker.service = service

    def consume_queued_reciprocal_ids(self) -> list[str]:
        """Return and clear queued reciprocal playbook IDs on Save."""
        items = list(dict.fromkeys(self.queued_reciprocal_ids))
        self.queued_reciprocal_ids.clear()
        return items

    def split_scrollbars(self) -> list[NeonAnimatedScrollBar]:
        return [self._v_scroll, self._h_scroll] + self.preview_viewer.split_scrollbars()

    def set_split_scroll_active(self, active: bool) -> None:
        self._v_scroll.set_split_active(active)
        self._h_scroll.set_split_active(active)
        self.preview_viewer.set_split_scroll_active(active)

    def _load_taxonomy_meta(self) -> None:
        try:
            tax = load_taxonomy(self.root_dir)
            self._domain_specs = dict(tax.domains_by_folder)
            os_enum = tax.schema.enums.get("os", [])
            env_enum = tax.schema.enums.get("environment", [])
            if os_enum:
                self._os_options = list(os_enum)
            if env_enum:
                self._env_options = list(env_enum)
        except Exception:
            self._domain_specs = {}

    def _attach_language_tools(self) -> None:
        dict_dir = self.user_playbooks_dir.parent if self.user_playbooks_dir is not None else None
        dict_path = get_custom_dictionary_path(dict_dir) if dict_dir is not None else None
        self.language_tools = EditorLanguageToolsController(
            enabled=self.spell_toggle_btn.isChecked(),
            mode=str(self.spell_mode_combo.currentData() or "bilingual"),  # type: ignore[arg-type]
            dictionary_path=dict_path,
            parent=self,
        )
        for heading, edit in self.section_edits.items():
            hl = self.section_highlighters.get(heading)
            if hl is not None:
                self.language_tools.attach_editor(edit, hl)
        self.language_tools.attach_editor(self.client_en_edit, self.client_en_highlighter)
        self.language_tools.attach_editor(self.client_fr_edit, self.client_fr_highlighter)
        self.language_tools.attach_editor(self.extra_md_edit, self.extra_md_highlighter)

    def _on_spell_toggled(self, checked: bool) -> None:
        self.language_tools.set_enabled(bool(checked))
        if self._user_state_service is not None:
            self._user_state_service.set_spellcheck_enabled(bool(checked))

    def _on_spell_mode_changed(self, _index: int) -> None:
        mode = str(self.spell_mode_combo.currentData() or "bilingual")
        self.language_tools.set_mode(mode)  # type: ignore[arg-type]
        if self._user_state_service is not None:
            self._user_state_service.set_spellcheck_mode(mode)

    def _setup_shortcuts(self) -> None:
        # Editor-scoped Ctrl+Shift+S so global Ctrl+S (Save Report) remains untouched.
        self.save_shortcut = QShortcut(QKeySequence("Ctrl+Shift+S"), self)
        self.save_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.save_shortcut.activated.connect(self._on_save_clicked)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_top_bar())

        self.skill_action_bar = SkillActionBar(
            SKILL_PLAYBOOK_FORM, self.skill_service, parent=self
        )
        self.paste_ai_md_btn = QPushButton("📥 Paste AI Output → Fill Form", self.skill_action_bar)
        self.paste_ai_md_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.paste_ai_md_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        self.paste_ai_md_btn.setToolTip(
            "Parse Canonical GuideIT Markdown (YAML frontmatter + ## headings) generated with "
            "Playbook SKILL.md directly into every form field"
        )
        self.paste_ai_md_btn.clicked.connect(self.open_paste_markdown_dialog)
        self.skill_action_bar.extra_slot.addWidget(self.paste_ai_md_btn)
        root_layout.addWidget(self.skill_action_bar)

        # Body stack: 0 = structured editor form, 1 = live Markdown preview
        self.body_stack = QStackedWidget(self)

        self.scroll_area = QScrollArea(self.body_stack)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setStyleSheet("background: transparent;")
        self._v_scroll = NeonAnimatedScrollBar(
            Qt.Orientation.Vertical, SPLIT_SCROLL_PALETTE, self._neon_clock, self.scroll_area
        )
        self._h_scroll = NeonAnimatedScrollBar(
            Qt.Orientation.Horizontal, SPLIT_SCROLL_PALETTE, self._neon_clock, self.scroll_area
        )
        self.scroll_area.setVerticalScrollBar(self._v_scroll)
        self.scroll_area.setHorizontalScrollBar(self._h_scroll)

        form_host = QWidget(self.scroll_area)
        form_host.setStyleSheet("background: transparent;")
        self._form_layout = QVBoxLayout(form_host)
        self._form_layout.setContentsMargins(14, 12, 14, 18)
        self._form_layout.setSpacing(12)

        self._form_layout.addWidget(self._build_frontmatter_card())
        self._form_layout.addWidget(self._build_cross_links_card())
        self._form_layout.addWidget(self._build_sections_card())
        self._form_layout.addWidget(self._build_extra_markdown_card())
        self._form_layout.addStretch(1)

        self.scroll_area.setWidget(form_host)
        self.body_stack.addWidget(self.scroll_area)

        self.preview_viewer = PlaybookViewer(self.body_stack, neon_clock=self._neon_clock)
        self.body_stack.addWidget(self.preview_viewer)

        root_layout.addWidget(self.body_stack, stretch=1)
        root_layout.addWidget(self._build_ai_chips_panel())
        root_layout.addWidget(self._build_ai_drawer())
        root_layout.addWidget(self._build_compliance_footer())

    def _build_top_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("editorTopBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        self.mode_badge = QLabel("New Playbook", bar)
        self.mode_badge.setObjectName("editorModeBadge")
        layout.addWidget(self.mode_badge)

        self.dirty_label = QLabel("*", bar)
        self.dirty_label.setStyleSheet(
            "color: #FBBF24; font-size: 16px; font-weight: 800; background: transparent;"
        )
        self.dirty_label.setToolTip("Unsaved changes")
        self.dirty_label.setVisible(False)
        layout.addWidget(self.dirty_label)

        self.target_combo = QComboBox(bar)
        self.target_combo.setObjectName("editorTargetCombo")
        self.target_combo.addItem("User Overlay", "user")
        self.target_combo.addItem("Repo (playbooks/)", "repo")
        self.target_combo.setToolTip(
            "Save destination: User Overlay (data/user_playbooks/) or Repo (playbooks/)"
        )
        self.target_combo.setFixedWidth(148)
        self.target_combo.currentIndexChanged.connect(self._update_mode_badge)
        if is_frozen():
            self.target_combo.setCurrentIndex(0)
            self.target_combo.setVisible(False)
        layout.addWidget(self.target_combo)

        layout.addStretch(1)

        # Pass 4 AI toolbar controls inside ai_toolbar_slot
        self.ai_toolbar_slot = QHBoxLayout()
        self.ai_toolbar_slot.setContentsMargins(0, 0, 0, 0)
        self.ai_toolbar_slot.setSpacing(6)

        self.ollama_status_pill = QPushButton("Ollama offline", bar)
        self.ollama_status_pill.setObjectName("ollamaHealthPill")
        self.ollama_status_pill.setProperty("status", "offline")
        self.ollama_status_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ollama_status_pill.setToolTip("Click to check local Ollama availability")
        self.ollama_status_pill.clicked.connect(self.probe_ollama_health)
        self.ai_toolbar_slot.addWidget(self.ollama_status_pill)

        self.ai_busy_label = QLabel("", bar)
        self.ai_busy_label.setStyleSheet(
            f"color: {ACCENT}; font-size: 11px; background: transparent;"
        )
        self.ai_busy_label.setVisible(False)
        self.ai_toolbar_slot.addWidget(self.ai_busy_label)

        self.ai_cancel_btn = QPushButton("✕ Cancel AI", bar)
        self.ai_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_cancel_btn.setToolTip("Cancel active local Ollama request")
        self.ai_cancel_btn.clicked.connect(self.cancel_active_ai)
        self.ai_cancel_btn.setVisible(False)
        self.ai_toolbar_slot.addWidget(self.ai_cancel_btn)

        self.ai_suggest_btn = QPushButton("✨ Suggest Tags & Links", bar)
        self.ai_suggest_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_suggest_btn.setToolTip(
            "Ask local Ollama to suggest taxonomy tags, related playbooks, and scripts"
        )
        self.ai_suggest_btn.clicked.connect(self.trigger_suggest_metadata_and_links)
        self.ai_toolbar_slot.addWidget(self.ai_suggest_btn)

        self.ai_draft_notes_btn = QPushButton("📋 Draft from Notes", bar)
        self.ai_draft_notes_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_draft_notes_btn.setToolTip(
            "Convert raw anonymized ticket notes into a structured playbook draft"
        )
        self.ai_draft_notes_btn.clicked.connect(self.open_draft_from_notes_dialog)
        self.ai_toolbar_slot.addWidget(self.ai_draft_notes_btn)

        layout.addLayout(self.ai_toolbar_slot)

        self.preview_btn = QPushButton("👁 Preview", bar)
        self.preview_btn.setCheckable(True)
        self.preview_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_btn.setToolTip("Toggle live rendered Markdown preview")
        self.preview_btn.toggled.connect(self._on_preview_toggled)
        layout.addWidget(self.preview_btn)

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
        self.spell_toggle_btn = QPushButton("🔤 Spell", bar)
        self.spell_toggle_btn.setCheckable(True)
        self.spell_toggle_btn.setChecked(initial_spell_on)
        self.spell_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.spell_toggle_btn.setToolTip(
            "Toggle live IT-safe bilingual EN/FR spell-check underlines (never modifies text)"
        )
        self.spell_toggle_btn.toggled.connect(self._on_spell_toggled)
        layout.addWidget(self.spell_toggle_btn)

        self.spell_mode_combo = QComboBox(bar)
        self.spell_mode_combo.addItem("EN+FR", "bilingual")
        self.spell_mode_combo.addItem("EN", "en")
        self.spell_mode_combo.addItem("FR", "fr")
        s_idx = self.spell_mode_combo.findData(initial_spell_mode)
        self.spell_mode_combo.setCurrentIndex(s_idx if s_idx >= 0 else 0)
        self.spell_mode_combo.setFixedWidth(72)
        self.spell_mode_combo.setToolTip("Spell-check & Synonyms preferred language (Shift+F7)")
        self.spell_mode_combo.currentIndexChanged.connect(self._on_spell_mode_changed)
        layout.addWidget(self.spell_mode_combo)

        self.revert_btn = QPushButton("↩ Revert to Bundled", bar)
        self.revert_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.revert_btn.setToolTip("Delete user override and restore the bundled playbook")
        self.revert_btn.clicked.connect(self._on_revert_clicked)
        self.revert_btn.setVisible(False)
        layout.addWidget(self.revert_btn)

        self.cancel_btn = QPushButton("✕ Cancel", bar)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setToolTip("Close editor (Esc)")
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)
        layout.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("💾 Save", bar)
        self.save_btn.setObjectName("SuccessButton")
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.setToolTip("Save playbook and update FTS5 index (Ctrl+Shift+S)")
        self.save_btn.clicked.connect(self._on_save_clicked)
        layout.addWidget(self.save_btn)

        return bar

    def _make_card(self, title: str, right_slot: QHBoxLayout | None = None) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(self)
        card.setObjectName("editorCard")
        outer = QVBoxLayout(card)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(8)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        lbl = QLabel(title, card)
        lbl.setStyleSheet(
            f"color: {ACCENT}; font-size: 12.5px; font-weight: 700; background: transparent;"
        )
        head.addWidget(lbl)
        head.addStretch(1)
        if right_slot is not None:
            head.addLayout(right_slot)
        outer.addLayout(head)
        return card, outer

    def _build_frontmatter_card(self) -> QFrame:
        card, layout = self._make_card("📋 Frontmatter & Metadata")

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)

        lbl_domain = QLabel("Domain", card)
        lbl_domain.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.domain_combo = QComboBox(card)
        for folder in DOMAIN_SUBJECT_MAP:
            self.domain_combo.addItem(folder, folder)
        self.domain_combo.currentIndexChanged.connect(self._on_domain_changed)

        lbl_id = QLabel("Playbook ID", card)
        lbl_id.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.id_input = QLineEdit(card)
        self.id_input.setPlaceholderText("id-001")
        self.id_input.textEdited.connect(self._on_id_manually_edited)
        self.id_input.textChanged.connect(self._on_field_edited)

        self.auto_id_cb = QCheckBox("Auto", card)
        self.auto_id_cb.setChecked(True)
        self.auto_id_cb.setToolTip(
            "Automatically assign Playbook ID from Domain and Subcategory (100-series blocks)"
        )
        self.auto_id_cb.toggled.connect(self._on_auto_id_toggled)

        id_row = QHBoxLayout()
        id_row.setContentsMargins(0, 0, 0, 0)
        id_row.setSpacing(6)
        id_row.addWidget(self.id_input, stretch=1)
        id_row.addWidget(self.auto_id_cb)

        lbl_subcat = QLabel("Subcategory", card)
        lbl_subcat.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.subcategory_combo = QComboBox(card)
        self.subcategory_combo.currentIndexChanged.connect(self._on_subcategory_changed)

        grid.addWidget(lbl_domain, 0, 0)
        grid.addWidget(self.domain_combo, 0, 1)
        grid.addWidget(lbl_id, 0, 2)
        grid.addLayout(id_row, 0, 3)

        lbl_title = QLabel("Title", card)
        lbl_title.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.title_input = QLineEdit(card)
        self.title_input.setPlaceholderText("Concise troubleshooting title...")
        self.title_input.textChanged.connect(self._on_field_edited)
        grid.addWidget(lbl_title, 1, 0)
        grid.addWidget(self.title_input, 1, 1, 1, 3)

        grid.addWidget(lbl_subcat, 2, 0)
        grid.addWidget(self.subcategory_combo, 2, 1)

        lbl_tier = QLabel("Tier", card)
        lbl_tier.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.tier_combo = QComboBox(card)
        self.tier_combo.addItems(["L1", "L2", "L3"])
        self.tier_combo.currentIndexChanged.connect(self._on_field_edited)

        lbl_risk = QLabel("Risk", card)
        lbl_risk.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.risk_combo = QComboBox(card)
        self.risk_combo.addItems(["low", "medium", "high"])
        self.risk_combo.currentIndexChanged.connect(self._on_field_edited)

        tier_risk_row = QHBoxLayout()
        tier_risk_row.setSpacing(6)
        tier_risk_row.addWidget(self.tier_combo)
        tier_risk_row.addWidget(lbl_risk)
        tier_risk_row.addWidget(self.risk_combo)
        grid.addWidget(lbl_tier, 2, 2)
        grid.addLayout(tier_risk_row, 2, 3)

        lbl_verified = QLabel("Last Verified", card)
        lbl_verified.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.last_verified_input = QLineEdit(card)
        self.last_verified_input.setPlaceholderText("YYYY-MM-DD")
        self.last_verified_input.textChanged.connect(self._on_field_edited)

        self.requires_admin_cb = QCheckBox("Requires Admin", card)
        self.requires_admin_cb.toggled.connect(self._on_field_edited)

        grid.addWidget(lbl_verified, 3, 0)
        grid.addWidget(self.last_verified_input, 3, 1)
        grid.addWidget(self.requires_admin_cb, 3, 2, 1, 2)

        lbl_kw_en = QLabel("Keywords (EN)", card)
        lbl_kw_en.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.keywords_en_input = QLineEdit(card)
        self.keywords_en_input.setPlaceholderText("comma-separated English symptoms...")
        self.keywords_en_input.textChanged.connect(self._on_field_edited)

        lbl_kw_fr = QLabel("Keywords (FR)", card)
        lbl_kw_fr.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.keywords_fr_input = QLineEdit(card)
        self.keywords_fr_input.setPlaceholderText("mots-clés français séparés par des virgules...")
        self.keywords_fr_input.textChanged.connect(self._on_field_edited)

        grid.addWidget(lbl_kw_en, 4, 0)
        grid.addWidget(self.keywords_en_input, 4, 1, 1, 3)
        grid.addWidget(lbl_kw_fr, 5, 0)
        grid.addWidget(self.keywords_fr_input, 5, 1, 1, 3)

        lbl_codes = QLabel("Error Codes", card)
        lbl_codes.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.error_codes_input = QLineEdit(card)
        self.error_codes_input.setPlaceholderText("4740, 0x0000011b, AADSTS50053")
        self.error_codes_input.textChanged.connect(self._on_field_edited)

        lbl_tools = QLabel("Tools", card)
        lbl_tools.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.tools_input = QLineEdit(card)
        self.tools_input.setPlaceholderText("PowerShell, Event Viewer")
        self.tools_input.textChanged.connect(self._on_field_edited)

        grid.addWidget(lbl_codes, 6, 0)
        grid.addWidget(self.error_codes_input, 6, 1)
        grid.addWidget(lbl_tools, 6, 2)
        grid.addWidget(self.tools_input, 6, 3)

        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(3, 2)
        layout.addLayout(grid)

        # OS multi-select chips
        os_lbl = QLabel("Operating Systems", card)
        os_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        layout.addWidget(os_lbl)
        os_wrap = QWidget(card)
        os_wrap.setStyleSheet("background: transparent;")
        os_flow = FlowLayout(os_wrap, spacing=5)
        for os_val in self._os_options:
            cb = QCheckBox(os_val, os_wrap)
            cb.setObjectName("editorChipCheck")
            cb.toggled.connect(self._on_field_edited)
            self._os_checkboxes[os_val] = cb
            os_flow.addWidget(cb)
        layout.addWidget(os_wrap)

        # Environment multi-select chips
        env_lbl = QLabel("Environments", card)
        env_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        layout.addWidget(env_lbl)
        env_wrap = QWidget(card)
        env_wrap.setStyleSheet("background: transparent;")
        env_flow = FlowLayout(env_wrap, spacing=5)
        for env_val in self._env_options:
            cb = QCheckBox(env_val, env_wrap)
            cb.setObjectName("editorChipCheck")
            cb.toggled.connect(self._on_field_edited)
            self._env_checkboxes[env_val] = cb
            env_flow.addWidget(cb)
        layout.addWidget(env_wrap)

        # Tags picker with autocomplete + removable pills
        tags_lbl = QLabel("Tags (snake_case)", card)
        tags_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        layout.addWidget(tags_lbl)

        tag_row = QHBoxLayout()
        tag_row.setSpacing(6)
        self.tag_input = QLineEdit(card)
        self.tag_input.setPlaceholderText("Add tag (e.g., print_spooler) and press Enter...")
        self._tag_completer_model = QStringListModel(self)
        self._tag_completer = QCompleter(self._tag_completer_model, self.tag_input)
        self._tag_completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._tag_completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.tag_input.setCompleter(self._tag_completer)
        self.tag_input.returnPressed.connect(self._add_tag_from_input)
        tag_row.addWidget(self.tag_input, stretch=1)

        add_tag_btn = QPushButton("＋ Add Tag", card)
        add_tag_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_tag_btn.clicked.connect(self._add_tag_from_input)
        tag_row.addWidget(add_tag_btn)
        layout.addLayout(tag_row)

        self.tags_pills_wrap = QWidget(card)
        self.tags_pills_wrap.setStyleSheet("background: transparent;")
        self._tags_pills_layout = FlowLayout(self.tags_pills_wrap, spacing=5)
        layout.addWidget(self.tags_pills_wrap)

        return card

    def _build_cross_links_card(self) -> QFrame:
        card, layout = self._make_card("🔗 Cross-Links (Zero Broken Links)")

        # Related playbooks picker
        rel_lbl = QLabel("Related Playbooks (related_ids)", card)
        rel_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        layout.addWidget(rel_lbl)

        rel_row = QHBoxLayout()
        rel_row.setSpacing(6)
        self.related_combo = QComboBox(card)
        self.related_combo.setEditable(True)
        self.related_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.related_combo.lineEdit() is not None:
            self.related_combo.lineEdit().setPlaceholderText("Search playbook ID or title...")
        self.related_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.related_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        rel_row.addWidget(self.related_combo, stretch=1)

        add_rel_btn = QPushButton("＋ Link Playbook", card)
        add_rel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_rel_btn.clicked.connect(self._add_related_from_picker)
        rel_row.addWidget(add_rel_btn)
        layout.addLayout(rel_row)

        self.related_pills_wrap = QWidget(card)
        self.related_pills_wrap.setStyleSheet("background: transparent;")
        self._related_pills_layout = FlowLayout(self.related_pills_wrap, spacing=5)
        layout.addWidget(self.related_pills_wrap)

        # Linked scripts picker
        sc_lbl = QLabel("Linked PowerShell Scripts (linked_scripts)", card)
        sc_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        layout.addWidget(sc_lbl)

        sc_row = QHBoxLayout()
        sc_row.setSpacing(6)
        self.script_combo = QComboBox(card)
        self.script_combo.setEditable(True)
        self.script_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.script_combo.lineEdit() is not None:
            self.script_combo.lineEdit().setPlaceholderText(
                "Search NN_Category/Verb-Noun.ps1..."
            )
        self.script_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self.script_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        sc_row.addWidget(self.script_combo, stretch=1)

        add_sc_btn = QPushButton("＋ Link Script", card)
        add_sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        add_sc_btn.clicked.connect(self._add_script_from_picker)
        sc_row.addWidget(add_sc_btn)
        layout.addLayout(sc_row)

        self.script_pills_wrap = QWidget(card)
        self.script_pills_wrap.setStyleSheet("background: transparent;")
        self._script_pills_layout = FlowLayout(self.script_pills_wrap, spacing=5)
        layout.addWidget(self.script_pills_wrap)

        return card

    def _build_sections_card(self) -> QFrame:
        container = QFrame(self)
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.ai_instruction_input = QLineEdit(container)
        self.ai_instruction_input.setPlaceholderText(
            "Optional AI instruction for ✨ Enhance (e.g., Make steps concise for L1)..."
        )
        layout.addWidget(self.ai_instruction_input)

        for heading in CANONICAL_SECTIONS:
            if heading == _CLIENT_SNIPPETS_HEADING:
                layout.addWidget(self._build_client_snippets_card())
                continue
            label_text, placeholder, required = _SECTION_LABELS.get(
                heading, (heading, "", False)
            )
            title = f"{'★ ' if required else ''}{label_text}{' (Required)' if required else ' (Optional)'}"
            ai_slot = QHBoxLayout()
            ai_slot.setContentsMargins(0, 0, 0, 0)
            ai_slot.setSpacing(4)
            enhance_btn = QPushButton("✨ Enhance", container)
            enhance_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            enhance_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
            enhance_btn.setToolTip(f"Enhance '{heading}' using local Ollama (non-destructive preview)")
            enhance_btn.clicked.connect(
                lambda _checked=False, sec=heading: self.trigger_enhance_section(sec)
            )
            ai_slot.addWidget(enhance_btn)
            self.section_enhance_buttons[heading] = enhance_btn
            self.section_ai_slots[heading] = ai_slot

            card, card_layout = self._make_card(title, right_slot=ai_slot)
            edit = _SectionTextEdit(heading, card)
            edit.setPlaceholderText(placeholder)
            edit.setMinimumHeight(96 if required else 72)
            edit.textChanged.connect(self._on_field_edited)
            edit.focused.connect(self._on_section_focused)
            self.section_edits[heading] = edit
            self.section_gutters[heading] = attach_line_number_gutter(edit)
            self.section_highlighters[heading] = PaneHighlightController(edit, parent=edit)
            card_layout.addWidget(edit)
            layout.addWidget(card)

        return container

    def _build_client_snippets_card(self) -> QFrame:
        ai_slot = QHBoxLayout()
        ai_slot.setContentsMargins(0, 0, 0, 0)
        ai_slot.setSpacing(4)
        self.ai_bilingual_btn = QPushButton("🌐 Generate EN/FR", self)
        self.ai_bilingual_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ai_bilingual_btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self.ai_bilingual_btn.setToolTip(
            "Generate matched EN and Quebec French (fr-CA) client updates via local Ollama"
        )
        self.ai_bilingual_btn.clicked.connect(self.trigger_generate_bilingual_updates)
        ai_slot.addWidget(self.ai_bilingual_btn)
        self.section_ai_slots[_CLIENT_SNIPPETS_HEADING] = ai_slot

        card, layout = self._make_card(
            "💬 Client Update Snippets (EN / FR) (Optional)",
            right_slot=ai_slot,
        )
        row = QHBoxLayout()
        row.setSpacing(8)

        en_col = QVBoxLayout()
        en_lbl = QLabel("English Update (EN)", card)
        en_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.client_en_edit = _SectionTextEdit("client_update_en", card)
        self.client_en_edit.setPlaceholderText("Customer-facing resolution update in English...")
        self.client_en_edit.setMinimumHeight(76)
        self.client_en_edit.textChanged.connect(self._on_field_edited)
        self.client_en_edit.focused.connect(self._on_section_focused)
        self.client_en_highlighter = PaneHighlightController(
            self.client_en_edit, parent=self.client_en_edit
        )
        en_col.addWidget(en_lbl)
        en_col.addWidget(self.client_en_edit)

        fr_col = QVBoxLayout()
        fr_lbl = QLabel("Mise à jour client (FR)", card)
        fr_lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
        self.client_fr_edit = _SectionTextEdit("client_update_fr", card)
        self.client_fr_edit.setPlaceholderText("Message client de résolution en français...")
        self.client_fr_edit.setMinimumHeight(76)
        self.client_fr_edit.textChanged.connect(self._on_field_edited)
        self.client_fr_edit.focused.connect(self._on_section_focused)
        self.client_fr_highlighter = PaneHighlightController(
            self.client_fr_edit, parent=self.client_fr_edit
        )
        fr_col.addWidget(fr_lbl)
        fr_col.addWidget(self.client_fr_edit)

        row.addLayout(en_col, 1)
        row.addLayout(fr_col, 1)
        layout.addLayout(row)
        return card

    def _build_extra_markdown_card(self) -> QFrame:
        card = QFrame(self)
        card.setObjectName("editorCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(6)

        self.extra_md_toggle_btn = QPushButton("▸ Extra Markdown (Unrecognized Sections)", card)
        self.extra_md_toggle_btn.setObjectName("stripToggleButton")
        self.extra_md_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.extra_md_toggle_btn.clicked.connect(self._toggle_extra_markdown)
        layout.addWidget(self.extra_md_toggle_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self.extra_md_edit = _SectionTextEdit("extra_markdown", card)
        self.extra_md_edit.setPlaceholderText(
            "Preserves any unrecognized ## headings verbatim on round-trip save..."
        )
        self.extra_md_edit.setMinimumHeight(90)
        self.extra_md_edit.textChanged.connect(self._on_field_edited)
        self.extra_md_edit.focused.connect(self.focused_section_changed.emit)
        self.extra_md_gutter = attach_line_number_gutter(self.extra_md_edit)
        self.extra_md_highlighter = PaneHighlightController(self.extra_md_edit, parent=self.extra_md_edit)
        self.extra_md_edit.setVisible(False)
        layout.addWidget(self.extra_md_edit)
        return card

    def _build_compliance_footer(self) -> QFrame:
        footer = QFrame(self)
        footer.setObjectName("complianceBar")
        vbox = QVBoxLayout(footer)
        vbox.setContentsMargins(12, 6, 12, 6)
        vbox.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)

        self.compliance_pill_btn = QPushButton("✓ Schema & PII OK", footer)
        self.compliance_pill_btn.setObjectName("healthPill")
        self.compliance_pill_btn.setProperty("status", "ok")
        self.compliance_pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.compliance_pill_btn.clicked.connect(self._toggle_issues_panel)
        row.addWidget(self.compliance_pill_btn)

        self.compliance_hint_label = QLabel("", footer)
        self.compliance_hint_label.setStyleSheet(
            f"color: {TEXT_DIM}; font-size: 11px; background: transparent;"
        )
        row.addWidget(self.compliance_hint_label, 1)
        vbox.addLayout(row)

        self.issues_panel = QPlainTextEdit(footer)
        self.issues_panel.setObjectName("complianceIssuesList")
        self.issues_panel.setReadOnly(True)
        self.issues_panel.setFixedHeight(110)
        self.issues_panel.setVisible(False)
        vbox.addWidget(self.issues_panel)
        return footer

    # ------------------------------------------------------------------
    # Dynamic Pickers & Pill Rendering
    # ------------------------------------------------------------------

    def refresh_picker_sources(self, exclude_playbook_id: str | None = None) -> None:
        """Reload tag autocomplete, related_ids dropdown, and linked_scripts dropdown."""
        # Tags autocomplete
        if self.db_path is not None and self.db_path.is_file():
            try:
                facets = list_facets(self.db_path)
                self._tag_completer_model.setStringList(facets.get("tags", []))
            except Exception:
                self._tag_completer_model.setStringList([])
        else:
            self._tag_completer_model.setStringList([])

        # Related playbooks picker
        self.related_combo.blockSignals(True)
        self.related_combo.clear()
        self._titles_by_id.clear()
        if self.db_path is not None and self.db_path.is_file():
            try:
                titles = get_playbook_titles(self.db_path)
            except Exception:
                titles = {}
            self._titles_by_id = dict(titles)
            for pid, title in sorted(titles.items()):
                if exclude_playbook_id and pid == exclude_playbook_id:
                    continue
                self.related_combo.addItem(f"{pid} — {title}", pid)
        self.related_combo.setCurrentIndex(-1)
        self.related_combo.setEditText("")
        self.related_combo.blockSignals(False)

        # Linked scripts picker
        self.script_combo.blockSignals(True)
        self.script_combo.clear()
        self._script_summaries_by_path.clear()
        summaries: list[LinkedScriptSummary] = []
        if self.cross_link_service is not None:
            summaries = self.cross_link_service.list_available_scripts()
        for summary in sorted(summaries, key=lambda s: s.relative_path):
            self._script_summaries_by_path[summary.relative_path] = summary
            risk_tag = "REM" if summary.risk_level == "remediation" else "RO"
            admin_tag = " | ADMIN" if summary.requires_admin else ""
            label = f"{summary.relative_path}  [{risk_tag}{admin_tag}]"
            self.script_combo.addItem(label, summary.relative_path)
        self.script_combo.setCurrentIndex(-1)
        self.script_combo.setEditText("")
        self.script_combo.blockSignals(False)

        self._render_script_pills()

    def _populate_subcategories(self, domain: str, selected: str = "") -> None:
        self.subcategory_combo.blockSignals(True)
        self.subcategory_combo.clear()
        spec = self._domain_specs.get(domain)
        prefix = spec.prefix if spec is not None else "pb"
        self.subcategory_combo.addItem(f"(None — {prefix}-0xx)", "")
        if spec is not None:
            for idx, sub in enumerate(spec.subcategories, start=1):
                self.subcategory_combo.addItem(f"{sub.label} ({prefix}-{idx}xx)", sub.id)
        if selected:
            idx = self.subcategory_combo.findData(selected)
            if idx >= 0:
                self.subcategory_combo.setCurrentIndex(idx)
        self.subcategory_combo.blockSignals(False)

    def _clear_flow_layout(self, layout: FlowLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _render_tag_pills(self) -> None:
        self._clear_flow_layout(self._tags_pills_layout)
        for tag in self._tags:
            pill = _RemovablePill(tag, parent=self.tags_pills_wrap)
            pill.removed.connect(self._remove_tag)
            self._tags_pills_layout.addWidget(pill)

    def _render_related_pills(self) -> None:
        self._clear_flow_layout(self._related_pills_layout)
        for rel_id in self._related_ids:
            pill = _RemovablePill(rel_id, display_text=f"[{rel_id}]", parent=self.related_pills_wrap)
            pill.removed.connect(self._remove_related_id)
            self._related_pills_layout.addWidget(pill)

    def _render_script_pills(self) -> None:
        self._clear_flow_layout(self._script_pills_layout)
        for path in self._linked_scripts:
            summary = self._script_summaries_by_path.get(path)
            badges: list[tuple[str, str, str, str]] = []
            if summary is not None:
                if summary.risk_level == "remediation":
                    badges.append(("REMEDIATION", "#2A1A12", "#F59E0B", "#FBBF24"))
                else:
                    badges.append(("READ-ONLY", "#0F2922", "#10B981", "#34D399"))
                if summary.requires_admin:
                    badges.append(("ADMIN", "#1E3A8A", "#3B82F6", "#93C5FD"))
            else:
                badges.append(("MISSING", "#2D1518", "#EF4444", "#F87171"))
            pill = _RemovablePill(path, display_text=path, badges=badges, parent=self.script_pills_wrap)
            pill.removed.connect(self._remove_linked_script)
            self._script_pills_layout.addWidget(pill)

    def _add_tag_from_input(self) -> None:
        raw = self.tag_input.text().strip().lower().replace(" ", "_")
        if not raw:
            return
        if raw not in self._tags:
            self._tags.append(raw)
            self._render_tag_pills()
            self._on_field_edited()
        self.tag_input.clear()

    def _remove_tag(self, value: str) -> None:
        if value in self._tags:
            self._tags.remove(value)
            self._render_tag_pills()
            self._on_field_edited()

    def _add_related_from_picker(self) -> None:
        text = self.related_combo.currentText().strip()
        if not text:
            return
        # Extract leading ID when user selected "id-001 — Title"
        candidate = text.split("—", 1)[0].split(" ", 1)[0].strip()
        if candidate == self.id_input.text().strip():
            return
        if candidate and candidate not in self._related_ids:
            self._related_ids.append(candidate)
            self._render_related_pills()
            self._on_field_edited()
        self.related_combo.setCurrentIndex(-1)
        self.related_combo.setEditText("")

    def _remove_related_id(self, value: str) -> None:
        if value in self._related_ids:
            self._related_ids.remove(value)
            self._render_related_pills()
            self._on_field_edited()

    def _add_script_from_picker(self) -> None:
        text = self.script_combo.currentText().strip()
        if not text:
            return
        # Extract canonical NN_Category/Script.ps1 before badges
        candidate = text.split("[", 1)[0].strip()
        if candidate and candidate not in self._linked_scripts:
            self._linked_scripts.append(candidate)
            self._render_script_pills()
            self._on_field_edited()
        self.script_combo.setCurrentIndex(-1)
        self.script_combo.setEditText("")

    def _remove_linked_script(self, value: str) -> None:
        if value in self._linked_scripts:
            self._linked_scripts.remove(value)
            self._render_script_pills()
            self._on_field_edited()

    # ------------------------------------------------------------------
    # Loading & Building Drafts
    # ------------------------------------------------------------------

    def load_new_draft(
        self,
        domain: str = "01_Identity_AD_Entra",
        subcategory: str = "",
    ) -> None:
        """Initialize the form for creating a brand-new playbook."""
        self._loading = True
        try:
            self._mode = "new"
            self._id_manually_edited = False
            self._source_rel_path = None
            self._source_kind = "new"
            self._is_override = False
            self._bundled_exists = False
            self._extra_frontmatter = {}

            self.target_combo.setCurrentIndex(0)
            self.target_combo.setEnabled(not is_frozen())
            self.target_combo.setVisible(not is_frozen())

            dom_idx = self.domain_combo.findData(domain)
            if dom_idx < 0:
                dom_idx = 0
                domain = str(self.domain_combo.itemData(0))
            self.domain_combo.setCurrentIndex(dom_idx)
            self.domain_combo.setEnabled(True)
            self._populate_subcategories(domain, subcategory)
            effective_subcat = str(self.subcategory_combo.currentData() or "")

            self.auto_id_cb.blockSignals(True)
            self.auto_id_cb.setVisible(True)
            self.auto_id_cb.setChecked(True)
            self.auto_id_cb.blockSignals(False)
            self.id_input.setReadOnly(True)
            self.id_input.setToolTip(
                "Auto-assigned from Domain + Subcategory (uncheck Auto to customize)"
            )

            next_id = compute_next_playbook_id(
                domain,
                subcategory=effective_subcat,
                root_dir=self.root_dir,
                user_playbooks_dir=self.user_playbooks_dir,
            )
            self.id_input.setText(next_id)
            self.title_input.clear()
            self.tier_combo.setCurrentText("L1")
            self.risk_combo.setCurrentText("low")
            self.requires_admin_cb.setChecked(False)
            self.last_verified_input.setText(date.today().isoformat())
            self.keywords_en_input.clear()
            self.keywords_fr_input.clear()
            self.error_codes_input.clear()
            self.tools_input.setText("PowerShell")

            for val, cb in self._os_checkboxes.items():
                cb.setChecked(val == "windows")
            for val, cb in self._env_checkboxes.items():
                cb.setChecked(val == "local_endpoint")

            self._tags = []
            self._related_ids = []
            self._linked_scripts = []
            self.refresh_picker_sources(exclude_playbook_id=next_id)
            self._render_tag_pills()
            self._render_related_pills()
            self._render_script_pills()

            for edit in self.section_edits.values():
                edit.clear()
            self.client_en_edit.clear()
            self.client_fr_edit.clear()
            self.extra_md_edit.clear()
            self._set_extra_markdown_expanded(False)

            self.preview_btn.setChecked(False)
            self.body_stack.setCurrentIndex(0)
            self.revert_btn.setVisible(False)
            self._dismiss_ai_drawer()
            self._dismiss_ai_chips()
            self.queued_reciprocal_ids.clear()
            self._set_dirty(False)
            self._update_mode_badge()
        finally:
            self._loading = False
        self.run_validation_now()
        self.probe_ollama_health()
        self.scroll_area.verticalScrollBar().setValue(0)

    def load_draft(self, draft: PlaybookDraft) -> None:
        """Populate every form widget from an existing ``PlaybookDraft``."""
        self._loading = True
        try:
            fm = draft.frontmatter
            self._mode = "edit"
            self._id_manually_edited = True
            self._source_rel_path = draft.source_rel_path
            self._source_kind = draft.source
            self._is_override = bool(draft.is_override)
            self._extra_frontmatter = dict(fm.extra_frontmatter)

            self._bundled_exists = False
            if self._source_rel_path:
                bundled_candidate = get_playbooks_dir(self.root_dir) / self._source_rel_path
                self._bundled_exists = bundled_candidate.is_file()

            self.target_combo.setCurrentIndex(0)
            self.target_combo.setEnabled(not is_frozen())
            self.target_combo.setVisible(not is_frozen())

            dom_idx = self.domain_combo.findData(fm.domain)
            if dom_idx >= 0:
                self.domain_combo.setCurrentIndex(dom_idx)
            self._populate_subcategories(fm.domain, fm.subcategory)

            self.auto_id_cb.blockSignals(True)
            self.auto_id_cb.setChecked(False)
            self.auto_id_cb.setVisible(False)
            self.auto_id_cb.blockSignals(False)
            self.id_input.setReadOnly(False)
            self.id_input.setToolTip("Playbook ID (e.g., id-001)")
            self.id_input.setText(fm.id)
            self.title_input.setText(fm.title)
            self.tier_combo.setCurrentText(fm.tier)
            self.risk_combo.setCurrentText(fm.risk_level)
            self.requires_admin_cb.setChecked(fm.requires_admin)
            self.last_verified_input.setText(fm.last_verified)
            self.keywords_en_input.setText(", ".join(fm.keywords_en))
            self.keywords_fr_input.setText(", ".join(fm.keywords_fr))
            self.error_codes_input.setText(", ".join(fm.error_codes))
            self.tools_input.setText(", ".join(fm.tools))

            os_set = set(fm.os)
            for val, cb in self._os_checkboxes.items():
                cb.setChecked(val in os_set)
            env_set = set(fm.environment)
            for val, cb in self._env_checkboxes.items():
                cb.setChecked(val in env_set)

            self._tags = list(fm.tags)
            self._related_ids = list(fm.related_ids)
            self._linked_scripts = list(fm.linked_scripts)
            self.refresh_picker_sources(exclude_playbook_id=fm.id)
            self._render_tag_pills()
            self._render_related_pills()
            self._render_script_pills()

            for heading, edit in self.section_edits.items():
                edit.setPlainText(draft.sections.get(heading, ""))

            en_snip, fr_snip = split_client_update_snippets(
                draft.sections.get(_CLIENT_SNIPPETS_HEADING, "")
            )
            self.client_en_edit.setPlainText(en_snip)
            self.client_fr_edit.setPlainText(fr_snip)

            extra_md = (draft.extra_markdown or "").strip()
            self.extra_md_edit.setPlainText(extra_md)
            self._set_extra_markdown_expanded(bool(extra_md))

            self.preview_btn.setChecked(False)
            self.body_stack.setCurrentIndex(0)
            self.revert_btn.setVisible(self._is_override and self._bundled_exists)
            self._dismiss_ai_drawer()
            self._dismiss_ai_chips()
            self.queued_reciprocal_ids.clear()
            self._set_dirty(False)
            self._update_mode_badge()
        finally:
            self._loading = False
        self.run_validation_now()
        self.probe_ollama_health()
        self.scroll_area.verticalScrollBar().setValue(0)

    def build_draft(self) -> PlaybookDraft:
        """Assemble the current form values into a ``PlaybookDraft``."""
        domain = str(self.domain_combo.currentData() or "01_Identity_AD_Entra")
        subject = DOMAIN_SUBJECT_MAP.get(domain, "")
        subcat = str(self.subcategory_combo.currentData() or "")
        pb_id = self.id_input.text().strip() or "id-999"
        title = self.title_input.text().strip() or "Untitled Playbook"
        os_selected = [val for val, cb in self._os_checkboxes.items() if cb.isChecked()]
        env_selected = [val for val, cb in self._env_checkboxes.items() if cb.isChecked()]

        # Validate frontmatter softly if user is mid-typing an ID so validation footer can flag it
        try:
            fm = PlaybookFrontmatter(
                id=pb_id,
                domain=domain,  # type: ignore[arg-type]
                subject=subject,
                subcategory=subcat,
                title=title,
                tier=self.tier_combo.currentText(),  # type: ignore[arg-type]
                keywords_en=_split_csv(self.keywords_en_input.text()),
                keywords_fr=_split_csv(self.keywords_fr_input.text()),
                error_codes=_split_csv(self.error_codes_input.text()),
                tags=list(self._tags),
                os=os_selected,
                environment=env_selected,
                tools=_split_csv(self.tools_input.text()),
                risk_level=self.risk_combo.currentText(),  # type: ignore[arg-type]
                requires_admin=self.requires_admin_cb.isChecked(),
                last_verified=self.last_verified_input.text().strip(),
                related_ids=list(self._related_ids),
                linked_scripts=list(self._linked_scripts),
                extra_frontmatter=dict(self._extra_frontmatter),
            )
        except Exception:
            # Construct without failing validation on partially typed ID/title
            fm = PlaybookFrontmatter.model_construct(
                id=pb_id,
                domain=domain,
                subject=subject,
                subcategory=subcat,
                title=self.title_input.text().strip(),
                tier=self.tier_combo.currentText(),
                keywords_en=_split_csv(self.keywords_en_input.text()),
                keywords_fr=_split_csv(self.keywords_fr_input.text()),
                error_codes=_split_csv(self.error_codes_input.text()),
                tags=list(self._tags),
                os=os_selected,
                environment=env_selected,
                tools=_split_csv(self.tools_input.text()),
                risk_level=self.risk_combo.currentText(),
                requires_admin=self.requires_admin_cb.isChecked(),
                last_verified=self.last_verified_input.text().strip(),
                related_ids=list(self._related_ids),
                linked_scripts=list(self._linked_scripts),
                extra_frontmatter=dict(self._extra_frontmatter),
            )

        sections: dict[str, str] = {}
        for heading, edit in self.section_edits.items():
            sections[heading] = edit.toPlainText().strip()

        client_md = format_client_update_snippets(
            self.client_en_edit.toPlainText(),
            self.client_fr_edit.toPlainText(),
        )
        if client_md:
            sections[_CLIENT_SNIPPETS_HEADING] = client_md

        return PlaybookDraft(
            frontmatter=fm,
            sections=sections,
            extra_markdown=self.extra_md_edit.toPlainText().strip(),
            source_rel_path=self._source_rel_path,
            is_override=self._is_override,
            source=self._source_kind,  # type: ignore[arg-type]
        )

    # ------------------------------------------------------------------
    # Event Handlers & Live Validation
    # ------------------------------------------------------------------

    def _set_dirty(self, dirty: bool) -> None:
        if self._dirty == dirty:
            self.dirty_label.setVisible(dirty)
            return
        self._dirty = dirty
        self.dirty_label.setVisible(dirty)
        self.dirty_changed.emit(dirty)

    def _update_mode_badge(self) -> None:
        if self._mode == "new":
            label = "New Playbook"
            status = "new"
        elif self._is_override:
            label = "Editing Override"
            status = "override"
        elif self._source_kind == "bundled":
            if self.current_target == "repo":
                label = "Editing Repo"
                status = "repo"
            else:
                label = "Editing Bundled → Override"
                status = "override"
        else:
            label = "Editing User Playbook"
            status = "user"
        self.mode_badge.setText(label)
        self.mode_badge.setProperty("mode", status)
        self.mode_badge.style().unpolish(self.mode_badge)
        self.mode_badge.style().polish(self.mode_badge)

    def _refresh_auto_id(self) -> None:
        if self._mode != "new" or not self.auto_id_cb.isChecked():
            return
        domain = str(self.domain_combo.currentData() or "01_Identity_AD_Entra")
        subcategory = str(self.subcategory_combo.currentData() or "")
        next_id = compute_next_playbook_id(
            domain,
            subcategory=subcategory,
            root_dir=self.root_dir,
            user_playbooks_dir=self.user_playbooks_dir,
        )
        self.id_input.blockSignals(True)
        self.id_input.setText(next_id)
        self.id_input.blockSignals(False)

    def _on_auto_id_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        if checked and self._mode == "new":
            self._id_manually_edited = False
            self.id_input.setReadOnly(True)
            self.id_input.setToolTip(
                "Auto-assigned from Domain + Subcategory (uncheck Auto to customize)"
            )
            self._refresh_auto_id()
            self._on_field_edited()
        else:
            self.id_input.setReadOnly(False)
            self.id_input.setToolTip("Playbook ID (e.g., id-001)")

    def _on_domain_changed(self) -> None:
        if self._loading:
            return
        domain = str(self.domain_combo.currentData() or "01_Identity_AD_Entra")
        self._populate_subcategories(domain, "")
        self._refresh_auto_id()
        self._on_field_edited()

    def _on_subcategory_changed(self) -> None:
        if self._loading:
            return
        self._refresh_auto_id()
        self._on_field_edited()

    def _on_id_manually_edited(self) -> None:
        if not self._loading:
            self._id_manually_edited = True

    def _on_field_edited(self, *_args) -> None:
        if self._loading:
            return
        self._set_dirty(True)
        self._validation_timer.start()

    def _toggle_extra_markdown(self) -> None:
        self._set_extra_markdown_expanded(not self._extra_md_expanded)

    def _set_extra_markdown_expanded(self, expanded: bool) -> None:
        self._extra_md_expanded = bool(expanded)
        self.extra_md_edit.setVisible(self._extra_md_expanded)
        arrow = "▾" if self._extra_md_expanded else "▸"
        self.extra_md_toggle_btn.setText(f"{arrow} Extra Markdown (Unrecognized Sections)")

    def _toggle_issues_panel(self) -> None:
        if not self._last_issues:
            self._issues_expanded = False
            self.issues_panel.setVisible(False)
            return
        self._issues_expanded = not self._issues_expanded
        self.issues_panel.setVisible(self._issues_expanded)

    def _on_preview_toggled(self, checked: bool) -> None:
        if checked:
            draft = self.build_draft()
            serialized = serialize_playbook_md(draft)
            # Extract body after closing YAML fence for PlaybookViewer
            parts = serialized.split("\n---\n", 1)
            body = parts[1].lstrip("\n") if len(parts) == 2 else serialized
            fm = draft.frontmatter
            rel_path = f"playbooks/{resolve_draft_rel_path(draft)}"
            record = {
                "id": fm.id,
                "path": rel_path,
                "domain": fm.domain,
                "subject": fm.subject or DOMAIN_SUBJECT_MAP.get(fm.domain, ""),
                "subcategory": fm.subcategory,
                "title": fm.title or "(Untitled Playbook)",
                "tier": fm.tier,
                "risk_level": fm.risk_level,
                "requires_admin": fm.requires_admin,
                "last_verified": fm.last_verified,
                "os": list(fm.os),
                "environment": list(fm.environment),
                "tags": list(fm.tags),
                "error_codes": list(fm.error_codes),
                "tools": list(fm.tools),
                "related_ids": list(fm.related_ids),
                "linked_scripts": list(fm.linked_scripts),
                "body_markdown": body,
                "source": "user" if self.current_target == "user" else "bundled",
                "is_override": self._is_override,
            }
            linked = (
                self.cross_link_service.get_scripts_for_paths(list(fm.linked_scripts))
                if self.cross_link_service is not None
                else []
            )
            self.preview_viewer.display_playbook(
                record,
                root_dir=self.root_dir,
                linked_scripts=linked,
            )
            self.body_stack.setCurrentIndex(1)
            self.preview_btn.setText("✎ Edit")
        else:
            self.body_stack.setCurrentIndex(0)
            self.preview_btn.setText("👁 Preview")

    def run_validation_now(self) -> list[ValidationIssue]:
        """Run strict compliance & PII checks synchronously and update the footer bar."""
        self._validation_timer.stop()
        draft = self.build_draft()
        avail_scripts: set[str] | None = None
        if self.cross_link_service is not None and self.cross_link_service.catalog_repo is not None:
            avail_scripts = {
                s.relative_path for s in self.cross_link_service.list_available_scripts()
            }
        issues = validate_draft(
            draft,
            root_dir=self.root_dir,
            user_playbooks_dir=self.user_playbooks_dir,
            db_path=self.db_path,
            available_scripts=avail_scripts,
        )
        # Flag empty title explicitly if construct bypassed min_length=1
        if not draft.frontmatter.title.strip() and not any(i.code == "INVALID_TITLE" for i in issues):
            issues.append(
                ValidationIssue(
                    severity="error",
                    code="INVALID_TITLE",
                    path=f"playbooks/{resolve_draft_rel_path(draft)}",
                    field="title",
                    message="Field 'title' must be a non-empty string.",
                )
            )

        self._last_issues = issues
        err_cnt = sum(1 for i in issues if i.severity == "error")
        warn_cnt = sum(1 for i in issues if i.severity == "warning")
        self._has_blocking_errors = err_cnt > 0

        if err_cnt > 0:
            status = "err"
            pill_txt = f"✕ {err_cnt} error(s)" + (f", {warn_cnt} warning(s)" if warn_cnt else "")
            hint = "Resolve error-level issues (PII, schema, or broken links) to enable Save."
        elif warn_cnt > 0:
            status = "warn"
            pill_txt = f"⚠ {warn_cnt} warning(s)"
            hint = "Warnings are non-blocking — click pill to inspect."
        else:
            status = "ok"
            pill_txt = "✓ Schema & PII OK"
            hint = "All required fields, sections, cross-links, and PII checks passed."

        self.compliance_pill_btn.setText(pill_txt)
        self.compliance_pill_btn.setProperty("status", status)
        self.compliance_pill_btn.style().unpolish(self.compliance_pill_btn)
        self.compliance_pill_btn.style().polish(self.compliance_pill_btn)
        self.compliance_hint_label.setText(hint)

        self.save_btn.setEnabled(not self._has_blocking_errors)
        if self._has_blocking_errors:
            self.save_btn.setToolTip(
                f"Save blocked by {err_cnt} strict compliance error(s). Click footer pill for details."
            )
        else:
            self.save_btn.setToolTip("Save playbook and update FTS5 index (Ctrl+Shift+S)")

        if issues:
            lines = [
                f"[{i.severity.upper()}] {i.code}"
                + (f" ({i.field})" if i.field else "")
                + f": {i.message}"
                for i in issues
            ]
            self.issues_panel.setPlainText("\n".join(lines))
        else:
            self.issues_panel.setPlainText("")
            self._issues_expanded = False
            self.issues_panel.setVisible(False)

        return issues

    def trigger_save(self) -> bool:
        """Validate synchronously and emit ``save_requested`` if free of error-level issues."""
        issues = self.run_validation_now()
        if any(i.severity == "error" for i in issues):
            self._issues_expanded = True
            self.issues_panel.setVisible(True)
            return False
        draft = self.build_draft()
        self.save_requested.emit(draft, self.current_target)
        return True

    def _on_save_clicked(self) -> None:
        self.trigger_save()

    def _on_revert_clicked(self) -> None:
        if not self._source_rel_path:
            return
        self.revert_requested.emit(self.id_input.text().strip(), self._source_rel_path)

    def mark_saved(self) -> None:
        self._set_dirty(False)

    # ------------------------------------------------------------------
    # Pass 4: Ollama Health, Suggestion Drawer, Review Chips & Modal
    # ------------------------------------------------------------------

    def _build_ai_chips_panel(self) -> QFrame:
        panel = QFrame(self)
        panel.setObjectName("aiChipsPanel")
        panel.setVisible(False)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(12, 8, 12, 8)
        vbox.setSpacing(6)

        head = QHBoxLayout()
        title = QLabel("✨ AI Suggestions (Review Before Adding)", panel)
        title.setStyleSheet(
            f"color: {ACCENT}; font-size: 12px; font-weight: 700; background: transparent;"
        )
        head.addWidget(title)

        self.reciprocal_link_cb = QCheckBox("Queue reciprocal link on Save", panel)
        self.reciprocal_link_cb.setToolTip(
            "When accepting a related playbook chip, queue a reciprocal related_ids link "
            "applied safely in user_playbooks/ only when you click Save"
        )
        head.addWidget(self.reciprocal_link_cb)
        head.addStretch(1)

        self.ai_chips_accept_all_btn = QPushButton("Accept All", panel)
        self.ai_chips_accept_all_btn.setStyleSheet("padding: 2px 10px; font-size: 11px;")
        self.ai_chips_accept_all_btn.clicked.connect(self._accept_all_ai_chips)
        head.addWidget(self.ai_chips_accept_all_btn)

        self.ai_chips_dismiss_btn = QPushButton("Dismiss", panel)
        self.ai_chips_dismiss_btn.setStyleSheet("padding: 2px 10px; font-size: 11px;")
        self.ai_chips_dismiss_btn.clicked.connect(self._dismiss_ai_chips)
        head.addWidget(self.ai_chips_dismiss_btn)
        vbox.addLayout(head)

        self.ai_chips_tags_wrap = QWidget(panel)
        self.ai_chips_tags_wrap.setStyleSheet("background: transparent;")
        self._ai_chips_tags_layout = FlowLayout(self.ai_chips_tags_wrap, spacing=5)
        vbox.addWidget(self.ai_chips_tags_wrap)

        self.ai_chips_playbooks_wrap = QWidget(panel)
        self.ai_chips_playbooks_wrap.setStyleSheet("background: transparent;")
        self._ai_chips_playbooks_layout = FlowLayout(self.ai_chips_playbooks_wrap, spacing=5)
        vbox.addWidget(self.ai_chips_playbooks_wrap)

        self.ai_chips_scripts_wrap = QWidget(panel)
        self.ai_chips_scripts_wrap.setStyleSheet("background: transparent;")
        self._ai_chips_scripts_layout = FlowLayout(self.ai_chips_scripts_wrap, spacing=5)
        vbox.addWidget(self.ai_chips_scripts_wrap)

        self.ai_chips_panel = panel
        return panel

    def _build_ai_drawer(self) -> QFrame:
        drawer = QFrame(self)
        drawer.setObjectName("aiDrawer")
        drawer.setVisible(False)
        vbox = QVBoxLayout(drawer)
        vbox.setContentsMargins(12, 8, 12, 8)
        vbox.setSpacing(6)

        head = QHBoxLayout()
        self.ai_drawer_title = QLabel("✨ AI Suggestion Preview", drawer)
        self.ai_drawer_title.setStyleSheet(
            f"color: {ACCENT}; font-size: 12px; font-weight: 700; background: transparent;"
        )
        head.addWidget(self.ai_drawer_title)
        head.addStretch(1)
        vbox.addLayout(head)

        self.ai_drawer_pii_banner = QLabel("", drawer)
        self.ai_drawer_pii_banner.setObjectName("aiPiiBanner")
        self.ai_drawer_pii_banner.setWordWrap(True)
        self.ai_drawer_pii_banner.setVisible(False)
        vbox.addWidget(self.ai_drawer_pii_banner)

        self.ai_drawer_preview = QTextEdit(drawer)
        self.ai_drawer_preview.setReadOnly(True)
        self.ai_drawer_preview.setObjectName("complianceIssuesList")
        self.ai_drawer_preview.setFixedHeight(140)
        vbox.addWidget(self.ai_drawer_preview)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        self.ai_replace_btn = QPushButton("Replace Section", drawer)
        self.ai_replace_btn.setObjectName("SuccessButton")
        self.ai_replace_btn.clicked.connect(lambda: self._apply_enhance_result(mode="replace"))
        btn_row.addWidget(self.ai_replace_btn)

        self.ai_append_btn = QPushButton("Append to Section", drawer)
        self.ai_append_btn.clicked.connect(lambda: self._apply_enhance_result(mode="append"))
        btn_row.addWidget(self.ai_append_btn)

        self.ai_apply_both_btn = QPushButton("Apply Both", drawer)
        self.ai_apply_both_btn.setObjectName("SuccessButton")
        self.ai_apply_both_btn.clicked.connect(lambda: self._apply_bilingual_result("both"))
        btn_row.addWidget(self.ai_apply_both_btn)

        self.ai_apply_en_btn = QPushButton("Apply EN Only", drawer)
        self.ai_apply_en_btn.clicked.connect(lambda: self._apply_bilingual_result("en"))
        btn_row.addWidget(self.ai_apply_en_btn)

        self.ai_apply_fr_btn = QPushButton("Apply FR Only", drawer)
        self.ai_apply_fr_btn.clicked.connect(lambda: self._apply_bilingual_result("fr"))
        btn_row.addWidget(self.ai_apply_fr_btn)

        self.ai_dismiss_btn = QPushButton("Dismiss", drawer)
        self.ai_dismiss_btn.clicked.connect(self._dismiss_ai_drawer)
        btn_row.addWidget(self.ai_dismiss_btn)
        vbox.addLayout(btn_row)

        self.ai_drawer = drawer
        return drawer

    def _connect_ollama_worker(self) -> None:
        self.ollama_worker.task_started.connect(self._on_ai_task_started)
        self.ollama_worker.status_changed.connect(self._on_ai_status_changed)
        self.ollama_worker.task_finished.connect(self._on_ai_task_finished)
        self.ollama_worker.task_failed.connect(self._on_ai_task_failed)

    def _on_section_focused(self, section_key: str) -> None:
        self._focused_section = section_key
        self.focused_section_changed.emit(section_key)

    def _set_ai_buttons_enabled(self, enabled: bool) -> None:
        self.ai_suggest_btn.setEnabled(enabled)
        self.ai_draft_notes_btn.setEnabled(enabled)
        self.ai_bilingual_btn.setEnabled(enabled)
        for btn in self.section_enhance_buttons.values():
            btn.setEnabled(enabled)

    def _apply_ollama_health_state(
        self,
        health: OllamaHealthStatus,
        *,
        initial: bool = False,
    ) -> None:
        if health.available and health.model_installed:
            self._ollama_ready = True
            model = self.ollama_service.config.model
            self.ollama_status_pill.setText(f"Ollama: {model}")
            self.ollama_status_pill.setProperty("status", "ok")
            self.ollama_status_pill.setToolTip(
                f"Local Ollama online with {model} ready. Click to re-check."
            )
            self._set_ai_buttons_enabled(True)
        elif health.available:
            self._ollama_ready = False
            self.ollama_status_pill.setText("Ollama: model missing")
            self.ollama_status_pill.setProperty("status", "warn")
            self.ollama_status_pill.setToolTip(
                f"Ollama reachable, but '{self.ollama_service.config.model}' is not installed. Click to re-check."
            )
            self._set_ai_buttons_enabled(False)
        else:
            self._ollama_ready = False
            self.ollama_status_pill.setText("Ollama offline")
            self.ollama_status_pill.setProperty("status", "offline")
            tip = "Local Ollama offline — manual editor remains 100% functional. Click to retry."
            if health.error and not initial:
                tip = f"{tip}\n({health.error})"
            self.ollama_status_pill.setToolTip(tip)
            self._set_ai_buttons_enabled(False)

        self.ollama_status_pill.style().unpolish(self.ollama_status_pill)
        self.ollama_status_pill.style().polish(self.ollama_status_pill)

    def probe_ollama_health(self) -> str | None:
        try:
            task_id = self.ollama_worker.run_health_check()
        except Exception:
            return None
        self._ollama_task_meta[task_id] = ("health", "")
        return task_id

    def cancel_active_ai(self) -> None:
        self._ollama_task_meta.clear()
        self.ollama_worker.cancel_active()
        self.ai_busy_label.setVisible(False)
        self.ai_cancel_btn.setVisible(False)

    def shutdown_ai_worker(self) -> None:
        self._ollama_task_meta.clear()
        self.ollama_worker.shutdown()

    def _on_ai_task_started(self, task_id: str) -> None:
        meta = self._ollama_task_meta.get(task_id)
        if meta and meta[0] != "health":
            self.ai_busy_label.setVisible(True)
            self.ai_cancel_btn.setVisible(True)

    def _on_ai_status_changed(self, task_id: str, message: str) -> None:
        meta = self._ollama_task_meta.get(task_id)
        if meta and meta[0] != "health":
            self.ai_busy_label.setText(message)

    def _on_ai_task_finished(self, task_id: str, result: object) -> None:
        meta = self._ollama_task_meta.pop(task_id, None)
        if meta is None:
            return
        kind, section_key = meta
        self.ai_busy_label.setVisible(False)
        self.ai_cancel_btn.setVisible(False)

        if kind == "health" and isinstance(result, OllamaHealthStatus):
            self._apply_ollama_health_state(result)
        elif kind == "enhance" and isinstance(result, EnhanceSectionResponse):
            self._show_enhance_drawer(section_key, result)
        elif kind == "suggest" and isinstance(result, SuggestMetadataAndLinksResponse):
            self._show_suggestions_chips(result)
        elif kind == "bilingual" and isinstance(result, BilingualClientUpdateResponse):
            self._show_bilingual_drawer(result)

    def _on_ai_task_failed(self, task_id: str, error_message: str) -> None:
        meta = self._ollama_task_meta.pop(task_id, None)
        if meta is None:
            return
        kind, _sec = meta
        self.ai_busy_label.setVisible(False)
        self.ai_cancel_btn.setVisible(False)
        if kind == "health":
            self._apply_ollama_health_state(
                OllamaHealthStatus(
                    available=False,
                    model_installed=False,
                    installed_models=[],
                    error=error_message,
                )
            )
            return
        self.compliance_hint_label.setText(f"AI error: {error_message}")

    def trigger_enhance_section(self, section_heading: str) -> str | None:
        draft = self.build_draft()
        instruction = self.ai_instruction_input.text().strip()
        try:
            task_id = self.ollama_worker.run_enhance_section(
                draft, section_heading, instruction
            )
        except Exception:
            return None
        self._ollama_task_meta[task_id] = ("enhance", section_heading)
        self.ai_busy_label.setText(f"Enhancing '{section_heading}'...")
        self.ai_busy_label.setVisible(True)
        self.ai_cancel_btn.setVisible(True)
        return task_id

    def trigger_suggest_metadata_and_links(self) -> str | None:
        draft = self.build_draft()
        try:
            task_id = self.ollama_worker.run_suggest_metadata_and_links(
                draft, focused_section=self._focused_section
            )
        except Exception:
            return None
        self._ollama_task_meta[task_id] = ("suggest", self._focused_section)
        self.ai_busy_label.setText("Suggesting tags and cross-links...")
        self.ai_busy_label.setVisible(True)
        self.ai_cancel_btn.setVisible(True)
        return task_id

    def trigger_generate_bilingual_updates(self) -> str | None:
        draft = self.build_draft()
        try:
            task_id = self.ollama_worker.run_generate_bilingual_updates(draft)
        except Exception:
            return None
        self._ollama_task_meta[task_id] = ("bilingual", _CLIENT_SNIPPETS_HEADING)
        self.ai_busy_label.setText("Generating EN / FR-CA client updates...")
        self.ai_busy_label.setVisible(True)
        self.ai_cancel_btn.setVisible(True)
        return task_id

    def open_draft_from_notes_dialog(self) -> bool:
        dlg = DraftFromNotesDialog(self.ollama_worker, parent=self)
        if dlg.exec() == DraftFromNotesDialog.DialogCode.Accepted and dlg.result_response is not None:
            return self.apply_draft_from_notes(dlg.result_response)
        return False

    def open_paste_markdown_dialog(self) -> bool:
        dlg = PastePlaybookMarkdownDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.pasted_markdown:
            return self.apply_pasted_markdown(dlg.pasted_markdown)
        return False

    def apply_pasted_markdown(
        self,
        raw_markdown: str,
        *,
        confirm_if_dirty: bool = True,
    ) -> bool:
        """Parse Canonical GuideIT Markdown (SKILL.md format) into all form fields."""
        cleaned = _strip_markdown_fence(raw_markdown)
        if not cleaned or not cleaned.startswith("---"):
            QMessageBox.warning(
                self,
                "Invalid Playbook Markdown",
                "Expected Canonical GuideIT Markdown starting with YAML frontmatter ('---').",
            )
            return False

        try:
            draft = parse_playbook_md(cleaned, source="new")
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Parse Failed",
                f"Could not parse the pasted Playbook Markdown:\n{exc}",
            )
            return False

        if confirm_if_dirty and self._dirty:
            choice = QMessageBox.question(
                self,
                "Replace Current Draft?",
                "Replace the current unsaved playbook edits with the pasted AI Markdown?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return False

        fm = draft.frontmatter
        self._loading = True
        try:
            dom_idx = self.domain_combo.findData(fm.domain)
            if dom_idx >= 0:
                self.domain_combo.setCurrentIndex(dom_idx)
            self._populate_subcategories(fm.domain, fm.subcategory)

            if self._mode == "new" and self.auto_id_cb.isChecked():
                self._refresh_auto_id()
            elif fm.id:
                self.id_input.setText(fm.id)

            self.title_input.setText(fm.title)
            if fm.tier:
                self.tier_combo.setCurrentText(fm.tier)
            if fm.risk_level:
                self.risk_combo.setCurrentText(fm.risk_level)
            self.requires_admin_cb.setChecked(bool(fm.requires_admin))
            self.last_verified_input.setText(fm.last_verified or date.today().isoformat())
            self.keywords_en_input.setText(", ".join(fm.keywords_en))
            self.keywords_fr_input.setText(", ".join(fm.keywords_fr))
            self.error_codes_input.setText(", ".join(fm.error_codes))
            self.tools_input.setText(", ".join(fm.tools))

            os_set = set(fm.os)
            for val, cb in self._os_checkboxes.items():
                cb.setChecked(val in os_set)
            env_set = set(fm.environment)
            for val, cb in self._env_checkboxes.items():
                cb.setChecked(val in env_set)

            self._tags = [
                t.strip().lower().replace(" ", "_") for t in fm.tags if str(t).strip()
            ]
            current_id = self.id_input.text().strip()
            known_ids = set(self._titles_by_id.keys())
            self._related_ids = [
                rid
                for rid in fm.related_ids
                if rid != current_id and (not known_ids or rid in known_ids)
            ]
            known_scripts = set(self._script_summaries_by_path.keys())
            self._linked_scripts = [
                sp
                for sp in fm.linked_scripts
                if (not known_scripts or sp in known_scripts)
            ]
            self._render_tag_pills()
            self._render_related_pills()
            self._render_script_pills()

            for heading, edit in self.section_edits.items():
                edit.setPlainText(draft.sections.get(heading, ""))

            en_snip, fr_snip = split_client_update_snippets(
                draft.sections.get(_CLIENT_SNIPPETS_HEADING, "")
            )
            self.client_en_edit.setPlainText(en_snip)
            self.client_fr_edit.setPlainText(fr_snip)

            extra_md = (draft.extra_markdown or "").strip()
            self.extra_md_edit.setPlainText(extra_md)
            self._set_extra_markdown_expanded(bool(extra_md))
            self._extra_frontmatter = dict(fm.extra_frontmatter)
        finally:
            self._loading = False

        self._set_dirty(True)
        self.run_validation_now()
        return True

    def apply_draft_from_notes(self, resp: DraftFromNotesResponse) -> bool:
        """Apply a ``DraftFromNotesResponse`` into form fields and route links to review chips."""
        has_user_content = self._dirty or bool(self.title_input.text().strip()) or any(
            edit.toPlainText().strip() for edit in self.section_edits.values()
        )
        if has_user_content:
            choice = QMessageBox.question(
                self,
                "Replace Current Draft?",
                "Replace the current playbook draft with the AI-generated draft from raw notes?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return False

        dom_idx = self.domain_combo.findData(resp.domain)
        if dom_idx >= 0:
            self.domain_combo.setCurrentIndex(dom_idx)
        self._refresh_auto_id()
        self.title_input.setText(resp.title)
        self.tier_combo.setCurrentText(resp.tier)
        self.risk_combo.setCurrentText(resp.risk_level)

        for tag in resp.tags:
            cleaned = str(tag).strip().lower().replace(" ", "_")
            if cleaned and cleaned not in self._tags:
                self._tags.append(cleaned)
        self._render_tag_pills()

        for sec_name, sec_text in resp.sections.items():
            if sec_name in self.section_edits:
                self._apply_text_with_undo(self.section_edits[sec_name], sec_text, mode="replace")
            elif sec_name == _CLIENT_SNIPPETS_HEADING:
                en_s, fr_s = split_client_update_snippets(sec_text)
                if en_s:
                    self._apply_text_with_undo(self.client_en_edit, en_s, mode="replace")
                if fr_s:
                    self._apply_text_with_undo(self.client_fr_edit, fr_s, mode="replace")

        if resp.pii_warnings:
            self.ai_drawer_pii_banner.setText(
                "⚠ PII Warning: " + " | ".join(resp.pii_warnings)
            )
            self.ai_drawer_pii_banner.setVisible(True)
            self.ai_drawer_title.setText("⚠ Draft Applied — Review PII Warnings")
            self.ai_drawer_preview.setPlainText("\n".join(resp.pii_warnings))
            self._set_drawer_buttons("none")
            self.ai_drawer.setVisible(True)

        if resp.playbook_links or resp.script_links:
            synth = SuggestMetadataAndLinksResponse(
                suggested_tags=[],
                bilingual_keywords={},
                playbook_links=list(resp.playbook_links),
                script_links=list(resp.script_links),
            )
            self._show_suggestions_chips(synth)

        self._set_dirty(True)
        self.run_validation_now()
        return True

    def _render_diff_html(self, old_text: str, new_text: str, checklist: list[str]) -> str:
        diff_lines = difflib.ndiff(old_text.splitlines(), new_text.splitlines())
        html_lines: list[str] = []
        for line in diff_lines:
            escaped = html.escape(line)
            if line.startswith("+ "):
                html_lines.append(
                    f'<div style="background-color:#064E3B;color:#A7F3D0;">{escaped}</div>'
                )
            elif line.startswith("- "):
                html_lines.append(
                    f'<div style="background-color:#450A0A;color:#FECACA;">{escaped}</div>'
                )
            elif line.startswith("? "):
                continue
            else:
                html_lines.append(f'<div style="color:#CBD5E1;">{escaped}</div>')
        if checklist:
            html_lines.append(
                '<div style="margin-top:6px;color:#38BDF8;font-weight:700;">Checklist additions:</div>'
            )
            for item in checklist:
                html_lines.append(f'<div style="color:#BAE6FD;">• {html.escape(item)}</div>')
        return "".join(html_lines)

    def _set_drawer_buttons(self, mode: str) -> None:
        is_enh = mode == "enhance"
        is_bi = mode == "bilingual"
        self.ai_replace_btn.setVisible(is_enh)
        self.ai_append_btn.setVisible(is_enh)
        self.ai_apply_both_btn.setVisible(is_bi)
        self.ai_apply_en_btn.setVisible(is_bi)
        self.ai_apply_fr_btn.setVisible(is_bi)

    def _show_enhance_drawer(self, section_heading: str, resp: EnhanceSectionResponse) -> None:
        self._pending_ai_kind = "enhance"
        self._pending_enhance_section = section_heading
        self._pending_enhance_resp = resp
        self._pending_bilingual_resp = None

        edit = self.section_edits.get(section_heading)
        old_text = edit.toPlainText() if edit is not None else ""
        self.ai_drawer_title.setText(f"✨ Enhance Preview — {section_heading}")
        if resp.pii_warnings:
            self.ai_drawer_pii_banner.setText("⚠ PII Warning: " + " | ".join(resp.pii_warnings))
            self.ai_drawer_pii_banner.setVisible(True)
        else:
            self.ai_drawer_pii_banner.setVisible(False)
        self.ai_drawer_preview.setHtml(
            self._render_diff_html(old_text, resp.rewritten_markdown, resp.checklist_additions)
        )
        self._set_drawer_buttons("enhance")
        self.ai_drawer.setVisible(True)

    def _show_bilingual_drawer(self, resp: BilingualClientUpdateResponse) -> None:
        self._pending_ai_kind = "bilingual"
        self._pending_bilingual_resp = resp
        self._pending_enhance_resp = None
        self.ai_drawer_title.setText("🌐 EN / FR-CA Client Update Preview")
        if resp.pii_warnings:
            self.ai_drawer_pii_banner.setText("⚠ PII Warning: " + " | ".join(resp.pii_warnings))
            self.ai_drawer_pii_banner.setVisible(True)
        else:
            self.ai_drawer_pii_banner.setVisible(False)
        preview_html = (
            '<div style="color:#38BDF8;font-weight:700;">EN:</div>'
            f'<div style="color:#F1F5F9;margin-bottom:6px;">{html.escape(resp.client_update_en)}</div>'
            '<div style="color:#38BDF8;font-weight:700;">FR-CA:</div>'
            f'<div style="color:#F1F5F9;">{html.escape(resp.client_update_fr)}</div>'
        )
        self.ai_drawer_preview.setHtml(preview_html)
        self._set_drawer_buttons("bilingual")
        self.ai_drawer.setVisible(True)

    def _dismiss_ai_drawer(self) -> None:
        self._pending_ai_kind = ""
        self._pending_enhance_section = ""
        self._pending_enhance_resp = None
        self._pending_bilingual_resp = None
        self.ai_drawer_pii_banner.setVisible(False)
        self.ai_drawer.setVisible(False)

    def _apply_text_with_undo(
        self,
        edit: QPlainTextEdit,
        new_text: str,
        *,
        mode: str = "replace",
    ) -> None:
        """Apply AI text inside one QTextCursor edit block so Ctrl+Z undoes cleanly."""
        cursor = edit.textCursor()
        cursor.beginEditBlock()
        try:
            if mode == "append":
                cursor.movePosition(QTextCursor.MoveOperation.End)
                if edit.toPlainText().strip():
                    cursor.insertText("\n\n")
                cursor.insertText(new_text)
            else:
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.insertText(new_text)
        finally:
            cursor.endEditBlock()
        edit.setTextCursor(cursor)

    def _apply_enhance_result(self, *, mode: str) -> None:
        resp = self._pending_enhance_resp
        edit = self.section_edits.get(self._pending_enhance_section)
        if resp is None or edit is None:
            return
        self._apply_text_with_undo(edit, resp.rewritten_markdown, mode=mode)
        self._dismiss_ai_drawer()
        self._on_field_edited()

    def _apply_bilingual_result(self, mode: str) -> None:
        resp = self._pending_bilingual_resp
        if resp is None:
            return
        if mode in ("both", "en"):
            self._apply_text_with_undo(self.client_en_edit, resp.client_update_en, mode="replace")
        if mode in ("both", "fr"):
            self._apply_text_with_undo(self.client_fr_edit, resp.client_update_fr, mode="replace")
        self._dismiss_ai_drawer()
        self._on_field_edited()

    def _show_suggestions_chips(self, resp: SuggestMetadataAndLinksResponse) -> None:
        self._current_suggestions = resp
        self._chip_tags = list(resp.suggested_tags)
        self._chip_playbook_links = list(resp.playbook_links)
        self._chip_script_links = list(resp.script_links)

        self._clear_flow_layout(self._ai_chips_tags_layout)
        self._clear_flow_layout(self._ai_chips_playbooks_layout)
        self._clear_flow_layout(self._ai_chips_scripts_layout)

        if self._chip_tags:
            lbl = QLabel("Tags:", self.ai_chips_tags_wrap)
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
            self._ai_chips_tags_layout.addWidget(lbl)
            bilingual_tip = ""
            if resp.bilingual_keywords:
                pairs = [f"{k} -> {', '.join(v)}" for k, v in resp.bilingual_keywords.items()]
                bilingual_tip = "\nBilingual synonyms: " + "; ".join(pairs)
            for tag in self._chip_tags:
                btn = QPushButton(f"＋ {tag}", self.ai_chips_tags_wrap)
                btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
                btn.setToolTip(f"Add tag '{tag}'{bilingual_tip}")
                btn.clicked.connect(
                    lambda _checked=False, t=tag, b=btn: self._accept_tag_chip(t, b)
                )
                self._ai_chips_tags_layout.addWidget(btn)

        if self._chip_playbook_links:
            lbl = QLabel("Related Playbooks:", self.ai_chips_playbooks_wrap)
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
            self._ai_chips_playbooks_layout.addWidget(lbl)
            for pl in self._chip_playbook_links:
                title = self._titles_by_id.get(pl.playbook_id, "")
                cap = f"＋ [{pl.playbook_id}] {title}".strip()
                btn = QPushButton(cap, self.ai_chips_playbooks_wrap)
                btn.setStyleSheet("padding: 2px 8px; font-size: 11px;")
                btn.setToolTip(pl.reason)
                btn.clicked.connect(
                    lambda _checked=False, p=pl, b=btn: self._accept_playbook_chip(p, b)
                )
                self._ai_chips_playbooks_layout.addWidget(btn)

        if self._chip_script_links:
            lbl = QLabel("Scripts:", self.ai_chips_scripts_wrap)
            lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 11px; background: transparent;")
            self._ai_chips_scripts_layout.addWidget(lbl)
            for sl in self._chip_script_links:
                summary = self._script_summaries_by_path.get(sl.script_path)
                is_rem = summary is not None and summary.risk_level == "remediation"
                is_admin = summary is not None and summary.requires_admin
                risk_txt = "REM" if is_rem else "RO"
                admin_txt = "|ADMIN" if is_admin else ""
                border_col = "#F59E0B" if is_rem else "#10B981"
                tip = sl.reason
                if sl.suggested_params:
                    tip += f"\nParams: {sl.suggested_params}"

                wrap = QFrame(self.ai_chips_scripts_wrap)
                wrap.setObjectName("editorPill")
                wrap.setStyleSheet(f"border-color: {border_col};")
                hl = QHBoxLayout(wrap)
                hl.setContentsMargins(6, 2, 4, 2)
                hl.setSpacing(4)

                add_btn = QPushButton(f"＋ {sl.script_path} [{risk_txt}{admin_txt}]", wrap)
                add_btn.setStyleSheet("padding: 1px 6px; font-size: 10.5px; border: none;")
                add_btn.setToolTip(tip)
                add_btn.clicked.connect(
                    lambda _checked=False, s=sl, b=add_btn: self._accept_script_chip(s, b)
                )
                hl.addWidget(add_btn)

                ins_btn = QPushButton("↳ Insert psstore://", wrap)
                ins_btn.setStyleSheet("padding: 1px 6px; font-size: 10.5px;")
                ins_btn.setToolTip(f"Insert psstore:// link into '{sl.target_section}'")
                ins_btn.clicked.connect(
                    lambda _checked=False, s=sl: self._insert_psstore_reference(s)
                )
                hl.addWidget(ins_btn)
                self._ai_chips_scripts_layout.addWidget(wrap)

        has_any = bool(self._chip_tags or self._chip_playbook_links or self._chip_script_links)
        self.ai_chips_panel.setVisible(has_any)

    def _dismiss_ai_chips(self) -> None:
        self._current_suggestions = None
        self._chip_tags.clear()
        self._chip_playbook_links.clear()
        self._chip_script_links.clear()
        self.ai_chips_panel.setVisible(False)

    def _accept_tag_chip(self, tag: str, button: QPushButton | None = None) -> None:
        cleaned = tag.strip().lower().replace(" ", "_")
        if cleaned and cleaned not in self._tags:
            self._tags.append(cleaned)
            self._render_tag_pills()
            self._on_field_edited()
        if button is not None:
            button.setEnabled(False)

    def _accept_playbook_chip(
        self,
        suggestion: PlaybookLinkSuggestion,
        button: QPushButton | None = None,
    ) -> None:
        pid = suggestion.playbook_id.strip()
        if pid and pid != self.id_input.text().strip() and pid not in self._related_ids:
            self._related_ids.append(pid)
            self._render_related_pills()
            self._on_field_edited()
        if (
            pid
            and self.reciprocal_link_cb.isChecked()
            and pid != self.id_input.text().strip()
            and pid not in self.queued_reciprocal_ids
        ):
            self.queued_reciprocal_ids.append(pid)
        if button is not None:
            button.setEnabled(False)

    def _accept_script_chip(
        self,
        suggestion: ScriptLinkSuggestion,
        button: QPushButton | None = None,
    ) -> None:
        path = suggestion.script_path.strip().replace("\\", "/")
        if path and path not in self._linked_scripts:
            self._linked_scripts.append(path)
            self._render_script_pills()
            self._on_field_edited()
        if button is not None:
            button.setEnabled(False)

    def _insert_psstore_reference(self, suggestion: ScriptLinkSuggestion) -> None:
        path = suggestion.script_path.strip().replace("\\", "/")
        if path not in self._linked_scripts:
            self._linked_scripts.append(path)
            self._render_script_pills()

        summary = self._script_summaries_by_path.get(path)
        is_rem = summary is not None and summary.risk_level == "remediation"
        is_admin = summary is not None and summary.requires_admin
        query = f"?{urlencode(suggestion.suggested_params)}" if suggestion.suggested_params else ""
        label = Path(path).stem
        md_link = f"[{label}](psstore://{path}{query})"
        if is_rem or is_admin:
            line = f"- **[REMEDIATION — CONFIRM BEFORE RUNNING]** {md_link}"
        else:
            line = f"- {md_link}"

        target_sec = (
            "Remediation (Confirm Before Running)"
            if is_rem
            else suggestion.target_section
        )
        edit = self.section_edits.get(target_sec)
        if edit is None:
            edit = self.section_edits.get(REQUIRED_SECTIONS[1])
        if edit is not None:
            self._apply_text_with_undo(edit, line, mode="append")
            self._on_field_edited()

    def _accept_all_ai_chips(self) -> None:
        for tag in list(self._chip_tags):
            self._accept_tag_chip(tag)
        for pl in list(self._chip_playbook_links):
            self._accept_playbook_chip(pl)
        for sl in list(self._chip_script_links):
            self._accept_script_chip(sl)
        self._dismiss_ai_chips()
