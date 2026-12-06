"""Offscreen unit and integration tests for Neon FX, palettes, Split View scrollbars, and toggle persistence."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QPushButton, QVBoxLayout

from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.effects import install_button_fx
from guideit_master.ui.neon_fx import (
    PLAYBOOKS_PALETTE,
    SCRIPTS_PALETTE,
    SPLIT_SCROLL_PALETTE,
    AnimatedGradientLabel,
    NeonAnimatedScrollBar,
    NeonFxClock,
    NeonPanelFrame,
)
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT


def test_palettes_distinct_and_match_spec() -> None:
    assert PLAYBOOKS_PALETTE.border_stops[:3] == ("#00F5FF", "#3B82F6", "#8B5CF6")
    assert SCRIPTS_PALETTE.border_stops[:3] == ("#F59E0B", "#F43F5E", "#D946EF")
    assert SPLIT_SCROLL_PALETTE.border_stops[:3] == ("#00F5FF", "#6366F1", "#EC4899")
    assert len({PLAYBOOKS_PALETTE.name, SCRIPTS_PALETTE.name, SPLIT_SCROLL_PALETTE.name}) == 3


def test_clock_offscreen_and_env_disable(qapp, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.delenv("GUIDEIT_DISABLE_FX", raising=False)
    clock_offscreen = NeonFxClock()
    assert clock_offscreen.is_runtime_disabled is True
    assert clock_offscreen.enabled is False
    assert clock_offscreen.effective_mode == "off"
    assert clock_offscreen.intensity == 0.0
    assert clock_offscreen.is_running() is False

    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setenv("GUIDEIT_DISABLE_FX", "1")
    clock_env = NeonFxClock()
    assert clock_env.is_runtime_disabled is True
    assert clock_env.enabled is False
    assert clock_env.intensity == 0.0
    assert clock_env.is_running() is False


def test_clock_three_state_cycle_fps_and_pause_resume(qapp, monkeypatch) -> None:
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setenv("GUIDEIT_DISABLE_FX", "0")

    clock = NeonFxClock(initial_mode="full")
    emitted: list[str] = []
    clock.mode_changed.connect(emitted.append)

    assert clock.is_runtime_disabled is False
    assert clock.fx_mode == "full"
    assert clock.intensity == 1.0
    assert clock.is_running() is True
    assert clock._timer.interval() <= 34
    assert clock._speed == 0.008

    # full -> subtle
    assert clock.cycle_fx_mode() == "subtle"
    assert clock.fx_mode == "subtle"
    assert clock.intensity == 0.45
    assert clock.is_running() is True
    assert clock._timer.interval() == 50
    assert clock._speed == 0.004

    # subtle -> off (stops QTimer completely)
    assert clock.cycle_fx_mode() == "off"
    assert clock.fx_mode == "off"
    assert clock.intensity == 0.0
    assert clock._timer.isActive() is False
    assert clock.is_running() is False

    # Unpausing while off keeps timer stopped
    clock.set_paused(True)
    clock.set_paused(False)
    assert clock._timer.isActive() is False

    # off -> full
    assert clock.cycle_fx_mode() == "full"
    assert clock.fx_mode == "full"
    assert clock.intensity == 1.0
    assert clock.is_running() is True

    # Pause & resume in active mode
    clock.set_paused(True)
    assert clock.is_paused is True
    assert clock.is_running() is False
    clock.set_paused(False)
    assert clock.is_paused is False
    assert clock.is_running() is True

    assert emitted == ["subtle", "off", "full"]
    clock.set_paused(True)


def test_neon_widgets_paint_and_child_hover_tracking(qapp, monkeypatch) -> None:
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setenv("GUIDEIT_DISABLE_FX", "0")
    clock = NeonFxClock(initial_mode="full")

    panel = NeonPanelFrame(PLAYBOOKS_PALETTE, clock)
    panel.resize(260, 180)
    lay = QVBoxLayout(panel)
    lbl = AnimatedGradientLabel("Cyber Aurora Heading", PLAYBOOKS_PALETTE, clock, panel)
    lbl.setWordWrap(True)
    child_btn = QPushButton("Nested Control", panel)
    v_bar = NeonAnimatedScrollBar(Qt.Orientation.Vertical, SPLIT_SCROLL_PALETTE, clock, panel)
    h_bar = NeonAnimatedScrollBar(Qt.Orientation.Horizontal, SPLIT_SCROLL_PALETTE, clock, panel)
    lay.addWidget(lbl)
    lay.addWidget(child_btn)
    lay.addWidget(v_bar)
    lay.addWidget(h_bar)

    panel.show()
    qapp.processEvents()

    # Hover nested child button to exercise child-tracking spotlight via QApplication.sendEvent
    move_evt = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(12, 10),
        QPointF(panel.mapToGlobal(child_btn.pos()) + child_btn.rect().center()),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(child_btn, move_evt)
    assert panel._hovered is True

    v_bar.set_split_active(True)
    h_bar.set_split_active(True)
    assert v_bar.is_split_active is True
    assert h_bar.is_split_active is True

    for mode in ("full", "subtle", "off"):
        clock.set_fx_mode(mode)
        pixmap = panel.grab()
        assert not pixmap.isNull()

    clock.set_paused(True)
    panel.close()


def test_shell_window_top_bar_toggle_and_persistence(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    data_dir = tmp_path / "isolated_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("GUIDEIT_DISABLE_FX", "1")

    state_svc = UserStateService()
    win1 = shell_window_factory(user_state_service=state_svc)
    btn = win1.fx_mode_btn
    assert 28 <= btn.width() <= 32
    assert btn.text() == "✨"
    assert btn.toolTip() == "Neon FX: Full (click for Subtle)"

    # Click 1: full -> subtle
    btn.click()
    qapp.processEvents()
    assert btn.text() == "🌙"
    assert btn.toolTip() == "Neon FX: Subtle (click for Off)"
    assert win1.neon_clock.fx_mode == "subtle"

    state_file = data_dir / "user_state.json"
    assert state_file.is_file()
    saved_json = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_json["fx_mode"] == "subtle"

    # Re-instantiate under offscreen / GUIDEIT_DISABLE_FX=1: saved preference must load intact without overwrite
    state_svc2 = UserStateService()
    win2 = shell_window_factory(user_state_service=state_svc2)
    assert win2.neon_clock.fx_mode == "subtle"
    assert win2.neon_clock.effective_mode == "off"
    assert win2.fx_mode_btn.text() == "🌙"
    assert json.loads(state_file.read_text(encoding="utf-8"))["fx_mode"] == "subtle"

    # Click 2: subtle -> off
    win2.fx_mode_btn.click()
    qapp.processEvents()
    assert win2.fx_mode_btn.text() == "○"
    assert win2.fx_mode_btn.toolTip() == "Neon FX: Off (click for Full)"
    assert json.loads(state_file.read_text(encoding="utf-8"))["fx_mode"] == "off"

    # Click 3: off -> full
    win2.fx_mode_btn.click()
    qapp.processEvents()
    assert win2.fx_mode_btn.text() == "✨"
    assert win2.fx_mode_btn.toolTip() == "Neon FX: Full (click for Subtle)"
    assert json.loads(state_file.read_text(encoding="utf-8"))["fx_mode"] == "full"


def test_split_view_scrollbars_and_workspace_palettes(shell_window_factory, qapp) -> None:
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS)
    pb = win.playbooks_workspace
    sc = win.scripts_workspace

    # Playbooks uses Cyber Aurora palette
    assert pb.filter_sidebar.neon_palette == PLAYBOOKS_PALETTE
    assert pb.results_list.neon_palette == PLAYBOOKS_PALETTE
    assert pb.viewer.neon_palette == PLAYBOOKS_PALETTE

    # Scripts uses Plasma Volt palette
    assert sc.sidebar.neon_palette == SCRIPTS_PALETTE
    assert sc.catalog_view.neon_palette == SCRIPTS_PALETTE
    assert sc.inspector_frame.neon_palette == SCRIPTS_PALETTE

    # Left pane scrollbars: H & V on domain_tree, results_widget, and viewer scroll_area
    left_scrollbars = [
        pb.filter_sidebar.domain_tree.verticalScrollBar(),
        pb.filter_sidebar.domain_tree.horizontalScrollBar(),
        pb.results_list.results_widget.verticalScrollBar(),
        pb.results_list.results_widget.horizontalScrollBar(),
        pb.viewer.scroll_area.verticalScrollBar(),
        pb.viewer.scroll_area.horizontalScrollBar(),
    ]
    assert len(left_scrollbars) == 6
    for sb in left_scrollbars:
        assert isinstance(sb, NeonAnimatedScrollBar)
        assert sb.neon_palette == SPLIT_SCROLL_PALETTE
        assert sb.is_split_active is False

    # Enter Split View (Alt+3): toggles set_split_active(True) without reparenting
    win.set_mode(MODE_SPLIT)
    qapp.processEvents()
    assert pb.parentWidget() is win.mode_splitter
    assert sc.parentWidget() is win.mode_splitter
    assert all(sb.is_split_active for sb in left_scrollbars)

    # Leave Split View -> set_split_active(False)
    win.set_mode(MODE_SCRIPTS)
    qapp.processEvents()
    assert not any(sb.is_split_active for sb in left_scrollbars)


def test_playbook_viewer_related_and_back_click_with_button_fx_and_live_clock(
    shell_window_factory, tmp_path: Path, monkeypatch, qapp
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.setenv("GUIDEIT_DISABLE_FX", "0")

    install_button_fx(qapp)
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS)
    win.show()
    qapp.processEvents()

    pb = win.playbooks_workspace
    pb.navigate_to_playbook("id-005")
    qapp.processEvents()
    assert pb.viewer.current_playbook_id == "id-005"

    # Click related playbook pill while ButtonFx + live NeonFxClock are active
    rel_btn = pb.viewer.related_buttons["srv-012"]
    c1 = QPointF(rel_btn.rect().center())
    g1 = QPointF(rel_btn.mapToGlobal(rel_btn.rect().center()))
    qapp.sendEvent(rel_btn, QEnterEvent(c1, c1, g1))
    qapp.sendEvent(
        rel_btn,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            c1,
            g1,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    qapp.sendEvent(
        rel_btn,
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            c1,
            g1,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    win.neon_clock._advance()
    qapp.processEvents()
    assert pb.viewer.current_playbook_id == "srv-012"

    # Click Back button while ButtonFx + live NeonFxClock are active
    back_btn = pb.viewer.back_button
    assert back_btn is not None and back_btn.isEnabled()
    c2 = QPointF(back_btn.rect().center())
    g2 = QPointF(back_btn.mapToGlobal(back_btn.rect().center()))
    qapp.sendEvent(back_btn, QEnterEvent(c2, c2, g2))
    qapp.sendEvent(
        back_btn,
        QMouseEvent(
            QEvent.Type.MouseButtonPress,
            c2,
            g2,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    qapp.sendEvent(
        back_btn,
        QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            c2,
            g2,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    win.neon_clock._advance()
    qapp.processEvents()
    assert pb.viewer.current_playbook_id == "id-005"
    win.neon_clock.set_paused(True)
