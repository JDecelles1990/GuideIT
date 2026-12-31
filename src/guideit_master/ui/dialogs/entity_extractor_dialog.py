"""Dark cyber-aurora modal extracting operational IT entities with 1-click actions."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from guideit_master.core.entity_extractor import (
    EntityKind,
    ExtractedEntity,
    ScriptParamCandidate,
    extract_entities,
    format_entities_for_copy,
    rank_matching_script_params,
    score_script_param_match,
)
from guideit_master.core.event_bus import AppEventBus

_CATEGORY_DEFS: tuple[tuple[str, str], ...] = (
    ("all", "All"),
    ("email", "Emails"),
    ("ipv4", "IPs"),
    ("guid", "GUIDs"),
    ("event_id", "Event IDs"),
    ("error_code", "Errors"),
    ("url", "URLs"),
    ("hostname", "Hosts"),
)

_BADGE_COLORS: dict[EntityKind, tuple[str, str, str]] = {
    "email": ("rgba(30, 58, 138, 0.55)", "#3b82f6", "#93c5fd"),
    "ipv4": ("rgba(6, 78, 59, 0.55)", "#10b981", "#6ee7b7"),
    "guid": ("rgba(88, 28, 135, 0.55)", "#a855f7", "#e9d5ff"),
    "event_id": ("rgba(120, 53, 15, 0.62)", "#f59e0b", "#fde68a"),
    "error_code": ("rgba(127, 29, 29, 0.62)", "#ef4444", "#fca5a5"),
    "url": ("rgba(14, 116, 144, 0.52)", "#06b6d4", "#a5f3fc"),
    "hostname": ("rgba(51, 65, 85, 0.72)", "#64748b", "#e2e8f0"),
}


class EntityExtractorDialog(QDialog):
    """Modal extracting IPs, UPNs, GUIDs, Event IDs, errors, URLs, and hostnames."""

    playbook_search_requested = Signal(str)
    param_applied = Signal(str, str)  # (param_name, value)

    def __init__(
        self,
        *,
        get_raw_console_text: Callable[[], str],
        get_playbook_text: Callable[[], str],
        get_param_candidates: Callable[[], Sequence[ScriptParamCandidate]],
        apply_param_value: Callable[[str, str], tuple[bool, str]],
        event_bus: AppEventBus | None = None,
        initial_source: str = "raw_console",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_raw_console_text = get_raw_console_text
        self._get_playbook_text = get_playbook_text
        self._get_param_candidates = get_param_candidates
        self._apply_param_value = apply_param_value
        self._event_bus = event_bus

        self._active_source: str = (
            initial_source if initial_source in ("raw_console", "playbook", "clipboard") else "raw_console"
        )
        self._active_category: str = "all"
        self._all_entities: tuple[ExtractedEntity, ...] = ()
        self.visible_entities: list[ExtractedEntity] = []
        self.row_widgets: list[QFrame] = []
        self.source_buttons: dict[str, QPushButton] = {}
        self.category_buttons: dict[str, QPushButton] = {}

        self.setObjectName("EntityExtractorDialog")
        self.setWindowTitle("Smart Entity Extractor — GuideIT Master")
        self.resize(820, 580)
        self.setMinimumSize(680, 440)
        self.setMaximumHeight(680)
        self.setModal(True)
        self.setStyleSheet(
            """
            QDialog#EntityExtractorDialog {
                background-color: #0b1120;
                border: 1px solid rgba(56, 189, 248, 0.36);
            }
            QFrame#EntityHeaderCard {
                background-color: rgba(15, 23, 42, 0.80);
                border: 1px solid rgba(148, 163, 184, 0.24);
                border-radius: 8px;
            }
            QFrame#EntityRowCard {
                background-color: rgba(15, 23, 42, 0.72);
                border: 1px solid rgba(148, 163, 184, 0.20);
                border-radius: 6px;
            }
            QFrame#EntityRowCard:hover {
                border: 1px solid rgba(56, 189, 248, 0.55);
            }
            QPushButton#SourcePill, QPushButton#CategoryChip {
                background-color: rgba(30, 41, 59, 0.78);
                color: #cbd5e1;
                border: 1px solid rgba(148, 163, 184, 0.26);
                border-radius: 10px;
                padding: 3px 10px;
                font-size: 11px;
                font-weight: 600;
            }
            QPushButton#SourcePill:checked, QPushButton#CategoryChip:checked {
                background-color: rgba(29, 78, 216, 0.90);
                border: 1px solid #38bdf8;
                color: #ffffff;
            }
            """
        )

        self._build_ui()
        self.refresh_entities()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(820, 580)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header card: title + source switcher + filter input
        header_card = QFrame(self)
        header_card.setObjectName("EntityHeaderCard")
        header_lay = QVBoxLayout(header_card)
        header_lay.setContentsMargins(12, 10, 12, 10)
        header_lay.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        title_lbl = QLabel("🔍 Smart Entity Extractor", header_card)
        title_lbl.setStyleSheet(
            "font-size: 15px; font-weight: 700; color: #67e8f9; background: transparent;"
        )
        top_row.addWidget(title_lbl)
        top_row.addStretch(1)

        src_lbl = QLabel("Source:", header_card)
        src_lbl.setStyleSheet("color: #94a3b8; font-size: 11.5px; background: transparent;")
        top_row.addWidget(src_lbl)

        self._source_group = QButtonGroup(self)
        self._source_group.setExclusive(True)
        for key, label in (
            ("raw_console", "Raw Console"),
            ("playbook", "Playbook"),
            ("clipboard", "Clipboard"),
        ):
            btn = QPushButton(label, header_card)
            btn.setObjectName("SourcePill")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setChecked(key == self._active_source)
            btn.clicked.connect(lambda _checked=False, s=key: self.set_source(s))
            self._source_group.addButton(btn)
            self.source_buttons[key] = btn
            top_row.addWidget(btn)

        refresh_btn = QPushButton("↻", header_card)
        refresh_btn.setFixedSize(28, 24)
        refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        refresh_btn.setToolTip("Rescan active source text")
        refresh_btn.clicked.connect(self.refresh_entities)
        top_row.addWidget(refresh_btn)
        header_lay.addLayout(top_row)

        self.filter_input = QLineEdit(header_card)
        self.filter_input.setClearButtonEnabled(True)
        self.filter_input.setPlaceholderText(
            "Filter extracted entities (e.g., 10.0., AADSTS, 4740, contoso)..."
        )
        self.filter_input.textChanged.connect(self._render_rows)
        header_lay.addWidget(self.filter_input)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(6)
        self._cat_group = QButtonGroup(self)
        self._cat_group.setExclusive(True)
        for cat_key, cat_label in _CATEGORY_DEFS:
            chip = QPushButton(f"{cat_label} (0)", header_card)
            chip.setObjectName("CategoryChip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setChecked(cat_key == self._active_category)
            chip.clicked.connect(lambda _checked=False, c=cat_key: self.set_category(c))
            self._cat_group.addButton(chip)
            self.category_buttons[cat_key] = chip
            cat_row.addWidget(chip)
        cat_row.addStretch(1)
        header_lay.addLayout(cat_row)

        root.addWidget(header_card)

        # Scrollable entity rows
        self.scroll_area = QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.viewport().setStyleSheet("background: transparent;")

        self.rows_container = QWidget(self.scroll_area)
        self.rows_container.setStyleSheet("background: transparent;")
        self.rows_layout = QVBoxLayout(self.rows_container)
        self.rows_layout.setContentsMargins(2, 2, 2, 2)
        self.rows_layout.setSpacing(6)
        self.scroll_area.setWidget(self.rows_container)
        root.addWidget(self.scroll_area, 1)

        # Footer bulk-copy & close bar
        footer = QHBoxLayout()
        footer.setSpacing(8)

        self.status_label = QLabel("", self)
        self.status_label.setStyleSheet("color: #94a3b8; font-size: 11.5px; background: transparent;")
        footer.addWidget(self.status_label, 1)

        self.copy_visible_btn = QPushButton("📋 Copy Visible", self)
        self.copy_visible_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_visible_btn.setToolTip("Copy all visible entity values (one per line)")
        self.copy_visible_btn.clicked.connect(lambda: self.copy_visible(as_powershell_array=False))
        footer.addWidget(self.copy_visible_btn)

        self.copy_ps_array_btn = QPushButton("🐢 Copy as PS @(...)", self)
        self.copy_ps_array_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_ps_array_btn.setToolTip(
            "Copy all visible entity values as a PowerShell 5.1 @('a', 'b') array"
        )
        self.copy_ps_array_btn.clicked.connect(lambda: self.copy_visible(as_powershell_array=True))
        footer.addWidget(self.copy_ps_array_btn)

        self.close_btn = QPushButton("Close", self)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.accept)
        footer.addWidget(self.close_btn)
        root.addLayout(footer)

    def _read_source_text(self) -> str:
        if self._active_source == "playbook":
            return self._get_playbook_text() or ""
        if self._active_source == "clipboard":
            cb = QApplication.clipboard()
            return cb.text() if cb is not None else ""
        return self._get_raw_console_text() or ""

    def set_source(self, source: str) -> None:
        if source not in ("raw_console", "playbook", "clipboard"):
            return
        self._active_source = source
        btn = self.source_buttons.get(source)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self.refresh_entities()

    def set_category(self, category: str) -> None:
        self._active_category = category
        btn = self.category_buttons.get(category)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        self._render_rows()

    def refresh_entities(self) -> tuple[ExtractedEntity, ...]:
        """Re-extract entities from the active source and update live category counts."""
        text = self._read_source_text()
        self._all_entities = extract_entities(text)
        counts_by_kind: dict[str, int] = {}
        for ent in self._all_entities:
            counts_by_kind[ent.kind] = counts_by_kind.get(ent.kind, 0) + 1
        for cat_key, cat_label in _CATEGORY_DEFS:
            cnt = len(self._all_entities) if cat_key == "all" else counts_by_kind.get(cat_key, 0)
            self.category_buttons[cat_key].setText(f"{cat_label} ({cnt})")
        self._render_rows()
        return self._all_entities

    def _clear_rows(self) -> None:
        self.row_widgets.clear()
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _render_rows(self) -> None:
        self._clear_rows()
        query = self.filter_input.text().strip().lower()
        filtered: list[ExtractedEntity] = []
        for ent in self._all_entities:
            if self._active_category != "all" and ent.kind != self._active_category:
                continue
            if query and query not in ent.value.lower() and query not in ent.badge.lower():
                continue
            filtered.append(ent)

        self.visible_entities = filtered
        param_candidates = list(self._get_param_candidates() or ())

        if not filtered:
            empty = QLabel("No matching entities found in the selected source.", self.rows_container)
            empty.setStyleSheet(
                "color: #94a3b8; font-style: italic; padding: 18px; background: transparent;"
            )
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.rows_layout.addWidget(empty)
            self.rows_layout.addStretch(1)
            self.status_label.setText("0 entities shown")
            self.copy_visible_btn.setEnabled(False)
            self.copy_ps_array_btn.setEnabled(False)
            return

        for ent in filtered:
            card = self._build_entity_row(ent, param_candidates)
            self.row_widgets.append(card)
            self.rows_layout.addWidget(card)
        self.rows_layout.addStretch(1)

        self.status_label.setText(
            f"{len(filtered)} of {len(self._all_entities)} entity(ies) shown"
        )
        self.copy_visible_btn.setEnabled(True)
        self.copy_ps_array_btn.setEnabled(True)

    def _build_entity_row(
        self,
        entity: ExtractedEntity,
        param_candidates: Sequence[ScriptParamCandidate],
    ) -> QFrame:
        card = QFrame(self.rows_container)
        card.setObjectName("EntityRowCard")
        row = QHBoxLayout(card)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)

        bg, border, fg = _BADGE_COLORS.get(
            entity.kind,
            ("rgba(51, 65, 85, 0.72)", "#64748b", "#e2e8f0"),
        )
        badge_lbl = QLabel(entity.badge, card)
        badge_lbl.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border: 1px solid {border}; "
            "border-radius: 4px; padding: 2px 7px; font-size: 10.5px; font-weight: 700;"
        )
        badge_lbl.setMinimumWidth(72)
        badge_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(badge_lbl)

        val_lbl = QLabel(entity.value, card)
        val_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        val_lbl.setStyleSheet(
            "color: #f8fafc; font-family: 'Cascadia Mono', 'Consolas', monospace; "
            "font-size: 12px; background: transparent;"
        )
        row.addWidget(val_lbl, 1)

        if entity.count > 1:
            cnt_lbl = QLabel(f"×{entity.count}", card)
            cnt_lbl.setStyleSheet(
                "background-color: rgba(30, 41, 59, 0.85); color: #94a3b8; "
                "border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 4px; "
                "padding: 1px 6px; font-size: 10.5px; font-weight: 600;"
            )
            row.addWidget(cnt_lbl)

        copy_btn = QPushButton("📋 Copy", card)
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        copy_btn.clicked.connect(
            lambda _checked=False, v=entity.value: self._copy_value(v)
        )
        row.addWidget(copy_btn)

        ranked_params = rank_matching_script_params(entity, param_candidates)
        param_btn = QPushButton("⚡ Param", card)
        param_btn.setObjectName("EntityParamButton")
        param_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        param_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
        if ranked_params:
            top_name = ranked_params[0].name
            param_btn.setToolTip(f"Inject into active script parameter (-{top_name})")
            param_btn.clicked.connect(
                lambda _checked=False, e=entity, matches=ranked_params, b=param_btn: (
                    self._on_send_param_clicked(e, matches, b)
                )
            )
        else:
            param_btn.setEnabled(False)
            param_btn.setToolTip("Select a script with compatible parameters first")
        row.addWidget(param_btn)

        if entity.kind in ("error_code", "event_id"):
            pb_btn = QPushButton("📖 Playbooks", card)
            pb_btn.setObjectName("EntityPlaybooksButton")
            pb_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            pb_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
            pb_btn.setToolTip(f"Search GuideIT playbooks for '{entity.value}'")
            pb_btn.clicked.connect(
                lambda _checked=False, v=entity.value: self._on_search_playbooks(v)
            )
            row.addWidget(pb_btn)

        if entity.kind == "url":
            open_btn = QPushButton("🌐 Open", card)
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setStyleSheet("padding: 3px 8px; font-size: 11px;")
            open_btn.setToolTip(f"Open {entity.value} in default browser")
            open_btn.clicked.connect(
                lambda _checked=False, u=entity.value: QDesktopServices.openUrl(QUrl(u))
            )
            row.addWidget(open_btn)

        return card

    def _copy_value(self, value: str) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(value)
        self.status_label.setText(f"Copied: {value}")

    def copy_visible(self, *, as_powershell_array: bool = False) -> str:
        text = format_entities_for_copy(
            self.visible_entities,
            as_powershell_array=as_powershell_array,
        )
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        mode = "PowerShell @(...)" if as_powershell_array else "plain list"
        self.status_label.setText(
            f"Copied {len(self.visible_entities)} entity(ies) as {mode}."
        )
        return text

    def _apply_to_param(self, param_name: str, value: str) -> bool:
        ok, msg = self._apply_param_value(param_name, value)
        self.status_label.setText(msg)
        if ok:
            self.param_applied.emit(param_name, value)
        return ok

    def _on_send_param_clicked(
        self,
        entity: ExtractedEntity,
        ranked_params: Sequence[ScriptParamCandidate],
        anchor_btn: QPushButton,
    ) -> None:
        if not ranked_params:
            return
        if len(ranked_params) == 1:
            self._apply_to_param(ranked_params[0].name, entity.value)
            return

        top_score = score_script_param_match(entity, ranked_params[0]) or 0
        second_score = score_script_param_match(entity, ranked_params[1]) or 0
        if top_score > second_score:
            self._apply_to_param(ranked_params[0].name, entity.value)
            return

        menu = QMenu(anchor_btn)
        for cand in ranked_params:
            act = menu.addAction(f"-{cand.name} ({cand.param_type})")
            act.triggered.connect(
                lambda _checked=False, name=cand.name, val=entity.value: (
                    self._apply_to_param(name, val)
                )
            )
        menu.exec(anchor_btn.mapToGlobal(anchor_btn.rect().bottomLeft()))
        menu.deleteLater()

    def _on_search_playbooks(self, query: str) -> None:
        self.playbook_search_requested.emit(query)
        if self._event_bus is not None:
            self._event_bus.search_guideit_requested.emit(query)
        self.status_label.setText(f"Searching playbooks for: {query}")
