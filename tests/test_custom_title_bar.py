"""Offscreen unit and integration tests for frameless Cyber-Aurora CustomTitleBar."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMenuBar

from guideit_master.ui.custom_title_bar import CustomTitleBar
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT


def test_frameless_flags_and_no_menu_bar(shell_window_factory, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    win = shell_window_factory()
    flags = win.windowFlags()
    assert bool(flags & Qt.WindowType.FramelessWindowHint) is True

    # Ensure zero visible QMenuBar
    for mb in win.findChildren(QMenuBar):
        assert not mb.isVisible()
    assert win.centralWidget().layout().indexOf(win.title_bar) == 0


def test_custom_title_bar_three_zone_layout_and_mode_sync(
    shell_window_factory, tmp_path: Path, monkeypatch, qapp
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    win = shell_window_factory(initial_mode=MODE_SCRIPTS)
    win.show()
    qapp.processEvents()

    bar = win.title_bar
    assert isinstance(bar, CustomTitleBar)
    assert 32 <= bar.height() <= 40

    # Left zone: transparent brand + compact mode buttons
    assert bar.brand_label.text() == "🛡️ GuideIT Master"
    assert bar.brand_label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents) is True
    assert bar.btn_mode_playbooks.text() == "📖"
    assert bar.btn_mode_scripts.text() == "⚡"
    assert bar.btn_mode_split.text() == "◫"
    assert bar.btn_mode_scripts.isChecked() is True

    # Mode buttons stay synchronized without reparenting workspaces
    win.set_mode(MODE_PLAYBOOKS)
    qapp.processEvents()
    assert bar.btn_mode_playbooks.isChecked() is True
    assert win.playbooks_workspace.parentWidget() is win.mode_splitter
    assert win.scripts_workspace.parentWidget() is win.mode_splitter

    bar.btn_mode_split.click()
    qapp.processEvents()
    assert win.current_mode == MODE_SPLIT
    assert bar.btn_mode_split.isChecked() is True
    assert win.playbooks_workspace.parentWidget() is win.mode_splitter
    assert win.scripts_workspace.parentWidget() is win.mode_splitter

    # Center zone: protected expanding drag spacer (>= 60px)
    assert bar.drag_spacer.minimumWidth() >= 60

    # Right zone: emoji-only window controls + tooltips
    assert bar.btn_minimize.text() == "➖"
    assert bar.btn_maximize.text() in ("⬜", "❐")
    assert bar.btn_close.text() == "❌"
    assert bar.btn_minimize.toolTip()
    assert bar.btn_maximize.toolTip()
    assert bar.btn_close.toolTip()

    bar.set_maximized(True)
    assert bar.btn_maximize.text() == "❐"
    assert bar.btn_maximize.toolTip() == "Restore"
    bar.set_maximized(False)
    assert bar.btn_maximize.text() == "⬜"
    assert bar.btn_maximize.toolTip() == "Maximize"


def test_title_bar_drag_and_double_click_maximize(
    shell_window_factory, tmp_path: Path, monkeypatch, qapp
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    win = shell_window_factory()
    win.show()
    qapp.processEvents()

    bar = win.title_bar
    mock_handle = MagicMock()
    mock_handle.startSystemMove.return_value = True
    monkeypatch.setattr(win, "windowHandle", lambda: mock_handle)

    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(20, 10),
        QPointF(bar.drag_spacer.mapToGlobal(QPoint(20, 10))),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.drag_spacer.mousePressEvent(press)
    mock_handle.startSystemMove.assert_called_once()

    was_max = win.isMaximized()
    dbl = QMouseEvent(
        QEvent.Type.MouseButtonDblClick,
        QPointF(20, 10),
        QPointF(bar.drag_spacer.mapToGlobal(QPoint(20, 10))),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    bar.drag_spacer.mouseDoubleClickEvent(dbl)
    qapp.processEvents()
    assert win.isMaximized() is (not was_max)


def test_close_button_tray_minimize_and_shell_controls_intact(
    shell_window_factory, tmp_path: Path, monkeypatch, qapp
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    win = shell_window_factory()
    win.show()
    qapp.processEvents()

    # Simulate visible system tray icon so closeEvent hides to tray instead of quitting
    fake_tray = MagicMock()
    fake_tray.isVisible.return_value = True
    fake_tray.supportsMessages.return_value = False
    win.tray_icon = fake_tray

    win.title_bar.btn_close.click()
    qapp.processEvents()
    assert win.isHidden() is True
    assert win.hotkey_manager is not None
    assert hasattr(win, "opacity_slider")
    assert win.opacity_slider.minimum() == 60
    assert win.opacity_slider.maximum() == 100
    assert hasattr(win, "omnibox_input")
    assert hasattr(win, "btn_useful_tools")


def test_edge_resize_hit_testing_and_screen_clamping(
    shell_window_factory, tmp_path: Path, monkeypatch, qapp
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    win = shell_window_factory()
    win.showNormal()
    win.resize(900, 650)
    qapp.processEvents()

    w, h = win.width(), win.height()
    assert win._hit_test_resize_edges(QPoint(2, h // 2)) == Qt.Edge.LeftEdge
    assert win._hit_test_resize_edges(QPoint(w - 2, h // 2)) == Qt.Edge.RightEdge
    assert win._hit_test_resize_edges(QPoint(w // 2, 2)) == Qt.Edge.TopEdge
    assert win._hit_test_resize_edges(QPoint(w // 2, h - 2)) == Qt.Edge.BottomEdge
    assert win._hit_test_resize_edges(QPoint(2, 2)) == (Qt.Edge.LeftEdge | Qt.Edge.TopEdge)
    assert win._hit_test_resize_edges(QPoint(w - 2, h - 2)) == (
        Qt.Edge.RightEdge | Qt.Edge.BottomEdge
    )
    assert win._hit_test_resize_edges(QPoint(w // 2, h // 2)) == Qt.Edge(0)

    # Clamping bounds oversized window to primary screen availableGeometry
    screen = win.screen() or QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        win.setGeometry(avail.left() - 200, avail.top() - 100, avail.width() + 500, avail.height() + 400)
        win._clamp_to_available_geometry()
        assert win.width() <= avail.width()
        assert win.height() <= avail.height()
        assert win.x() >= avail.left()
        assert win.y() >= avail.top()
