"""Right-pane interactive playbook viewer with section cards, code copy, and EN/FR snippets."""

from __future__ import annotations

import html
import math
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from guideit_master.guideit.frontmatter import extract_sections
from guideit_master.guideit.ui.markdown_blocks import (
    CodeBlock,
    ParsedSection,
    ProseBlock,
    parse_section_blocks,
)
from guideit_master.guideit.ui.theme import (
    ACCENT,
    ACCENT_BG,
    BG_ELEVATED,
    BORDER,
    REMEDIATION_TEXT,
    RISK_COLORS,
    SECTION_ACCENTS,
    TEXT_DIM,
    TEXT_MUTED,
    TIER_COLORS,
)
from guideit_master.guideit.ui.widgets.code_block import CodeBlockWidget
from guideit_master.services.cross_link_service import (
    LinkedScriptSummary,
    parse_psstore_uri,
    partition_linked_scripts,
)
from guideit_master.ui.flow_layout import FlowLayout
from guideit_master.ui.neon_fx import (
    PLAYBOOKS_PALETTE,
    SPLIT_SCROLL_PALETTE,
    AnimatedGradientLabel,
    NeonAnimatedScrollBar,
    NeonFxClock,
    NeonPanelFrame,
)
from guideit_master.ui.widgets.pane_power_tools import (
    PaneFindBar,
    PaneHighlightController,
)

_FlowLayout = FlowLayout


class _PlaybookProseBrowser(QTextBrowser):
    """Frameless auto-sizing QTextBrowser supporting ExtraSelection overlays and link clicks."""

    ctrl_word_clicked = Signal(object, int)

    def __init__(self, html_content: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QTextBrowser { background: transparent; color: #DCE4EE; "
            "font-size: 13px; border: none; padding: 0px; }"
        )
        self.viewport().setStyleSheet("background: transparent;")
        self.document().setDocumentMargin(2)
        self.document().setDefaultStyleSheet(
            "body, p, li, div { color: #DCE4EE; font-size: 13px; } "
            "a { color: #38BDF8; }"
        )
        self.setHtml(html_content)
        self.document().documentLayout().documentSizeChanged.connect(
            lambda _sz: self._adjust_height()
        )
        self._adjust_height()

    def _adjust_height(self) -> None:
        doc = self.document()
        avail_w = self.viewport().width()
        if avail_w < 60:
            avail_w = max(240, self.width() - 4)
        if abs(doc.textWidth() - avail_w) > 1.0:
            doc.setTextWidth(avail_w)
        target_h = max(22, math.ceil(doc.size().height()) + 6)
        if target_h != self.height():
            self.setFixedHeight(target_h)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._adjust_height()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._adjust_height()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            anchor = self.anchorAt(pos)
            if anchor:
                # Always yield Ctrl+Click on psstore:// / https:// / guideit:// links!
                self.anchorClicked.emit(QUrl(anchor))
                event.accept()
                return
            offset = self.cursorForPosition(pos).position()
            self.ctrl_word_clicked.emit(self, offset)
            event.accept()
            return
        super().mousePressEvent(event)


def _attach_copy_feedback(button: QPushButton, default_text: str) -> QTimer:
    """Attach a child single-shot QTimer to reset button label safely after copy."""
    timer = QTimer(button)
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: button.setText(default_text))
    return timer


def _pill_label(text: str, bg: str, border: str, fg: str, parent: QWidget) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setStyleSheet(
        f"background-color: {bg}; color: {fg}; border: 1px solid {border}; "
        "border-radius: 4px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
    )
    return lbl


