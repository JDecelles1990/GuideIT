"""Offline mocked pytest suite for local Ollama right-click actions across GuideIT Master."""

from __future__ import annotations

import base64
import json
import threading
import time
import urllib.error
from typing import Any

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QPlainTextEdit

from guideit_master.services.ollama_service import (
    DEFAULT_OLLAMA_BASE_URL,
    DEFAULT_OLLAMA_MODEL,
    ESCAPE_HATCH_SENTENCE,
    MAX_DOC_INPUT_CHARS,
    OLLAMA_ACTIONS,
    OLLAMA_ACTIONS_BY_ID,
    OLLAMA_NUM_CTX,
    SCOPE_CONSOLE_DOC,
    SCOPE_PLAYBOOK_DOC,
    SCOPE_SCRIPT_DOC,
    SCOPE_SELECTION,
    OllamaClient,
    OllamaClientError,
    get_actions_for_scope,
    normalize_qt_text,
)
from guideit_master.ui.ollama_preview_dialog import OllamaPreviewDialog
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT


def _find_ollama_submenu(menu: QMenu) -> QMenu:
    for action in menu.actions():
        sub = action.menu()
        if sub is not None and sub.objectName() == "OllamaContextMenu":
            return sub
    raise AssertionError("Expected 'OllamaContextMenu' submenu inside context menu.")


def _ollama_items(menu: QMenu) -> list[tuple[str, str, bool]]:
    """Return (action_id, text, enabled) for every non-separator item in the Ollama submenu."""
    sub = _find_ollama_submenu(menu)
    items: list[tuple[str, str, bool]] = []
    for act in sub.actions():
        if act.isSeparator():
            continue
        items.append((str(act.data() or ""), act.text(), act.isEnabled()))
    return items


def _make_test_image() -> QImage:
    img = QImage(24, 16, QImage.Format.Format_RGBA8888)
    img.fill(QColor("#38bdf8"))
    return img


