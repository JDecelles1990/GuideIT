"""Offline bilingual (EN/FR) TTS Playbook Reader controller and FloatingTtsPill."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from guideit_master.core.tts_reader_state import (
    SpeakableMap,
    TtsLanguage,
    TtsPlaybackState,
    TtsPositionMemory,
    build_speakable_text_map,
    compute_progress_percent,
    detect_preferred_tts_language,
    format_speed_label,
    next_speed_multiplier,
    normalize_speed_multiplier,
    rate_multiplier_to_qt_rate,
)
from guideit_master.ui.widgets.pane_power_tools import PaneHighlightController, TextPaneWidget


class TtsBackend(QObject):
    """Minimal injectable TTS backend contract for offline testing and QtTextToSpeech."""

    word_spoken = Signal(int, int)  # (start_in_spoken_text, length)
    state_changed = Signal(str)     # "idle" | "playing" | "paused"

    def is_available(self) -> bool:
        return False

    def speak(self, text: str, *, language: TtsLanguage, rate_multiplier: float) -> bool:
        return False

    def pause(self) -> None:
        return None

    def resume(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def set_rate_multiplier(self, rate_multiplier: float) -> None:
        return None

    def set_language(self, language: TtsLanguage) -> None:
        return None


class QtTextToSpeechBackend(TtsBackend):
    """Lazy wrapper around PySide6.QtTextToSpeech with EN/FR voice auto-selection."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine: Any = None
        self._available: bool | None = None
        self._current_lang: TtsLanguage = "en"
        self._current_rate: float = 1.0

    def _ensure_engine(self) -> bool:
        if self._available is not None:
            return self._available
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except Exception:
            self._available = False
            return False

        try:
            engine = QTextToSpeech(self)
            state_enum = QTextToSpeech.State
            if engine.state() == state_enum.Error:
                self._available = False
                return False
            self._engine = engine
            self._available = True
            if hasattr(engine, "sayingWord"):
                engine.sayingWord.connect(
                    lambda _word, _id, start, length: self.word_spoken.emit(int(start), int(length))
                )
            engine.stateChanged.connect(self._on_qt_state_changed)
            self._apply_voice(self._current_lang)
            engine.setRate(rate_multiplier_to_qt_rate(self._current_rate))
            return True
        except Exception:
            self._available = False
            return False

    def _on_qt_state_changed(self, state: Any) -> None:
        try:
            from PySide6.QtTextToSpeech import QTextToSpeech
        except Exception:
            return
        if state == QTextToSpeech.State.Speaking:
            self.state_changed.emit("playing")
        elif state == QTextToSpeech.State.Paused:
            self.state_changed.emit("paused")
        elif state == QTextToSpeech.State.Ready:
            self.state_changed.emit("idle")

    def _apply_voice(self, language: TtsLanguage) -> None:
        if self._engine is None:
            return
        try:
            from PySide6.QtCore import QLocale

            preferred_locales = (
                (QLocale.Language.French, QLocale.Country.Canada),
                (QLocale.Language.French, QLocale.Country.France),
            ) if language == "fr" else (
                (QLocale.Language.English, QLocale.Country.Canada),
                (QLocale.Language.English, QLocale.Country.UnitedStates),
            )

            voices = self._engine.availableVoices()
            selected = None
            for lang, country in preferred_locales:
                for voice in voices:
                    loc = voice.locale()
                    if loc.language() == lang and loc.country() == country:
                        selected = voice
                        break
                if selected is not None:
                    break
            if selected is None:
                target_lang = preferred_locales[0][0]
                for voice in voices:
                    if voice.locale().language() == target_lang:
                        selected = voice
                        break
            if selected is not None:
                self._engine.setVoice(selected)
        except Exception:
            pass

    def is_available(self) -> bool:
        return self._ensure_engine()

    def set_language(self, language: TtsLanguage) -> None:
        self._current_lang = language
        if self._engine is not None:
            self._apply_voice(language)

    def set_rate_multiplier(self, rate_multiplier: float) -> None:
        self._current_rate = normalize_speed_multiplier(rate_multiplier)
        if self._engine is not None:
            try:
                self._engine.setRate(rate_multiplier_to_qt_rate(self._current_rate))
            except Exception:
                pass

    def speak(self, text: str, *, language: TtsLanguage, rate_multiplier: float) -> bool:
        if not self._ensure_engine():
            return False
        self.set_language(language)
        self.set_rate_multiplier(rate_multiplier)
        try:
            self._engine.say(text)
            return True
        except Exception:
            return False

    def pause(self) -> None:
        if self._engine is not None:
            try:
                self._engine.pause()
            except Exception:
                pass

    def resume(self) -> None:
        if self._engine is not None:
            try:
                self._engine.resume()
            except Exception:
                pass

    def stop(self) -> None:
        if self._engine is not None:
            try:
                self._engine.stop()
            except Exception:
                pass


