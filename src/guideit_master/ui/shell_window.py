"""Unified desktop shell window hosting Playbooks, Scripts, and Split View."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPushButton,
    QSlider,
    QSplitter,
    QStatusBar,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from guideit_master.ai.ollama_explain_service import OllamaExplainClient
from guideit_master.ai.ollama_explain_spec import ExplainRequest
from guideit_master.core.event_bus import AppEventBus
from guideit_master.core.pii_scrubber import (
    PiiScrubResult,
    format_scrub_summary,
    scrub_plain_text,
)
from guideit_master.guideit.models import ValidationReport
from guideit_master.guideit.taxonomy_bridge import (
    ensure_taxonomy_bridge_current,
    export_taxonomy_bridge_json,
    sanitize_search_query,
)
from guideit_master.guideit.ui.main_window import PlaybooksWorkspaceWidget
from guideit_master.paths import get_taxonomy_bridge_path, get_user_data_dir
from guideit_master.psstore.repositories.catalog_repo import CatalogRepo
from guideit_master.psstore.services.clipboard_service import ClipboardService
from guideit_master.psstore.services.hotkey_service import (
    GlobalHotkeyManager,
    bring_window_to_foreground,
)
from guideit_master.psstore.services.report_service import ReportService
from guideit_master.psstore.services.runner import ScriptRunner
from guideit_master.psstore.services.scanner import ScriptScanner
from guideit_master.psstore.services.startup_service import StartupService
from guideit_master.psstore.ui.launcher_view import ScriptsWorkspaceWidget
from guideit_master.services.cross_link_service import CrossLinkService, coerce_param_overrides
from guideit_master.services.ollama_service import SCOPE_PLAYBOOK_DOC, OllamaClient
from guideit_master.services.unified_search import UnifiedSearchResponse, search_all
from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.backdrop_fx import install_backdrop_fx
from guideit_master.ui.custom_title_bar import CustomTitleBar
from guideit_master.ui.dialogs.entity_extractor_dialog import EntityExtractorDialog
from guideit_master.ui.dialogs.resources_dialog import ResourcesDialog
from guideit_master.ui.effects import GlowItemDelegate, install_item_view_glow_recursive
from guideit_master.ui.explain_context_helper import attach_explain_context_action
from guideit_master.ui.neon_fx import FX_MODE_META, SCRIPTS_PALETTE, NeonFxClock
from guideit_master.ui.ollama_context_menu import OllamaContextMenuController
from guideit_master.ui.widgets.explain_technically_bubble import ExplainTechnicallyBubble
from guideit_master.ui.widgets.neon_fx_widgets import (
    BackdropClickRippleOverlay,
    set_glass_context_menu_enabled,
)
from guideit_master.ui.widgets.pane_power_tools import PaneFindBar
from guideit_master.ui.widgets.tts_playbook_reader import PlaybookTtsController

logger = logging.getLogger(__name__)

MODE_PLAYBOOKS = 0
MODE_SCRIPTS = 1
MODE_SPLIT = 2
EDGE_RESIZE_MARGIN = 5


def _cursor_for_edges(edges: Qt.Edge) -> Qt.CursorShape | None:
    top = bool(edges & Qt.Edge.TopEdge)
    bottom = bool(edges & Qt.Edge.BottomEdge)
    left = bool(edges & Qt.Edge.LeftEdge)
    right = bool(edges & Qt.Edge.RightEdge)
    if (left and top) or (right and bottom):
        return Qt.CursorShape.SizeFDiagCursor
    if (right and top) or (left and bottom):
        return Qt.CursorShape.SizeBDiagCursor
    if left or right:
        return Qt.CursorShape.SizeHorCursor
    if top or bottom:
        return Qt.CursorShape.SizeVerCursor
    return None


class _FramelessEdgeResizer(QObject):
    """Handles 5px perimeter cursor feedback and native startSystemResize for frameless window."""

    def __init__(self, window: "UnifiedShellWindow") -> None:
        super().__init__(window)
        self._window = window
        self._active_cursor = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if not shiboken6.isValid(self._window) or not self._window.isVisible():
            return False
        if not isinstance(obj, QWidget):
            return False
        if obj is not self._window and not self._window.isAncestorOf(obj):
            return False

        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            if hasattr(event, "globalPosition"):
                local = self._window.mapFromGlobal(event.globalPosition().toPoint())
                edges = self._window._hit_test_resize_edges(local)
                shape = _cursor_for_edges(edges)
                if shape is not None:
                    self._window.setCursor(shape)
                    self._active_cursor = True
                elif self._active_cursor:
                    self._window.unsetCursor()
                    self._active_cursor = False
        elif etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            if hasattr(event, "globalPosition"):
                local = self._window.mapFromGlobal(event.globalPosition().toPoint())
                edges = self._window._hit_test_resize_edges(local)
                if edges:
                    handle = self._window.windowHandle()
                    if handle is not None and handle.startSystemResize(edges):
                        return True
        return False


class UnifiedShellWindow(QMainWindow):
    """Unified main window owning navigation modes, tray icon, opacity, startup, and Win+F8."""

    def __init__(
        self,
        repo: CatalogRepo | None = None,
        scanner: ScriptScanner | None = None,
        clipboard_service: ClipboardService | None = None,
        runner: ScriptRunner | None = None,
        report_service: ReportService | None = None,
        startup_service: StartupService | None = None,
        hotkey_manager: GlobalHotkeyManager | None = None,
        event_bus: AppEventBus | None = None,
        user_state_service: UserStateService | None = None,
        playbooks_root_dir: Path | None = None,
        guideit_db_path: Path | None = None,
        ollama_client: OllamaClient | None = None,
        explain_client: OllamaExplainClient | None = None,
        tts_backend: Any | None = None,
        initial_mode: int = MODE_SCRIPTS,
        initial_domain: str | None = None,
        initial_search: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("GuideIT Master — Unified MSP Knowledge & Script Workstation")
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setMenuBar(None)
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(
                min(1400, max(640, avail.width() - 32)),
                min(860, max(480, avail.height() - 48)),
            )
        else:
            self.resize(1400, 860)
        self._clamp_to_available_geometry()

        self.app_icon = self._create_app_icon()
        self.setWindowIcon(self.app_icon)

        self.event_bus = event_bus if event_bus is not None else AppEventBus(self)
        self.user_state_service = (
            user_state_service if user_state_service is not None else UserStateService()
        )
        self.startup_service = (
            startup_service if startup_service is not None else StartupService()
        )
        self.hotkey_manager = (
            hotkey_manager if hotkey_manager is not None else GlobalHotkeyManager(parent=self)
        )
        self.neon_clock = NeonFxClock(
            initial_mode=self.user_state_service.get_fx_mode(),
            parent=self,
        )

        self._force_quit = False
        self._current_mode = MODE_SCRIPTS
        self._last_focused_pane = "playbook"
        self._last_unified_response: UnifiedSearchResponse | None = None
        self._last_unified_query: str = ""
        self._playbooks_kw = {
            "root_dir": playbooks_root_dir,
            "db_path": guideit_db_path,
        }
        self._workspaces_kw = {
            "repo": repo,
            "scanner": scanner,
            "clipboard_service": clipboard_service,
            "runner": runner,
            "report_service": report_service,
        }

        self._init_ui()
        set_glass_context_menu_enabled(
            self.user_state_service.get_fx_glass_context_menu_enabled()
        )
        self.tts_controller = PlaybookTtsController(
            self.playbooks_workspace.viewer,
            backend=tts_backend,
            initial_speed=self.user_state_service.get_tts_speed_multiplier(),
            on_speed_changed=self.user_state_service.set_tts_speed_multiplier,
            parent=self,
        )
        self.tts_controller.status_message_requested.connect(self.status_bar.showMessage)
        self.playbooks_workspace.viewer.tts_read_requested.connect(
            self.tts_controller.resume_playbook
        )
        self.playbooks_workspace.viewer.ctrl_word_clicked.connect(
            self.tts_controller.jump_to_widget_offset
        )
        self.explain_client = (
            explain_client if explain_client is not None else OllamaExplainClient()
        )
        self.explain_bubble = ExplainTechnicallyBubble(
            client=self.explain_client,
            event_bus=self.event_bus,
            parent=self,
        )
        self.explain_bubble.copied.connect(
            lambda msg: self.status_bar.showMessage(msg, 3000)
        )
        self.ollama_controller = OllamaContextMenuController(
            client=ollama_client,
            event_bus=self.event_bus,
            dialog_parent=self,
            copy_scrubbed_callback=self.copy_scrubbed_active_output,
            extract_entities_callback=lambda src: self.open_entity_extractor(initial_source=src),
            tts_menu_builder=self._append_playbook_tts_menu_actions,
            parent=self,
        )
        self.last_entity_dialog: EntityExtractorDialog | None = None
        self._resources_window: ResourcesDialog | None = None
        self.ollama_controller.attach_playbook_viewer(self.playbooks_workspace.viewer)
        self.ollama_controller.attach_raw_console(self.scripts_workspace.console_view.raw_console)
        self.ollama_controller.attach_script_source(self.scripts_workspace.console_view.code_preview)
        attach_explain_context_action(
            self.playbooks_workspace.viewer,
            "playbook_viewer",
            self.open_explain_bubble,
        )
        attach_explain_context_action(
            self.scripts_workspace.console_view.raw_console,
            "raw_console",
            self.open_explain_bubble,
        )
        attach_explain_context_action(
            self.scripts_workspace.console_view.code_preview,
            "script_source",
            self.open_explain_bubble,
        )
        if hasattr(self.playbooks_workspace.editor, "explainable_text_widgets"):
            for editor_widget in self.playbooks_workspace.editor.explainable_text_widgets():
                attach_explain_context_action(
                    editor_widget,
                    "draft_editor",
                    self.open_explain_bubble,
                )
        self._connect_signals()
        self._init_shortcuts()
        self._init_tray_icon()

        self.scripts_workspace.set_startup_checked(self.startup_service.is_startup_enabled())
        if self.playbooks_workspace.last_report is not None:
            self._update_health_pill(self.playbooks_workspace.last_report)
        if self.playbooks_workspace.index_status_text:
            self.index_status_label.setText(self.playbooks_workspace.index_status_text)

        has_deeplink = bool(sanitize_search_query(initial_domain)) or bool(
            sanitize_search_query(initial_search)
        )
        self.set_mode(MODE_PLAYBOOKS if has_deeplink else initial_mode)
        if has_deeplink:
            self.apply_startup_deeplink(
                initial_domain=initial_domain,
                initial_search=initial_search,
            )
        self._sync_taxonomy_bridge(force=False)

        install_item_view_glow_recursive(self)
        for view in (
            self.scripts_workspace.sidebar.category_list,
            self.scripts_workspace.catalog_view.table,
        ):
            delegate = view.itemDelegate()
            if isinstance(delegate, GlowItemDelegate):
                delegate.set_neon_theme(SCRIPTS_PALETTE, self.neon_clock)
        install_backdrop_fx(self)
        self.ripple_overlay = BackdropClickRippleOverlay(
            self,
            enabled=self.user_state_service.get_fx_backdrop_ripple_enabled(),
        )

        self._edge_resizer = _FramelessEdgeResizer(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._edge_resizer)
            app.focusChanged.connect(self._on_app_focus_changed)

        if self.user_state_service.get_always_on_top():
            self.set_always_on_top(True, persist=False, announce=False)

    def _init_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("CentralBackdrop")
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(8, 6, 8, 6)
        central_layout.setSpacing(6)
        central_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.setMinimumSize(640, 480)

        # Frameless cyber-aurora title bar mounted once above all modes
        self.title_bar = CustomTitleBar(neon_clock=self.neon_clock, parent=central)
        self.title_bar.mode_requested.connect(self.set_mode)
        self.title_bar.minimize_requested.connect(self.showMinimized)
        self.title_bar.maximize_restore_requested.connect(self.toggle_maximize_restore)
        self.title_bar.close_requested.connect(self.close)
        central_layout.addWidget(self.title_bar)

        # Top unified shell navigation header
        self.shell_header = QFrame(central)
        self.shell_header.setObjectName("ShellHeaderFrame")
        self.shell_header.setFixedHeight(52)
        header_layout = QHBoxLayout(self.shell_header)
        header_layout.setContentsMargins(14, 6, 14, 6)
        header_layout.setSpacing(12)

        brand_label = QLabel("⚡ GuideIT Master", self.shell_header)
        brand_label.setStyleSheet("font-size: 15px; font-weight: 700; color: #f8fafc;")
        header_layout.addWidget(brand_label)

        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)

        self.btn_mode_playbooks = QPushButton("📘 Playbooks", self.shell_header)
        self.btn_mode_playbooks.setObjectName("ModeSwitchButton")
        self.btn_mode_playbooks.setCheckable(True)
        self.btn_mode_playbooks.setToolTip("Switch to GuideIT Playbooks workspace (Alt+1)")
        self.btn_mode_playbooks.clicked.connect(lambda: self.set_mode(MODE_PLAYBOOKS))
        self.mode_group.addButton(self.btn_mode_playbooks, MODE_PLAYBOOKS)
        header_layout.addWidget(self.btn_mode_playbooks)

        self.btn_mode_scripts = QPushButton("⚡ Scripts", self.shell_header)
        self.btn_mode_scripts.setObjectName("ModeSwitchButton")
        self.btn_mode_scripts.setCheckable(True)
        self.btn_mode_scripts.setToolTip("Switch to PowerShellStore Scripts workstation (Alt+2)")
        self.btn_mode_scripts.clicked.connect(lambda: self.set_mode(MODE_SCRIPTS))
        self.mode_group.addButton(self.btn_mode_scripts, MODE_SCRIPTS)
        header_layout.addWidget(self.btn_mode_scripts)

        self.btn_mode_split = QPushButton("🔀 Split View", self.shell_header)
        self.btn_mode_split.setObjectName("ModeSwitchButton")
        self.btn_mode_split.setCheckable(True)
        self.btn_mode_split.setToolTip(
            "Show Playbooks and PowerShell Scripts side by side without leaving context (Alt+3)"
        )
        self.btn_mode_split.clicked.connect(lambda: self.set_mode(MODE_SPLIT))
        self.mode_group.addButton(self.btn_mode_split, MODE_SPLIT)
        header_layout.addWidget(self.btn_mode_split)

        self.omnibox_input = QLineEdit(self.shell_header)
        self.omnibox_input.setObjectName("omniboxInput")
        self.omnibox_input.setClearButtonEnabled(True)
        self.omnibox_input.setMinimumWidth(200)
        self.omnibox_input.setPlaceholderText(
            "🔍 Unified search (playbooks & scripts, EN/FR, 4740)...  [Ctrl+Shift+K]"
        )
        self.omnibox_input.setToolTip(
            "Unified EN/FR search across GuideIT playbooks and PowerShellStore scripts (Ctrl+Shift+K)"
        )
        header_layout.addWidget(self.omnibox_input, 1)

        self.btn_useful_tools = QPushButton("🌐 Useful Tools", self.shell_header)
        self.btn_useful_tools.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_useful_tools.setToolTip(
            "Open curated MSP & Data Center websites and external tools (Ctrl+T)"
        )
        header_layout.addWidget(self.btn_useful_tools)

        self.health_pill_btn = QPushButton("Checking...", self.shell_header)
        self.health_pill_btn.setObjectName("healthPill")
        self.health_pill_btn.setProperty("status", "unknown")
        self.health_pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.health_pill_btn.setToolTip(
            "Click to inspect GuideIT playbook validation & multi-tenant PII report"
        )
        header_layout.addWidget(self.health_pill_btn)

        opacity_container = QWidget(self.shell_header)
        opacity_layout = QHBoxLayout(opacity_container)
        opacity_layout.setContentsMargins(0, 0, 0, 0)
        opacity_layout.setSpacing(6)

        self.opacity_title = QLabel("Opacity:", opacity_container)
        self.opacity_title.setStyleSheet("color: #9ca3af; font-size: 11px; font-weight: 500;")
        opacity_layout.addWidget(self.opacity_title)

        self.opacity_slider = QSlider(Qt.Orientation.Horizontal, opacity_container)
        self.opacity_slider.setRange(60, 100)
        self.opacity_slider.setValue(100)
        self.opacity_slider.setFixedWidth(84)
        self.opacity_slider.setToolTip(
            "Adjust window opacity (60% - 100%) — Ctrl+= / Ctrl+- / Ctrl+0"
        )
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)
        opacity_layout.addWidget(self.opacity_slider)

        self.opacity_label = QLabel("100%", opacity_container)
        self.opacity_label.setFixedWidth(36)
        self.opacity_label.setStyleSheet(
            "color: #9ca3af; font-size: 11px; font-family: Consolas, monospace;"
        )
        opacity_layout.addWidget(self.opacity_label)

        self.pin_on_top_btn = QPushButton("📌", opacity_container)
        self.pin_on_top_btn.setObjectName("AlwaysOnTopButton")
        self.pin_on_top_btn.setCheckable(True)
        self.pin_on_top_btn.setChecked(False)
        self.pin_on_top_btn.setProperty("pinned", False)
        self.pin_on_top_btn.setFixedSize(30, 28)
        self.pin_on_top_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_on_top_btn.setToolTip("Toggle Always-on-Top Pin (Alt+T)")
        self.pin_on_top_btn.clicked.connect(
            lambda checked: self.set_always_on_top(bool(checked))
        )
        opacity_layout.addWidget(self.pin_on_top_btn)

        self.fx_mode_btn = QPushButton("", opacity_container)
        self.fx_mode_btn.setObjectName("FxModeButton")
        self.fx_mode_btn.setFixedSize(30, 28)
        self.fx_mode_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fx_mode_btn.setStyleSheet("padding: 0px; font-size: 13px;")
        self.fx_mode_btn.clicked.connect(self._on_cycle_fx_mode)
        opacity_layout.addWidget(self.fx_mode_btn)
        self._update_fx_mode_button()

        self.fx_options_btn = QPushButton("🎛", opacity_container)
        self.fx_options_btn.setObjectName("FxOptionsButton")
        self.fx_options_btn.setFixedSize(30, 28)
        self.fx_options_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fx_options_btn.setToolTip("Toggle Cyber Neon FX options (live, no restart)")
        self.fx_options_btn.setStyleSheet("padding: 0px; font-size: 13px;")
        self.fx_options_menu = QMenu(self.fx_options_btn)
        self.action_fx_glass_menus = QAction("Iridescent Glass Context Menus", self.fx_options_menu)
        self.action_fx_glass_menus.setCheckable(True)
        self.action_fx_glass_menus.setChecked(
            self.user_state_service.get_fx_glass_context_menu_enabled()
        )
        self.action_fx_glass_menus.toggled.connect(self.set_fx_glass_context_menu_enabled)
        self.fx_options_menu.addAction(self.action_fx_glass_menus)

        self.action_fx_backdrop_ripples = QAction("Backdrop Click Ripples", self.fx_options_menu)
        self.action_fx_backdrop_ripples.setCheckable(True)
        self.action_fx_backdrop_ripples.setChecked(
            self.user_state_service.get_fx_backdrop_ripple_enabled()
        )
        self.action_fx_backdrop_ripples.toggled.connect(self.set_fx_backdrop_ripple_enabled)
        self.fx_options_menu.addAction(self.action_fx_backdrop_ripples)
        self.fx_options_btn.setMenu(self.fx_options_menu)
        opacity_layout.addWidget(self.fx_options_btn)

        header_layout.addWidget(opacity_container)
        central_layout.addWidget(self.shell_header)

        # Permanent top-level splitter hosting both workspaces (zero reparenting on mode switch)
        self.mode_splitter = QSplitter(Qt.Orientation.Horizontal, central)
        self.mode_splitter.setChildrenCollapsible(False)

        self.playbooks_workspace = PlaybooksWorkspaceWidget(
            **self._playbooks_kw,
            event_bus=self.event_bus,
            user_state_service=self.user_state_service,
            embedded_in_shell=True,
            neon_clock=self.neon_clock,
            parent=self.mode_splitter,
        )
        self.scripts_workspace = ScriptsWorkspaceWidget(
            **self._workspaces_kw,
            event_bus=self.event_bus,
            user_state_service=self.user_state_service,
            neon_clock=self.neon_clock,
            parent=self.mode_splitter,
        )

        self.mode_splitter.addWidget(self.playbooks_workspace)
        self.mode_splitter.addWidget(self.scripts_workspace)
        central_layout.addWidget(self.mode_splitter, 1)

        self.cross_link_service = CrossLinkService(
            guideit_db_path=self.playbooks_workspace.db_path,
            catalog_repo=self.scripts_workspace.repo,
        )
        self.playbooks_workspace.set_cross_link_service(self.cross_link_service)
        self.scripts_workspace.set_cross_link_service(self.cross_link_service)

        self.setCentralWidget(central)

        self.status_bar = QStatusBar(self)
        self.status_bar.setSizeGripEnabled(True)
        self.setStatusBar(self.status_bar)
        self.index_status_label = QLabel("", self)
        self.index_status_label.setStyleSheet(
            "color: #93A4B8; padding-right: 8px; font-size: 12px;"
        )
        self.status_bar.addPermanentWidget(self.index_status_label)
        self.status_bar.showMessage("Ready")

        # Unified Omnibox floating results overlay
        self.omnibox_popup = QFrame(self)
        self.omnibox_popup.setObjectName("OmniboxPopup")
        self.omnibox_popup.setVisible(False)
        popup_layout = QVBoxLayout(self.omnibox_popup)
        popup_layout.setContentsMargins(10, 8, 10, 8)
        popup_layout.setSpacing(6)

        popup_head = QHBoxLayout()
        popup_head.setContentsMargins(2, 0, 2, 0)
        self.omnibox_status_label = QLabel("Unified Search", self.omnibox_popup)
        self.omnibox_status_label.setStyleSheet(
            "color: #93A4B8; font-size: 11px; font-weight: 600; background: transparent;"
        )
        popup_head.addWidget(self.omnibox_status_label, 1)

        self.omnibox_close_btn = QPushButton("✕", self.omnibox_popup)
        self.omnibox_close_btn.setFixedSize(22, 22)
        self.omnibox_close_btn.setToolTip("Close unified search results (Esc)")
        self.omnibox_close_btn.setStyleSheet("padding: 0px; font-size: 11px;")
        self.omnibox_close_btn.clicked.connect(self.omnibox_popup.hide)
        popup_head.addWidget(self.omnibox_close_btn)
        popup_layout.addLayout(popup_head)

        self.omnibox_results_list = QListWidget(self.omnibox_popup)
        self.omnibox_results_list.setObjectName("OmniboxResultsList")
        self.omnibox_results_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        popup_layout.addWidget(self.omnibox_results_list, 1)

        self._omnibox_timer = QTimer(self)
        self._omnibox_timer.setSingleShot(True)
        self._omnibox_timer.setInterval(150)
        self._omnibox_timer.timeout.connect(self.run_unified_search)

    def _connect_signals(self) -> None:
        self.playbooks_workspace.status_message_requested.connect(self.status_bar.showMessage)
        self.playbooks_workspace.validation_report_updated.connect(self._update_health_pill)
        self.playbooks_workspace.index_status_updated.connect(self.index_status_label.setText)
        self.btn_useful_tools.clicked.connect(self.open_resources_dialog)
        self.health_pill_btn.clicked.connect(self.playbooks_workspace.show_validation_dialog)

        self.scripts_workspace.status_message_requested.connect(self.status_bar.showMessage)
        self.scripts_workspace.startup_toggled.connect(self._on_sidebar_startup_toggled)
        self.scripts_workspace.console_view.copy_scrubbed_requested.connect(
            self.copy_scrubbed_active_output
        )
        self.scripts_workspace.console_view.extract_entities_requested.connect(
            lambda: self.open_entity_extractor(initial_source="raw_console")
        )
        self.scripts_workspace.script_changed.connect(
            lambda _path: self.ollama_controller.invalidate_pending()
        )
        self.event_bus.status_toast_requested.connect(self.status_bar.showMessage)
        self.event_bus.open_script_requested.connect(self._on_open_script_requested)
        self.event_bus.copy_script_requested.connect(self._on_copy_script_requested)
        self.event_bus.copy_scripts_bundle_requested.connect(
            self._on_copy_scripts_bundle_requested
        )
        self.event_bus.select_scripts_batch_requested.connect(
            self._on_select_scripts_batch_requested
        )
        self.event_bus.run_script_requested.connect(self._on_run_script_requested)
        self.event_bus.open_playbook_requested.connect(self._on_open_playbook_requested)
        self.event_bus.search_guideit_requested.connect(self._on_search_guideit_requested)
        self.event_bus.draft_promoted.connect(self._on_draft_promoted)
        self.event_bus.catalog_synced.connect(self._on_catalog_synced)
        self.event_bus.playbooks_reindexed.connect(self._on_playbooks_reindexed)
        self.omnibox_input.textChanged.connect(self._on_omnibox_text_changed)
        self.omnibox_input.returnPressed.connect(self._on_omnibox_return_pressed)
        self.omnibox_results_list.itemClicked.connect(self._on_omnibox_item_activated)
        self.omnibox_results_list.itemActivated.connect(self._on_omnibox_item_activated)
        self.hotkey_manager.triggered.connect(self.toggle_window_visibility)

    def _update_health_pill(self, report: ValidationReport) -> None:
        err_cnt = len(report.errors)
        warn_cnt = len(report.warnings)
        broken_links = sum(1 for err in report.errors if err.code == "BROKEN_LINKED_SCRIPT")
        if err_cnt > 0:
            status = "err"
            text = f"✕ {err_cnt} Error(s)"
        elif warn_cnt > 0:
            status = "warn"
            text = f"⚠ {warn_cnt} Warning(s)"
        else:
            status = "ok"
            text = f"✓ {report.checked_files} Valid"

        self.health_pill_btn.setText(text)
        self.health_pill_btn.setProperty("status", status)
        self.health_pill_btn.style().unpolish(self.health_pill_btn)
        self.health_pill_btn.style().polish(self.health_pill_btn)
        if broken_links > 0:
            self.health_pill_btn.setToolTip(
                f"{err_cnt} validation error(s), including {broken_links} broken linked_scripts "
                "reference(s). Click to inspect report."
            )
        elif err_cnt > 0:
            self.health_pill_btn.setToolTip(
                f"{err_cnt} validation error(s). Click to inspect GuideIT validation report."
            )
        elif warn_cnt > 0:
            self.health_pill_btn.setToolTip(
                f"{warn_cnt} validation warning(s). Click to inspect GuideIT validation report."
            )
        else:
            self.health_pill_btn.setToolTip(
                "All playbooks, linked_scripts, and multi-tenant PII rules passed. Click to inspect."
            )

    def _register_shortcut(
        self,
        name: str,
        keys: str | list[str],
        callback: Callable[[], None],
    ) -> QShortcut:
        """Registers a window-scoped keyboard shortcut and tracks it in self.shortcuts."""
        key_list = [keys] if isinstance(keys, str) else keys
        shortcut = QShortcut(self)
        shortcut.setKeys([QKeySequence(k) for k in key_list])
        shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut.activated.connect(callback)
        self.shortcuts[name] = shortcut
        return shortcut

    def _init_shortcuts(self) -> None:
        self.shortcuts: dict[str, QShortcut] = {}

        # Shell view mode switcher shortcuts
        self._register_shortcut("mode_playbooks", "Alt+1", lambda: self.set_mode(MODE_PLAYBOOKS))
        self._register_shortcut("mode_scripts", "Alt+2", lambda: self.set_mode(MODE_SCRIPTS))
        self._register_shortcut("mode_split", "Alt+3", lambda: self.set_mode(MODE_SPLIT))

        # Navigation & catalog shortcuts
        self.shortcut_sidebar = self._register_shortcut(
            "toggle_sidebar", "Ctrl+B", self._toggle_active_sidebar
        )
        self._register_shortcut(
            "open_scripts_folder", "Ctrl+O", self.scripts_workspace.open_scripts_folder
        )
        self._register_shortcut("focus_search", "Ctrl+F", self._handle_ctrl_f)
        self._register_shortcut(
            "pane_find", "Ctrl+Shift+F", self.open_active_pane_find
        )
        self._register_shortcut(
            "focus_playbook_search", "Ctrl+K", self._focus_playbook_search
        )
        self._register_shortcut(
            "focus_unified_search", "Ctrl+Shift+K", self._focus_unified_search
        )
        self._register_shortcut(
            "useful_tools", "Ctrl+T", self.open_resources_dialog
        )
        self._register_shortcut(
            "reset_playbook_filters", "Ctrl+R", self.playbooks_workspace.reset_all
        )
        self._register_shortcut(
            "playbook_back", "Alt+Left", self.playbooks_workspace.navigate_back
        )
        self._register_shortcut(
            "copy_linked_readonly_bundle",
            "Ctrl+Shift+B",
            self._shortcut_copy_linked_readonly_bundle,
        )
        self._register_shortcut(
            "toggle_pin_favorite",
            "Ctrl+D",
            self._shortcut_toggle_pin_favorite,
        )
        self._register_shortcut(
            "new_playbook",
            "Ctrl+N",
            self._shortcut_new_playbook,
        )
        self._register_shortcut(
            "edit_playbook",
            "Ctrl+E",
            self._shortcut_edit_playbook,
        )
        self._register_shortcut(
            "import_drafts",
            "Ctrl+Shift+I",
            self._shortcut_import_drafts,
        )
        self._register_shortcut("sync_catalog", "F5", self._sync_all_libraries)
        self._register_shortcut("escape_action", "Esc", self._handle_escape)
        self._register_shortcut(
            "check_all_visible",
            "Ctrl+Shift+A",
            self.scripts_workspace._shortcut_check_all_visible,
        )
        self._register_shortcut(
            "check_read_only_visible",
            "Ctrl+Shift+O",
            self.scripts_workspace._shortcut_check_read_only_visible,
        )
        self._register_shortcut(
            "clear_checked_scripts",
            "Ctrl+Shift+D",
            self.scripts_workspace._shortcut_clear_checked,
        )
        self._register_shortcut(
            "split_diff",
            "Ctrl+Alt+Shift+D",
            self.open_active_split_diff,
        )

        # Core technician script actions & parameters
        self._register_shortcut(
            "copy_raw_script", "Ctrl+Shift+C", self.scripts_workspace._on_copy_raw_clicked
        )
        self._register_shortcut(
            "copy_rmm_script", "Ctrl+Shift+R", self.scripts_workspace._on_copy_rmm_clicked
        )
        self._register_shortcut(
            "run_local",
            ["Ctrl+Return", "Ctrl+Enter"],
            self.scripts_workspace._shortcut_run_local,
        )
        self._register_shortcut(
            "stop_execution", "Shift+F5", self.scripts_workspace._shortcut_stop_execution
        )
        self._register_shortcut(
            "reset_parameters",
            "Ctrl+Alt+R",
            self.scripts_workspace._shortcut_reset_parameters,
        )

        # Workstation tab switching & reporting shortcuts
        self._register_shortcut(
            "tab_results", "Ctrl+1", lambda: self.scripts_workspace._switch_console_tab(0)
        )
        self._register_shortcut(
            "tab_raw_console", "Ctrl+2", lambda: self.scripts_workspace._switch_console_tab(1)
        )
        self._register_shortcut(
            "tab_script_source", "Ctrl+3", lambda: self.scripts_workspace._switch_console_tab(2)
        )
        self._register_shortcut(
            "tab_run_history", "Ctrl+4", lambda: self.scripts_workspace._switch_console_tab(3)
        )
        self._register_shortcut(
            "copy_ticket_report",
            "Ctrl+Shift+T",
            self.scripts_workspace._shortcut_copy_report,
        )
        self._register_shortcut(
            "save_html_report", "Ctrl+S", self.scripts_workspace._shortcut_save_report
        )
        self._register_shortcut(
            "copy_scrubbed_pii",
            "Ctrl+Alt+P",
            self.copy_scrubbed_active_output,
        )
        self._register_shortcut(
            "open_entity_extractor",
            "Ctrl+Alt+Q",
            self.open_entity_extractor,
        )
        self._register_shortcut(
            "clear_console", "Ctrl+L", self.scripts_workspace._shortcut_clear_console
        )

        # Window opacity & application lifecycle shortcuts
        self._register_shortcut(
            "opacity_increase", ["Ctrl+=", "Ctrl++"], lambda: self._adjust_opacity(5)
        )
        self._register_shortcut("opacity_decrease", "Ctrl+-", lambda: self._adjust_opacity(-5))
        self._register_shortcut("opacity_reset", "Ctrl+0", self._reset_opacity)
        self._register_shortcut("toggle_always_on_top", "Alt+T", self.toggle_always_on_top)
        self._register_shortcut("quit_app", "Ctrl+Q", self.quit_application)

        try:
            self.hotkey_manager.register(int(self.winId()))
        except Exception as exc:
            logger.warning("Could not register global Win+F8 hotkey: %s", exc)

    @property
    def current_mode(self) -> int:
        return self._current_mode

    def set_mode(self, mode: int) -> None:
        """Switches between Playbooks (0), Scripts (1), and Split View (2) without reparenting."""
        if mode not in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT):
            mode = MODE_SCRIPTS
        self._current_mode = mode
        if hasattr(self, "ollama_controller"):
            self.ollama_controller.invalidate_pending()

        if mode == MODE_PLAYBOOKS:
            self.btn_mode_playbooks.setChecked(True)
            self.playbooks_workspace.setVisible(True)
            self.scripts_workspace.setVisible(False)
            self.playbooks_workspace.set_compact_mode(False)
            self.scripts_workspace.set_compact_mode(False)
            self.playbooks_workspace.set_split_scroll_active(False)
            self.mode_splitter.setSizes([1, 0])
            self.status_bar.showMessage("View mode: Playbooks", 2000)
        elif mode == MODE_SCRIPTS:
            self.btn_mode_scripts.setChecked(True)
            self.playbooks_workspace.setVisible(False)
            self.scripts_workspace.setVisible(True)
            self.playbooks_workspace.set_compact_mode(False)
            self.scripts_workspace.set_compact_mode(False)
            self.playbooks_workspace.set_split_scroll_active(False)
            self.mode_splitter.setSizes([0, 1])
            self.status_bar.showMessage("View mode: PowerShell Scripts", 2000)
        else:
            self.btn_mode_split.setChecked(True)
            self.playbooks_workspace.setVisible(True)
            self.scripts_workspace.setVisible(True)
            self.playbooks_workspace.set_compact_mode(True)
            self.scripts_workspace.set_compact_mode(True)
            self.playbooks_workspace.set_split_scroll_active(True)
            half = max(480, self.width() // 2)
            self.mode_splitter.setSizes([half, half])
            self.status_bar.showMessage("View mode: Split View (Playbook + Script Runner)", 2500)
        if hasattr(self, "title_bar"):
            self.title_bar.set_active_mode(mode)

    def _toggle_active_sidebar(self) -> None:
        if self._current_mode == MODE_PLAYBOOKS:
            self.playbooks_workspace.toggle_sidebar()
        else:
            if self._current_mode == MODE_SPLIT:
                self.set_mode(MODE_SCRIPTS)
            self.scripts_workspace.toggle_sidebar()

    def _open_playbook_viewer_find(self) -> PaneFindBar:
        """Open and focus PlaybookViewer's PaneFindBar, pre-filling any trimmed selection."""
        pb_viewer = self.playbooks_workspace.viewer
        sel = pb_viewer.get_selected_text_for_find()
        pb_viewer.find_bar.open_bar(prefill=sel or None)
        return pb_viewer.find_bar

    def _handle_ctrl_f(self) -> None:
        """Context-aware Ctrl+F: search inside active Playbook or focus Script Search Box."""
        if self._current_mode == MODE_PLAYBOOKS:
            self._open_playbook_viewer_find()
            return

        if self._current_mode == MODE_SPLIT:
            focus_widget = QApplication.focusWidget()
            if focus_widget is not None and (
                focus_widget is self.playbooks_workspace
                or self.playbooks_workspace.isAncestorOf(focus_widget)
            ):
                self._open_playbook_viewer_find()
                return
            self._focus_search_input()
            return

        self.scripts_workspace._focus_search_input()

    def _focus_search_input(self) -> None:
        if self._current_mode != MODE_SCRIPTS:
            self.set_mode(MODE_SCRIPTS)
        self.scripts_workspace._focus_search_input()

    def _focus_playbook_search(self) -> None:
        if self._current_mode != MODE_PLAYBOOKS:
            self.set_mode(MODE_PLAYBOOKS)
        self.playbooks_workspace.focus_search()

    def _shortcut_new_playbook(self) -> None:
        if self._current_mode == MODE_SCRIPTS:
            self.set_mode(MODE_PLAYBOOKS)
        self.playbooks_workspace.open_new_playbook_editor()

    def _shortcut_edit_playbook(self) -> None:
        if self._current_mode == MODE_SCRIPTS:
            self.set_mode(MODE_PLAYBOOKS)
        self.playbooks_workspace.open_edit_playbook_editor()

    def _shortcut_import_drafts(self) -> None:
        if self._current_mode == MODE_SCRIPTS:
            self.set_mode(MODE_PLAYBOOKS)
        self.playbooks_workspace.open_import_drafts_dialog()

    def _focus_unified_search(self) -> None:
        self.omnibox_input.setFocus()
        self.omnibox_input.selectAll()
        if self.omnibox_input.text().strip():
            self.run_unified_search()

    def _on_omnibox_text_changed(self, text: str) -> None:
        if not text.strip():
            self._omnibox_timer.stop()
            self.omnibox_popup.hide()
            return
        self._omnibox_timer.start()

    def _on_omnibox_return_pressed(self) -> None:
        self._omnibox_timer.stop()
        text = self.omnibox_input.text().strip()
        if not text:
            self.omnibox_popup.hide()
            return
        if self.omnibox_popup.isVisible() and self._last_unified_query == text:
            current = self.omnibox_results_list.currentItem()
            if current is not None and current.data(Qt.ItemDataRole.UserRole) is not None:
                self._on_omnibox_item_activated(current)
                return
        self.run_unified_search(text)

    def _position_omnibox_popup(self) -> None:
        anchor = self.omnibox_input.mapTo(self, QPoint(0, self.omnibox_input.height() + 4))
        popup_w = max(480, min(self.width() - 24, max(self.omnibox_input.width() + 140, 620)))
        popup_h = min(400, max(160, self.height() - anchor.y() - 36))
        x = max(12, min(anchor.x(), self.width() - popup_w - 12))
        y = max(self.shell_header.geometry().bottom() + 4, anchor.y())
        self.omnibox_popup.setGeometry(x, y, popup_w, popup_h)

    def run_unified_search(self, query: str | None = None) -> UnifiedSearchResponse:
        """Execute unified bilingual FTS5 search across playbooks and PowerShell scripts."""
        if query is not None:
            text = query.strip()
            if self.omnibox_input.text().strip() != text:
                self.omnibox_input.blockSignals(True)
                self.omnibox_input.setText(text)
                self.omnibox_input.blockSignals(False)
        else:
            text = self.omnibox_input.text().strip()

        if not text:
            self.omnibox_popup.hide()
            empty = UnifiedSearchResponse(
                query="",
                expanded_tags=[],
                suggested_domains=[],
                total_playbook_hits=0,
                total_script_hits=0,
                playbook_hits=[],
                script_hits=[],
            )
            self._last_unified_response = empty
            self._last_unified_query = ""
            return empty

        response = search_all(
            text,
            guideit_db_path=self.playbooks_workspace.db_path,
            catalog_repo=self.scripts_workspace.repo,
            root_dir=self.playbooks_workspace.root_dir,
            playbook_limit=6,
            script_limit=6,
        )
        self._last_unified_response = response
        self._last_unified_query = text

        self.omnibox_results_list.clear()
        tags_note = (
            f"  •  Tags: {', '.join(response.expanded_tags[:5])}"
            if response.expanded_tags
            else ""
        )
        self.omnibox_status_label.setText(
            f"{response.total_playbook_hits} playbook(s)  •  "
            f"{response.total_script_hits} script(s){tags_note}"
        )

        first_selectable_row = -1

        if response.playbook_hits:
            hdr = QListWidgetItem(f"📘 PLAYBOOKS ({response.total_playbook_hits})")
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            hdr.setForeground(QColor("#38BDF8"))
            self.omnibox_results_list.addItem(hdr)
            for pb in response.playbook_hits:
                item = QListWidgetItem(f"  [{pb.id}] {pb.title}  —  {pb.tier} • {pb.subject}")
                item.setData(Qt.ItemDataRole.UserRole, ("playbook", pb.id))
                item.setToolTip(
                    f"{pb.path}\nClick to open Playbook (Shift+Click for Split View)"
                )
                self.omnibox_results_list.addItem(item)
                if first_selectable_row == -1:
                    first_selectable_row = self.omnibox_results_list.count() - 1

        if response.script_hits:
            hdr = QListWidgetItem(f"⚡ POWERSHELL SCRIPTS ({response.total_script_hits})")
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            hdr.setForeground(QColor("#C084FC"))
            self.omnibox_results_list.addItem(hdr)
            for sc in response.script_hits:
                admin_str = "ADMIN" if sc.requires_admin else "USER"
                item = QListWidgetItem(
                    f"  {sc.title}  —  {sc.relative_path} [{sc.risk_level.upper()} | {admin_str}]"
                )
                item.setData(Qt.ItemDataRole.UserRole, ("script", sc.relative_path))
                item.setToolTip(
                    f"{sc.synopsis}\nClick to open Script (Shift+Click for Split View)"
                )
                self.omnibox_results_list.addItem(item)
                if first_selectable_row == -1:
                    first_selectable_row = self.omnibox_results_list.count() - 1

        if first_selectable_row == -1:
            empty_item = QListWidgetItem("No matching playbooks or PowerShell scripts found.")
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            empty_item.setForeground(QColor("#93A4B8"))
            self.omnibox_results_list.addItem(empty_item)
        else:
            self.omnibox_results_list.setCurrentRow(first_selectable_row)

        self._position_omnibox_popup()
        self.omnibox_popup.show()
        self.omnibox_popup.raise_()
        return response

    def _on_omnibox_item_activated(self, item: QListWidgetItem) -> None:
        payload = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        kind, target = payload
        split_view = bool(
            QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        self.omnibox_popup.hide()
        if kind == "playbook":
            self.event_bus.open_playbook_requested.emit(str(target), split_view)
        elif kind == "script":
            self.event_bus.open_script_requested.emit(str(target), {}, split_view)

    def _sync_all_libraries(self) -> None:
        self.scripts_workspace.sync_and_refresh()
        self.playbooks_workspace.start_reindex()

    def copy_scrubbed_active_output(
        self,
        source_text: str | None = None,
    ) -> PiiScrubResult | None:
        """Scrub selection or active console/playbook output and copy without mutating widgets."""
        if source_text is None:
            raw_console = self.scripts_workspace.console_view.raw_console
            sel = (
                raw_console.textCursor().selectedText().replace("\u2029", "\n")
                if raw_console.textCursor().hasSelection()
                else ""
            )
            if sel.strip():
                target_text = sel
            elif self._current_mode == MODE_PLAYBOOKS:
                pb_sel = self.ollama_controller.get_selected_text(SCOPE_PLAYBOOK_DOC)
                target_text = pb_sel or self.ollama_controller.get_document_text(SCOPE_PLAYBOOK_DOC)
            else:
                target_text = raw_console.toPlainText()
                if not target_text.strip():
                    target_text = self.ollama_controller.get_document_text(SCOPE_PLAYBOOK_DOC)
        else:
            target_text = source_text

        if not target_text or not target_text.strip():
            self.status_bar.showMessage("No text available to scrub and copy.", 3000)
            return None

        result = scrub_plain_text(target_text)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(result.text)
        summary = format_scrub_summary(result.counts)
        self.status_bar.showMessage(f"🛡️ Copied scrubbed text ({summary})", 4500)
        return result

    def open_entity_extractor(
        self,
        *,
        initial_source: str | None = None,
        exec_dialog: bool = True,
    ) -> EntityExtractorDialog:
        """Open the Smart Entity Extractor modal wired to active panes and script params."""
        src = initial_source or (
            "playbook" if self._current_mode == MODE_PLAYBOOKS else "raw_console"
        )
        dlg = EntityExtractorDialog(
            get_raw_console_text=lambda: self.scripts_workspace.console_view.raw_console.toPlainText(),
            get_playbook_text=lambda: self.ollama_controller.get_document_text(SCOPE_PLAYBOOK_DOC),
            get_param_candidates=self.scripts_workspace.get_active_script_param_candidates,
            apply_param_value=self.scripts_workspace.set_active_script_param_value,
            event_bus=self.event_bus,
            initial_source=src,
            parent=self,
        )
        self.last_entity_dialog = dlg
        if exec_dialog:
            dlg.exec()
        return dlg

    def open_explain_bubble(
        self,
        req: ExplainRequest,
        anchor_global_pos: QPoint,
    ) -> int:
        """Open the floating Explain Technically bubble anchored near the selection."""
        return self.explain_bubble.show_for_request(
            req,
            anchor_global_pos,
            bounds_widget=self,
        )

    def _on_search_guideit_requested(self, query: str) -> None:
        """Route a highlighted Explain term into Playbooks search & Unified Omnibox."""
        clean = query.strip()
        if not clean:
            return
        self.playbooks_workspace.search_input.blockSignals(True)
        self.playbooks_workspace.search_input.setText(clean)
        self.playbooks_workspace.search_input.blockSignals(False)
        self.playbooks_workspace.run_search_now()
        self.run_unified_search(clean)
        self.status_bar.showMessage(f"Searching GuideIT for: {clean}", 3000)

    def open_active_split_diff(self, *, exec_dialog: bool = True):
        """Open SplitDiffDialog for the active overridden playbook or script (Ctrl+Alt+Shift+D)."""
        dlg = None
        if self._current_mode == MODE_PLAYBOOKS:
            dlg = self.playbooks_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
        elif self._current_mode == MODE_SCRIPTS:
            dlg = self.scripts_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
        else:
            focus_widget = QApplication.focusWidget()
            if focus_widget is not None and (
                focus_widget is self.scripts_workspace
                or self.scripts_workspace.isAncestorOf(focus_widget)
            ):
                dlg = self.scripts_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
                if dlg is None:
                    dlg = self.playbooks_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
            else:
                dlg = self.playbooks_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
                if dlg is None:
                    dlg = self.scripts_workspace.open_diff_vs_bundled(exec_dialog=exec_dialog)
        if dlg is None:
            self.status_bar.showMessage("No bundled override found for the active item", 3000)
        return dlg

    def _on_app_focus_changed(self, _old: QWidget | None, new: QWidget | None) -> None:
        if not shiboken6.isValid(self) or new is None:
            return
        if new is self.playbooks_workspace.viewer or self.playbooks_workspace.viewer.isAncestorOf(new):
            self._last_focused_pane = "playbook"
        elif new is self.scripts_workspace.script_editor or self.scripts_workspace.script_editor.isAncestorOf(new):
            self._last_focused_pane = "script_editor"
        elif new is self.scripts_workspace.console_view.raw_console:
            self._last_focused_pane = "raw_console"
        elif new is self.scripts_workspace.console_view.code_preview:
            self._last_focused_pane = "script_source"

    def _active_pane_find_bars(self) -> list[PaneFindBar]:
        return [
            self.playbooks_workspace.viewer.find_bar,
            self.scripts_workspace.console_view.raw_find_bar,
            self.scripts_workspace.console_view.code_find_bar,
            self.scripts_workspace.script_editor.find_bar,
        ]

    def open_active_pane_find(self) -> PaneFindBar | None:
        """Open the in-pane Regex Find & Extract bar for the focused or active visible pane."""
        focus_widget = QApplication.focusWidget()
        console = self.scripts_workspace.console_view
        pb_viewer = self.playbooks_workspace.viewer
        sc_editor = self.scripts_workspace.script_editor

        target_bar: PaneFindBar | None = None
        prefill: str | None = None

        def _is_in(container: QWidget | None) -> bool:
            return (
                container is not None
                and focus_widget is not None
                and (focus_widget is container or container.isAncestorOf(focus_widget))
            )

        if _is_in(sc_editor) and self.scripts_workspace.isVisible() and self.scripts_workspace.is_editing_script:
            target_bar = sc_editor.find_bar
            cur = sc_editor.code_edit.textCursor()
            prefill = cur.selectedText() if cur.hasSelection() else None
        elif _is_in(console.raw_console) and self.scripts_workspace.isVisible():
            target_bar = console.raw_find_bar
            cur = console.raw_console.textCursor()
            prefill = cur.selectedText() if cur.hasSelection() else None
        elif _is_in(console.code_preview) and self.scripts_workspace.isVisible():
            target_bar = console.code_find_bar
            cur = console.code_preview.textCursor()
            prefill = cur.selectedText() if cur.hasSelection() else None
        elif _is_in(pb_viewer) and self.playbooks_workspace.isVisible():
            target_bar = pb_viewer.find_bar
            sel = pb_viewer.get_selected_text_for_find()
            prefill = sel or None
        elif self._current_mode == MODE_PLAYBOOKS:
            target_bar = pb_viewer.find_bar
            sel = pb_viewer.get_selected_text_for_find()
            prefill = sel or None
        elif self._current_mode == MODE_SCRIPTS:
            if self.scripts_workspace.is_editing_script:
                target_bar = sc_editor.find_bar
                cur = sc_editor.code_edit.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
            elif console.currentIndex() == 2:
                target_bar = console.code_find_bar
                cur = console.code_preview.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
            else:
                if console.currentIndex() != 1:
                    console.setCurrentIndex(1)
                target_bar = console.raw_find_bar
                cur = console.raw_console.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
        else:
            # Split View: route to last-focused content pane
            if self._last_focused_pane == "script_editor" and self.scripts_workspace.is_editing_script:
                target_bar = sc_editor.find_bar
                cur = sc_editor.code_edit.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
            elif self._last_focused_pane == "raw_console":
                if console.currentIndex() != 1:
                    console.setCurrentIndex(1)
                target_bar = console.raw_find_bar
                cur = console.raw_console.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
            elif self._last_focused_pane == "script_source":
                if console.currentIndex() != 2:
                    console.setCurrentIndex(2)
                target_bar = console.code_find_bar
                cur = console.code_preview.textCursor()
                prefill = cur.selectedText() if cur.hasSelection() else None
            else:
                target_bar = pb_viewer.find_bar
                sel = pb_viewer.get_selected_text_for_find()
                prefill = sel or None

        if target_bar is not None:
            target_bar.open_bar(prefill=prefill)
        return target_bar

    def _close_visible_pane_find_bar(self) -> bool:
        """Close the focused (or first visible) in-pane Find bar; return True if one closed."""
        focus_widget = QApplication.focusWidget()
        bars = self._active_pane_find_bars()
        for bar in bars:
            if bar.isVisible() and focus_widget is not None and (
                focus_widget is bar or bar.isAncestorOf(focus_widget)
            ):
                bar.close_bar()
                return True
        for bar in bars:
            if bar.isVisible():
                bar.close_bar()
                return True
        return False

    def _handle_escape(self) -> None:
        if hasattr(self, "explain_bubble") and self.explain_bubble.isVisible():
            self.explain_bubble.dismiss()
        elif self._close_visible_pane_find_bar():
            return
        elif self.scripts_workspace.runner.is_running:
            self.scripts_workspace._handle_escape()
        elif self.omnibox_popup.isVisible():
            self.omnibox_popup.hide()
        elif self._current_mode in (MODE_PLAYBOOKS, MODE_SPLIT) and self.playbooks_workspace.is_editing():
            self.playbooks_workspace.request_cancel_editor()
        elif self._current_mode == MODE_PLAYBOOKS:
            self.playbooks_workspace.handle_escape()
        else:
            self.scripts_workspace._handle_escape()

    # ------------------------------------------------------------------
    # EventBus Cross-Module Orchestration
    # ------------------------------------------------------------------

    def _on_catalog_synced(self) -> None:
        self.cross_link_service.invalidate_cache()
        self.playbooks_workspace.refresh_current_playbook()
        self.playbooks_workspace.refresh_validation()

    def _sync_taxonomy_bridge(self, *, force: bool = False) -> None:
        """Export/refresh bridge/taxonomy_export.json silently without blocking UI startup."""
        try:
            db_path = self._playbooks_kw.get("db_path")
            root_dir = self._playbooks_kw.get("root_dir")
            bridge_data_dir = (
                db_path.resolve().parent if db_path is not None else get_user_data_dir()
            )
            bridge_path = get_taxonomy_bridge_path(data_dir=bridge_data_dir)
            if force:
                export_taxonomy_bridge_json(
                    output_path=bridge_path,
                    root_dir=root_dir,
                    db_path=self.playbooks_workspace.db_path,
                )
            else:
                ensure_taxonomy_bridge_current(
                    output_path=bridge_path,
                    root_dir=root_dir,
                    db_path=self.playbooks_workspace.db_path,
                )
        except Exception as exc:
            logger.warning("Taxonomy bridge sync skipped: %s", exc)

    def apply_startup_deeplink(
        self,
        *,
        initial_domain: str | None = None,
        initial_search: str | None = None,
    ) -> bool:
        """Switch to Playbooks mode and apply optional deep-link domain/search filters."""
        self.set_mode(MODE_PLAYBOOKS)
        return self.playbooks_workspace.apply_deeplink(
            domain=initial_domain,
            search_query=initial_search,
        )

    def _on_playbooks_reindexed(self) -> None:
        self.cross_link_service.invalidate_cache()
        self.scripts_workspace.refresh_reverse_playbook_links()
        self._sync_taxonomy_bridge(force=True)

    def _on_open_script_requested(
        self, relative_path: str, params: dict[str, Any], split_view: bool
    ) -> None:
        found = self.scripts_workspace.select_and_preload_script(relative_path, params or None)
        if found:
            self.set_mode(MODE_SPLIT if split_view else MODE_SCRIPTS)

    def _on_copy_script_requested(
        self, relative_path: str, params: dict[str, Any], inject_params: bool
    ) -> None:
        script = self.scripts_workspace.repo.get_script_by_path(relative_path)
        if script is None:
            self.status_bar.showMessage(f"Linked script not found: {relative_path}", 4000)
            return
        if inject_params:
            merged = {
                p["name"]: p.get("default")
                for p in (script.params or [])
                if p.get("name")
            }
            validated = coerce_param_overrides(script.params, params)
            merged.update(validated)
            self.scripts_workspace.clipboard_service.copy_rmm_ready_script(
                script.relative_path, merged
            )
            self.status_bar.showMessage(f"⚡ Copied RMM-ready '{script.title}' to clipboard", 4000)
        else:
            self.scripts_workspace.clipboard_service.copy_raw_script(script.relative_path)
            self.status_bar.showMessage(f"📋 Copied raw '{script.title}' to clipboard", 4000)

    def _on_run_script_requested(self, relative_path: str, params: dict[str, Any]) -> None:
        found = self.scripts_workspace.select_and_preload_script(relative_path, params or None)
        if found:
            self.set_mode(MODE_SPLIT)
            self.scripts_workspace.run_current_script_locally()

    def _on_open_playbook_requested(self, playbook_id: str, split_view: bool) -> None:
        self.playbooks_workspace.navigate_to_playbook(playbook_id)
        self.set_mode(MODE_SPLIT if split_view else MODE_PLAYBOOKS)

    def _on_draft_promoted(self, playbook_id: str, _promoted_path: str) -> None:
        if self.playbooks_workspace.viewer.current_playbook_id != playbook_id:
            self.playbooks_workspace.navigate_to_playbook(playbook_id)
        if self._current_mode == MODE_SCRIPTS:
            self.set_mode(MODE_PLAYBOOKS)
        self.cross_link_service.invalidate_cache()
        self.scripts_workspace.refresh_reverse_playbook_links()
        self._sync_taxonomy_bridge(force=True)
        self.status_bar.showMessage(f"📥 Promoted [{playbook_id}] to Playbook Library", 4500)

    def _shortcut_copy_linked_readonly_bundle(self) -> None:
        if self._current_mode not in (MODE_PLAYBOOKS, MODE_SPLIT):
            self.status_bar.showMessage(
                "Switch to Playbooks (Alt+1) or Split View (Alt+3) to copy a playbook's read-only script bundle.",
                3000,
            )
            return
        if not self.playbooks_workspace.trigger_copy_readonly_bundle():
            self.status_bar.showMessage(
                "Current playbook has fewer than 2 linked read-only scripts to bundle.",
                3000,
            )

    def _playbook_excluded_remediation_count(self, relative_paths: list[str]) -> int:
        normalized = [
            str(p).strip().replace("\\", "/")
            for p in relative_paths
            if str(p).strip()
        ]
        viewer = self.playbooks_workspace.viewer
        if (
            normalized
            and set(normalized) == set(viewer.linked_readonly_paths)
            and viewer.linked_remediation_count > 0
        ):
            return viewer.linked_remediation_count
        return 0

    def _on_copy_scripts_bundle_requested(
        self, relative_paths: list[str], rmm_ready: bool
    ) -> None:
        excluded_hint = self._playbook_excluded_remediation_count(relative_paths)
        self.scripts_workspace.copy_readonly_scripts_bundle(
            relative_paths,
            rmm_ready=rmm_ready,
            excluded_remediation_count=excluded_hint,
        )

    def _on_select_scripts_batch_requested(self, relative_paths: list[str]) -> None:
        excluded_hint = self._playbook_excluded_remediation_count(relative_paths)
        loaded_count, _excluded, toast_msg = self.scripts_workspace.load_readonly_scripts_batch(
            relative_paths,
            excluded_remediation_count=excluded_hint,
            emit_status=False,
        )
        if loaded_count > 0:
            self.set_mode(MODE_SCRIPTS)
        self.status_bar.showMessage(toast_msg, 5000)

    def _shortcut_toggle_pin_favorite(self) -> None:
        if self._current_mode == MODE_SCRIPTS:
            self.scripts_workspace.toggle_current_script_favorite()
        elif self._current_mode == MODE_SPLIT:
            focus_widget = QApplication.focusWidget()
            if focus_widget is not None and (
                focus_widget is self.scripts_workspace
                or self.scripts_workspace.isAncestorOf(focus_widget)
            ):
                self.scripts_workspace.toggle_current_script_favorite()
            else:
                self.playbooks_workspace.toggle_current_playbook_favorite()
        else:
            self.playbooks_workspace.toggle_current_playbook_favorite()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "omnibox_popup") and self.omnibox_popup.isVisible():
            self._position_omnibox_popup()

    # ------------------------------------------------------------------
    # Window Opacity, Tray Icon, Global Hotkey & Lifecycle
    # ------------------------------------------------------------------

    def _on_opacity_changed(self, value: int) -> None:
        clamped = max(60, min(100, value))
        self.opacity_label.setText(f"{clamped}%")
        self.setWindowOpacity(clamped / 100.0)

    def _adjust_opacity(self, delta: int) -> None:
        new_val = max(
            self.opacity_slider.minimum(),
            min(self.opacity_slider.maximum(), self.opacity_slider.value() + delta),
        )
        self.opacity_slider.setValue(new_val)
        self.status_bar.showMessage(f"Window opacity: {new_val}%", 2000)

    def _reset_opacity(self) -> None:
        self.opacity_slider.setValue(100)
        self.status_bar.showMessage("Window opacity reset to 100%", 2000)

    def is_always_on_top(self) -> bool:
        """Return True when Qt.WindowType.WindowStaysOnTopHint is active on the shell window."""
        return bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)

    def set_always_on_top(
        self,
        enabled: bool,
        *,
        persist: bool = True,
        announce: bool = True,
    ) -> bool:
        """Toggle WindowStaysOnTopHint cleanly while preserving geometry, opacity, mode, and tray."""
        flag = bool(enabled)
        was_visible = self.isVisible()
        was_maximized = self.isMaximized()
        saved_geom = self.geometry()
        saved_opacity = self.windowOpacity()
        prev_win_id = int(self.winId()) if self.testAttribute(Qt.WidgetAttribute.WA_WState_Created) else 0

        if self.is_always_on_top() != flag:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, flag)
            if was_visible:
                if was_maximized:
                    self.showMaximized()
                else:
                    self.show()
                    if saved_geom.isValid():
                        self.setGeometry(saved_geom)
                self.setWindowOpacity(saved_opacity)
                self.raise_()
                self.activateWindow()
            try:
                new_win_id = int(self.winId()) if was_visible else 0
                if new_win_id and new_win_id != prev_win_id:
                    self.hotkey_manager.unregister()
                    self.hotkey_manager.register(new_win_id)
            except Exception as exc:
                logger.warning("Could not re-register Win+F8 hotkey after pin toggle: %s", exc)

        self.pin_on_top_btn.blockSignals(True)
        try:
            self.pin_on_top_btn.setChecked(flag)
            self.pin_on_top_btn.setProperty("pinned", flag)
            self.pin_on_top_btn.setToolTip(
                "Unpin Always-on-Top (Alt+T)" if flag else "Toggle Always-on-Top Pin (Alt+T)"
            )
            style = self.pin_on_top_btn.style()
            if style is not None:
                style.unpolish(self.pin_on_top_btn)
                style.polish(self.pin_on_top_btn)
        finally:
            self.pin_on_top_btn.blockSignals(False)

        if persist:
            self.user_state_service.set_always_on_top(flag)
        if announce:
            self.status_bar.showMessage(
                "📌 Window pinned Always on Top" if flag else "📌 Always-on-Top disabled",
                2500,
            )
        return flag

    def toggle_always_on_top(self) -> bool:
        """Flip Always-on-Top pin state (Alt+T)."""
        return self.set_always_on_top(not self.is_always_on_top())

    def _update_fx_mode_button(self) -> None:
        emoji, tooltip = FX_MODE_META.get(
            self.neon_clock.fx_mode,
            FX_MODE_META["full"],
        )
        self.fx_mode_btn.setText(emoji)
        self.fx_mode_btn.setToolTip(tooltip)

    def _append_playbook_tts_menu_actions(
        self,
        menu: QMenu,
        source_widget: QWidget | None,
        selected_text: str,
    ) -> None:
        if not hasattr(self, "tts_controller"):
            return
        if menu.actions() and not menu.actions()[-1].isSeparator():
            menu.addSeparator()
        if selected_text and selected_text.strip():
            sel_act = menu.addAction("🔊 Read Selected Text")
            sel_act.setData("tts_read_selection")
            sel_act.triggered.connect(
                lambda _c=False, txt=selected_text, sw=source_widget: (
                    self.tts_controller.read_selected_text(txt, source_widget=sw)
                )
            )
        whole_act = menu.addAction("🔊 Read Whole Playbook")
        whole_act.setData("tts_read_whole")
        whole_act.triggered.connect(lambda _c=False: self.tts_controller.read_playbook(0))
        if self.tts_controller.has_resume_position():
            res_act = menu.addAction("▶ Resume Reading Playbook")
            res_act.setData("tts_resume")
            res_act.triggered.connect(lambda _c=False: self.tts_controller.resume_playbook())

    def set_fx_glass_context_menu_enabled(self, enabled: bool) -> bool:
        flag = bool(enabled)
        set_glass_context_menu_enabled(flag)
        self.user_state_service.set_fx_glass_context_menu_enabled(flag)
        if hasattr(self, "action_fx_glass_menus"):
            self.action_fx_glass_menus.blockSignals(True)
            self.action_fx_glass_menus.setChecked(flag)
            self.action_fx_glass_menus.blockSignals(False)
        self.status_bar.showMessage(
            f"Iridescent glass menus {'enabled' if flag else 'disabled'}", 2200
        )
        return flag

    def set_fx_backdrop_ripple_enabled(self, enabled: bool) -> bool:
        flag = bool(enabled)
        if hasattr(self, "ripple_overlay"):
            self.ripple_overlay.set_enabled(flag)
        self.user_state_service.set_fx_backdrop_ripple_enabled(flag)
        if hasattr(self, "action_fx_backdrop_ripples"):
            self.action_fx_backdrop_ripples.blockSignals(True)
            self.action_fx_backdrop_ripples.setChecked(flag)
            self.action_fx_backdrop_ripples.blockSignals(False)
        self.status_bar.showMessage(
            f"Backdrop click ripples {'enabled' if flag else 'disabled'}", 2200
        )
        return flag

    def _on_cycle_fx_mode(self) -> None:
        new_mode = self.neon_clock.cycle_fx_mode()
        self.user_state_service.set_fx_mode(new_mode)
        self._update_fx_mode_button()
        self.status_bar.showMessage(f"Neon FX: {new_mode.title()}", 2000)

    def _hit_test_resize_edges(self, local_pos: QPoint) -> Qt.Edge:
        """Return active resize Qt.Edge flags within EDGE_RESIZE_MARGIN px of outer border."""
        if self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)
        rect = self.rect()
        if not rect.contains(local_pos):
            return Qt.Edge(0)
        margin = EDGE_RESIZE_MARGIN
        edges = Qt.Edge(0)
        if local_pos.x() <= rect.left() + margin:
            edges |= Qt.Edge.LeftEdge
        elif local_pos.x() >= rect.right() - margin:
            edges |= Qt.Edge.RightEdge
        if local_pos.y() <= rect.top() + margin:
            edges |= Qt.Edge.TopEdge
        elif local_pos.y() >= rect.bottom() - margin:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _clamp_to_available_geometry(self) -> None:
        """Clamp window geometry to the active screen's availableGeometry (taskbar-safe)."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        if not avail.isValid():
            return
        if self.isMaximized():
            if self.geometry() != avail:
                self.setGeometry(avail)
            return
        cur = self.geometry()
        new_w = min(cur.width(), avail.width())
        new_h = min(cur.height(), avail.height())
        new_x = max(avail.left(), min(cur.x(), avail.right() - new_w + 1))
        new_y = max(avail.top(), min(cur.y(), avail.bottom() - new_h + 1))
        if (new_x, new_y, new_w, new_h) != (cur.x(), cur.y(), cur.width(), cur.height()):
            self.setGeometry(new_x, new_y, new_w, new_h)

    def toggle_maximize_restore(self) -> None:
        """Toggle between normal and maximized states while respecting available screen area."""
        if self.isMaximized():
            self.showNormal()
            self._clamp_to_available_geometry()
        else:
            self.showMaximized()
            self._clamp_to_available_geometry()
        if hasattr(self, "title_bar"):
            self.title_bar.set_maximized(self.isMaximized())

    def hideEvent(self, event) -> None:  # noqa: N802
        if hasattr(self, "explain_bubble") and self.explain_bubble is not None:
            self.explain_bubble.dismiss()
        self.neon_clock.set_paused(True)
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._clamp_to_available_geometry()
        if hasattr(self, "title_bar"):
            self.title_bar.set_maximized(self.isMaximized())
        self.neon_clock.set_paused(self.isMinimized())

    def changeEvent(self, event) -> None:  # noqa: N802
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMaximized():
                self._clamp_to_available_geometry()
            if hasattr(self, "title_bar"):
                self.title_bar.set_maximized(self.isMaximized())
            self.neon_clock.set_paused(self.isMinimized() or self.isHidden())
        super().changeEvent(event)

    def _create_app_icon(self) -> QIcon:
        """Draws a crisp dark-blue badge with a terminal prompt symbol (>_) for window and tray."""
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#2563eb"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(4, 4, 56, 56, 12, 12)
        painter.setPen(QColor("#ffffff"))
        painter.setFont(QFont("Consolas", 22, QFont.Weight.Bold))
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, ">_")
        painter.end()
        return QIcon(pixmap)

    def _init_tray_icon(self) -> None:
        """Initializes the Windows notification area (System Tray) icon and context menu."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            logger.info("System tray is not available on this platform.")
            return

        self.tray_icon = QSystemTrayIcon(self.app_icon, self)
        self.tray_icon.setToolTip("GuideIT Master — Press Win+F8 to Open or Minimize")

        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #1f2937; color: #f3f4f6; border: 1px solid #374151; padding: 4px; } "
            "QMenu::item { padding: 6px 20px; } "
            "QMenu::item:selected { background-color: #2563eb; border-radius: 4px; } "
            "QMenu::separator { height: 1px; background-color: #374151; margin: 4px 0px; }"
        )

        self.action_tray_toggle = QAction("Show / Minimize GuideIT Master (Win+F8)", self)
        font = self.action_tray_toggle.font()
        font.setBold(True)
        self.action_tray_toggle.setFont(font)
        self.action_tray_toggle.triggered.connect(self.toggle_window_visibility)
        menu.addAction(self.action_tray_toggle)

        self.action_tray_startup = QAction("Start at Windows Startup", self)
        self.action_tray_startup.setCheckable(True)
        self.action_tray_startup.setChecked(self.startup_service.is_startup_enabled())
        self.action_tray_startup.toggled.connect(self._on_tray_startup_toggled)
        menu.addAction(self.action_tray_startup)

        menu.addSeparator()

        action_quit = QAction("Exit GuideIT Master (Ctrl+Q)", self)
        action_quit.triggered.connect(self.quit_application)
        menu.addAction(action_quit)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_window_visibility()

    def _on_sidebar_startup_toggled(self, enabled: bool) -> None:
        success = self.startup_service.toggle_startup(enabled)
        actual = self.startup_service.is_startup_enabled()
        self.scripts_workspace.set_startup_checked(actual)
        if hasattr(self, "action_tray_startup"):
            self.action_tray_startup.blockSignals(True)
            self.action_tray_startup.setChecked(actual)
            self.action_tray_startup.blockSignals(False)
        state_str = "enabled" if enabled else "disabled"
        status_msg = (
            f"Windows startup {state_str}."
            if success
            else "Failed to update Windows startup registry."
        )
        self.status_bar.showMessage(status_msg, 3000)

    def _on_tray_startup_toggled(self, enabled: bool) -> None:
        success = self.startup_service.toggle_startup(enabled)
        actual = self.startup_service.is_startup_enabled()
        self.scripts_workspace.set_startup_checked(actual)
        if hasattr(self, "action_tray_startup"):
            self.action_tray_startup.blockSignals(True)
            self.action_tray_startup.setChecked(actual)
            self.action_tray_startup.blockSignals(False)
        state_str = "enabled" if enabled else "disabled"
        status_msg = (
            f"Windows startup {state_str}."
            if success
            else "Failed to update Windows startup registry."
        )
        self.status_bar.showMessage(status_msg, 3000)

    def toggle_window_visibility(self) -> None:
        """Toggles the window between active foreground on screen and minimized."""
        if self.isHidden() or self.isMinimized() or not self.isActiveWindow():
            self.setWindowState(
                (self.windowState() & ~Qt.WindowState.WindowMinimized)
                | Qt.WindowState.WindowActive
            )
            self.show()
            self.raise_()
            self.activateWindow()
            bring_window_to_foreground(int(self.winId()))
        else:
            self.showMinimized()

    def open_resources_dialog(self) -> ResourcesDialog:
        """Open or focus the single-instance modeless Useful Tools window (Ctrl+T)."""
        if self._resources_window is None or not shiboken6.isValid(self._resources_window):
            win = ResourcesDialog(root_dir=self.playbooks_workspace.root_dir, parent=None)
            win.setWindowIcon(self.app_icon)
            win.status_message_requested.connect(self.status_bar.showMessage)
            self._resources_window = win
        else:
            win = self._resources_window
            win.refresh_from_store()

        win.setWindowState(
            (win.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    def _close_resources_window(self) -> None:
        """Cleanly close and discard the modeless Useful Tools window on app exit."""
        win = self._resources_window
        self._resources_window = None
        if win is not None and shiboken6.isValid(win):
            try:
                win.close()
                win.deleteLater()
            except RuntimeError:
                pass

    def shutdown_ollama(self) -> None:
        """Cancel pending local Ollama responses and wait cleanly for active worker threads."""
        if hasattr(self, "explain_bubble") and self.explain_bubble is not None:
            self.explain_bubble.shutdown()
        if hasattr(self, "ollama_controller") and self.ollama_controller is not None:
            self.ollama_controller.shutdown()

    def closeEvent(self, event) -> None:  # noqa: N802
        """Intercepts close: minimizes to system tray unless force quit was invoked."""
        if (
            self._force_quit
            or not hasattr(self, "tray_icon")
            or not self.tray_icon.isVisible()
        ):
            self.neon_clock.set_paused(True)
            app = QApplication.instance()
            if app is not None and hasattr(self, "_edge_resizer"):
                app.removeEventFilter(self._edge_resizer)
            if app is not None:
                try:
                    app.focusChanged.disconnect(self._on_app_focus_changed)
                except (RuntimeError, TypeError):
                    pass
            if hasattr(self, "tts_controller"):
                self.tts_controller.shutdown()
            if hasattr(self, "ripple_overlay"):
                self.ripple_overlay.cleanup()
            self.shutdown_ollama()
            self._close_resources_window()
            self.playbooks_workspace.shutdown_workers()
            self.hotkey_manager.unregister()
            event.accept()
        else:
            if hasattr(self, "explain_bubble") and self.explain_bubble is not None:
                self.explain_bubble.dismiss()
            event.ignore()
            self.hide()
            try:
                if self.tray_icon.supportsMessages():
                    self.tray_icon.showMessage(
                        "GuideIT Master",
                        "Application minimized to system tray. Press Win+F8 anytime to open.",
                        QSystemTrayIcon.MessageIcon.Information,
                        2000,
                    )
            except Exception:
                pass

    def quit_application(self) -> None:
        """Completely terminates the application and unregisters global hotkeys."""
        self._force_quit = True
        self.neon_clock.set_paused(True)
        app = QApplication.instance()
        if app is not None and hasattr(self, "_edge_resizer"):
            app.removeEventFilter(self._edge_resizer)
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except (RuntimeError, TypeError):
                pass
        if hasattr(self, "tts_controller"):
            self.tts_controller.shutdown()
        if hasattr(self, "ripple_overlay"):
            self.ripple_overlay.cleanup()
        self.shutdown_ollama()
        self._close_resources_window()
        self.playbooks_workspace.shutdown_workers()
        self.hotkey_manager.unregister()
        if hasattr(self, "tray_icon"):
            self.tray_icon.hide()
        self.close()
        if app:
            app.quit()