def _wait_until(qapp: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _wait_for_workers(qapp: QApplication, controller, timeout_ms: int = 3000) -> None:
    _wait_until(qapp, lambda: controller.inflight_count == 0, timeout_ms=timeout_ms)
    qapp.processEvents()


def test_action_registry_static_prompts_and_escape_hatch() -> None:
    assert len(OLLAMA_ACTIONS) == 10
    assert len(get_actions_for_scope(SCOPE_SELECTION)) == 5
    assert len(get_actions_for_scope(SCOPE_PLAYBOOK_DOC)) == 2
    assert len(get_actions_for_scope(SCOPE_CONSOLE_DOC)) == 1
    assert len(get_actions_for_scope(SCOPE_SCRIPT_DOC)) == 1
    assert "triage_clipboard_screenshot" in OLLAMA_ACTIONS_BY_ID

    for spec in OLLAMA_ACTIONS:
        assert ESCAPE_HATCH_SENTENCE in spec.system_prompt
        assert spec.max_input_chars <= MAX_DOC_INPUT_CHARS

    assert OLLAMA_ACTIONS_BY_ID["redact_sensitive"].temperature == 0.0
    assert OLLAMA_ACTIONS_BY_ID["explain_selection"].temperature == 0.1
    assert OLLAMA_ACTIONS_BY_ID["adapt_client_reply"].temperature == 0.2
    assert OLLAMA_ACTIONS_BY_ID["draft_client_update_playbook"].temperature == 0.2


def test_menu_switches_between_selection_and_pane_actions(
    shell_window_factory, qapp: QApplication
) -> None:
    cb = QApplication.clipboard()
    cb.clear()

    client = OllamaClient(transport=lambda _u, _p, _t: {"message": {"content": "ok"}})
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS, ollama_client=client)
    controller = win.ollama_controller

    # Ensure a playbook with code blocks & links is loaded
    win.playbooks_workspace.navigate_to_playbook("net-001")
    qapp.processEvents()

    viewer = win.playbooks_workspace.viewer
    raw_console = win.scripts_workspace.console_view.raw_console
    code_preview = win.scripts_workspace.console_view.code_preview

    assert len(viewer.code_widgets) > 0
    code_editor = viewer.code_widgets[0].editor
    prose_labels = [
        lbl
        for lbl in viewer.scroll_area.widget().findChildren(QLabel)
        if bool(lbl.textInteractionFlags() & lbl.textInteractionFlags().TextSelectableByMouse)
    ]
    assert prose_labels

    # --- 1. PlaybookViewer WITHOUT selection ---
    code_editor.moveCursor(code_editor.textCursor().MoveOperation.Start)
    pb_menu = controller.build_context_menu(SCOPE_PLAYBOOK_DOC, code_editor)
    base_texts = [a.text() for a in pb_menu.actions() if not a.isSeparator()]
    assert any("Copy" in t for t in base_texts)
    assert any("Select All" in t for t in base_texts)
    pb_items = _ollama_items(pb_menu)
    assert [i[0] for i in pb_items] == [
        "summarize_playbook",
        "draft_client_update_playbook",
    ]
    assert all(enabled for _, _, enabled in pb_items)

    # --- 2. PlaybookViewer WITH selection in CodeBlockWidget.editor ---
    code_editor.selectAll()
    pb_sel_menu = controller.build_context_menu(SCOPE_PLAYBOOK_DOC, code_editor)
    sel_ids = [i[0] for i in _ollama_items(pb_sel_menu)]
    assert sel_ids == [s.action_id for s in get_actions_for_scope(SCOPE_SELECTION)]
    code_editor.moveCursor(code_editor.textCursor().MoveOperation.Start)

    # --- 3. PlaybookViewer WITH selection in selectable QLabel (plus link click preserved) ---
    sample_label = prose_labels[0]
    sample_label.setSelection(0, 6)
    assert sample_label.hasSelectedText()
    lbl_menu = controller.build_context_menu(SCOPE_PLAYBOOK_DOC, sample_label)
    assert [i[0] for i in _ollama_items(lbl_menu)] == [
        s.action_id for s in get_actions_for_scope(SCOPE_SELECTION)
    ]
    lbl_base = [a.text() for a in lbl_menu.actions() if not a.isSeparator()]
    assert any("Copy" in t for t in lbl_base)
    assert any("Select All" in t for t in lbl_base)
    sample_label.setSelection(0, 0)

    # Verify guideit:// and psstore:// links still emit signals cleanly
    opened_scripts: list[str] = []
    related_pbs: list[str] = []
    viewer.open_script_requested.connect(lambda p, _d, _s: opened_scripts.append(p))
    viewer.related_playbook_clicked.connect(related_pbs.append)
    viewer._handle_link("guideit://id-001")
    viewer._handle_link("psstore://04_Devices/Reset-PrintSpooler.ps1")
    assert related_pbs == ["id-001"]
    assert opened_scripts == ["04_Devices/Reset-PrintSpooler.ps1"]

    # --- 4. Raw Console WITHOUT & WITH selection ---
    raw_console.setPlainText("PASS: DNS lookup ok\nFAIL: Ping timeout")
    rc_menu = controller.build_context_menu(SCOPE_CONSOLE_DOC, raw_console)
    assert [i[0] for i in _ollama_items(rc_menu)] == ["summarize_console_ticket"]
    assert _ollama_items(rc_menu)[0][2] is True
    rc_base = [a.text() for a in rc_menu.actions() if not a.isSeparator()]
    assert any("Copy" in t for t in rc_base)
    assert any("Select All" in t for t in rc_base)

    raw_console.selectAll()
    rc_sel_menu = controller.build_context_menu(SCOPE_CONSOLE_DOC, raw_console)
    assert [i[0] for i in _ollama_items(rc_sel_menu)] == [
        s.action_id for s in get_actions_for_scope(SCOPE_SELECTION)
    ]

    # --- 5. Script Source WITHOUT & WITH selection ---
    code_preview.setPlainText("Get-Date | Format-Table")
    sc_menu = controller.build_context_menu(SCOPE_SCRIPT_DOC, code_preview)
    assert [i[0] for i in _ollama_items(sc_menu)] == ["explain_script"]
    assert _ollama_items(sc_menu)[0][2] is True

    code_preview.selectAll()
    sc_sel_menu = controller.build_context_menu(SCOPE_SCRIPT_DOC, code_preview)
    assert [i[0] for i in _ollama_items(sc_sel_menu)] == [
        s.action_id for s in get_actions_for_scope(SCOPE_SELECTION)
    ]


def test_empty_panes_disable_doc_actions_and_clipboard_image_toggles_screenshot_action(
    shell_window_factory, qapp: QApplication
) -> None:
    cb = QApplication.clipboard()
    cb.clear()

    client = OllamaClient(transport=lambda _u, _p, _t: {"message": {"content": "ok"}})
    win = shell_window_factory(initial_mode=MODE_SCRIPTS, ollama_client=client)
    controller = win.ollama_controller

    viewer = win.playbooks_workspace.viewer
    raw_console = win.scripts_workspace.console_view.raw_console
    code_preview = win.scripts_workspace.console_view.code_preview

    viewer.clear_view()
    raw_console.clear()
    code_preview.clear()
    qapp.processEvents()

    # Empty panes disable doc actions; no clipboard image -> screenshot item hidden
    for scope, widget in (
        (SCOPE_PLAYBOOK_DOC, viewer),
        (SCOPE_CONSOLE_DOC, raw_console),
        (SCOPE_SCRIPT_DOC, code_preview),
    ):
        items = _ollama_items(controller.build_context_menu(scope, widget))
        assert all(enabled is False for _, _, enabled in items)
        assert all(aid != "triage_clipboard_screenshot" for aid, _, _ in items)

    # Setting a QImage on clipboard reveals & enables screenshot triage on all 3 panes
    cb.setImage(_make_test_image())
    try:
        qapp.processEvents()
        for scope, widget in (
            (SCOPE_PLAYBOOK_DOC, viewer),
            (SCOPE_CONSOLE_DOC, raw_console),
            (SCOPE_SCRIPT_DOC, code_preview),
        ):
            items = _ollama_items(controller.build_context_menu(scope, widget))
            shot_items = [i for i in items if i[0] == "triage_clipboard_screenshot"]
            assert len(shot_items) == 1
            assert shot_items[0][2] is True
            # Doc actions remain disabled while the pane text is empty
            for aid, _, enabled in items:
                if aid != "triage_clipboard_screenshot":
                    assert enabled is False
    finally:
        cb.clear()


