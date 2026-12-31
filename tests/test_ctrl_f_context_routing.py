"""Tests for context-aware Ctrl+F routing across Playbooks, Scripts, and Split View."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT


def test_ctrl_f_playbooks_mode_opens_viewer_find_prefills_selection_and_esc_preserves_filter(
    qapp: QApplication,
    shell_window_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "pb_data"))
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS)
    win.show()
    win.playbooks_workspace.search_input.setText("DNS")
    win.playbooks_workspace.run_search_now()
    win.playbooks_workspace.navigate_to_playbook("net-001")
    qapp.processEvents()

    pb_ws = win.playbooks_workspace
    sc_ws = win.scripts_workspace
    pb_viewer = pb_ws.viewer

    # Select text inside a PlaybookViewer searchable target to verify pre-fill
    targets = pb_viewer.searchable_text_targets()
    assert len(targets) >= 1
    first_widget, _ctrl = targets[0]
    first_text = first_widget.toPlainText()
    assert first_text.strip()
    first_line_word = first_text.strip().splitlines()[0].split()[0]
    start = first_text.index(first_line_word)
    cursor = first_widget.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(start + len(first_line_word), QTextCursor.MoveMode.KeepAnchor)
    first_widget.setTextCursor(cursor)
    qapp.processEvents()

    # Trigger Ctrl+F -> stays in Playbooks mode, opens & focuses PaneFindBar with selection
    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()

    assert win.current_mode == MODE_PLAYBOOKS
    assert pb_viewer.find_bar.isVisible() is True
    assert pb_viewer.find_bar.search_input.hasFocus() is True
    assert pb_viewer.find_bar.search_input.text() == first_line_word

    # Esc closes find bar cleanly WITHOUT clearing Playbook catalog filter
    win._handle_escape()
    qapp.processEvents()
    assert pb_viewer.find_bar.isVisible() is False
    assert pb_ws.search_input.text() == "DNS"

    # Zero widget reparenting
    assert win.mode_splitter.widget(0) is pb_ws
    assert win.mode_splitter.widget(1) is sc_ws


def test_ctrl_f_scripts_mode_expands_sidebar_and_focuses_script_search(
    qapp: QApplication,
    shell_window_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "sc_data"))
    win = shell_window_factory(initial_mode=MODE_SCRIPTS)
    win.show()
    qapp.processEvents()

    win.scripts_workspace.toggle_sidebar()
    qapp.processEvents()
    assert win.scripts_workspace.sidebar.isVisible() is False

    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()

    assert win.current_mode == MODE_SCRIPTS
    assert win.scripts_workspace.sidebar.isVisible() is True
    assert win.scripts_workspace.sidebar.search_input.hasFocus() is True


def test_ctrl_f_split_view_routes_by_focused_workspace_and_preserves_ctrl_k_and_ctrl_shift_f(
    qapp: QApplication,
    shell_window_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "split_data"))
    win = shell_window_factory(initial_mode=MODE_SPLIT)
    win.show()
    win.playbooks_workspace.navigate_to_playbook("net-001")
    qapp.processEvents()

    pb_ws = win.playbooks_workspace
    sc_ws = win.scripts_workspace
    pb_viewer = pb_ws.viewer
    console = sc_ws.console_view

    # Focus PlaybookViewer child target -> Ctrl+F opens PlaybookViewer PaneFindBar
    targets = pb_viewer.searchable_text_targets()
    assert len(targets) >= 1
    targets[0][0].setFocus()
    qapp.processEvents()

    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()
    assert win.current_mode == MODE_SPLIT
    assert pb_viewer.find_bar.isVisible() is True
    assert pb_viewer.find_bar.search_input.hasFocus() is True

    win._handle_escape()
    qapp.processEvents()
    assert pb_viewer.find_bar.isVisible() is False

    # Focus ScriptsWorkspaceWidget (Raw Console) -> Ctrl+F focuses Script Search Box
    console.setCurrentIndex(1)
    console.raw_console.setFocus()
    qapp.processEvents()

    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()
    assert sc_ws.sidebar.isVisible() is True
    assert sc_ws.sidebar.search_input.hasFocus() is True

    # Zero widget reparenting
    assert win.mode_splitter.widget(0) is pb_ws
    assert win.mode_splitter.widget(1) is sc_ws

    # Ctrl+K still focuses Playbook catalog search
    win.shortcuts["focus_playbook_search"].activated.emit()
    qapp.processEvents()
    assert win.current_mode == MODE_PLAYBOOKS
    assert pb_ws.search_input.hasFocus() is True

    # Ctrl+Shift+F still opens in-pane Find in Raw Console and Script Source
    win.set_mode(MODE_SCRIPTS)
    console.setCurrentIndex(1)
    console.raw_console.setPlainText("INFO: Test line")
    console.raw_console.setFocus()
    qapp.processEvents()
    win.shortcuts["pane_find"].activated.emit()
    qapp.processEvents()
    assert console.raw_find_bar.isVisible() is True
    win._handle_escape()
    qapp.processEvents()
    assert console.raw_find_bar.isVisible() is False

    console.setCurrentIndex(2)
    console.set_script_source("Write-Output 'Hello'")
    console.code_preview.setFocus()
    qapp.processEvents()
    win.shortcuts["pane_find"].activated.emit()
    qapp.processEvents()
    assert console.code_find_bar.isVisible() is True
    win._handle_escape()
    qapp.processEvents()
    assert console.code_find_bar.isVisible() is False
