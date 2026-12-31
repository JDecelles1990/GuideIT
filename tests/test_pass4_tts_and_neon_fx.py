"""Pass 4 pytest suite: Offline TTS Playbook Reader, IridescentGlassMenu & Backdrop Ripples."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from guideit_master.core.neon_fx_engine import (
    GlassMenuFxState,
    append_or_upgrade_ripple,
    compute_ripple_dirty_rect,
    prune_expired_ripples,
)
from guideit_master.core.tts_reader_state import (
    TTS_SPEED_STEPS,
    TtsLanguage,
    TtsPositionMemory,
    build_speakable_text_map,
    detect_preferred_tts_language,
    next_speed_multiplier,
    rate_multiplier_to_qt_rate,
)
from guideit_master.services.ollama_service import SCOPE_PLAYBOOK_DOC
from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SPLIT
from guideit_master.ui.widgets.neon_fx_widgets import (
    IridescentGlassMenu,
    is_glass_context_menu_enabled,
    set_glass_context_menu_enabled,
)
from guideit_master.ui.widgets.tts_playbook_reader import TtsBackend

REPO_ROOT = Path(__file__).resolve().parents[1]


class FakeTtsBackend(TtsBackend):
    """Deterministic offline TTS backend requiring zero audio hardware."""

    def __init__(self, *, available: bool = True) -> None:
        super().__init__()
        self.available = available
        self.spoken_texts: list[str] = []
        self.languages: list[TtsLanguage] = []
        self.rates: list[float] = []
        self.paused = False
        self.stopped = False

    def is_available(self) -> bool:
        return self.available

    def speak(self, text: str, *, language: TtsLanguage, rate_multiplier: float) -> bool:
        if not self.available:
            return False
        self.spoken_texts.append(text)
        self.languages.append(language)
        self.rates.append(rate_multiplier)
        self.paused = False
        self.stopped = False
        return True

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def stop(self) -> None:
        self.stopped = True

    def set_rate_multiplier(self, rate_multiplier: float) -> None:
        self.rates.append(rate_multiplier)

    def set_language(self, language: TtsLanguage) -> None:
        self.languages.append(language)

    def emit_word(self, start: int, length: int) -> None:
        self.word_spoken.emit(start, length)


# ---------------------------------------------------------------------------
# 1. Pure Core Tests (tts_reader_state.py & neon_fx_engine.py)
# ---------------------------------------------------------------------------


def test_tts_speakable_map_position_memory_speed_and_language_detect() -> None:
    raw = "Hello \ufffcworld\u2029Second line"
    smap = build_speakable_text_map(raw, start_doc_offset=0)
    assert "\ufffc" not in smap.speakable_text
    assert "\u2029" not in smap.speakable_text
    assert smap.speakable_text == "Hello world\nSecond line"

    # Word "world" starts at index 6 in speakable_text, maps to doc offset 7..12 past \ufffc
    mapped = smap.map_speakable_span(6, 5)
    assert mapped == (7, 12)
    assert raw[mapped[0] : mapped[1]] == "world"

    # Position memory per playbook_id
    mem = TtsPositionMemory()
    assert mem.has_resume_position("id-001") is False
    mem.save("id-001", 42, 200, "fr")
    assert mem.has_resume_position("id-001") is True
    assert mem.get("id-001").language == "fr"
    mem.clear("id-001")
    assert mem.has_resume_position("id-001") is False

    # Speed presets map cleanly into [-1.0, 1.0]
    assert TTS_SPEED_STEPS == (0.85, 1.0, 1.15, 1.25, 1.5)
    assert next_speed_multiplier(1.0) == 1.15
    assert next_speed_multiplier(1.5) == 0.85
    for step in TTS_SPEED_STEPS:
        qt_rate = rate_multiplier_to_qt_rate(step)
        assert -1.0 <= qt_rate <= 1.0

    # Bilingual auto-language detection
    assert (
        detect_preferred_tts_language(
            "Veuillez vérifier le compte utilisateur et le réseau pour ce billet."
        )
        == "fr"
    )
    assert (
        detect_preferred_tts_language(
            "Please check the user account status and verify network connectivity."
        )
        == "en"
    )


def test_neon_fx_engine_ripples_dedup_dirty_rect_and_menu_state() -> None:
    ripples = append_or_upgrade_ripple([], 120.0, 140.0, "left", now_ms=1000)
    assert len(ripples) == 1
    assert ripples[0].kind == "left"
    assert ripples[0].ring_count == 3

    # Rapid double-click within 280ms & 16px upgrades left -> double burst
    ripples = append_or_upgrade_ripple(ripples, 126.0, 144.0, "double", now_ms=1120)
    assert len(ripples) == 1
    assert ripples[0].kind == "double"
    assert ripples[0].ring_count == 4

    # Dirty rect has positive bounds
    x, y, w, h = compute_ripple_dirty_rect(ripples[0], margin=12)
    assert w > 0 and h > 0
    assert x < 126.0 < x + w
    assert y < 144.0 < y + h

    # Pruning after duration empties list
    assert prune_expired_ripples(ripples, now_ms=2000) == []

    # Right click accent wave
    right_waves = append_or_upgrade_ripple([], 50.0, 50.0, "right", now_ms=100)
    assert right_waves[0].ring_count == 2

    # Glass menu FX state phase wraps cleanly
    fx = GlassMenuFxState(phase=355.0)
    new_phase = fx.advance(200.0)
    assert 0.0 <= new_phase < 360.0
    (ax, ay), (bx, by) = fx.orb_positions()
    assert 0.0 <= ax <= 1.0 and 0.0 <= ay <= 1.0
    assert 0.0 <= bx <= 1.0 and 0.0 <= by <= 1.0


# ---------------------------------------------------------------------------
# 2. Mocked TTS, ExtraSelection Layering & Link Safety Qt Tests
# ---------------------------------------------------------------------------


def test_tts_reader_pill_extra_selection_resume_and_ctrl_click_link_safety(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_dir = tmp_path / "isolated_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(isolated_dir))
    state_path = isolated_dir / "user_state.json"

    fake_tts = FakeTtsBackend(available=True)
    state = UserStateService(state_path=state_path)
    win = shell_window_factory(
        initial_mode=MODE_PLAYBOOKS,
        user_state_service=state,
        tts_backend=fake_tts,
    )
    win.show()
    pb = win.playbooks_workspace
    sc = win.scripts_workspace
    viewer = pb.viewer
    tts = win.tts_controller

    pb.navigate_to_playbook("net-001")
    qapp.processEvents()
    html_before = viewer.prose_widgets[0].toHtml()

    # Open Pass 1 PaneFindBar highlight first so we prove TTS doesn't wipe it
    find_bar = win.open_active_pane_find()
    assert find_bar is viewer.find_bar
    find_bar.search_input.setText("DNS")
    qapp.processEvents()
    assert find_bar.total_matches >= 1

    # Start reading via Playbook header 🔊 button
    assert viewer.tts_read_button is not None
    viewer.tts_read_button.click()
    qapp.processEvents()
    assert tts.state == "playing"
    assert tts.pill.isVisible() is True

    # Simulate spoken word inside first prose target
    first_widget, first_ctrl = viewer.searchable_text_targets()[0]
    first_find_count = len(first_ctrl.find_spans)
    fake_tts.emit_word(0, 5)
    qapp.processEvents()
    assert first_ctrl.tts_span is not None
    assert first_ctrl.tts_paused is False
    # Pass 1 Find highlights preserved alongside TTS active-word highlight
    assert len(first_ctrl.find_spans) == first_find_count
    # Document HTML never mutated
    assert viewer.prose_widgets[0].toHtml() == html_before

    # Pause / Resume toggle
    tts.pill.play_pause_btn.click()
    assert tts.state == "paused"
    assert first_ctrl.tts_paused is True
    assert tts.pill.play_pause_btn.text() == "▶"

    tts.pill.play_pause_btn.click()
    assert tts.state == "playing"
    assert first_ctrl.tts_paused is False

    # Speed cycle persists under GUIDEIT_DATA_DIR
    tts.pill.speed_btn.click()
    assert tts.speed_multiplier == 1.15
    assert UserStateService(state_path=state_path).get_tts_speed_multiplier() == 1.15

    # Toggle EN/FR voice language
    prev_lang = tts.language
    tts.pill.lang_btn.click()
    assert tts.language != prev_lang

    # Switch playbook -> position memory preserves Resume Reading Playbook
    fake_tts.emit_word(12, 6)
    pb.navigate_to_playbook("prt-001")
    qapp.processEvents()
    assert tts.has_resume_position("net-001") is True

    # Switch back in Split View (Alt+3) without reparenting
    win.set_mode(MODE_SPLIT)
    pb.navigate_to_playbook("net-001")
    qapp.processEvents()
    assert win.mode_splitter.widget(0) is pb
    assert win.mode_splitter.widget(1) is sc
    menu = win.ollama_controller.build_context_menu(SCOPE_PLAYBOOK_DOC, viewer.prose_widgets[0])
    assert any("Resume Reading Playbook" in a.text() for a in menu.actions())

    # Ctrl+Click on a psstore:// link yields strictly to script link handling
    link_browser = next(
        (b for b in viewer.prose_widgets if "psstore://" in b.toHtml()),
        None,
    )
    if link_browser is not None:
        anchor_hits: list[str] = []
        tts_hits: list[int] = []
        link_browser.anchorClicked.connect(lambda u: anchor_hits.append(u.toString()))
        link_browser.ctrl_word_clicked.connect(lambda _w, off: tts_hits.append(off))
        monkeypatch.setattr(link_browser, "anchorAt", lambda _p: "psstore://02_Network/Test-PortConnectivity.ps1")
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(10.0, 10.0),
            QPointF(10.0, 10.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.ControlModifier,
        )
        link_browser.mousePressEvent(ev)
        assert anchor_hits == ["psstore://02_Network/Test-PortConnectivity.ps1"]
        assert tts_hits == []

    # Stop button hides pill and clears TTS highlight
    tts.stop()
    assert tts.state == "idle"
    assert tts.pill.isVisible() is False


# ---------------------------------------------------------------------------
# 3. Neon FX Zero-Idle-CPU & Live-Toggle Qt Tests
# ---------------------------------------------------------------------------


def test_iridescent_glass_menu_submenu_inheritance_and_zero_idle_timer(
    qapp: QApplication,
) -> None:
    set_glass_context_menu_enabled(True)
    menu = IridescentGlassMenu("Root", glass_enabled=True, allow_offscreen_timer=True)
    menu.addAction("Action 1")
    sub = menu.addMenu("Submenu")
    assert isinstance(sub, IridescentGlassMenu)
    assert sub.glass_enabled is True
    assert menu.animation_timer.isActive() is False

    menu.show()
    qapp.processEvents()
    assert menu.animation_timer.isActive() is True

    menu.hide()
    qapp.processEvents()
    assert menu.animation_timer.isActive() is False
    menu.deleteLater()


def test_backdrop_ripple_overlay_timer_lifecycle_and_live_fx_toggles(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_dir = tmp_path / "isolated_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(isolated_dir))
    state_path = isolated_dir / "user_state.json"

    state = UserStateService(state_path=state_path)
    win = shell_window_factory(user_state_service=state)
    overlay = win.ripple_overlay

    # Idle initially: 0% CPU timer stopped
    assert overlay.animation_timer.isActive() is False

    # Force left click + rapid double click under offscreen
    overlay.trigger_ripple(100, 100, "left", now_ms=100, force=True)
    assert overlay.animation_timer.isActive() is True
    overlay.trigger_ripple(105, 102, "double", now_ms=220, force=True)
    assert len(overlay.active_ripples) == 1
    assert overlay.active_ripples[0].kind == "double"

    # Tick past expiration -> timer stops immediately
    overlay._on_tick(now_ms=2000)
    assert overlay.active_ripples == ()
    assert overlay.animation_timer.isActive() is False

    # Live FX toggles persist under GUIDEIT_DATA_DIR with zero restart
    win.set_fx_glass_context_menu_enabled(False)
    win.set_fx_backdrop_ripple_enabled(False)
    assert is_glass_context_menu_enabled() is False
    assert overlay.enabled is False
    assert overlay.trigger_ripple(50, 50, "left", now_ms=3000, force=True) == []

    reloaded = UserStateService(state_path=state_path)
    assert reloaded.get_fx_glass_context_menu_enabled() is False
    assert reloaded.get_fx_backdrop_ripple_enabled() is False

    # Restore default for subsequent tests in same process
    set_glass_context_menu_enabled(True)


# ---------------------------------------------------------------------------
# 4. Strict Decoupling & Zero-Blur AST Audit
# ---------------------------------------------------------------------------


def test_pass4_ast_isolation_zero_blur_and_no_sibling_coupling() -> None:
    pure_files = [
        REPO_ROOT / "src" / "guideit_master" / "core" / "tts_reader_state.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "neon_fx_engine.py",
    ]
    checked_files = [
        *pure_files,
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "tts_playbook_reader.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "neon_fx_widgets.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "pane_power_tools.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "synonyms_popup.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "ollama_context_menu.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "playbook_viewer.py",
        REPO_ROOT / "src" / "guideit_master" / "services" / "user_state_service.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
    ]

    forbidden_tokens = (
        "T-Notes",
        "techpad.db",
        r"C:\Dev\T-Notes",
        "QGraphicsBlurEffect",
        "_MEIPASS",
    )
    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token '{token}' found in {path}"

    for pure_path in pure_files:
        tree = ast.parse(pure_path.read_text(encoding="utf-8"), filename=str(pure_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            else:
                continue
            for mod in mods:
                assert not mod.startswith("PySide6"), f"PySide6 imported in {pure_path}"
                assert mod.split(".")[0] != "sqlite3", f"sqlite3 imported in {pure_path}"
