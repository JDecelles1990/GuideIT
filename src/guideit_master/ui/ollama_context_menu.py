"""Non-blocking QThread worker and right-click context menu controller for local Ollama."""

from __future__ import annotations

import base64
import logging
from typing import Any, Callable

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPoint, Qt, QThread, Signal
from PySide6.QtGui import QImage, QTextDocument
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from guideit_master.core.event_bus import AppEventBus
from guideit_master.services.ollama_service import (
    OLLAMA_ACTIONS_BY_ID,
    SCOPE_CONSOLE_DOC,
    SCOPE_PLAYBOOK_DOC,
    SCOPE_SCRIPT_DOC,
    SCOPE_SELECTION,
    OllamaActionSpec,
    OllamaClient,
    OllamaClientError,
    get_actions_for_scope,
    normalize_qt_text,
)
from guideit_master.ui.explain_context_helper import (
    append_explain_action_to_menu,
    disable_standalone_explain_slot,
    get_explain_binding,
)
from guideit_master.ui.ollama_preview_dialog import OllamaPreviewDialog
from guideit_master.ui.widgets.neon_fx_widgets import (
    create_glass_context_menu,
    wrap_standard_context_menu,
)

logger = logging.getLogger(__name__)

_HOOKED_PROP = "_ollama_menu_hooked"

_PANE_DISPLAY_NAMES = {
    SCOPE_PLAYBOOK_DOC: "PlaybookViewer",
    SCOPE_CONSOLE_DOC: "Raw Console",
    SCOPE_SCRIPT_DOC: "Script Source",
}

_CONTEXT_MENU_QSS = """
QMenu {
    background-color: #0f172a;
    color: #f3f4f6;
    border: 1px solid rgba(148, 163, 184, 0.32);
    border-radius: 6px;
    padding: 4px;
}
QMenu::item {
    padding: 6px 22px 6px 12px;
    border-radius: 4px;
}
QMenu::item:selected {
    background-color: #2563eb;
    color: #ffffff;
}
QMenu::item:disabled {
    color: #64748b;
}
QMenu::separator {
    height: 1px;
    background-color: rgba(148, 163, 184, 0.22);
    margin: 4px 8px;
}
"""


def encode_qimage_to_png_base64(image: QImage) -> str:
    """Encode a QImage into base64-encoded PNG bytes suitable for Ollama's images field."""
    if image is None or image.isNull():
        raise OllamaClientError("Clipboard does not contain a valid image.")
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OllamaClientError("Could not open memory buffer for screenshot encoding.")
    try:
        if not image.save(buffer, "PNG"):
            raise OllamaClientError("Failed to encode clipboard image as PNG.")
        raw_bytes = bytes(buffer.data())
    finally:
        buffer.close()
    if not raw_bytes:
        raise OllamaClientError("Encoded clipboard screenshot is empty.")
    return base64.b64encode(raw_bytes).decode("ascii")


