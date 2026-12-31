"""Cyber-aurora frosted-glass floating popover streaming local Ollama explanations.

Painted strictly with QPainter gradients/paths (zero blur graphics effects) and
runs its 30 ms chunk-flush QTimer exclusively while streaming (0% idle CPU).
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from guideit_master.ai.ollama_explain_service import (
    OllamaExplainClient,
    OllamaExplainWorker,
)
from guideit_master.ai.ollama_explain_spec import (
    ExplainLanguage,
    ExplainRequest,
    compute_clamped_bubble_pos,
    normalize_qt_text,
)
from guideit_master.core.event_bus import AppEventBus

BUBBLE_MIN_WIDTH = 360
BUBBLE_DEFAULT_WIDTH = 400
BUBBLE_MAX_WIDTH = 420
BUBBLE_MIN_HEIGHT = 220
BUBBLE_MAX_HEIGHT = 340
FLUSH_INTERVAL_MS = 30
MAX_CHIP_CHARS = 26


def _elide_chip_text(raw: str, limit: int = MAX_CHIP_CHARS) -> str:
    single_line = " ".join(normalize_qt_text(raw).split())
    if len(single_line) <= limit:
        return single_line
    return f"{single_line[: max(1, limit - 1)].rstrip()}…"


class ExplainTechnicallyBubble(QWidget):
    """Floating streaming popover explaining selected technical text via local Ollama."""

    copied = Signal(str)
    search_guideit_requested = Signal(str)
    explanation_completed = Signal(int, str)
    explanation_failed = Signal(int, str)
    dismissed = Signal()

    def __init__(
        self,
        *,
        client: OllamaExplainClient | None = None,
        event_bus: AppEventBus | None = None,
        default_language: ExplainLanguage = "en",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.client = client if client is not None else OllamaExplainClient()
        self.event_bus = event_bus

        self._language: ExplainLanguage = default_language if default_language in ("en", "fr") else "en"
        self._current_request: ExplainRequest | None = None
        self._last_anchor_global: QPoint = QPoint(0, 0)
        self._bounds_widget: QWidget | None = None

        self._request_seq: int = 0
        self._active_request_id: int | None = None
        self._active_worker: OllamaExplainWorker | None = None
        self._workers: set[OllamaExplainWorker] = set()
        self._is_streaming: bool = False
        self._received_any_chunk: bool = False
        self._shutting_down: bool = False
        self._filter_installed: bool = False
        self._pending_chunks: list[str] = []

        self.setObjectName("ExplainTechnicallyBubble")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumWidth(BUBBLE_MIN_WIDTH)
        self.setMaximumWidth(BUBBLE_MAX_WIDTH)
        self.setMinimumHeight(BUBBLE_MIN_HEIGHT)
        self.setMaximumHeight(BUBBLE_MAX_HEIGHT)
        self.resize(BUBBLE_DEFAULT_WIDTH, 268)

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(FLUSH_INTERVAL_MS)
        self._flush_timer.timeout.connect(self._flush_pending_chunks)

        self._copy_feedback_timer = QTimer(self)
        self._copy_feedback_timer.setSingleShot(True)
        self._copy_feedback_timer.setInterval(1500)
        self._copy_feedback_timer.timeout.connect(self._reset_copy_button_label)

        self._build_ui()
        self._update_language_button()
        self._update_streaming_chrome()

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def current_language(self) -> ExplainLanguage:
        return self._language

    @property
    def active_request_id(self) -> int | None:
        return self._active_request_id

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming

    @property
    def active_worker_count(self) -> int:
        return sum(1 for w in self._workers if w.isRunning())

    @property
    def explanation_text(self) -> str:
        return self.body_view.toPlainText()

    # ------------------------------------------------------------------
    # UI Construction & Custom QPainter Frosted-Glass Chrome
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header row
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)

        self.title_label = QLabel("✨ Explain Technically", self)
        self.title_label.setObjectName("ExplainTitleLabel")
        self.title_label.setStyleSheet(
            "font-size: 12.5px; font-weight: 700; color: #f8fafc; background: transparent;"
        )
        header.addWidget(self.title_label)

        self.snippet_chip = QLabel("", self)
        self.snippet_chip.setObjectName("ExplainSnippetChip")
        self.snippet_chip.setStyleSheet(
            "background-color: rgba(56, 189, 248, 0.14); color: #7dd3fc; "
            "border: 1px solid rgba(56, 189, 248, 0.36); border-radius: 5px; "
            "padding: 1px 6px; font-family: 'Cascadia Mono', 'Consolas', monospace; "
            "font-size: 10.5px; font-weight: 600;"
        )
        self.snippet_chip.setMaximumWidth(150)
        header.addWidget(self.snippet_chip, 0)
        header.addStretch(1)

        self.lang_toggle_btn = QPushButton("", self)
        self.lang_toggle_btn.setObjectName("ExplainLangToggleBtn")
        self.lang_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lang_toggle_btn.setToolTip(
            "Switch explanation language between English and Quebec French"
        )
        self.lang_toggle_btn.setStyleSheet(
            "QPushButton#ExplainLangToggleBtn { "
            "background-color: rgba(30, 41, 59, 0.85); color: #e2e8f0; "
            "border: 1px solid rgba(129, 140, 248, 0.45); border-radius: 10px; "
            "padding: 2px 8px; font-size: 10.5px; font-weight: 700; } "
            "QPushButton#ExplainLangToggleBtn:hover { "
            "background-color: rgba(79, 70, 229, 0.65); border-color: #38bdf8; color: #ffffff; }"
        )
        self.lang_toggle_btn.clicked.connect(self.toggle_language)
        header.addWidget(self.lang_toggle_btn)

        self.close_btn = QPushButton("✕", self)
        self.close_btn.setObjectName("ExplainCloseBtn")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setToolTip("Close (Esc)")
        self.close_btn.setStyleSheet(
            "QPushButton#ExplainCloseBtn { "
            "background-color: rgba(30, 41, 59, 0.72); color: #cbd5e1; "
            "border: 1px solid rgba(148, 163, 184, 0.28); border-radius: 6px; "
            "padding: 0px; font-size: 11px; font-weight: 700; } "
            "QPushButton#ExplainCloseBtn:hover { "
            "background-color: rgba(239, 68, 68, 0.55); border-color: #f87171; color: #ffffff; }"
        )
        self.close_btn.clicked.connect(self.dismiss)
        header.addWidget(self.close_btn)
        root.addLayout(header)

        # Streaming status cue
        self.status_label = QLabel(f"Streaming via {self.client.model}…", self)
        self.status_label.setObjectName("ExplainStatusLabel")
        self.status_label.setStyleSheet(
            "font-size: 11px; color: #7dd3fc; font-style: italic; background: transparent;"
        )
        root.addWidget(self.status_label)

        # Amber offline/error banner
        self.error_banner = QLabel("", self)
        self.error_banner.setObjectName("ExplainErrorBanner")
        self.error_banner.setWordWrap(True)
        self.error_banner.setStyleSheet(
            "background-color: rgba(120, 53, 15, 0.62); color: #fde68a; "
            "border: 1px solid #f59e0b; border-radius: 6px; "
            "padding: 6px 8px; font-size: 11.5px; font-weight: 600;"
        )
        self.error_banner.setVisible(False)
        root.addWidget(self.error_banner)

        # Selectable read-only scrollable streaming body
        self.body_view = QPlainTextEdit(self)
        self.body_view.setObjectName("ExplainBodyView")
        self.body_view.setReadOnly(True)
        self.body_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.body_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.body_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body_font = QFont("Segoe UI", 10)
        self.body_view.setFont(body_font)
        self.body_view.setStyleSheet(
            "QPlainTextEdit#ExplainBodyView { "
            "background-color: rgba(9, 14, 28, 0.72); color: #f1f5f9; "
            "border: 1px solid rgba(56, 189, 248, 0.24); border-radius: 8px; "
            "padding: 7px 9px; selection-background-color: #2563eb; selection-color: #ffffff; }"
        )
        root.addWidget(self.body_view, 1)

        # Footer row
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)

        self.stop_btn = QPushButton("⏹ Stop", self)
        self.stop_btn.setObjectName("ExplainStopBtn")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setToolTip("Stop streaming and keep received text")
        self.stop_btn.setStyleSheet(
            "QPushButton#ExplainStopBtn { "
            "background-color: rgba(127, 29, 29, 0.72); color: #fecaca; "
            "border: 1px solid rgba(248, 113, 113, 0.55); border-radius: 6px; "
            "padding: 4px 9px; font-size: 11px; font-weight: 600; } "
            "QPushButton#ExplainStopBtn:hover { "
            "background-color: rgba(220, 38, 38, 0.85); color: #ffffff; }"
        )
        self.stop_btn.clicked.connect(self.stop_streaming)
        self.stop_btn.setVisible(False)
        footer.addWidget(self.stop_btn)

        footer.addStretch(1)

        self.copy_btn = QPushButton("📋 Copy", self)
        self.copy_btn.setObjectName("ExplainCopyBtn")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setToolTip("Copy explanation to clipboard")
        self.copy_btn.setStyleSheet(
            "QPushButton#ExplainCopyBtn { "
            "background-color: rgba(30, 41, 59, 0.88); color: #e2e8f0; "
            "border: 1px solid rgba(148, 163, 184, 0.34); border-radius: 6px; "
            "padding: 4px 10px; font-size: 11px; font-weight: 600; } "
            "QPushButton#ExplainCopyBtn:hover { "
            "background-color: rgba(37, 99, 235, 0.82); border-color: #38bdf8; color: #ffffff; }"
        )
        self.copy_btn.clicked.connect(self.copy_explanation)
        footer.addWidget(self.copy_btn)

        self.search_btn = QPushButton("🔍 Search GuideIT", self)
        self.search_btn.setObjectName("ExplainSearchBtn")
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.setToolTip(
            "Search the highlighted term across GuideIT playbooks and scripts"
        )
        self.search_btn.setStyleSheet(
            "QPushButton#ExplainSearchBtn { "
            "background-color: rgba(30, 58, 138, 0.85); color: #e0f2fe; "
            "border: 1px solid rgba(56, 189, 248, 0.50); border-radius: 6px; "
            "padding: 4px 10px; font-size: 11px; font-weight: 600; } "
            "QPushButton#ExplainSearchBtn:hover { "
            "background-color: rgba(14, 116, 144, 0.90); border-color: #7dd3fc; color: #ffffff; }"
        )
        self.search_btn.clicked.connect(self.trigger_search_guideit)
        footer.addWidget(self.search_btn)

        root.addLayout(footer)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
            radius = 12.0
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)

            # Deep obsidian-navy frosted glass fill
            bg = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            bg.setColorAt(0.0, QColor(10, 16, 32, 242))
            bg.setColorAt(1.0, QColor(15, 23, 42, 238))
            painter.fillPath(path, bg)

            # Subtle cyber-aurora radial sheen along top edge
            painter.save()
            painter.setClipPath(path)
            aurora_left = QRadialGradient(
                QPointF(rect.left() + rect.width() * 0.22, rect.top() + 8.0),
                rect.width() * 0.58,
            )
            aurora_left.setColorAt(0.0, QColor(56, 189, 248, 36))
            aurora_left.setColorAt(1.0, QColor(56, 189, 248, 0))
            painter.fillRect(rect, aurora_left)

            aurora_right = QRadialGradient(
                QPointF(rect.right() - rect.width() * 0.18, rect.top() + 12.0),
                rect.width() * 0.50,
            )
            aurora_right.setColorAt(0.0, QColor(129, 140, 248, 30))
            aurora_right.setColorAt(1.0, QColor(129, 140, 248, 0))
            painter.fillRect(rect, aurora_right)

            # Crisp top specular highlight line
            spec_pen = QPen(QColor(224, 242, 254, 48), 1.0)
            painter.setPen(spec_pen)
            painter.drawLine(
                QPointF(rect.left() + radius, rect.top() + 1.0),
                QPointF(rect.right() - radius, rect.top() + 1.0),
            )
            painter.restore()

            # Animated-feeling cyber-aurora gradient border
            border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            border_grad.setColorAt(0.0, QColor(56, 189, 248, 190))
            border_grad.setColorAt(0.52, QColor(99, 102, 241, 185))
            border_grad.setColorAt(1.0, QColor(192, 132, 252, 175))
            painter.setPen(QPen(border_grad, 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        finally:
            painter.end()

    # ------------------------------------------------------------------
    # State Helpers
    # ------------------------------------------------------------------

    def _update_language_button(self) -> None:
        if self._language == "fr":
            self.lang_toggle_btn.setText("EN / ● FR")
        else:
            self.lang_toggle_btn.setText("● EN / FR")

    def _update_streaming_chrome(self) -> None:
        self.stop_btn.setVisible(self._is_streaming)
        show_waiting = self._is_streaming and not self._received_any_chunk
        self.status_label.setText(f"Streaming via {self.client.model}…")
        self.status_label.setVisible(show_waiting)

    def _resolve_bounds_rect(self) -> QRect:
        app = QApplication.instance()
        if app is not None:
            screen = app.screenAt(self._last_anchor_global) or app.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                if avail.isValid() and avail.width() > 0 and avail.height() > 0:
                    return avail
        if self._bounds_widget is not None:
            geo = self._bounds_widget.frameGeometry()
            if geo.isValid() and geo.width() > 0 and geo.height() > 0:
                return geo
        return QRect(0, 0, 1280, 720)

    def _position_near_anchor(self, anchor_global_pos: QPoint) -> None:
        self._last_anchor_global = QPoint(anchor_global_pos)
        bounds = self._resolve_bounds_rect()
        x, y = compute_clamped_bubble_pos(
            anchor_global_pos.x(),
            anchor_global_pos.y(),
            self.width(),
            self.height(),
            bounds,
        )
        self.move(x, y)

    def _install_outside_click_filter(self) -> None:
        if self._filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._filter_installed = True

    def _remove_outside_click_filter(self) -> None:
        if not self._filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._filter_installed = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def show_for_request(
        self,
        req: ExplainRequest,
        anchor_global_pos: QPoint,
        *,
        bounds_widget: QWidget | None = None,
    ) -> int:
        """Anchor the bubble near anchor_global_pos and start streaming an explanation."""
        self._shutting_down = False
        self._bounds_widget = bounds_widget
        normalized_req = ExplainRequest(
            selected_text=normalize_qt_text(req.selected_text),
            surrounding_context=normalize_qt_text(req.surrounding_context),
            source_pane=req.source_pane,
            language=self._language,
        )
        self._current_request = normalized_req
        self.snippet_chip.setText(_elide_chip_text(normalized_req.selected_text))
        self.snippet_chip.setToolTip(normalized_req.selected_text)
        self._update_language_button()
        self._position_near_anchor(anchor_global_pos)
        self.show()
        self.raise_()
        self.activateWindow()
        self._install_outside_click_filter()
        return self._start_stream(normalized_req)

    def set_language(self, language: ExplainLanguage) -> int | None:
        """Switch target language and immediately re-stream if a request is active."""
        target: ExplainLanguage = "fr" if language == "fr" else "en"
        if target == self._language:
            return self._active_request_id
        self._language = target
        self._update_language_button()
        if self._current_request is None:
            return None
        updated = ExplainRequest(
            selected_text=self._current_request.selected_text,
            surrounding_context=self._current_request.surrounding_context,
            source_pane=self._current_request.source_pane,
            language=self._language,
        )
        self._current_request = updated
        return self._start_stream(updated)

    def toggle_language(self) -> int | None:
        """Toggle between English and Quebec French and re-stream immediately."""
        next_lang: ExplainLanguage = "fr" if self._language == "en" else "en"
        return self.set_language(next_lang)

    def _start_stream(self, req: ExplainRequest) -> int:
        self._cancel_active_worker()
        self._pending_chunks.clear()
        self.body_view.clear()
        self.error_banner.clear()
        self.error_banner.setVisible(False)
        self._received_any_chunk = False
        self._is_streaming = True

        self._request_seq += 1
        req_id = self._request_seq
        self._active_request_id = req_id

        self._update_streaming_chrome()
        self._flush_timer.start()

        worker = OllamaExplainWorker(
            request_id=req_id,
            request=req,
            client=self.client,
            parent=self,
        )
        worker.chunk_received.connect(self._on_worker_chunk)
        worker.completed.connect(self._on_worker_completed)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self._workers.add(worker)
        self._active_worker = worker
        worker.start()
        return req_id

    def _cancel_active_worker(self) -> None:
        self._active_request_id = None
        worker = self._active_worker
        self._active_worker = None
        if worker is not None:
            worker.cancel()

    def _flush_pending_chunks(self) -> None:
        if not self._pending_chunks:
            if not self._is_streaming:
                self._flush_timer.stop()
            return
        batch = "".join(self._pending_chunks)
        self._pending_chunks.clear()
        cursor = self.body_view.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(batch)
        self.body_view.setTextCursor(cursor)
        self.body_view.ensureCursorVisible()

    def _on_worker_chunk(self, request_id: int, delta: str) -> None:
        if self._shutting_down or request_id != self._active_request_id:
            return
        if not delta:
            return
        self._received_any_chunk = True
        self._pending_chunks.append(delta)
        self.status_label.setVisible(False)
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _on_worker_completed(self, request_id: int, full_text: str) -> None:
        if self._shutting_down or request_id != self._active_request_id:
            return
        self._active_worker = None
        self._is_streaming = False
        self._flush_pending_chunks()
        self._flush_timer.stop()
        if not self.body_view.toPlainText().strip() and full_text:
            self.body_view.setPlainText(full_text)
        self._update_streaming_chrome()
        self.explanation_completed.emit(request_id, self.body_view.toPlainText().strip())

    def _on_worker_failed(self, request_id: int, error_message: str) -> None:
        if self._shutting_down or request_id != self._active_request_id:
            return
        self._active_worker = None
        self._is_streaming = False
        self._flush_pending_chunks()
        self._flush_timer.stop()
        self.error_banner.setText(f"⚠ {error_message}")
        self.error_banner.setVisible(True)
        self._update_streaming_chrome()
        self.explanation_failed.emit(request_id, error_message)

    def _on_worker_finished(self, worker: OllamaExplainWorker) -> None:
        self._workers.discard(worker)
        if worker is self._active_worker:
            self._active_worker = None
        worker.deleteLater()

    def stop_streaming(self) -> None:
        """Stop any in-flight stream while preserving already received text for copying."""
        self._cancel_active_worker()
        self._is_streaming = False
        self._flush_pending_chunks()
        self._flush_timer.stop()
        self._update_streaming_chrome()

    def _reset_copy_button_label(self) -> None:
        self.copy_btn.setText("📋 Copy")

    def copy_explanation(self) -> str:
        """Copy the rendered explanation text to the clipboard with brief button feedback."""
        self._flush_pending_chunks()
        text = self.body_view.toPlainText().strip()
        if not text:
            return ""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.copy_btn.setText("✓ Copied")
        self._copy_feedback_timer.start()
        self.copied.emit("Copied technical explanation to clipboard.")
        return text

    def trigger_search_guideit(self) -> str:
        """Route the trimmed highlighted term to GuideIT search via AppEventBus and dismiss."""
        term = (
            normalize_qt_text(self._current_request.selected_text)
            if self._current_request is not None
            else ""
        )
        if not term:
            return ""
        self.search_guideit_requested.emit(term)
        if self.event_bus is not None:
            self.event_bus.search_guideit_requested.emit(term)
        self.dismiss()
        return term

    def dismiss(self) -> None:
        """Cancel streaming, stop flush timer (0% idle CPU), remove event filter, and hide."""
        self._cancel_active_worker()
        self._is_streaming = False
        self._pending_chunks.clear()
        self._flush_timer.stop()
        self._copy_feedback_timer.stop()
        self._reset_copy_button_label()
        self._remove_outside_click_filter()
        self._update_streaming_chrome()
        if self.isVisible():
            self.hide()
        self.dismissed.emit()

    def wait_for_workers(self, timeout_ms: int = 2000) -> bool:
        """Wait for all tracked worker threads to exit cleanly."""
        all_done = True
        for worker in list(self._workers):
            if worker.isRunning():
                if not worker.wait(timeout_ms):
                    all_done = False
        return all_done

    def shutdown(self, timeout_ms: int = 2000) -> None:
        """Cancel active streams, remove event filters, and wait cleanly for worker threads."""
        self._shutting_down = True
        self.dismiss()
        self.wait_for_workers(timeout_ms=timeout_ms)

    # ------------------------------------------------------------------
    # Qt Events
    # ------------------------------------------------------------------

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.dismiss()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._flush_timer.stop()
        self._remove_outside_click_filter()
        super().hideEvent(event)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            self.isVisible()
            and event.type() == QEvent.Type.MouseButtonPress
            and hasattr(event, "globalPosition")
        ):
            global_pt = event.globalPosition().toPoint()
            if not self.frameGeometry().contains(global_pt):
                self.dismiss()
        return super().eventFilter(obj, event)