def test_native_payload_contract_normalization_doc_cap_and_tags() -> None:
    recorded: list[tuple[str, dict[str, Any] | None, float]] = []

    def fake_transport(url: str, payload: dict[str, Any] | None, timeout: float) -> bytes:
        recorded.append((url, payload, timeout))
        if url.endswith("/api/tags"):
            return json.dumps({"models": [{"name": "qwen3.5:4b"}]}).encode("utf-8")
        return json.dumps({"message": {"content": "Diagnostic summary"}}).encode("utf-8")

    client = OllamaClient(transport=fake_transport)

    # Test every non-image action keeps fixed num_ctx=16384 and native /api/chat
    for spec in OLLAMA_ACTIONS:
        if spec.requires_image:
            continue
        raw_input = "Line 1\u2029Line 2\u2029Line 3"
        result = client.run_action(spec, raw_input)
        assert result == "Diagnostic summary"

        url, payload, _timeout = recorded[-1]
        assert url == f"{DEFAULT_OLLAMA_BASE_URL}/api/chat"
        assert "/v1/chat/completions" not in url
        assert payload is not None
        assert payload["model"] == DEFAULT_OLLAMA_MODEL
        assert payload["think"] is False
        assert payload["stream"] is False
        assert payload["options"] == {
            "num_ctx": OLLAMA_NUM_CTX,
            "temperature": spec.temperature,
        }
        assert payload["messages"][0] == {
            "role": "system",
            "content": spec.system_prompt,
        }
        assert "\u2029" not in payload["messages"][1]["content"]
        assert payload["messages"][1]["content"] == "Line 1\nLine 2\nLine 3"

    # Test 24,000 char cap on Summarize Active Playbook
    huge_doc = "A" * (MAX_DOC_INPUT_CHARS + 5000)
    client.run_action(OLLAMA_ACTIONS_BY_ID["summarize_playbook"], huge_doc)
    _, capped_payload, _ = recorded[-1]
    assert capped_payload is not None
    assert len(capped_payload["messages"][1]["content"]) <= MAX_DOC_INPUT_CHARS

    # Verify normalize_qt_text directly
    assert normalize_qt_text("a\u2029b\r\nc\rd") == "a\nb\nc\nd"

    # Verify /api/tags
    models = client.list_models()
    assert models == ["qwen3.5:4b"]
    assert recorded[-1][0] == f"{DEFAULT_OLLAMA_BASE_URL}/api/tags"
    assert recorded[-1][1] is None


def test_screenshot_triage_png_b64_and_preview_dialog_copy_modes(
    shell_window_factory, qapp: QApplication
) -> None:
    captured_payloads: list[dict[str, Any]] = []

    def fake_transport(url: str, payload: dict[str, Any] | None, _timeout: float) -> dict[str, Any]:
        assert url.endswith("/api/chat")
        assert payload is not None
        captured_payloads.append(payload)
        return {"message": {"content": "Line One\nLine Two"}}

    client = OllamaClient(transport=fake_transport)
    win = shell_window_factory(initial_mode=MODE_SCRIPTS, ollama_client=client)
    controller = win.ollama_controller
    raw_console = win.scripts_workspace.console_view.raw_console
    raw_console.setPlainText("Original console output")

    shot_spec = OLLAMA_ACTIONS_BY_ID["triage_clipboard_screenshot"]
    req_id = controller.trigger_action(shot_spec, "Raw Console", image=_make_test_image())
    assert req_id is not None

    assert _wait_until(qapp, lambda: controller.last_dialog is not None)
    _wait_for_workers(qapp, controller)

    assert len(captured_payloads) == 1
    payload = captured_payloads[0]
    assert payload["think"] is False
    assert payload["options"]["num_ctx"] == OLLAMA_NUM_CTX
    images = payload["messages"][1]["images"]
    assert isinstance(images, list) and len(images) == 1
    png_bytes = base64.b64decode(images[0])
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    dialog: OllamaPreviewDialog = controller.last_dialog
    assert isinstance(dialog, OllamaPreviewDialog)
    assert dialog.output_edit.isReadOnly() is False
    assert dialog.output_edit.toPlainText() == "Line One\nLine Two"

    # Edit text & test Copy to Clipboard
    cb = QApplication.clipboard()
    dialog.output_edit.setPlainText("Edited line 1\n\nEdited line 2")
    dialog.copy_to_clipboard()
    assert cb.text() == "Edited line 1\n\nEdited line 2"

    # Test Copy as Markdown Quote
    quote_dialog = OllamaPreviewDialog("Test", "Raw Console", "Alpha\n\nBeta")
    quote_dialog.copy_as_markdown_quote()
    assert cb.text() == "> Alpha\n>\n> Beta"

    # Test Cancel leaves clipboard & source pane untouched
    cb.setText("Keep me")
    cancel_dialog = OllamaPreviewDialog("Test", "Raw Console", "Discard me")
    cancel_dialog.reject()
    assert cb.text() == "Keep me"
    assert raw_console.toPlainText() == "Original console output"