class OllamaActionWorker(QThread):
    """Background worker executing a single native Ollama /api/chat request."""

    succeeded = Signal(int, object, str, str)  # request_id, action, pane_name, response_text
    failed = Signal(int, object, str, str)     # request_id, action, pane_name, error_message

    def __init__(
        self,
        request_id: int,
        client: OllamaClient,
        action: OllamaActionSpec,
        pane_name: str,
        *,
        text: str = "",
        images_b64: list[str] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.request_id = int(request_id)
        self.client = client
        self.action = action
        self.pane_name = pane_name
        self.text = text
        self.images_b64 = list(images_b64) if images_b64 else None

    def run(self) -> None:
        try:
            response_text = self.client.run_action(
                self.action,
                self.text,
                images_b64=self.images_b64,
            )
            self.succeeded.emit(
                self.request_id,
                self.action,
                self.pane_name,
                response_text,
            )
        except OllamaClientError as exc:
            self.failed.emit(
                self.request_id,
                self.action,
                self.pane_name,
                str(exc),
            )
        except Exception as exc:
            logger.exception("Unexpected error in OllamaActionWorker")
            self.failed.emit(
                self.request_id,
                self.action,
                self.pane_name,
                f"Unexpected error: {exc}",
            )


class OllamaContextMenuController(QObject):
    """Attaches non-blocking local Ollama right-click menus across GuideIT Master panes."""

    status_message_requested = Signal(str, int)
    request_succeeded = Signal(int, str)
    request_failed = Signal(int, str)

    def __init__(
        self,
        *,
        client: OllamaClient | None = None,
        event_bus: AppEventBus | None = None,
        dialog_parent: QWidget | None = None,
        dialog_factory: Callable[..., Any] | None = None,
        copy_scrubbed_callback: Callable[[str], Any] | None = None,
        extract_entities_callback: Callable[[str], Any] | None = None,
        tts_menu_builder: Callable[[QMenu, QWidget | None, str], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.client = client if client is not None else OllamaClient()
        self.event_bus = event_bus
        self._dialog_parent = dialog_parent
        self._dialog_factory = dialog_factory or OllamaPreviewDialog
        self._copy_scrubbed_callback = copy_scrubbed_callback
        self._extract_entities_callback = extract_entities_callback
        self._tts_menu_builder = tts_menu_builder

        self._playbook_viewer: QWidget | None = None
        self._raw_console: QPlainTextEdit | None = None
        self._script_source: QPlainTextEdit | None = None

        self._request_id: int = 0
        self._active_request_id: int | None = None
        self._shutting_down: bool = False
        self._inflight_workers: set[OllamaActionWorker] = set()
        self.last_dialog: Any | None = None

    @property
    def active_request_id(self) -> int | None:
        return self._active_request_id

    @property
    def inflight_count(self) -> int:
        return len(self._inflight_workers)

    # ------------------------------------------------------------------
    # Pane Attachment
    # ------------------------------------------------------------------

    def attach_playbook_viewer(self, viewer: QWidget) -> None:
        """Attach context menus to PlaybookViewer, its scroll viewport, and dynamic child content."""
        self._playbook_viewer = viewer
        self._hook_widget(viewer, SCOPE_PLAYBOOK_DOC)
        scroll_area = getattr(viewer, "scroll_area", None)
        if scroll_area is not None:
            self._hook_widget(scroll_area.viewport(), SCOPE_PLAYBOOK_DOC)
        playbook_changed = getattr(viewer, "playbook_changed", None)
        if playbook_changed is not None:
            playbook_changed.connect(self._on_playbook_changed)
        self.refresh_playbook_viewer_hooks()

    def refresh_playbook_viewer_hooks(self) -> None:
        """Hook newly rendered CodeBlockWidget editors and selectable QLabels inside PlaybookViewer."""
        viewer = self._playbook_viewer
        if viewer is None:
            return
        scroll_area = getattr(viewer, "scroll_area", None)
        container = scroll_area.widget() if scroll_area is not None else viewer
        if container is None:
            return

        for editor in container.findChildren(QPlainTextEdit):
            self._hook_widget(editor, SCOPE_PLAYBOOK_DOC)

        for browser in container.findChildren(QTextEdit):
            self._hook_widget(browser, SCOPE_PLAYBOOK_DOC)

        for label in container.findChildren(QLabel):
            flags = label.textInteractionFlags()
            if bool(flags & Qt.TextInteractionFlag.TextSelectableByMouse):
                self._hook_widget(label, SCOPE_PLAYBOOK_DOC)

    def attach_raw_console(self, raw_console: QPlainTextEdit) -> None:
        """Attach context menu to PowerShellStore Raw Console (Ctrl+2)."""
        self._raw_console = raw_console
        self._hook_widget(raw_console, SCOPE_CONSOLE_DOC)

    def attach_script_source(self, code_preview: QPlainTextEdit) -> None:
        """Attach context menu to PowerShellStore Script Source (Ctrl+3)."""
        self._script_source = code_preview
        self._hook_widget(code_preview, SCOPE_SCRIPT_DOC)

    def _hook_widget(self, widget: QWidget, pane_scope: str) -> None:
        if widget is None or bool(widget.property(_HOOKED_PROP)):
            return
        disable_standalone_explain_slot(widget)
        widget.setProperty(_HOOKED_PROP, True)
        widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        widget.customContextMenuRequested.connect(
            lambda pos, w=widget, scope=pane_scope: self._show_context_menu(
                scope, w, pos
            )
        )

    def _on_playbook_changed(self, _playbook_id: str) -> None:
        self.invalidate_pending()
        self.refresh_playbook_viewer_hooks()

    # ------------------------------------------------------------------
    # Selection, Document & Clipboard Extraction
    # ------------------------------------------------------------------

    def get_selected_text(
        self,
        pane_scope: str,
        source_widget: QWidget | None = None,
    ) -> str:
        """Extract normalized highlighted text from source_widget or active pane children."""
        if isinstance(source_widget, (QPlainTextEdit, QTextEdit)):
            return normalize_qt_text(source_widget.textCursor().selectedText())
        if isinstance(source_widget, QLabel):
            return normalize_qt_text(source_widget.selectedText())

        if pane_scope == SCOPE_CONSOLE_DOC and self._raw_console is not None:
            return normalize_qt_text(self._raw_console.textCursor().selectedText())
        if pane_scope == SCOPE_SCRIPT_DOC and self._script_source is not None:
            return normalize_qt_text(self._script_source.textCursor().selectedText())
        if pane_scope == SCOPE_PLAYBOOK_DOC and self._playbook_viewer is not None:
            scroll_area = getattr(self._playbook_viewer, "scroll_area", None)
            container = (
                scroll_area.widget()
                if scroll_area is not None
                else self._playbook_viewer
            )
            if container is not None:
                for editor in container.findChildren(QPlainTextEdit):
                    sel = editor.textCursor().selectedText()
                    if sel and sel.strip():
                        return normalize_qt_text(sel)
                for browser in container.findChildren(QTextEdit):
                    sel = browser.textCursor().selectedText()
                    if sel and sel.strip():
                        return normalize_qt_text(sel)
                for label in container.findChildren(QLabel):
                    if label.hasSelectedText():
                        sel = label.selectedText()
                        if sel and sel.strip():
                            return normalize_qt_text(sel)
        return ""

    def get_document_text(self, pane_scope: str) -> str:
        """Extract normalized full-document text for the specified pane without mutating state."""
        if pane_scope == SCOPE_CONSOLE_DOC:
            if self._raw_console is None:
                return ""
            return normalize_qt_text(self._raw_console.toPlainText())

        if pane_scope == SCOPE_SCRIPT_DOC:
            if self._script_source is None:
                return ""
            return normalize_qt_text(self._script_source.toPlainText())

        if pane_scope == SCOPE_PLAYBOOK_DOC:
            viewer = self._playbook_viewer
            record = getattr(viewer, "current_record", None) if viewer is not None else None
            if not isinstance(record, dict):
                return ""
            parts: list[str] = []
            pb_id = str(record.get("id", "")).strip()
            title = str(record.get("title", "")).strip()
            if pb_id or title:
                parts.append(f"# [{pb_id}] {title}".strip())
            meta_items = []
            for key, label in (
                ("subject", "Subject"),
                ("tier", "Tier"),
                ("risk_level", "Risk"),
                ("requires_admin", "Requires Admin"),
            ):
                val = record.get(key)
                if val is not None and str(val).strip():
                    meta_items.append(f"{label}: {val}")
            if meta_items:
                parts.append(" | ".join(meta_items))
            body = str(record.get("body_markdown", "")).strip()
            if body:
                parts.append(body)
            return normalize_qt_text("\n\n".join(parts))

        return ""

    def get_clipboard_image(self) -> QImage | None:
        """Return a valid QImage if the system clipboard currently holds an image."""
        clipboard = QApplication.clipboard()
        if clipboard is None:
            return None
        image = clipboard.image()
        if image.isNull() or image.width() <= 0 or image.height() <= 0:
            return None
        return image

    # ------------------------------------------------------------------
    # Context Menu Building
    # ------------------------------------------------------------------

    def _select_all_label(self, label: QLabel) -> None:
        raw_text = label.text()
        if not raw_text:
            return
        if label.textFormat() == Qt.TextFormat.PlainText:
            length = len(raw_text)
        else:
            doc = QTextDocument()
            doc.setHtml(raw_text)
            length = len(doc.toPlainText())
        if length > 0:
            label.setSelection(0, length)

    def _build_base_menu(
        self,
        pane_scope: str,
        source_widget: QWidget | None,
    ) -> QMenu:
        if isinstance(source_widget, (QPlainTextEdit, QTextEdit)):
            menu = wrap_standard_context_menu(source_widget)
        elif isinstance(source_widget, QLabel):
            menu = create_glass_context_menu(source_widget)
            copy_action = menu.addAction("&Copy\tCtrl+C")
            copy_action.setEnabled(source_widget.hasSelectedText())
            copy_action.triggered.connect(
                lambda _checked=False, lbl=source_widget: (
                    QApplication.clipboard().setText(normalize_qt_text(lbl.selectedText()))
                    if QApplication.clipboard() is not None and lbl.hasSelectedText()
                    else None
                )
            )
            select_all_action = menu.addAction("Select All\tCtrl+A")
            select_all_action.setEnabled(bool(source_widget.text()))
            select_all_action.triggered.connect(
                lambda _checked=False, lbl=source_widget: self._select_all_label(lbl)
            )
        else:
            parent_widget = source_widget or self._dialog_parent
            menu = create_glass_context_menu(parent_widget)
            sel = self.get_selected_text(pane_scope, source_widget)
            if sel:
                copy_action = menu.addAction("&Copy\tCtrl+C")
                copy_action.triggered.connect(
                    lambda _checked=False, text=sel: (
                        QApplication.clipboard().setText(text)
                        if QApplication.clipboard() is not None
                        else None
                    )
                )
        return menu

    def build_context_menu(
        self,
        pane_scope: str,
        source_widget: QWidget | None = None,
        *,
        local_pos: QPoint | None = None,
    ) -> QMenu:
        """Build the context menu extending standard actions with Explain and Ollama items."""
        menu = self._build_base_menu(pane_scope, source_widget)
        pane_name = _PANE_DISPLAY_NAMES.get(pane_scope, pane_scope)
        selected_text = self.get_selected_text(pane_scope, source_widget)
        doc_text = self.get_document_text(pane_scope)

        explain_binding = get_explain_binding(source_widget)
        if explain_binding is None and pane_scope == SCOPE_PLAYBOOK_DOC:
            explain_binding = get_explain_binding(self._playbook_viewer)
        if explain_binding is not None:
            explain_target = source_widget if source_widget is not None else self._playbook_viewer
            if explain_target is not None:
                append_explain_action_to_menu(
                    menu,
                    explain_target,
                    explain_binding.source_pane,
                    explain_binding.on_explain_requested,
                    local_pos=local_pos,
                    fallback_full_text=doc_text,
                )

        if pane_scope == SCOPE_CONSOLE_DOC and self._copy_scrubbed_callback is not None:
            if menu.actions() and not menu.actions()[-1].isSeparator():
                menu.addSeparator()
            scrub_payload = selected_text if selected_text.strip() else doc_text
            scrub_action = menu.addAction("🛡️ Copy Scrubbed")
            scrub_action.setData("copy_scrubbed_pii")
            scrub_action.setEnabled(bool(scrub_payload.strip()))
            scrub_action.triggered.connect(
                lambda _checked=False, txt=scrub_payload: self._copy_scrubbed_callback(txt)
            )

        if (
            pane_scope in (SCOPE_CONSOLE_DOC, SCOPE_PLAYBOOK_DOC)
            and self._extract_entities_callback is not None
        ):
            if menu.actions() and not menu.actions()[-1].isSeparator():
                menu.addSeparator()
            src_key = "raw_console" if pane_scope == SCOPE_CONSOLE_DOC else "playbook"
            extract_action = menu.addAction("🔍 Extract Entities…")
            extract_action.setData("extract_entities")
            extract_action.setEnabled(bool(doc_text.strip()))
            extract_action.triggered.connect(
                lambda _checked=False, src=src_key: self._extract_entities_callback(src)
            )

        if pane_scope == SCOPE_PLAYBOOK_DOC and self._tts_menu_builder is not None:
            self._tts_menu_builder(menu, source_widget, selected_text)

        if menu.actions() and not menu.actions()[-1].isSeparator():
            menu.addSeparator()

        ollama_menu = menu.addMenu("✨ Local Ollama")
        ollama_menu.setObjectName("OllamaContextMenu")

        if selected_text.strip():
            for spec in get_actions_for_scope(SCOPE_SELECTION):
                action = ollama_menu.addAction(spec.label)
                action.setData(spec.action_id)
                action.triggered.connect(
                    lambda _checked=False, s=spec, p=pane_name, txt=selected_text: (
                        self.trigger_action(s, p, text=txt)
                    )
                )
        else:
            has_doc = bool(doc_text.strip())
            for spec in get_actions_for_scope(pane_scope):
                action = ollama_menu.addAction(spec.label)
                action.setData(spec.action_id)
                action.setEnabled(has_doc)
                action.triggered.connect(
                    lambda _checked=False, s=spec, p=pane_name, txt=doc_text: (
                        self.trigger_action(s, p, text=txt)
                    )
                )

            clip_image = self.get_clipboard_image()
            if clip_image is not None:
                shot_spec = OLLAMA_ACTIONS_BY_ID["triage_clipboard_screenshot"]
                if ollama_menu.actions():
                    ollama_menu.addSeparator()
                shot_action = ollama_menu.addAction(shot_spec.label)
                shot_action.setData(shot_spec.action_id)
                shot_action.triggered.connect(
                    lambda _checked=False, s=shot_spec, p=pane_name, img=clip_image: (
                        self.trigger_action(s, p, image=img)
                    )
                )

        return menu

    def _show_context_menu(
        self,
        pane_scope: str,
        source_widget: QWidget,
        local_pos: QPoint,
    ) -> None:
        menu = self.build_context_menu(pane_scope, source_widget, local_pos=local_pos)
        try:
            menu.exec(source_widget.mapToGlobal(local_pos))
        finally:
            menu.deleteLater()

    # ------------------------------------------------------------------
    # Request Dispatch, Invalidation & Shutdown
    # ------------------------------------------------------------------

    def _emit_status(self, message: str, timeout_ms: int = 0) -> None:
        self.status_message_requested.emit(message, timeout_ms)
        if self.event_bus is not None:
            self.event_bus.status_toast_requested.emit(message, timeout_ms)

    def trigger_action(
        self,
        spec: OllamaActionSpec,
        pane_name: str,
        *,
        text: str = "",
        image: QImage | None = None,
    ) -> int | None:
        """Dispatch an OllamaActionSpec asynchronously on a QThread with monotonic request ID."""
        if self._shutting_down:
            return None

        images_b64: list[str] | None = None
        payload_text = normalize_qt_text(text)

        if spec.requires_image:
            target_image = image if image is not None else self.get_clipboard_image()
            if target_image is None or target_image.isNull():
                self._emit_status(
                    f"Ollama error ({spec.label}): Clipboard does not contain an image.",
                    5000,
                )
                return None
            try:
                images_b64 = [encode_qimage_to_png_base64(target_image)]
            except OllamaClientError as exc:
                self._emit_status(f"Ollama error ({spec.label}): {exc}", 5000)
                return None
        elif not payload_text.strip():
            self._emit_status(
                f"Ollama error ({spec.label}): No text available in {pane_name}.",
                4000,
            )
            return None

        self._request_id += 1
        req_id = self._request_id
        self._active_request_id = req_id

        self._emit_status(f"Ollama: running '{spec.label}'...", 0)

        worker = OllamaActionWorker(
            request_id=req_id,
            client=self.client,
            action=spec,
            pane_name=pane_name,
            text=payload_text,
            images_b64=images_b64,
            parent=self,
        )
        worker.succeeded.connect(self._on_worker_succeeded)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        self._inflight_workers.add(worker)
        worker.start()
        return req_id

    def _on_worker_finished(self, worker: OllamaActionWorker) -> None:
        self._inflight_workers.discard(worker)
        worker.deleteLater()

    def _on_worker_succeeded(
        self,
        request_id: int,
        action: OllamaActionSpec,
        pane_name: str,
        response_text: str,
    ) -> None:
        if self._shutting_down or request_id != self._active_request_id:
            return
        self._active_request_id = None
        self._emit_status(f"Ollama: '{action.label}' ready.", 4000)
        self.request_succeeded.emit(request_id, response_text)

        dialog = self._dialog_factory(
            action_label=action.label,
            pane_name=pane_name,
            response_text=response_text,
            model_name=self.client.model,
            parent=self._dialog_parent,
        )
        if hasattr(dialog, "copied"):
            dialog.copied.connect(lambda msg: self._emit_status(msg, 3500))
        self.last_dialog = dialog
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _on_worker_failed(
        self,
        request_id: int,
        action: OllamaActionSpec,
        pane_name: str,
        error_message: str,
    ) -> None:
        if self._shutting_down or request_id != self._active_request_id:
            return
        self._active_request_id = None
        self._emit_status(f"Ollama error ({action.label}): {error_message}", 6000)
        self.request_failed.emit(request_id, error_message)

    def invalidate_pending(self) -> None:
        """Invalidate any in-flight Ollama request so stale responses are discarded silently."""
        self._active_request_id = None

    def shutdown(self, timeout_ms: int = 2000) -> None:
        """Cancel pending results, close preview dialog, and wait cleanly for active workers."""
        self._shutting_down = True
        self.invalidate_pending()
        if self.last_dialog is not None:
            try:
                self.last_dialog.close()
            except RuntimeError:
                pass
            self.last_dialog = None
        for worker in list(self._inflight_workers):
            if worker.isRunning():
                worker.wait(timeout_ms)