class PlaybookViewer(NeonPanelFrame):
    """Scrollable L1–L3 playbook viewer with one-click command and client-update copy."""

    related_playbook_clicked = Signal(str)
    back_requested = Signal()
    status_message = Signal(str)
    open_script_requested = Signal(str, dict, bool)
    copy_script_requested = Signal(str, dict, bool)
    copy_scripts_bundle_requested = Signal(list, bool)
    select_scripts_batch_requested = Signal(list)
    run_script_requested = Signal(str, dict)
    pin_toggled = Signal(str)
    playbook_changed = Signal(str)
    diff_vs_bundled_requested = Signal()
    tts_read_requested = Signal()
    ctrl_word_clicked = Signal(object, int)

    def __init__(self, parent=None, *, neon_clock: NeonFxClock | None = None) -> None:
        super().__init__(PLAYBOOKS_PALETTE, neon_clock, parent=parent)
        self._neon_clock = neon_clock if neon_clock is not None else NeonFxClock(parent=self)
        if neon_clock is None:
            self.set_clock(self._neon_clock)
        self.setObjectName("viewerPane")

        self.current_playbook_id: str | None = None
        self.current_record: dict[str, object] | None = None
        self.code_widgets: list[CodeBlockWidget] = []
        self.prose_widgets: list[QTextBrowser] = []
        self._searchable_targets: list[tuple[QPlainTextEdit | QTextEdit, PaneHighlightController]] = []
        self.related_buttons: dict[str, QPushButton] = {}
        self.error_code_buttons: dict[str, QPushButton] = {}
        self.linked_script_cards: dict[str, QFrame] = {}
        self.linked_script_buttons: dict[str, dict[str, QPushButton]] = {}
        self.linked_script_header_pills: dict[str, QPushButton] = {}
        self.copy_readonly_bundle_button: QPushButton | None = None
        self.load_readonly_batch_button: QPushButton | None = None
        self._linked_readonly_paths: list[str] = []
        self._linked_remediation_count: int = 0
        self._copy_readonly_bundle_timer: QTimer | None = None
        self.copy_en_button: QPushButton | None = None
        self.copy_fr_button: QPushButton | None = None
        self.back_button: QPushButton | None = None
        self.pin_button: QPushButton | None = None
        self.diff_vs_bundled_button: QPushButton | None = None
        self.tts_read_button: QPushButton | None = None
        self._tts_pill: QWidget | None = None
        self._root_dir: Path | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll_area = QScrollArea(self)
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

        self.find_bar = PaneFindBar(
            targets_provider=self.searchable_text_targets,
            scroll_area=self.scroll_area,
            extract_text_provider=self.get_searchable_plain_text,
            parent=self,
        )
        self.find_bar.status_message_requested.connect(
            lambda msg, _ms: self.status_message.emit(msg)
        )
        outer.addWidget(self.find_bar)
        outer.addWidget(self.scroll_area)

        self.clear_view()

    def attach_tts_pill(self, pill: QWidget) -> None:
        self._tts_pill = pill
        if hasattr(pill, "reposition_in_parent"):
            pill.reposition_in_parent()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._tts_pill is not None and hasattr(self._tts_pill, "reposition_in_parent"):
            self._tts_pill.reposition_in_parent()

    def searchable_text_targets(
        self,
    ) -> list[tuple[QPlainTextEdit | QTextEdit, PaneHighlightController]]:
        """Return live (widget, PaneHighlightController) pairs in document order."""
        return list(self._searchable_targets)

    def get_searchable_plain_text(self) -> str:
        """Return combined plain text across prose and code blocks for Extract."""
        parts = [w.toPlainText() for w, _c in self._searchable_targets]
        return "\n".join(p for p in parts if p)

    def get_selected_text_for_find(self) -> str:
        """Return the active selection across prose/code blocks or selectable labels."""
        for widget, _ctrl in self._searchable_targets:
            cur = widget.textCursor()
            if cur.hasSelection():
                sel = cur.selectedText().replace("\u2029", "\n").strip()
                if sel:
                    return sel
        container = self.scroll_area.widget()
        if container is not None:
            for lbl in container.findChildren(QLabel):
                if lbl.hasSelectedText():
                    sel = lbl.selectedText().replace("\u2029", "\n").strip()
                    if sel:
                        return sel
        return ""

    def _replace_scroll_widget(self, container: QWidget) -> None:
        """Detach old scroll content safely via deleteLater to avoid deleting an active clicked button mid-signal."""
        old_container = self.scroll_area.takeWidget()
        if old_container is not None:
            for lbl in old_container.findChildren(AnimatedGradientLabel):
                lbl.set_clock(None)
            old_container.hide()
            old_container.deleteLater()
        self.scroll_area.setWidget(container)

    def split_scrollbars(self) -> list[NeonAnimatedScrollBar]:
        return [self._v_scroll, self._h_scroll]

    def set_split_scroll_active(self, active: bool) -> None:
        self._v_scroll.set_split_active(active)
        self._h_scroll.set_split_active(active)

    def set_back_enabled(self, enabled: bool) -> None:
        if self.back_button is not None:
            self.back_button.setEnabled(enabled)

    def set_pinned_state(self, pinned: bool) -> None:
        """Update the header Pin button appearance in-place without reloading the viewer."""
        if self.pin_button is None:
            return
        self.pin_button.blockSignals(True)
        try:
            self.pin_button.setChecked(pinned)
            self.pin_button.setText("★ Pinned" if pinned else "☆ Pin")
            self.pin_button.setProperty("pinned", pinned)
            self.pin_button.setToolTip(
                "Unpin playbook from Favorites (Ctrl+D)"
                if pinned
                else "Pin playbook to Favorites (Ctrl+D)"
            )
            self.pin_button.style().unpolish(self.pin_button)
            self.pin_button.style().polish(self.pin_button)
        finally:
            self.pin_button.blockSignals(False)

    @property
    def linked_readonly_paths(self) -> list[str]:
        return list(self._linked_readonly_paths)

    @property
    def linked_remediation_count(self) -> int:
        return self._linked_remediation_count

    def can_copy_readonly_bundle(self) -> bool:
        """Return True when the active playbook has 2+ linked existing read-only scripts."""
        return len(self._linked_readonly_paths) >= 2

    def trigger_copy_readonly_bundle(self) -> bool:
        """Emit bundle-copy request for linked read-only scripts if 2+ exist."""
        if not self.can_copy_readonly_bundle():
            return False
        if (
            self.copy_readonly_bundle_button is not None
            and self._copy_readonly_bundle_timer is not None
        ):
            self.copy_readonly_bundle_button.setText("Copied ✓")
            self._copy_readonly_bundle_timer.start(1500)
        self.copy_scripts_bundle_requested.emit(list(self._linked_readonly_paths), True)
        return True

    def trigger_load_readonly_batch(self) -> bool:
        """Emit batch-select request for linked read-only scripts if 2+ exist."""
        if not self.can_copy_readonly_bundle():
            return False
        self.select_scripts_batch_requested.emit(list(self._linked_readonly_paths))
        return True

    def clear_view(
        self,
        message: str = "Select a playbook from the results pane to inspect L1–L3 diagnostics.",
    ) -> None:
        """Reset viewer state to a dark placeholder card."""
        self.current_playbook_id = None
        self.current_record = None
        self.code_widgets.clear()
        self.prose_widgets.clear()
        self._searchable_targets.clear()
        self.related_buttons.clear()
        self.error_code_buttons.clear()
        self.linked_script_cards.clear()
        self.linked_script_buttons.clear()
        self.linked_script_header_pills.clear()
        self.copy_readonly_bundle_button = None
        self.load_readonly_batch_button = None
        self._linked_readonly_paths = []
        self._linked_remediation_count = 0
        self._copy_readonly_bundle_timer = None
        self.copy_en_button = None
        self.copy_fr_button = None
        self.back_button = None
        self.pin_button = None
        self.diff_vs_bundled_button = None
        self.tts_read_button = None

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(20, 20, 20, 20)

        card = QFrame(container)
        card.setObjectName("emptyStateCard")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        lbl = QLabel(message, card)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {TEXT_MUTED}; font-size: 14px; background: transparent;")
        card_layout.addWidget(lbl)
        layout.addWidget(card)
        layout.addStretch(1)

        self._replace_scroll_widget(container)
        self.playbook_changed.emit("")

    def display_playbook(
        self,
        record: dict[str, object],
        *,
        root_dir: Path,
        can_go_back: bool = False,
        titles_by_id: dict[str, str] | None = None,
        subcategory_label: str = "",
        linked_scripts: list[LinkedScriptSummary] | None = None,
        is_pinned: bool = False,
    ) -> None:
        """Render full metadata header, linked script cards, L1-L3 sections, and EN/FR snippets."""
        self._root_dir = root_dir
        self.current_record = record
        self.current_playbook_id = str(record["id"])
        self.code_widgets.clear()
        self.prose_widgets.clear()
        self._searchable_targets.clear()
        self.related_buttons.clear()
        self.error_code_buttons.clear()
        self.linked_script_cards.clear()
        self.linked_script_buttons.clear()
        self.linked_script_header_pills.clear()
        self.copy_readonly_bundle_button = None
        self.load_readonly_batch_button = None
        self._linked_readonly_paths = []
        self._linked_remediation_count = 0
        self._copy_readonly_bundle_timer = None
        self.copy_en_button = None
        self.copy_fr_button = None
        self.pin_button = None
        self.diff_vs_bundled_button = None
        self.tts_read_button = None

        resolved_scripts = list(linked_scripts or [])

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        root_layout = QVBoxLayout(container)
        root_layout.setContentsMargins(18, 16, 18, 22)
        root_layout.setSpacing(14)

        root_layout.addWidget(
            self._build_header_card(
                record,
                can_go_back=can_go_back,
                titles_by_id=titles_by_id or {},
                subcategory_label=subcategory_label,
                linked_scripts=resolved_scripts,
                is_pinned=is_pinned,
            )
        )

        if resolved_scripts:
            root_layout.addWidget(self._build_linked_scripts_section(resolved_scripts))

        body_markdown = str(record.get("body_markdown", ""))
        order, sections = extract_sections(body_markdown)
        for heading in order:
            parsed = parse_section_blocks(heading, sections[heading])
            root_layout.addWidget(self._build_section_card(parsed))

        root_layout.addStretch(1)
        self._replace_scroll_widget(container)
        self.scroll_area.verticalScrollBar().setValue(0)
        if self.find_bar.isVisible():
            self.find_bar.refresh_matches(reset_index=True)
        self.playbook_changed.emit(self.current_playbook_id)

    def _build_header_card(
        self,
        record: dict[str, object],
        *,
        can_go_back: bool,
        titles_by_id: dict[str, str],
        subcategory_label: str,
        linked_scripts: list[LinkedScriptSummary],
        is_pinned: bool = False,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("headerCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        # Top action row
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        self.back_button = QPushButton("← Back", card)
        self.back_button.setEnabled(can_go_back)
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.setToolTip("Return to previous playbook (Alt+Left)")
        self.back_button.setStyleSheet("padding: 4px 10px; font-size: 12px;")
        self.back_button.clicked.connect(self.back_requested.emit)
        top_row.addWidget(self.back_button)

        pb_id = str(record["id"])
        id_lbl = QLabel(f"[{pb_id}]", card)
        id_lbl.setStyleSheet(
            f"background-color: {ACCENT_BG}; color: {ACCENT}; border: 1px solid #1E5D82; "
            "border-radius: 5px; padding: 3px 9px; "
            "font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 12px; font-weight: 700;"
        )
        top_row.addWidget(id_lbl)

        if record.get("is_override"):
            ovr_lbl = QLabel("OVERRIDE", card)
            ovr_lbl.setObjectName("overrideBadge")
            ovr_lbl.setToolTip("User overlay file overrides the bundled playbook")
            top_row.addWidget(ovr_lbl)
            self.diff_vs_bundled_button = QPushButton("⇄ Diff vs Bundled", card)
            self.diff_vs_bundled_button.setObjectName("DiffVsBundledButton")
            self.diff_vs_bundled_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.diff_vs_bundled_button.setStyleSheet("padding: 3px 10px; font-size: 12px;")
            self.diff_vs_bundled_button.setToolTip(
                "Compare this user_playbooks/ override against the bundled playbook (Ctrl+Alt+Shift+D)"
            )
            self.diff_vs_bundled_button.clicked.connect(self.diff_vs_bundled_requested.emit)
            top_row.addWidget(self.diff_vs_bundled_button)
        elif record.get("source") == "user":
            usr_lbl = _pill_label("USER PLAYBOOK", "#064E3B", "#10B981", "#6EE7B7", card)
            top_row.addWidget(usr_lbl)

        subject_text = str(record.get("subject", ""))
        if subcategory_label:
            subject_text = f"{subject_text}  ›  {subcategory_label}"
        subject_lbl = QLabel(subject_text, card)
        subject_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        top_row.addWidget(subject_lbl)

        top_row.addStretch(1)

        verified_lbl = QLabel(f"Verified {record.get('last_verified', '')}", card)
        verified_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px; background: transparent;")
        top_row.addWidget(verified_lbl)

        self.pin_button = QPushButton("★ Pinned" if is_pinned else "☆ Pin", card)
        self.pin_button.setObjectName("pinButton")
        self.pin_button.setCheckable(True)
        self.pin_button.setChecked(is_pinned)
        self.pin_button.setProperty("pinned", is_pinned)
        self.pin_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_button.setToolTip(
            "Unpin playbook from Favorites (Ctrl+D)"
            if is_pinned
            else "Pin playbook to Favorites (Ctrl+D)"
        )
        self.pin_button.clicked.connect(
            lambda _checked=False, target=pb_id: self.pin_toggled.emit(target)
        )
        top_row.addWidget(self.pin_button)

        self.tts_read_button = QPushButton("🔊", card)
        self.tts_read_button.setObjectName("ttsReadButton")
        self.tts_read_button.setFixedWidth(32)
        self.tts_read_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tts_read_button.setToolTip("Read this playbook aloud offline (EN / FR)")
        self.tts_read_button.setStyleSheet("padding: 3px 6px; font-size: 13px;")
        self.tts_read_button.clicked.connect(self.tts_read_requested.emit)
        top_row.addWidget(self.tts_read_button)

        rel_path = str(record.get("path", ""))
        copy_path_btn = QPushButton("Copy Path", card)
        copy_path_btn.setObjectName("copyButton")
        copy_path_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        path_timer = _attach_copy_feedback(copy_path_btn, "Copy Path")
        copy_path_btn.clicked.connect(
            lambda: self._copy_text(rel_path, copy_path_btn, path_timer, f"Copied path: {rel_path}")
        )
        top_row.addWidget(copy_path_btn)

        open_btn = QPushButton("Open .md", card)
        open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        open_btn.setStyleSheet("padding: 3px 10px; font-size: 12px;")
        open_btn.clicked.connect(lambda: self._open_markdown_file(rel_path))
        top_row.addWidget(open_btn)

        layout.addLayout(top_row)

        # Title
        title_lbl = AnimatedGradientLabel(
            str(record.get("title", "")),
            PLAYBOOKS_PALETTE,
            self._neon_clock,
            card,
        )
        title_font = QFont(title_lbl.font())
        title_font.setPixelSize(19)
        title_font.setWeight(QFont.Weight.Bold)
        title_lbl.setFont(title_font)
        title_lbl.setWordWrap(True)
        title_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_lbl.setStyleSheet(
            "font-size: 19px; font-weight: 700; color: #F8FAFC; background: transparent;"
        )
        layout.addWidget(title_lbl)

        # Badges row
        badges_wrap = QWidget(card)
        badges_wrap.setStyleSheet("background: transparent;")
        badges_flow = _FlowLayout(badges_wrap, spacing=6)

        tier = str(record.get("tier", ""))
        t_bg, t_border, t_fg = TIER_COLORS.get(tier, (BG_ELEVATED, BORDER, "#E6EDF3"))
        badges_flow.addWidget(_pill_label(f"Tier {tier}", t_bg, t_border, t_fg, badges_wrap))

        risk = str(record.get("risk_level", ""))
        r_bg, r_border, r_fg = RISK_COLORS.get(risk, (BG_ELEVATED, BORDER, "#E6EDF3"))
        badges_flow.addWidget(_pill_label(f"Risk: {risk.upper()}", r_bg, r_border, r_fg, badges_wrap))

        if record.get("requires_admin"):
            badges_flow.addWidget(
                _pill_label("Requires Admin", "#251E35", "#6D28D9", "#DDD6FE", badges_wrap)
            )
        else:
            badges_flow.addWidget(
                _pill_label("Standard User Safe", "#132238", "#2563EB", "#93C5FD", badges_wrap)
            )

        for os_name in record.get("os", []):
            badges_flow.addWidget(
                _pill_label(f"OS: {os_name}", BG_ELEVATED, BORDER, "#CBD5E1", badges_wrap)
            )
        for env_name in record.get("environment", []):
            badges_flow.addWidget(
                _pill_label(env_name, BG_ELEVATED, BORDER, TEXT_MUTED, badges_wrap)
            )

        layout.addWidget(badges_wrap)

        # Error codes & related playbooks
        error_codes = [str(c) for c in record.get("error_codes", [])]
        if error_codes:
            codes_row = QWidget(card)
            codes_row.setStyleSheet("background: transparent;")
            codes_flow = _FlowLayout(codes_row, spacing=6)
            codes_lbl = QLabel("Error Codes (click to copy):", codes_row)
            codes_lbl.setStyleSheet(
                f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
            )
            codes_flow.addWidget(codes_lbl)
            for code in error_codes:
                btn = QPushButton(code, codes_row)
                btn.setObjectName("codeChip")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                timer = _attach_copy_feedback(btn, code)
                btn.clicked.connect(
                    lambda _checked=False, c=code, b=btn, t=timer: self._copy_text(
                        c, b, t, f"Copied error code: {c}"
                    )
                )
                self.error_code_buttons[code] = btn
                codes_flow.addWidget(btn)
            layout.addWidget(codes_row)

        related_ids = [str(r) for r in record.get("related_ids", [])]
        if related_ids:
            rel_row = QWidget(card)
            rel_row.setStyleSheet("background: transparent;")
            rel_flow = _FlowLayout(rel_row, spacing=6)
            rel_lbl = QLabel("Related Playbooks:", rel_row)
            rel_lbl.setStyleSheet(
                f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
            )
            rel_flow.addWidget(rel_lbl)
            for rel_id in related_ids:
                btn = QPushButton(f"[{rel_id}]", rel_row)
                btn.setObjectName("relatedPill")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                if rel_id in titles_by_id:
                    btn.setToolTip(f"[{rel_id}] {titles_by_id[rel_id]}")
                btn.clicked.connect(
                    lambda _checked=False, target=rel_id: self.related_playbook_clicked.emit(target)
                )
                self.related_buttons[rel_id] = btn
                rel_flow.addWidget(btn)
            layout.addWidget(rel_row)

        if linked_scripts:
            ls_row = QWidget(card)
            ls_row.setStyleSheet("background: transparent;")
            ls_flow = FlowLayout(ls_row, spacing=6)
            ls_lbl = QLabel("⚡ Linked Scripts:", ls_row)
            ls_lbl.setStyleSheet(
                f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
            )
            ls_flow.addWidget(ls_lbl)
            for summary in linked_scripts:
                btn = QPushButton(Path(summary.relative_path).name, ls_row)
                btn.setObjectName("linkedScriptPill")
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setEnabled(summary.exists)
                btn.setToolTip(
                    f"{summary.title} ({summary.relative_path}) — Click to open in Split View"
                    if summary.exists
                    else f"Missing script: {summary.relative_path}"
                )
                btn.clicked.connect(
                    lambda _checked=False, target=summary.relative_path: (
                        self.open_script_requested.emit(target, {}, True)
                    )
                )
                self.linked_script_header_pills[summary.relative_path] = btn
                ls_flow.addWidget(btn)
            layout.addWidget(ls_row)

        # Tools & Bilingual keywords summary
        tools = ", ".join(str(t) for t in record.get("tools", []))
        kw_en = ", ".join(str(k) for k in record.get("keywords_en", []))
        kw_fr = ", ".join(str(k) for k in record.get("keywords_fr", []))
        meta_lbl = QLabel(
            f"<b>Tools:</b> {tools}<br>"
            f"<b>Keywords (EN):</b> {kw_en}<br>"
            f"<b>Mots-clés (FR):</b> {kw_fr}",
            card,
        )
        meta_lbl.setWordWrap(True)
        meta_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        meta_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 12px; line-height: 1.4; background: transparent;"
        )
        layout.addWidget(meta_lbl)

        return card

    def _build_section_card(self, section: ParsedSection) -> QFrame:
        is_remediation = section.category == "remediation"
        card = QFrame()
        card.setObjectName("remediationSectionCard" if is_remediation else "sectionCard")

        accent_color, pill_bg, pill_label = SECTION_ACCENTS.get(
            section.category, SECTION_ACCENTS["other"]
        )

        outer = QHBoxLayout(card)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        stripe = QFrame(card)
        stripe.setFixedWidth(4)
        stripe.setStyleSheet(
            f"background-color: {accent_color}; border-top-left-radius: 7px; border-bottom-left-radius: 7px;"
        )
        outer.addWidget(stripe)

        body_widget = QWidget(card)
        body_widget.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(body_widget)
        layout.setContentsMargins(16, 13, 16, 14)
        layout.setSpacing(10)

        # Heading row
        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        heading_lbl = QLabel(section.heading, body_widget)
        heading_lbl.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #F0F6FC; background: transparent;"
        )
        head_row.addWidget(heading_lbl)

        head_row.addWidget(_pill_label(pill_label, pill_bg, accent_color, accent_color, body_widget))
        head_row.addStretch(1)
        layout.addLayout(head_row)

        if is_remediation:
            banner = QLabel(
                "⚠ REMEDIATION — CONFIRM BEFORE RUNNING: Verify scope, prerequisites, and blast radius "
                "before running any state-changing command below.",
                body_widget,
            )
            banner.setWordWrap(True)
            banner.setStyleSheet(
                f"background-color: #2A1A12; color: {REMEDIATION_TEXT}; "
                "border: 1px solid #B45309; border-radius: 6px; padding: 8px 10px; "
                "font-size: 12px; font-weight: 600;"
            )
            layout.addWidget(banner)

        if section.category == "client_snippets" and section.snippets is not None:
            if section.snippets.en:
                card_en, btn_en = self._build_snippet_box(
                    "English Client Update (EN)", section.snippets.en, "Copy EN Update"
                )
                self.copy_en_button = btn_en
                layout.addWidget(card_en)
            if section.snippets.fr:
                card_fr, btn_fr = self._build_snippet_box(
                    "Mise à jour client (FR)", section.snippets.fr, "Copy FR Update"
                )
                self.copy_fr_button = btn_fr
                layout.addWidget(card_fr)
        else:
            for block in section.blocks:
                if isinstance(block, ProseBlock):
                    prose = _PlaybookProseBrowser(block.html, body_widget)
                    prose.anchorClicked.connect(lambda url: self._handle_link(url.toString()))
                    prose.ctrl_word_clicked.connect(self.ctrl_word_clicked.emit)
                    prose_ctrl = PaneHighlightController(prose, parent=prose)
                    self.prose_widgets.append(prose)
                    self._searchable_targets.append((prose, prose_ctrl))
                    layout.addWidget(prose)
                elif isinstance(block, CodeBlock):
                    cw = CodeBlockWidget(
                        block.language,
                        block.code,
                        is_remediation=block.is_remediation,
                        parent=body_widget,
                    )
                    cw.copied.connect(self.status_message.emit)
                    code_ctrl = PaneHighlightController(cw.editor, parent=cw.editor)
                    self.code_widgets.append(cw)
                    self._searchable_targets.append((cw.editor, code_ctrl))
                    layout.addWidget(cw)

        outer.addWidget(body_widget, stretch=1)
        return card

    def _build_linked_scripts_section(
        self,
        linked_scripts: list[LinkedScriptSummary],
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("linkedScriptsSectionCard")

        accent_color, pill_bg, pill_label = SECTION_ACCENTS.get(
            "linked_scripts", ("#8B5CF6", "#211938", "POWERSHELLSTORE")
        )

        outer = QHBoxLayout(card)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        stripe = QFrame(card)
        stripe.setFixedWidth(4)
        stripe.setStyleSheet(
            f"background-color: {accent_color}; border-top-left-radius: 7px; border-bottom-left-radius: 7px;"
        )
        outer.addWidget(stripe)

        body_widget = QWidget(card)
        body_widget.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(body_widget)
        layout.setContentsMargins(16, 13, 16, 14)
        layout.setSpacing(10)

        readonly_scripts, remediation_scripts = partition_linked_scripts(linked_scripts)
        self._linked_readonly_paths = [s.relative_path for s in readonly_scripts]
        self._linked_remediation_count = len(remediation_scripts)

        head_wrap = QWidget(body_widget)
        head_wrap.setStyleSheet("background: transparent;")
        head_flow = FlowLayout(head_wrap, spacing=8)
        head_flow.setContentsMargins(0, 0, 0, 0)

        title_group = QWidget(head_wrap)
        title_group.setStyleSheet("background: transparent;")
        title_row = QHBoxLayout(title_group)
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)
        heading_lbl = AnimatedGradientLabel(
            "⚡ Linked Diagnostic & Remediation Scripts",
            PLAYBOOKS_PALETTE,
            self._neon_clock,
            title_group,
        )
        heading_font = QFont(heading_lbl.font())
        heading_font.setPixelSize(15)
        heading_font.setWeight(QFont.Weight.Bold)
        heading_lbl.setFont(heading_font)
        heading_lbl.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #F0F6FC; background: transparent;"
        )
        title_row.addWidget(heading_lbl)
        title_row.addWidget(
            _pill_label(pill_label, pill_bg, accent_color, "#DDD6FE", title_group)
        )
        head_flow.addWidget(title_group)

        if len(readonly_scripts) >= 2:
            ro_count = len(readonly_scripts)
            rem_count = len(remediation_scripts)
            excl_note = (
                f"excludes {rem_count} remediation script{'s' if rem_count != 1 else ''}"
                if rem_count > 0
                else "remediation scripts are always excluded"
            )

            actions_group = QWidget(head_wrap)
            actions_group.setStyleSheet("background: transparent;")
            actions_row = QHBoxLayout(actions_group)
            actions_row.setContentsMargins(0, 0, 0, 0)
            actions_row.setSpacing(6)

            bundle_label = f"📦 Copy Read-Only Bundle ({ro_count})"
            btn_bundle = QPushButton(bundle_label, actions_group)
            btn_bundle.setObjectName("readOnlyBundleButton")
            btn_bundle.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_bundle.setToolTip(
                f"Copy {ro_count} linked READ-ONLY scripts as a single RMM-ready "
                f"PowerShell 5.1 bundle ({excl_note}) (Ctrl+Shift+B)"
            )
            self._copy_readonly_bundle_timer = _attach_copy_feedback(btn_bundle, bundle_label)
            btn_bundle.clicked.connect(self.trigger_copy_readonly_bundle)
            self.copy_readonly_bundle_button = btn_bundle
            actions_row.addWidget(btn_bundle)

            btn_batch = QPushButton(f"☑ Load Read-Only Batch ({ro_count})", actions_group)
            btn_batch.setObjectName("readOnlyBatchButton")
            btn_batch.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_batch.setToolTip(
                f"Switch to Scripts workstation (Alt+2), clear prior checkboxes, and check "
                f"only the {ro_count} linked READ-ONLY scripts ({excl_note})"
            )
            btn_batch.clicked.connect(self.trigger_load_readonly_batch)
            self.load_readonly_batch_button = btn_batch
            actions_row.addWidget(btn_batch)

            head_flow.addWidget(actions_group)

        layout.addWidget(head_wrap)

        for summary in linked_scripts:
            sub_card = QFrame(body_widget)
            sub_card.setObjectName("linkedScriptCard")
            sub_layout = QVBoxLayout(sub_card)
            sub_layout.setContentsMargins(12, 10, 12, 10)
            sub_layout.setSpacing(6)

            title_lbl = QLabel(summary.title, sub_card)
            title_lbl.setWordWrap(True)
            title_lbl.setStyleSheet(
                "font-size: 13.5px; font-weight: 700; color: #F8FAFC; background: transparent;"
            )
            sub_layout.addWidget(title_lbl)

            badges_row = QWidget(sub_card)
            badges_row.setStyleSheet("background: transparent;")
            badges_flow = FlowLayout(badges_row, spacing=6)
            badges_flow.addWidget(
                _pill_label(summary.category, BG_ELEVATED, "#3A475D", "#93C5FD", badges_row)
            )
            if summary.risk_level == "remediation":
                badges_flow.addWidget(
                    _pill_label("REMEDIATION", "#2A1A12", "#F59E0B", "#FBBF24", badges_row)
                )
            else:
                badges_flow.addWidget(
                    _pill_label("READ-ONLY", "#0F2922", "#10B981", "#34D399", badges_row)
                )
            if summary.requires_admin:
                badges_flow.addWidget(
                    _pill_label("🛡️ Requires Admin", "#1E3A8A", "#3B82F6", "#93C5FD", badges_row)
                )
            else:
                badges_flow.addWidget(
                    _pill_label("Standard User", BG_ELEVATED, BORDER, TEXT_MUTED, badges_row)
                )
            if not summary.exists:
                badges_flow.addWidget(
                    _pill_label("⚠ Missing Script", "#2D1518", "#EF4444", "#F87171", badges_row)
                )
            sub_layout.addWidget(badges_row)

            path_lbl = QLabel(summary.relative_path, sub_card)
            path_lbl.setWordWrap(True)
            path_lbl.setStyleSheet(
                "color: #7DD3FC; font-family: 'Cascadia Mono', 'Consolas', monospace; "
                "font-size: 11.5px; background: transparent;"
            )
            sub_layout.addWidget(path_lbl)

            if summary.synopsis:
                syn_lbl = QLabel(summary.synopsis, sub_card)
                syn_lbl.setWordWrap(True)
                syn_lbl.setStyleSheet(
                    f"color: {TEXT_MUTED}; font-size: 12px; background: transparent;"
                )
                sub_layout.addWidget(syn_lbl)

            actions_row = QWidget(sub_card)
            actions_row.setStyleSheet("background: transparent;")
            actions_flow = FlowLayout(actions_row, spacing=8)

            btn_rmm = QPushButton("⚡ Copy RMM-Ready", actions_row)
            btn_rmm.setObjectName("accentButton")
            btn_rmm.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_rmm.setToolTip(
                f"Copy RMM-ready script with injected defaults ({summary.relative_path})"
            )
            rmm_timer = _attach_copy_feedback(btn_rmm, "⚡ Copy RMM-Ready")
            btn_rmm.clicked.connect(
                lambda _checked=False, p=summary.relative_path, b=btn_rmm, t=rmm_timer: (
                    self._emit_copy_script(p, True, b, t)
                )
            )

            btn_raw = QPushButton("📋 Copy Raw", actions_row)
            btn_raw.setObjectName("copyButton")
            btn_raw.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_raw.setToolTip(f"Copy unmodified raw .ps1 script ({summary.relative_path})")
            raw_timer = _attach_copy_feedback(btn_raw, "📋 Copy Raw")
            btn_raw.clicked.connect(
                lambda _checked=False, p=summary.relative_path, b=btn_raw, t=raw_timer: (
                    self._emit_copy_script(p, False, b, t)
                )
            )

            btn_open = QPushButton("🔧 Open in Workstation", actions_row)
            btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_open.setToolTip(
                f"Switch to PowerShell Scripts workstation and preload {summary.relative_path}"
            )
            btn_open.clicked.connect(
                lambda _checked=False, p=summary.relative_path: (
                    self.open_script_requested.emit(p, {}, False)
                )
            )

            btn_split = QPushButton("🔀 Split View & Run", actions_row)
            btn_split.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_split.setToolTip(
                "Open Playbook and PowerShell Script Runner side-by-side in Split View (Alt+3)"
            )
            btn_split.clicked.connect(
                lambda _checked=False, p=summary.relative_path: (
                    self.open_script_requested.emit(p, {}, True)
                )
            )

            for btn in (btn_rmm, btn_raw, btn_open, btn_split):
                btn.setEnabled(summary.exists)
                actions_flow.addWidget(btn)

            sub_layout.addWidget(actions_row)
            layout.addWidget(sub_card)

            self.linked_script_cards[summary.relative_path] = sub_card
            self.linked_script_buttons[summary.relative_path] = {
                "copy_rmm": btn_rmm,
                "copy_raw": btn_raw,
                "open_workstation": btn_open,
                "split_view": btn_split,
            }

        outer.addWidget(body_widget, stretch=1)
        return card

    def _emit_copy_script(
        self,
        relative_path: str,
        rmm_ready: bool,
        button: QPushButton,
        timer: QTimer,
    ) -> None:
        button.setText("Copied ✓")
        timer.start(1500)
        self.copy_script_requested.emit(relative_path, {}, rmm_ready)

    def _build_snippet_box(
        self,
        title: str,
        text: str,
        button_label: str,
    ) -> tuple[QFrame, QPushButton]:
        box = QFrame()
        box.setObjectName("snippetCard")
        box.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        box.setStyleSheet(
            f"QFrame#snippetCard {{ background-color: #111822; border: 1px solid {BORDER}; border-radius: 6px; }}"
        )
        vbox = QVBoxLayout(box)
        vbox.setContentsMargins(12, 10, 12, 10)
        vbox.setSpacing(6)

        row = QHBoxLayout()
        lbl = QLabel(title, box)
        lbl.setStyleSheet(f"color: {ACCENT}; font-size: 12px; font-weight: 700; background: transparent;")
        row.addWidget(lbl)
        row.addStretch(1)

        btn = QPushButton(button_label, box)
        btn.setObjectName("copyButton")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        timer = _attach_copy_feedback(btn, button_label)
        btn.clicked.connect(
            lambda _checked=False, s=text, b=btn, t=timer, cap=title: self._copy_text(
                s, b, t, f"Copied {cap} to clipboard."
            )
        )
        row.addWidget(btn)
        vbox.addLayout(row)

        body = QLabel(text, box)
        body.setWordWrap(True)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet("color: #E6EDF3; font-size: 13px; line-height: 1.45; background: transparent;")
        vbox.addWidget(body)
        return box, btn

    def _copy_text(
        self,
        text: str,
        button: QPushButton,
        timer: QTimer,
        status: str,
    ) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        button.setText("Copied ✓")
        timer.start(1500)
        self.status_message.emit(status)

    def _open_markdown_file(self, rel_path: str) -> None:
        raw_fp = str((self.current_record or {}).get("file_path", "") or "").strip()
        if raw_fp:
            disk_path = Path(raw_fp).resolve()
            if disk_path.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(disk_path)))
                self.status_message.emit(f"Opened {disk_path.name}")
                return
        if self._root_dir is None or not rel_path:
            return
        full_path = (self._root_dir / rel_path).resolve()
        if full_path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(full_path)))
            self.status_message.emit(f"Opened {rel_path}")

    def _handle_link(self, url: str) -> None:
        if url.startswith("guideit://"):
            target_id = url.removeprefix("guideit://").strip()
            if target_id:
                self.related_playbook_clicked.emit(target_id)
            return
        if url.lower().startswith("psstore://"):
            parsed = parse_psstore_uri(html.unescape(url))
            if parsed is None:
                self.status_message.emit(f"Invalid PowerShellStore link: {url}")
                return
            rel_path, params = parsed
            self.open_script_requested.emit(rel_path, params, True)
            return
        QDesktopServices.openUrl(QUrl(url))
