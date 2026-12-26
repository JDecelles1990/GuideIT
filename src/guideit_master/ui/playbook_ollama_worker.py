"""Non-blocking PySide6 QThreadPool coordinator for PlaybookOllamaService."""

from __future__ import annotations

import itertools
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from guideit_master.models.playbook_editor_schemas import PlaybookDraft, SectionKey
from guideit_master.services.playbook_ollama_service import PlaybookOllamaService


class _WorkerSignals(QObject):
    """Qt Signal bridge emitted from a background QRunnable back to the GUI thread."""

    finished = Signal(str, object)  # (task_id, result)
    failed = Signal(str, str)       # (task_id, error_message)


class _OllamaTaskRunnable(QRunnable):
    """Single background callable wrapped as a Qt QRunnable."""

    def __init__(self, task_id: str, fn: Callable[[], Any]) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.task_id = task_id
        self._fn = fn
        self.signals = _WorkerSignals()

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:
            self.signals.failed.emit(self.task_id, str(exc))
            return
        self.signals.finished.emit(self.task_id, result)


class OllamaWorkerManager(QObject):
    """Runs PlaybookOllamaService operations off the GUI thread and drops stale results."""

    task_started = Signal(str)           # task_id
    status_changed = Signal(str, str)    # (task_id, message)
    task_finished = Signal(str, object)  # (task_id, validated_result)
    task_failed = Signal(str, str)       # (task_id, error_message)

    def __init__(
        self,
        service: PlaybookOllamaService | None = None,
        *,
        max_threads: int = 2,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(max_threads)))
        self._seq = itertools.count(1)
        self._active_task_id: str | None = None
        self._shut_down = False
        self._in_flight_signals: list[_WorkerSignals] = []

    @property
    def active_task_id(self) -> str | None:
        return self._active_task_id

    def submit(
        self,
        fn: Callable[[], Any],
        *,
        status_message: str = "Contacting local Ollama...",
    ) -> str:
        """Schedule ``fn`` on the thread pool, superseding any earlier active task."""
        if self._shut_down:
            raise RuntimeError("OllamaWorkerManager has been shut down.")
        task_id = f"ollama-{next(self._seq)}"
        self._active_task_id = task_id

        runnable = _OllamaTaskRunnable(task_id, fn)
        self._in_flight_signals.append(runnable.signals)
        runnable.signals.finished.connect(self._on_task_finished)
        runnable.signals.failed.connect(self._on_task_failed)

        self.task_started.emit(task_id)
        self.status_changed.emit(task_id, status_message)
        self._pool.start(runnable)
        return task_id

    def cancel_active(self) -> None:
        """Invalidate the active task so any late completion is dropped silently."""
        prev = self._active_task_id
        self._active_task_id = None
        if prev is not None:
            self.status_changed.emit(prev, "Cancelled")

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """Cancel active task and wait cleanly for queued/running pool threads."""
        self._shut_down = True
        self._active_task_id = None
        self._pool.clear()
        self._pool.waitForDone(max(0, int(timeout_ms)))
        self._in_flight_signals.clear()

    def _on_task_finished(self, task_id: str, result: object) -> None:
        self._cleanup_signal_ref()
        if self._shut_down or task_id != self._active_task_id:
            return
        self._active_task_id = None
        self.status_changed.emit(task_id, "Completed")
        self.task_finished.emit(task_id, result)

    def _on_task_failed(self, task_id: str, error_message: str) -> None:
        self._cleanup_signal_ref()
        if self._shut_down or task_id != self._active_task_id:
            return
        self._active_task_id = None
        self.status_changed.emit(task_id, f"Failed: {error_message}")
        self.task_failed.emit(task_id, error_message)

    def _cleanup_signal_ref(self) -> None:
        if self._in_flight_signals and self._pool.activeThreadCount() == 0:
            self._in_flight_signals.clear()

    # ------------------------------------------------------------------
    # Convenience Wrappers for PlaybookOllamaService
    # ------------------------------------------------------------------

    def _require_service(self) -> PlaybookOllamaService:
        if self.service is None:
            raise RuntimeError("No PlaybookOllamaService configured on OllamaWorkerManager.")
        return self.service

    def run_health_check(self) -> str:
        svc = self._require_service()
        return self.submit(svc.check_health, status_message="Checking local Ollama health...")

    def run_enhance_section(
        self,
        draft: PlaybookDraft,
        focused_section: SectionKey,
        user_instruction: str = "",
    ) -> str:
        svc = self._require_service()
        return self.submit(
            lambda: svc.enhance_section(draft, focused_section, user_instruction),
            status_message=f"Enhancing '{focused_section}'...",
        )

    def run_suggest_metadata_and_links(
        self,
        draft: PlaybookDraft,
        focused_section: SectionKey | None = None,
    ) -> str:
        svc = self._require_service()
        return self.submit(
            lambda: svc.suggest_metadata_and_links(draft, focused_section=focused_section),
            status_message="Suggesting tags and cross-links...",
        )

    def run_generate_bilingual_updates(self, draft: PlaybookDraft) -> str:
        svc = self._require_service()
        return self.submit(
            lambda: svc.generate_bilingual_updates(draft),
            status_message="Generating EN / FR-CA client updates...",
        )

    def run_draft_from_notes(self, raw_notes: str) -> str:
        svc = self._require_service()
        return self.submit(
            lambda: svc.draft_from_notes(raw_notes),
            status_message="Drafting playbook from ticket notes...",
        )
