"""Tests for GuideIT Master Useful Tools — Pass B (Frameless Cyber-Aurora Redesign & Top Bar)."""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QMenuBar

from guideit_master.core.frameless_window_math import (
    clamp_window_rect_to_bounds,
    hit_test_resize_edge,
)
from guideit_master.core.resources_store import ResourcesOverlayStore
from guideit_master.ui.dialogs.resources_dialog import (
    AddEditToolDialog,
    ResourcesDialog,
    UsefulToolsTitleBar,
)
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_RESOURCES_FILE = REPO_ROOT / "taxonomy" / "resources.json"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_hit_test_resize_edge_all_directions_and_guards() -> None:
    w, h, m = 900, 600, 6
    assert hit_test_resize_edge(2, 2, w, h, m) == "top_left"
    assert hit_test_resize_edge(w - 2, 2, w, h, m) == "top_right"
    assert hit_test_resize_edge(2, h - 2, w, h, m) == "bottom_left"
    assert hit_test_resize_edge(w - 2, h - 2, w, h, m) == "bottom_right"
    assert hit_test_resize_edge(2, h // 2, w, h, m) == "left"
    assert hit_test_resize_edge(w - 2, h // 2, w, h, m) == "right"
    assert hit_test_resize_edge(w // 2, 2, w, h, m) == "top"
    assert hit_test_resize_edge(w // 2, h - 2, w, h, m) == "bottom"
    assert hit_test_resize_edge(w // 2, h // 2, w, h, m) == "none"

    # Maximized and out-of-bounds always return "none"
    assert hit_test_resize_edge(1, 1, w, h, m, is_maximized=True) == "none"
    assert hit_test_resize_edge(-1, 10, w, h, m) == "none"
    assert hit_test_resize_edge(w, 10, w, h, m) == "none"
    assert hit_test_resize_edge(10, -1, w, h, m) == "none"
    assert hit_test_resize_edge(10, h, w, h, m) == "none"
    assert hit_test_resize_edge(10, 10, 0, h, m) == "none"


def test_clamp_window_rect_to_bounds_720p_and_multimonitor() -> None:
    # Off-screen bottom-right pulled back inside 1280x720
    assert clamp_window_rect_to_bounds(1100, 600, 900, 600, 0, 0, 1280, 720) == (
        380,
        120,
        900,
        600,
    )
    # Off-screen negative top-left pulled inside 1280x720
    assert clamp_window_rect_to_bounds(-200, -150, 800, 520, 0, 0, 1280, 720) == (
        0,
        0,
        800,
        520,
    )
    # Oversized 4K rect clamped down to 1280x720
    assert clamp_window_rect_to_bounds(50, 50, 2400, 1400, 0, 0, 1280, 720) == (
        0,
        0,
        1280,
        720,
    )
    # Undersized rect bumped up to minimum dimensions
    assert clamp_window_rect_to_bounds(100, 80, 300, 200, 0, 0, 1280, 720) == (
        100,
        80,
        760,
        500,
    )
    # Non-zero monitor origin preserved
    assert clamp_window_rect_to_bounds(1500, -20, 900, 600, 1920, 0, 1280, 720) == (
        1920,
        0,
        900,
        600,
    )


def test_frameless_chrome_title_bar_pin_maximize_and_geometry_persistence(
    qapp: QApplication,
    shell_window_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "pass_b_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(data_dir))
    pre_hash = _sha256_file(BUNDLED_RESOURCES_FILE)

    win = shell_window_factory()
    win.show()
    qapp.processEvents()

    tools_win = win.open_resources_dialog()
    qapp.processEvents()

    # Frameless translucent non-modal window with zero QMenuBar
    assert isinstance(tools_win, ResourcesDialog)
    assert bool(tools_win.windowFlags() & Qt.WindowType.FramelessWindowHint) is True
    assert tools_win.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
    assert tools_win.isModal() is False
    assert tools_win.findChildren(QMenuBar) == []

    # Matching custom top bar controls and tooltips
    bar = tools_win.title_bar
    assert isinstance(bar, UsefulToolsTitleBar)
    assert 38 <= bar.height() <= 46
    for btn in (
        bar.view_mode_btn,
        bar.pinned_filter_btn,
        bar.add_tool_btn,
        bar.pin_on_top_btn,
        bar.backup_btn,
        bar.btn_minimize,
        bar.btn_maximize,
        bar.btn_close,
    ):
        assert btn.isVisible() is True
        assert btn.toolTip()

    # Always-on-Top pin toggles WindowStaysOnTopHint & persists to user_resources.json
    bar.pin_on_top_btn.click()
    qapp.processEvents()
    assert tools_win.is_always_on_top() is True
    assert tools_win.isModal() is False
    assert ResourcesOverlayStore(bundle_dir=REPO_ROOT).get_view_prefs().always_on_top is True

    bar.pin_on_top_btn.click()
    qapp.processEvents()
    assert tools_win.is_always_on_top() is False
    assert ResourcesOverlayStore(bundle_dir=REPO_ROOT).get_view_prefs().always_on_top is False

    # Maximize / Restore updates glyph and disables edge hit-test while maximized
    bar.btn_maximize.click()
    qapp.processEvents()
    assert tools_win.isMaximized() is True
    assert bar.btn_maximize.text() == "\u2750"
    assert tools_win.hit_test_edge(QPoint(1, 1)) == "none"

    bar.btn_maximize.click()
    qapp.processEvents()
    assert tools_win.isMaximized() is False
    assert bar.btn_maximize.text() == "\u2610"
    assert tools_win.hit_test_edge(QPoint(1, 1)) == "top_left"

    # UnifiedShellWindow stays interactive while Useful Tools is open
    for mode in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT):
        win.set_mode(mode)
        qapp.processEvents()
        assert win.current_mode == mode
    win._focus_search_input()
    qapp.processEvents()
    assert win.current_mode == MODE_SCRIPTS

    # Resize/move then close persists geometry; reopening restores clamped to screen
    tools_win.setGeometry(40, 50, 780, 540)
    qapp.processEvents()
    bar.btn_close.click()
    qapp.processEvents()
    assert tools_win.isVisible() is False

    saved_geom = ResourcesOverlayStore(bundle_dir=REPO_ROOT).get_view_prefs().window_geometry
    assert saved_geom is not None
    assert saved_geom[2] == 780
    assert saved_geom[3] == 540

    reopened = ResourcesDialog(root_dir=REPO_ROOT, parent=None)
    qapp.processEvents()
    avail = (reopened.screen() or QApplication.primaryScreen()).availableGeometry()
    assert reopened.width() == min(780, avail.width())
    assert reopened.height() == min(540, avail.height())
    reopened.close()
    reopened.deleteLater()

    # Cohesive frameless AddEditToolDialog fits cleanly on 1280x720
    add_dlg = AddEditToolDialog(
        tools_win.store.get_all_categories(include_custom_default=True),
        clipboard_text="https://example.com/tool",
        parent=tools_win,
    )
    qapp.processEvents()
    assert bool(add_dlg.windowFlags() & Qt.WindowType.FramelessWindowHint) is True
    assert add_dlg.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
    assert add_dlg.sizeHint().height() <= 680
    assert add_dlg.sizeHint().height() < 620
    add_dlg.close()

    assert _sha256_file(BUNDLED_RESOURCES_FILE) == pre_hash


def test_pass_b_decoupling_zero_blur_and_no_forbidden_refs() -> None:
    checked_files = [
        REPO_ROOT / "src" / "guideit_master" / "core" / "frameless_window_math.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "resources_store.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "resources_dialog.py",
    ]
    forbidden_tokens = (
        "T-Notes",
        "techpad.db",
        r"C:\Dev\T-Notes",
        "QGraphicsBlurEffect",
    )
    ui_files = {
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "resources_dialog.py",
    }

    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} found in {path}"

        tree = ast.parse(text, filename=str(path))
        if path.parent.name == "core":
            for node in ast.walk(tree):
                mods = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                )
                for mod in mods:
                    assert mod.split(".")[0] not in {"PySide6", "sqlite3", "subprocess"}
        if path in ui_files:
            for node in ast.walk(tree):
                mods = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                )
                for mod in mods:
                    assert mod.split(".")[0] not in {"sqlite3", "subprocess", "hashlib"}