class FloatingTtsPill(QFrame):
    """Compact cyber-aurora floating TTS control pill anchored inside PlaybookViewer."""

    play_pause_clicked = Signal()
    stop_clicked = Signal()
    speed_clicked = Signal()
    language_clicked = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("FloatingTtsPill")
        self.setStyleSheet(
            """
            QFrame#FloatingTtsPill {
                background-color: rgba(11, 16, 32, 236);
                border: 1px solid #00f0ff;
                border-radius: 16px;
            }
            QPushButton#TtsPillBtn {
                background-color: rgba(30, 41, 59, 0.78);
                color: #e2e8f0;
                border: 1px solid rgba(148, 163, 184, 0.28);
                border-radius: 10px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton#TtsPillBtn:hover {
                border-color: #00f0ff;
                color: #ffffff;
            }
            QLabel#TtsPillProgress {
                color: #67e8f9;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 11px;
                font-weight: 700;
                background: transparent;
                padding: 0px 4px;
            }
            """
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)

        self.play_pause_btn = QPushButton("⏸", self)
        self.play_pause_btn.setObjectName("TtsPillBtn")
        self.play_pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_pause_btn.setToolTip("Play / Pause TTS reader")
        self.play_pause_btn.setFixedWidth(30)
        self.play_pause_btn.clicked.connect(self.play_pause_clicked.emit)
        lay.addWidget(self.play_pause_btn)

        self.progress_label = QLabel("0%", self)
        self.progress_label.setObjectName("TtsPillProgress")
        self.progress_label.setMinimumWidth(34)
        self.progress_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.progress_label)

        self.speed_btn = QPushButton("1.0x", self)
        self.speed_btn.setObjectName("TtsPillBtn")
        self.speed_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.speed_btn.setToolTip("Cycle TTS speed (0.85x · 1.0x · 1.15x · 1.25x · 1.5x)")
        self.speed_btn.clicked.connect(self.speed_clicked.emit)
        lay.addWidget(self.speed_btn)

        self.lang_btn = QPushButton("EN", self)
        self.lang_btn.setObjectName("TtsPillBtn")
        self.lang_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lang_btn.setToolTip("Switch offline TTS voice language (EN / FR)")
        self.lang_btn.clicked.connect(self.language_clicked.emit)
        lay.addWidget(self.lang_btn)

        self.stop_btn = QPushButton("⏹", self)
        self.stop_btn.setObjectName("TtsPillBtn")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setToolTip("Stop TTS reader")
        self.stop_btn.setFixedWidth(28)
        self.stop_btn.clicked.connect(self.stop_clicked.emit)
        lay.addWidget(self.stop_btn)

        self.adjustSize()
        self.setVisible(False)

    def update_state(
        self,
        *,
        state: TtsPlaybackState,
        progress_percent: int,
        speed_multiplier: float,
        language: TtsLanguage,
    ) -> None:
        self.play_pause_btn.setText("▶" if state == "paused" else "⏸")
        self.progress_label.setText(f"{max(0, min(100, int(progress_percent)))}%")
        self.speed_btn.setText(format_speed_label(speed_multiplier))
        self.lang_btn.setText(language.upper())
        border_col = "#a855f7" if state == "paused" else "#00f0ff"
        self.setStyleSheet(
            f"""
            QFrame#FloatingTtsPill {{
                background-color: rgba(11, 16, 32, 236);
                border: 1px solid {border_col};
                border-radius: 16px;
            }}
            QPushButton#TtsPillBtn {{
                background-color: rgba(30, 41, 59, 0.78);
                color: #e2e8f0;
                border: 1px solid rgba(148, 163, 184, 0.28);
                border-radius: 10px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: 700;
            }}
            QPushButton#TtsPillBtn:hover {{
                border-color: {border_col};
                color: #ffffff;
            }}
            QLabel#TtsPillProgress {{
                color: #67e8f9;
                font-family: "Cascadia Mono", "Consolas", monospace;
                font-size: 11px;
                font-weight: 700;
                background: transparent;
                padding: 0px 4px;
            }}
            """
        )
        self.adjustSize()
        self.reposition_in_parent()

    def reposition_in_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        margin_x = 16
        margin_y = 14
        x = max(8, parent.width() - self.width() - margin_x)
        y = max(8, parent.height() - self.height() - margin_y)
        self.move(x, y)
        self.raise_()