def test_stale_request_dropped_on_navigation_mode_switch_and_supersede(
    shell_window_factory, qapp: QApplication
) -> None:
    gate_first = threading.Event()
    started_first = threading.Event()
    gate_second = threading.Event()
    started_second = threading.Event()
    call_counter = 0
    lock = threading.Lock()

    def fake_transport(_url: str, _payload: dict[str, Any] | None, _timeout: float) -> dict[str, Any]:
        nonlocal call_counter
        with lock:
            call_counter += 1
            idx = call_counter
        if idx == 1:
            started_first.set()
            gate_first.wait(timeout=3.0)
            return {"message": {"content": "STALE-1"}}
        if idx == 2:
            started_second.set()
            gate_second.wait(timeout=3.0)
            return {"message": {"content": "STALE-2"}}
        return {"message": {"content": "FRESH-3"}}

    client = OllamaClient(transport=fake_transport)
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS, ollama_client=client)
    controller = win.ollama_controller
    spec = OLLAMA_ACTIONS_BY_ID["explain_selection"]

    # Case 1: Mode switch invalidates in-flight request #1
    controller.trigger_action(spec, "PlaybookViewer", text="Test-Connection")
    assert started_first.wait(timeout=2.0)
    win.set_mode(MODE_SPLIT)
    gate_first.set()
    _wait_for_workers(qapp, controller)
    assert controller.last_dialog is None

    # Case 2: Request #3 supersedes in-flight request #2
    controller.trigger_action(spec, "PlaybookViewer", text="Get-Service")
    assert started_second.wait(timeout=2.0)
    controller.trigger_action(spec, "PlaybookViewer", text="Get-Process")
    assert _wait_until(qapp, lambda: controller.last_dialog is not None)
    assert controller.last_dialog.output_edit.toPlainText() == "FRESH-3"

    # Releasing superseded #2 must NOT overwrite #3's dialog
    gate_second.set()
    _wait_for_workers(qapp, controller)
    assert controller.last_dialog.output_edit.toPlainText() == "FRESH-3"


def test_offline_errors_emit_clean_status_without_crashing_or_mutating_panes(
    shell_window_factory, qapp: QApplication
) -> None:
    error_cases = [
        lambda _u, _p, _t: (_ for _ in ()).throw(
            urllib.error.URLError(ConnectionRefusedError("refused"))
        ),
        lambda _u, _p, _t: (_ for _ in ()).throw(TimeoutError("timed out")),
        lambda _u, _p, _t: b"{not-valid-json",
    ]

    for transport in error_cases:
        client = OllamaClient(transport=transport)
        win = shell_window_factory(initial_mode=MODE_SCRIPTS, ollama_client=client)
        controller = win.ollama_controller
        raw_console = win.scripts_workspace.console_view.raw_console
        raw_console.setPlainText("Untouched evidence line")

        toasts: list[str] = []
        win.event_bus.status_toast_requested.connect(lambda msg, _ms: toasts.append(msg))

        failures: list[str] = []
        loop = QEventLoop()
        controller.request_failed.connect(lambda _id, msg: (failures.append(msg), loop.quit()))

        controller.trigger_action(
            OLLAMA_ACTIONS_BY_ID["summarize_console_ticket"],
            "Raw Console",
            text=raw_console.toPlainText(),
        )
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
        _wait_for_workers(qapp, controller)

        assert len(failures) == 1
        assert any("Ollama: running" in t for t in toasts)
        assert any("Ollama error" in t for t in toasts)
        assert controller.last_dialog is None
        assert raw_console.toPlainText() == "Untouched evidence line"
