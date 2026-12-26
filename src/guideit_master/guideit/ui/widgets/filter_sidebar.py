"""Left-pane facet filter sidebar for GuideIT PySide6 desktop app."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from guideit_master.guideit.taxonomy import DomainSpec
from guideit_master.guideit.ui.theme import TEXT_MUTED
from guideit_master.ui.neon_fx import (
    PLAYBOOKS_PALETTE,
    SPLIT_SCROLL_PALETTE,
    AnimatedGradientLabel,
    NeonAnimatedScrollBar,
    NeonFxClock,
    NeonPanelFrame,
)

DOMAIN_ROLE = int(Qt.ItemDataRole.UserRole)
SUBCAT_ROLE = int(Qt.ItemDataRole.UserRole) + 1


class FilterSidebar(NeonPanelFrame):
    """Faceted filter sidebar controlling tier, subdivided subjects tree, OS, env, and risk."""

    filters_changed = Signal()
    reset_requested = Signal()

    def __init__(self, parent=None, *, neon_clock: NeonFxClock | None = None) -> None:
        super().__init__(PLAYBOOKS_PALETTE, neon_clock, parent=parent)
        self._neon_clock = neon_clock if neon_clock is not None else NeonFxClock(parent=self)
        if neon_clock is None:
            self.set_clock(self._neon_clock)
        self.setObjectName("filterSidebar")
        self.setMinimumWidth(250)

        self._all_expanded = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)

        shortcuts_tooltip = (
            "Playbooks Shortcuts:\n"
            "• Ctrl+K — Focus Playbooks search\n"
            "• Ctrl+Shift+K — Unified search (Playbooks & Scripts)\n"
            "• Ctrl+T — Useful websites & external tools\n"
            "• F5 — Re-index playbooks\n"
            "• Ctrl+R — Reset all filters\n"
            "• Ctrl+N / Ctrl+E — New / Edit playbook\n"
            "• Alt+Left — Back to previous playbook"
        )

        header_row = QHBoxLayout()
        header_row.setSpacing(6)
        title = AnimatedGradientLabel("FILTERS", PLAYBOOKS_PALETTE, self._neon_clock, self)
        title_font = QFont(title.font())
        title_font.setPixelSize(11)
        title_font.setWeight(QFont.Weight.Bold)
        title.setFont(title_font)
        title.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 11px; font-weight: 700; "
            "letter-spacing: 1px; background: transparent;"
        )
        title.setToolTip(shortcuts_tooltip)
        header_row.addWidget(title)

        self.shortcuts_hint_btn = QLabel("⌨", self)
        self.shortcuts_hint_btn.setObjectName("shortcutsHintBadge")
        self.shortcuts_hint_btn.setCursor(Qt.CursorShape.WhatsThisCursor)
        self.shortcuts_hint_btn.setToolTip(shortcuts_tooltip)
        self.shortcuts_hint_btn.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 12px; padding: 0px 4px; background: transparent;"
        )
        header_row.addWidget(self.shortcuts_hint_btn)
        header_row.addStretch(1)

        self.reset_button = QPushButton("Reset", self)
        self.reset_button.setObjectName("resetButton")
        self.reset_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_button.setToolTip("Clear all filters and search query (Ctrl+R)")
        self.reset_button.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        self.reset_button.clicked.connect(self.reset_requested.emit)
        header_row.addWidget(self.reset_button)
        layout.addLayout(header_row)

        # Tier segmented pills
        layout.addWidget(self._section_label("Tier"))
        tier_row = QHBoxLayout()
        tier_row.setSpacing(4)
        self.tier_group = QButtonGroup(self)
        self.tier_group.setExclusive(True)
        self.tier_buttons: dict[str, QPushButton] = {}
        for label in ("All", "L1", "L2", "L3"):
            btn = QPushButton(label, self)
            btn.setObjectName("tierPill")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if label == "All":
                btn.setChecked(True)
            self.tier_group.addButton(btn)
            self.tier_buttons[label] = btn
            tier_row.addWidget(btn)
        self.tier_group.buttonClicked.connect(lambda _btn: self.filters_changed.emit())
        layout.addLayout(tier_row)

        # Subdivided Subjects tree header + Collapse/Expand button
        subj_row = QHBoxLayout()
        subj_row.setContentsMargins(0, 4, 0, 0)
        subj_lbl = AnimatedGradientLabel("Subjects", PLAYBOOKS_PALETTE, self._neon_clock, self)
        subj_font = QFont(subj_lbl.font())
        subj_font.setPixelSize(12)
        subj_font.setWeight(QFont.Weight.DemiBold)
        subj_lbl.setFont(subj_font)
        subj_lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; background: transparent;"
        )
        subj_row.addWidget(subj_lbl)
        subj_row.addStretch(1)

        self.toggle_expand_button = QPushButton("Collapse", self)
        self.toggle_expand_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_expand_button.setToolTip("Collapse or expand all domain sub-subjects")
        self.toggle_expand_button.setStyleSheet("padding: 1px 8px; font-size: 11px;")
        self.toggle_expand_button.clicked.connect(self._toggle_expand_all)
        subj_row.addWidget(self.toggle_expand_button)
        layout.addLayout(subj_row)

        self.domain_tree = QTreeWidget(self)
        self.domain_tree.setObjectName("domainTree")
        self.domain_tree.setProperty("_skip_glow_delegate", True)
        self.domain_tree.setHeaderHidden(True)
        self.domain_tree.setIndentation(14)
        self.domain_tree.setAnimated(False)
        self.domain_tree.setMinimumHeight(90)
        self.domain_tree.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._v_scroll = NeonAnimatedScrollBar(
            Qt.Orientation.Vertical, SPLIT_SCROLL_PALETTE, self._neon_clock, self.domain_tree
        )
        self._h_scroll = NeonAnimatedScrollBar(
            Qt.Orientation.Horizontal, SPLIT_SCROLL_PALETTE, self._neon_clock, self.domain_tree
        )
        self.domain_tree.setVerticalScrollBar(self._v_scroll)
        self.domain_tree.setHorizontalScrollBar(self._h_scroll)
        self.domain_tree.currentItemChanged.connect(lambda _cur, _prev: self.filters_changed.emit())
        layout.addWidget(self.domain_tree, stretch=1)

        # Dropdown facets
        self.os_label = self._section_label("Operating System")
        layout.addWidget(self.os_label)
        self.os_combo = QComboBox(self)
        self.os_combo.setToolTip("Filter playbooks by target operating system")
        self.os_combo.currentIndexChanged.connect(lambda _idx: self.filters_changed.emit())
        layout.addWidget(self.os_combo)

        self.env_label = self._section_label("Environment")
        layout.addWidget(self.env_label)
        self.env_combo = QComboBox(self)
        self.env_combo.setToolTip("Filter playbooks by environment (AD, Entra, M365, cloud, etc.)")
        self.env_combo.currentIndexChanged.connect(lambda _idx: self.filters_changed.emit())
        layout.addWidget(self.env_combo)

        self.risk_label = self._section_label("Risk Level")
        layout.addWidget(self.risk_label)
        self.risk_combo = QComboBox(self)
        self.risk_combo.setToolTip("Filter playbooks by remediation risk level")
        self.risk_combo.currentIndexChanged.connect(lambda _idx: self.filters_changed.emit())
        layout.addWidget(self.risk_combo)

    def _section_label(self, text: str) -> QLabel:
        lbl = AnimatedGradientLabel(text, PLAYBOOKS_PALETTE, self._neon_clock, self)
        font = QFont(lbl.font())
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        lbl.setFont(font)
        lbl.setMinimumHeight(18)
        lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        lbl.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: 12px; font-weight: 600; "
            "background: transparent;"
        )
        return lbl

    def split_scrollbars(self) -> list[NeonAnimatedScrollBar]:
        return [self._v_scroll, self._h_scroll]

    def set_split_scroll_active(self, active: bool) -> None:
        self._v_scroll.set_split_active(active)
        self._h_scroll.set_split_active(active)

    def _toggle_expand_all(self) -> None:
        target_expanded = not self._all_expanded
        for idx in range(self.domain_tree.topLevelItemCount()):
            top_item = self.domain_tree.topLevelItem(idx)
            if top_item is not None and top_item.childCount() > 0:
                top_item.setExpanded(target_expanded)
        self._all_expanded = target_expanded
        self.toggle_expand_button.setText("Collapse" if target_expanded else "Expand")

    def populate_facets(
        self,
        facets: dict[str, list[str]],
        domain_specs: dict[str, DomainSpec],
        domain_counts: dict[str, int],
        subcategory_counts: dict[tuple[str, str], int],
        total_count: int,
    ) -> None:
        """Populate subdivided Subjects tree and dropdown facets while preserving state."""
        prev = self.current_filters()
        collapsed_domains: set[str] = set()
        for idx in range(self.domain_tree.topLevelItemCount()):
            existing = self.domain_tree.topLevelItem(idx)
            if existing is not None:
                dom_val = existing.data(0, DOMAIN_ROLE)
                if dom_val and not existing.isExpanded():
                    collapsed_domains.add(str(dom_val))

        parent_font = QFont(self.font())
        parent_font.setWeight(QFont.Weight.DemiBold)

        child_font = QFont(self.font())
        child_font.setPointSize(max(8, self.font().pointSize() - 1))

        with QSignalBlocker(self.domain_tree):
            self.domain_tree.clear()
            all_item = QTreeWidgetItem([f"All Subjects ({total_count})"])
            all_item.setData(0, DOMAIN_ROLE, None)
            all_item.setData(0, SUBCAT_ROLE, None)
            all_item.setFont(0, parent_font)
            self.domain_tree.addTopLevelItem(all_item)

            target_item: QTreeWidgetItem = all_item
            for dom in facets.get("domains", []):
                prefix_num = dom.split("_", 1)[0]
                spec = domain_specs.get(dom)
                friendly = spec.subject if spec else dom
                count = domain_counts.get(dom, 0)

                dom_item = QTreeWidgetItem([f"{prefix_num}  {friendly} ({count})"])
                dom_item.setData(0, DOMAIN_ROLE, dom)
                dom_item.setData(0, SUBCAT_ROLE, None)
                dom_item.setFont(0, parent_font)
                dom_item.setToolTip(0, f"{dom} — {count} playbook(s)")
                self.domain_tree.addTopLevelItem(dom_item)

                if prev["domain"] == dom and prev["subcategory"] is None:
                    target_item = dom_item

                if spec:
                    for sub in spec.subcategories:
                        sub_cnt = subcategory_counts.get((dom, sub.id), 0)
                        sub_item = QTreeWidgetItem([f"{sub.label} ({sub_cnt})"])
                        sub_item.setData(0, DOMAIN_ROLE, dom)
                        sub_item.setData(0, SUBCAT_ROLE, sub.id)
                        sub_item.setFont(0, child_font)
                        sub_item.setToolTip(0, f"{friendly} › {sub.label} ({sub_cnt})")
                        dom_item.addChild(sub_item)
                        if prev["domain"] == dom and prev["subcategory"] == sub.id:
                            target_item = sub_item

                should_expand = (dom not in collapsed_domains) if collapsed_domains else self._all_expanded
                dom_item.setExpanded(should_expand)

            self.domain_tree.setCurrentItem(target_item)

        self._populate_combo(self.os_combo, "All OS", facets.get("os", []), prev["os_filter"])
        self._populate_combo(
            self.env_combo,
            "All Environments",
            facets.get("environments", []),
            prev["env_filter"],
        )
        self._populate_combo(
            self.risk_combo,
            "All Risk Levels",
            facets.get("risk_levels", []),
            prev["risk_level"],
        )

    def _populate_combo(
        self,
        combo: QComboBox,
        default_label: str,
        values: list[str],
        selected_value: str | None,
    ) -> None:
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItem(default_label, None)
            target_idx = 0
            for idx, val in enumerate(values, start=1):
                combo.addItem(val, val)
                if selected_value == val:
                    target_idx = idx
            combo.setCurrentIndex(target_idx)

    def current_filters(self) -> dict[str, str | None]:
        """Return active filter values matching search_playbooks parameters."""
        checked = self.tier_group.checkedButton()
        tier_val = None if checked is None or checked.text() == "All" else checked.text()

        item = self.domain_tree.currentItem()
        domain_val = item.data(0, DOMAIN_ROLE) if item else None
        subcat_val = item.data(0, SUBCAT_ROLE) if item else None

        return {
            "domain": str(domain_val) if domain_val else None,
            "subcategory": str(subcat_val) if subcat_val else None,
            "tier": tier_val,
            "os_filter": self.os_combo.currentData(),
            "env_filter": self.env_combo.currentData(),
            "risk_level": self.risk_combo.currentData(),
        }

    def select_domain_filter(
        self,
        domain: str | None,
        subcategory: str | None = None,
        *,
        emit_signal: bool = True,
    ) -> bool:
        """Select a domain (and optional subcategory) in the sidebar tree.

        Returns True when a matching tree item was found and selected; returns
        False gracefully when the domain does not exist in the tree.
        """
        if not domain:
            return False
        dom_lower = domain.lower()
        sub_lower = subcategory.lower() if subcategory else None

        target_item: QTreeWidgetItem | None = None
        for idx in range(self.domain_tree.topLevelItemCount()):
            top_item = self.domain_tree.topLevelItem(idx)
            if top_item is None:
                continue
            item_domain = top_item.data(0, DOMAIN_ROLE)
            if not item_domain or str(item_domain).lower() != dom_lower:
                continue
            target_item = top_item
            if sub_lower:
                for c_idx in range(top_item.childCount()):
                    child = top_item.child(c_idx)
                    if child is None:
                        continue
                    item_sub = child.data(0, SUBCAT_ROLE)
                    if item_sub and str(item_sub).lower() == sub_lower:
                        target_item = child
                        top_item.setExpanded(True)
                        break
            break

        if target_item is None:
            return False

        with QSignalBlocker(self.domain_tree):
            self.domain_tree.setCurrentItem(target_item)
        if emit_signal:
            self.filters_changed.emit()
        return True

    def reset_filters(self, *, emit_signal: bool = True) -> None:
        """Clear all active sidebar selections back to defaults."""
        with QSignalBlocker(self.tier_group):
            self.tier_buttons["All"].setChecked(True)
        with QSignalBlocker(self.domain_tree):
            if self.domain_tree.topLevelItemCount() > 0:
                self.domain_tree.setCurrentItem(self.domain_tree.topLevelItem(0))
        with QSignalBlocker(self.os_combo):
            self.os_combo.setCurrentIndex(0)
        with QSignalBlocker(self.env_combo):
            self.env_combo.setCurrentIndex(0)
        with QSignalBlocker(self.risk_combo):
            self.risk_combo.setCurrentIndex(0)
        if emit_signal:
            self.filters_changed.emit()