class PlaybookTtsController(QObject):
    """Coordinates offline TTS playback, ExtraSelection word highlights, and FloatingTtsPill."""

    status_message_requested = Signal(str, int)

    def __init__(
        self,
        viewer: QWidget,
        *,
        backend: TtsBackend | None = None,
        initial_speed: float = 1.0,
        on_speed_changed: Callable[[float], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._viewer = viewer
        self._backend: TtsBackend = (
            backend if backend is not None else QtTextToSpeechBackend(parent=self)
        )
        self._on_speed_changed = on_speed_changed
        self._speed_multiplier = normalize_speed_multiplier(initial_speed)
        self._language: TtsLanguage = "en"
        self._state: TtsPlaybackState = "idle"
        self._active_playbook_id: str | None = None
        self._selection_mode = False
        self._segments: list[tuple[int, int, TextPaneWidget, PaneHighlightController]] = []
        self._full_text = ""
        self._speak_map: SpeakableMap | None = None
        self._last_doc_offset = 0
        self._last_word_span: tuple[int, int] | None = None

        self.position_memory = TtsPositionMemory()
        self.pill = FloatingTtsPill(parent=viewer)
        if hasattr(viewer, "attach_tts_pill"):
            viewer.attach_tts_pill(self.pill)

        self.pill.play_pause_clicked.connect(self.toggle_play_pause)
        self.pill.stop_clicked.connect(self.stop)
        self.pill.speed_clicked.connect(self.cycle_speed)
        self.pill.language_clicked.connect(self.toggle_language)

        self._backend.word_spoken.connect(self._on_word_spoken)
        self._backend.state_changed.connect(self._on_backend_state_changed)

        pb_changed = getattr(viewer, "playbook_changed", None)
        if pb_changed is not None:
            pb_changed.connect(self._on_playbook_changed)

    @property
    def state(self) -> TtsPlaybackState:
        return self._state

    @property
    def language(self) -> TtsLanguage:
        return self._language

    @property
    def speed_multiplier(self) -> float:
        return self._speed_multiplier

    def _current_playbook_id(self) -> str:
        return str(getattr(self._viewer, "current_playbook_id", "") or "")

    def has_resume_position(self, playbook_id: str | None = None) -> bool:
        pid = playbook_id if playbook_id is not None else self._current_playbook_id()
        return self.position_memory.has_resume_position(pid)

    def _build_document_projection(
        self,
    ) -> tuple[str, list[tuple[int, int, TextPaneWidget, PaneHighlightController]]]:
        targets = getattr(self._viewer, "searchable_text_targets", lambda: [])()
        parts: list[str] = []
        segments: list[tuple[int, int, TextPaneWidget, PaneHighlightController]] = []
        cursor = 0
        for widget, controller in targets:
            txt = widget.toPlainText()
            if not txt:
                continue
            if parts:
                parts.append("\n")
                cursor += 1
            start = cursor
            end = cursor + len(txt)
            parts.append(txt)
            segments.append((start, end, widget, controller))
            cursor = end
        return "".join(parts), segments

    def _clear_all_tts_highlights(self) -> None:
        for _s, _e, _widget, controller in self._segments:
            try:
                controller.clear_tts_highlight()
            except RuntimeError:
                pass
        targets = getattr(self._viewer, "searchable_text_targets", lambda: [])()
        for _widget, controller in targets:
            try:
                controller.clear_tts_highlight()
            except RuntimeError:
                pass

    def _apply_doc_word_highlight(self, doc_start: int, doc_end: int, *, paused: bool) -> None:
        for seg_start, seg_end, widget, controller in self._segments:
            if doc_start >= seg_start and doc_start < seg_end:
                local_start = doc_start - seg_start
                local_end = min(seg_end - seg_start, doc_end - seg_start)
                try:
                    controller.set_tts_highlight(local_start, local_end, paused=paused)
                    self._ensure_word_visible(widget, local_start)
                except RuntimeError:
                    pass
            else:
                try:
                    controller.clear_tts_highlight()
                except RuntimeError:
                    pass

    def _ensure_word_visible(self, widget: TextPaneWidget, local_offset: int) -> None:
        scroll_area = getattr(self._viewer, "scroll_area", None)
        if scroll_area is None:
            return
        cur = widget.textCursor()
        cur.setPosition(max(0, local_offset))
        rect = widget.cursorRect(cur)
        top_in_vp = widget.mapTo(scroll_area.viewport(), rect.topLeft())
        vp_h = scroll_area.viewport().height()
        if top_in_vp.y() < 8 or top_in_vp.y() > vp_h - 32:
            scroll_area.ensureWidgetVisible(widget, 12, 48)

    def _update_pill(self) -> None:
        total = len(self._full_text)
        pct = compute_progress_percent(self._last_doc_offset, total)
        self.pill.update_state(
            state=self._state,
            progress_percent=pct,
            speed_multiplier=self._speed_multiplier,
            language=self._language,
        )

    def _on_playbook_changed(self, new_playbook_id: str) -> None:
        if self._state != "idle" and new_playbook_id != self._active_playbook_id:
            # Save reading bookmark before stopping cleanly.
            if self._active_playbook_id and not self._selection_mode and self._full_text:
                self.position_memory.save(
                    self._active_playbook_id,
                    self._last_doc_offset,
                    len(self._full_text),
                    self._language,
                )
            self._stop_internal(clear_bookmark=False)

    def _on_backend_state_changed(self, new_state: str) -> None:
        if new_state == "playing" and self._state != "idle":
            self._state = "playing"
            self._update_pill()
        elif new_state == "paused" and self._state != "idle":
            self._state = "paused"
            if self._last_word_span is not None:
                self._apply_doc_word_highlight(
                    self._last_word_span[0], self._last_word_span[1], paused=True
                )
            self._update_pill()
        elif new_state == "idle" and self._state == "playing":
            self._state = "idle"
            self._clear_all_tts_highlights()
            self.pill.setVisible(False)

    def _on_word_spoken(self, start: int, length: int) -> None:
        if self._speak_map is None or self._state == "idle":
            return
        mapped = self._speak_map.map_speakable_span(start, length)
        if mapped is None:
            return
        doc_start, doc_end = mapped
        self._last_doc_offset = doc_start
        self._last_word_span = (doc_start, doc_end)
        if self._active_playbook_id and not self._selection_mode:
            self.position_memory.save(
                self._active_playbook_id,
                doc_start,
                len(self._full_text),
                self._language,
            )
        self._apply_doc_word_highlight(
            doc_start,
            doc_end,
            paused=(self._state == "paused"),
        )
        self._update_pill()

    def read_playbook(
        self,
        start_offset: int = 0,
        *,
        language: TtsLanguage | None = None,
    ) -> bool:
        """Start reading the active PlaybookViewer content from ``start_offset``."""
        if not self._backend.is_available():
            self.status_message_requested.emit("Offline TTS unavailable on this system", 4000)
            return False

        full_text, segments = self._build_document_projection()
        if not full_text.strip():
            self.status_message_requested.emit("No playbook text available to read.", 3000)
            return False

        pid = self._current_playbook_id()
        safe_offset = max(0, min(int(start_offset), len(full_text) - 1))
        speak_map = build_speakable_text_map(full_text, safe_offset)
        if not speak_map.speakable_text.strip():
            return False

        chosen_lang = language or detect_preferred_tts_language(speak_map.speakable_text)
        self._active_playbook_id = pid
        self._selection_mode = False
        self._full_text = full_text
        self._segments = segments
        self._speak_map = speak_map
        self._last_doc_offset = safe_offset
        self._last_word_span = None
        self._language = chosen_lang

        started = self._backend.speak(
            speak_map.speakable_text,
            language=self._language,
            rate_multiplier=self._speed_multiplier,
        )
        if not started:
            self.status_message_requested.emit("Offline TTS unavailable on this system", 4000)
            return False

        self._state = "playing"
        if pid:
            self.position_memory.save(pid, safe_offset, len(full_text), self._language)
        self._update_pill()
        self.pill.setVisible(True)
        self.pill.reposition_in_parent()
        return True

    def resume_playbook(self) -> bool:
        """Resume the active playbook from its saved bookmark, or start from beginning."""
        pid = self._current_playbook_id()
        bm = self.position_memory.get(pid)
        if bm is not None and 0 < bm.doc_offset < bm.total_chars:
            return self.read_playbook(start_offset=bm.doc_offset, language=bm.language)
        return self.read_playbook(start_offset=0)

    def read_selected_text(
        self,
        text: str,
        *,
        source_widget: TextPaneWidget | None = None,
    ) -> bool:
        """Read selected text snippet using auto-detected EN/FR voice."""
        clean = (text or "").strip()
        if not clean:
            return False
        if not self._backend.is_available():
            self.status_message_requested.emit("Offline TTS unavailable on this system", 4000)
            return False

        self._active_playbook_id = self._current_playbook_id()
        self._selection_mode = True
        self._full_text = clean
        self._segments = []
        self._speak_map = build_speakable_text_map(clean, 0)
        self._last_doc_offset = 0
        self._last_word_span = None
        self._language = detect_preferred_tts_language(clean)

        if source_widget is not None:
            targets = getattr(self._viewer, "searchable_text_targets", lambda: [])()
            for w, ctrl in targets:
                if w is source_widget:
                    cur = source_widget.textCursor()
                    if cur.hasSelection():
                        self._segments = [(0, len(clean), source_widget, ctrl)]
                    break

        started = self._backend.speak(
            self._speak_map.speakable_text,
            language=self._language,
            rate_multiplier=self._speed_multiplier,
        )
        if not started:
            self.status_message_requested.emit("Offline TTS unavailable on this system", 4000)
            return False

        self._state = "playing"
        self._update_pill()
        self.pill.setVisible(True)
        self.pill.reposition_in_parent()
        return True

    def jump_to_widget_offset(self, widget: TextPaneWidget, local_offset: int) -> bool:
        """Jump TTS playback directly to the clicked word offset inside PlaybookViewer."""
        full_text, segments = self._build_document_projection()
        if not full_text:
            return False
        doc_offset = None
        for seg_start, seg_end, seg_widget, _ctrl in segments:
            if seg_widget is widget:
                doc_offset = max(seg_start, min(seg_end - 1, seg_start + max(0, local_offset)))
                break
        if doc_offset is None:
            return False
        return self.read_playbook(start_offset=doc_offset, language=self._language)

    def toggle_play_pause(self) -> TtsPlaybackState:
        if self._state == "playing":
            self._backend.pause()
            self._state = "paused"
            if self._last_word_span is not None:
                self._apply_doc_word_highlight(
                    self._last_word_span[0], self._last_word_span[1], paused=True
                )
            self._update_pill()
        elif self._state == "paused":
            self._backend.resume()
            self._state = "playing"
            if self._last_word_span is not None:
                self._apply_doc_word_highlight(
                    self._last_word_span[0], self._last_word_span[1], paused=False
                )
            self._update_pill()
        else:
            self.resume_playbook()
        return self._state

    def cycle_speed(self) -> float:
        self._speed_multiplier = next_speed_multiplier(self._speed_multiplier)
        self._backend.set_rate_multiplier(self._speed_multiplier)
        if self._on_speed_changed is not None:
            self._on_speed_changed(self._speed_multiplier)
        self._update_pill()
        return self._speed_multiplier

    def toggle_language(self) -> TtsLanguage:
        self._language = "fr" if self._language == "en" else "en"
        self._backend.set_language(self._language)
        if self._state in ("playing", "paused") and not self._selection_mode and self._full_text:
            self.read_playbook(start_offset=self._last_doc_offset, language=self._language)
        else:
            self._update_pill()
        return self._language

    def _stop_internal(self, *, clear_bookmark: bool) -> None:
        if clear_bookmark and self._active_playbook_id and not self._selection_mode:
            self.position_memory.clear(self._active_playbook_id)
        elif not clear_bookmark and self._active_playbook_id and not self._selection_mode and self._full_text:
            self.position_memory.save(
                self._active_playbook_id,
                self._last_doc_offset,
                len(self._full_text),
                self._language,
            )
        self._backend.stop()
        self._state = "idle"
        self._last_word_span = None
        self._clear_all_tts_highlights()
        self.pill.setVisible(False)

    def stop(self) -> None:
        self._stop_internal(clear_bookmark=True)

    def shutdown(self) -> None:
        self._stop_internal(clear_bookmark=False)
