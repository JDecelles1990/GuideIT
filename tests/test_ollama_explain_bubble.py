"""Offline mocked unit + native Qt tests for the '✨ Explain Technically' floating bubble."""

from __future__ import annotations

import ast
import json
import threading
import time
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QKeyEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QLabel, QMenu

from guideit_master.ai.ollama_explain_service import (
    OllamaExplainClient,
    OllamaExplainError,
)
from guideit_master.ai.ollama_explain_spec import (
    EXPLAIN_SYSTEM_PROMPT,
    OLLAMA_EXPLAIN_MODEL,
    OLLAMA_EXPLAIN_NUM_PREDICT,
    OLLAMA_EXPLAIN_TEMPERATURE,
    OLLAMA_FIXED_NUM_CTX,
    OLLAMA_HOST_DEFAULT,
    ExplainRequest,
    build_bounded_context,
    build_explain_user_prompt,
    compute_clamped_bubble_pos,
    normalize_qt_text,
)
from guideit_master.services.ollama_service import SCOPE_CONSOLE_DOC, SCOPE_PLAYBOOK_DOC, SCOPE_SCRIPT_DOC
from guideit_master.ui.dialogs.import_drafts_dialog import ImportPlaybookDraftsDialog
from guideit_master.ui.explain_context_helper import (
    EXPLAIN_ACTION_ID,
    EXPLAIN_ACTION_LABEL,
    build_explain_context_menu,
)
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parents[1]


def _wait_until(qapp: QApplication, predicate, timeout_ms: int = 3000) -> bool:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    qapp.processEvents()
    return bool(predicate())


def _find_explain_action(menu: QMenu):
    for action in menu.actions():
        if action.data() == EXPLAIN_ACTION_ID or action.text() == EXPLAIN_ACTION_LABEL:
            return action
    return None


def _ndjson(content: str, *, done: bool = False) -> bytes:
    return (json.dumps({"message": {"content": content}, "done": done}) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# 1. Pure Spec, Prompt, Context Window & Positioning Tests
# ---------------------------------------------------------------------------


def test_spec_constants_static_prompt_and_payload_contract() -> None:
    recorded: list[tuple[str, dict[str, Any], float, float]] = []

    def fake_transport(url: str, payload: dict[str, Any], ct: float, rt: float):
        recorded.append((url, payload, ct, rt))
        yield _ndjson("Checks Entra ")
        yield _ndjson("join status.", done=True)

    client = OllamaExplainClient(transport=fake_transport)
    assert client.chat_url == f"{OLLAMA_HOST_DEFAULT}/api/chat"
    assert "/v1" not in client.chat_url

    req = ExplainRequest(
        selected_text="dsregcmd /status\u2029",
        surrounding_context="Run\r\ndsregcmd /status\u2029to inspect PRT.",
        source_pane="playbook_viewer",
        language="en",
    )
    deltas = list(client.stream_explain(req))
    assert "".join(deltas) == "Checks Entra join status."

    assert len(recorded) == 1
    url, payload, connect_t, read_t = recorded[0]
    assert url == "http://127.0.0.1:11434/api/chat"
    assert "/v1" not in url
    assert connect_t == 2.0
    assert read_t == 15.0

    assert payload["model"] == OLLAMA_EXPLAIN_MODEL == "qwen3.5:4b"
    assert payload["think"] is False
    assert payload["stream"] is True
    assert payload["options"] == {
        "num_ctx": OLLAMA_FIXED_NUM_CTX,
        "temperature": OLLAMA_EXPLAIN_TEMPERATURE,
        "num_predict": OLLAMA_EXPLAIN_NUM_PREDICT,
    }
    assert payload["options"]["num_ctx"] == 16384
    assert payload["options"]["num_predict"] == 220
    assert payload["options"]["temperature"] == 0.1

    sys_msg, usr_msg = payload["messages"]
    assert sys_msg == {"role": "system", "content": EXPLAIN_SYSTEM_PROMPT}
    assert (
        "If an error code, parameter, or vendor term is ambiguous without full logs or "
        "environment context, explicitly state what is missing instead of guessing."
        in EXPLAIN_SYSTEM_PROMPT
    )
    assert (
        "Respond in the language requested by the user message (English or Quebec French). "
        "Return ONLY the explanation—no greeting, no preamble, no markdown code fences "
        "around the whole answer, and no closing remarks."
        in EXPLAIN_SYSTEM_PROMPT
    )
    assert "\u2029" not in usr_msg["content"]
    assert "\r" not in usr_msg["content"]
    assert "Language: English" in usr_msg["content"]
    assert "Context source: Playbook" in usr_msg["content"]

    fr_prompt = build_explain_user_prompt(
        ExplainRequest(
            selected_text="0x80070005",
            surrounding_context="Access denied",
            source_pane="raw_console",
            language="fr",
        )
    )
    assert "Language: Français (Québec)" in fr_prompt
    assert "Context source: PowerShell Console Output" in fr_prompt


def test_normalize_qt_text_and_bounded_context() -> None:
    assert normalize_qt_text("  line1\u2029line2\r\nline3\rline4  ") == (
        "line1\nline2\nline3\nline4"
    )
    assert normalize_qt_text("") == ""

    prefix = "A" * 500
    target = "0x80070005"
    suffix = "B" * 500
    full = f"{prefix}\r\n{target}\u2029{suffix}"
    start = full.index(target)
    end = start + len(target)
    ctx = build_bounded_context(full, start, end, max_radius=200)
    assert target in ctx
    assert "\u2029" not in ctx
    assert "\r" not in ctx
    assert ctx.startswith("…")
    assert ctx.endswith("…")
    assert len(ctx) <= 420


def test_compute_clamped_bubble_pos_edges_and_negative_monitor() -> None:
    bounds = (0, 0, 1280, 720)
    # Normal interior position
    x, y = compute_clamped_bubble_pos(100, 100, 400, 260, bounds)
    assert (x, y) == (110, 110)

    # Near bottom-right edge -> flips left and above anchor cleanly
    x_br, y_br = compute_clamped_bubble_pos(1250, 700, 400, 260, bounds)
    assert x_br + 400 <= 1280 - 12
    assert y_br + 260 <= 720 - 12
    assert y_br < 700 - 260

    # Negative multi-monitor bounds with duck-typed QRect
    neg_bounds = QRect(-1920, -100, 1920, 1080)
    x_neg, y_neg = compute_clamped_bubble_pos(-1915, -95, 400, 260, neg_bounds)
    assert x_neg >= -1920 + 12
    assert y_neg >= -100 + 12


def test_streaming_cancel_and_error_mapping() -> None:
    # Mid-stream cooperative cancel
    emitted: list[str] = []
    cancelled = False

    def multi_chunk_transport(_u, _p, _ct, _rt):
        yield _ndjson("Part 1 ")
        yield _ndjson("Part 2 ")
        yield _ndjson("Part 3", done=True)

    client = OllamaExplainClient(transport=multi_chunk_transport)
    req = ExplainRequest("Get-WinEvent", "Get-WinEvent -LogName System", "script_source")
    for delta in client.stream_explain(req, is_cancelled=lambda: cancelled):
        emitted.append(delta)
        cancelled = True
    assert emitted == ["Part 1 "]

    # Connection refused -> concise offline error
    def offline_transport(_u, _p, _ct, _rt):
        raise ConnectionRefusedError("refused")

    offline_client = OllamaExplainClient(transport=offline_transport)
    with pytest.raises(OllamaExplainError) as offline_exc:
        list(offline_client.stream_explain(req))
    assert (
        str(offline_exc.value)
        == "Ollama offline at 127.0.0.1:11434 — start Ollama to use ✨ Explain"
    )
    assert offline_exc.value.is_offline is True

    # HTTP 404 -> concise missing model message
    def missing_model_transport(_u, _p, _ct, _rt):
        raise urllib.error.HTTPError(
            "http://127.0.0.1:11434/api/chat",
            404,
            "Not Found",
            {},
            None,
        )

    missing_client = OllamaExplainClient(transport=missing_model_transport)
    with pytest.raises(OllamaExplainError) as missing_exc:
        list(missing_client.stream_explain(req))
    assert str(missing_exc.value) == "Model qwen3.5:4b not found in local Ollama"


# ---------------------------------------------------------------------------
# 2. Native Qt Context Menu, Streaming Bubble, Language Switch & Split View
# ---------------------------------------------------------------------------


def test_context_menus_gate_explain_action_by_selection_across_all_panes(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    client = OllamaExplainClient(
        transport=lambda _u, _p, _ct, _rt: iter([_ndjson("Explanation body.", done=True)])
    )
    win = shell_window_factory(initial_mode=MODE_PLAYBOOKS, explain_client=client)
    win.playbooks_workspace.navigate_to_playbook("net-001")
    qapp.processEvents()

    viewer = win.playbooks_workspace.viewer
    raw_console = win.scripts_workspace.console_view.raw_console
    code_preview = win.scripts_workspace.console_view.code_preview
    controller = win.ollama_controller

    # --- PlaybookViewer code editor ---
    assert viewer.code_widgets
    code_editor = viewer.code_widgets[0].editor
    code_editor.moveCursor(QTextCursor.MoveOperation.Start)
    assert _find_explain_action(controller.build_context_menu(SCOPE_PLAYBOOK_DOC, code_editor)) is None

    # 1-char selection must NOT show Explain Technically
    cur = code_editor.textCursor()
    cur.movePosition(QTextCursor.MoveOperation.Start)
    cur.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 1)
    code_editor.setTextCursor(cur)
    assert _find_explain_action(controller.build_context_menu(SCOPE_PLAYBOOK_DOC, code_editor)) is None

    # Multi-char selection shows Explain Technically AND preserves Copy / Select All
    code_editor.selectAll()
    pb_menu = controller.build_context_menu(SCOPE_PLAYBOOK_DOC, code_editor)
    assert _find_explain_action(pb_menu) is not None
    base_texts = [a.text() for a in pb_menu.actions() if not a.isSeparator()]
    assert any("Copy" in t for t in base_texts)
    assert any("Select All" in t for t in base_texts)

    # --- PlaybookViewer selectable prose QLabel ---
    prose_labels = [
        lbl
        for lbl in viewer.scroll_area.widget().findChildren(QLabel)
        if bool(lbl.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
    ]
    assert prose_labels
    lbl = prose_labels[0]
    lbl.setSelection(0, 0)
    assert _find_explain_action(controller.build_context_menu(SCOPE_PLAYBOOK_DOC, lbl)) is None
    lbl.setSelection(0, 5)
    lbl_menu = controller.build_context_menu(SCOPE_PLAYBOOK_DOC, lbl)
    assert _find_explain_action(lbl_menu) is not None
    lbl.setSelection(0, 0)

    # --- Raw Console ---
    raw_console.setPlainText("ERROR 0x80070005 Access is denied")
    raw_console.moveCursor(QTextCursor.MoveOperation.Start)
    assert _find_explain_action(controller.build_context_menu(SCOPE_CONSOLE_DOC, raw_console)) is None
    cur = raw_console.textCursor()
    cur.setPosition(6)
    cur.setPosition(16, QTextCursor.MoveMode.KeepAnchor)
    raw_console.setTextCursor(cur)
    rc_menu = controller.build_context_menu(SCOPE_CONSOLE_DOC, raw_console)
    assert _find_explain_action(rc_menu) is not None
    rc_texts = [a.text() for a in rc_menu.actions() if not a.isSeparator()]
    assert any("Copy" in t for t in rc_texts)
    assert any("Select All" in t for t in rc_texts)

    # --- Script Source ---
    code_preview.setPlainText("Get-WinEvent -LogName System -MaxEvents 20")
    code_preview.moveCursor(QTextCursor.MoveOperation.Start)
    assert _find_explain_action(controller.build_context_menu(SCOPE_SCRIPT_DOC, code_preview)) is None
    cur = code_preview.textCursor()
    cur.setPosition(0)
    cur.setPosition(12, QTextCursor.MoveMode.KeepAnchor)
    code_preview.setTextCursor(cur)
    sc_menu = controller.build_context_menu(SCOPE_SCRIPT_DOC, code_preview)
    assert _find_explain_action(sc_menu) is not None

    # --- Optional draft_editor (ImportPlaybookDraftsDialog) ---
    draft_dlg = ImportPlaybookDraftsDialog(
        root_dir=REPO_ROOT,
        user_playbooks_dir=tmp_path / "user_playbooks",
        inbox_dirs=[tmp_path / "empty_inbox"],
        explain_client=client,
    )
    try:
        draft_dlg.markdown_edit.setReadOnly(False)
        draft_dlg.markdown_edit.setPlainText("Test Get-WinEvent output")
        draft_dlg.markdown_edit.moveCursor(QTextCursor.MoveOperation.Start)
        no_sel = build_explain_context_menu(
            draft_dlg.markdown_edit,
            "draft_editor",
            draft_dlg._on_explain_requested,
        )
        assert _find_explain_action(no_sel) is None
        cur = draft_dlg.markdown_edit.textCursor()
        cur.setPosition(5)
        cur.setPosition(17, QTextCursor.MoveMode.KeepAnchor)
        draft_dlg.markdown_edit.setTextCursor(cur)
        with_sel = build_explain_context_menu(
            draft_dlg.markdown_edit,
            "draft_editor",
            draft_dlg._on_explain_requested,
        )
        assert _find_explain_action(with_sel) is not None
    finally:
        draft_dlg.close()
        draft_dlg.deleteLater()

    # Standard editing keys remain intact on searchable input
    win.omnibox_input.setText("alpha")
    win.omnibox_input.selectAll()
    QApplication.clipboard().setText("beta")
    win.omnibox_input.paste()
    assert win.omnibox_input.text() == "beta"
    win.omnibox_input.undo()
    assert win.omnibox_input.text() == "alpha"


def test_bubble_streaming_copy_language_switch_search_stop_and_esc_cleanup(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    en_gate = threading.Event()
    en_started = threading.Event()
    recorded_langs: list[str] = []
    lock = threading.Lock()

    def streaming_transport(_u: str, payload: dict[str, Any], _ct: float, _rt: float):
        user_content = payload["messages"][1]["content"]
        is_fr = "Français (Québec)" in user_content
        with lock:
            recorded_langs.append("fr" if is_fr else "en")
            call_num = len(recorded_langs)

        if call_num == 1:
            yield _ndjson("Windows error ")
            yield _ndjson("0x80070005 means Access Denied.", done=True)
        elif call_num == 2:
            en_started.set()
            yield _ndjson("STALE-EN-PART1 ")
            en_gate.wait(timeout=3.0)
            yield _ndjson("STALE-EN-PART2", done=True)
        else:
            yield _ndjson("Erreur Windows : ")
            yield _ndjson("accès refusé.", done=True)

    client = OllamaExplainClient(transport=streaming_transport)
    win = shell_window_factory(initial_mode=MODE_SCRIPTS, explain_client=client)
    win.show()
    qapp.processEvents()

    bubble = win.explain_bubble
    raw_console = win.scripts_workspace.console_view.raw_console
    raw_console.setPlainText("Command failed with 0x80070005 during query.")
    cur = raw_console.textCursor()
    cur.setPosition(20)
    cur.setPosition(30, QTextCursor.MoveMode.KeepAnchor)
    raw_console.setTextCursor(cur)

    # Trigger via real context menu action
    menu = win.ollama_controller.build_context_menu(SCOPE_CONSOLE_DOC, raw_console)
    explain_action = _find_explain_action(menu)
    assert explain_action is not None
    explain_action.trigger()

    assert bubble.isVisible() is True
    assert _wait_until(qapp, lambda: not bubble.is_streaming and bubble.active_worker_count == 0)
    assert bubble.explanation_text == "Windows error 0x80070005 means Access Denied."
    assert bubble.stop_btn.isVisible() is False
    assert bubble._flush_timer.isActive() is False

    # Copy button copies explanation cleanly
    copied_text = bubble.copy_explanation()
    assert copied_text == "Windows error 0x80070005 means Access Denied."
    assert QApplication.clipboard().text() == "Windows error 0x80070005 means Access Denied."

    # Start second stream (EN) that blocks mid-way, then toggle EN -> FR immediately
    first_req_id = win.open_explain_bubble(
        ExplainRequest("0x80070005", "Command failed with 0x80070005", "raw_console"),
        QPoint(120, 120),
    )
    assert en_started.wait(timeout=2.0)
    assert bubble.stop_btn.isVisible() is True
    fr_req_id = bubble.toggle_language()
    assert fr_req_id is not None and fr_req_id > first_req_id
    assert bubble.current_language == "fr"

    # Wait for FR response to finish, then release stalled EN stream -> stale chunks ignored
    assert _wait_until(qapp, lambda: not bubble.is_streaming and "accès refusé" in bubble.explanation_text)
    en_gate.set()
    assert _wait_until(qapp, lambda: bubble.active_worker_count == 0)
    assert "STALE-EN" not in bubble.explanation_text
    assert bubble.explanation_text == "Erreur Windows : accès refusé."

    # Search GuideIT routes through AppEventBus across Alt+1 / Alt+2 / Alt+3 with zero reparenting
    pb_ws = win.playbooks_workspace
    sc_ws = win.scripts_workspace
    for mode in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT):
        win.set_mode(mode)
        win.open_explain_bubble(
            ExplainRequest("0x80070005", "Access denied", "raw_console"),
            QPoint(150, 150),
        )
        assert _wait_until(qapp, lambda: bubble.active_worker_count == 0)
        search_events: list[str] = []
        conn = win.event_bus.search_guideit_requested.connect(search_events.append)
        try:
            term = bubble.trigger_search_guideit()
        finally:
            win.event_bus.search_guideit_requested.disconnect(conn)
        assert term == "0x80070005"
        assert search_events == ["0x80070005"]
        assert win.playbooks_workspace.search_input.text() == "0x80070005"
        assert win.mode_splitter.widget(0) is pb_ws
        assert win.mode_splitter.widget(1) is sc_ws
        assert bubble.isVisible() is False

    # Test Stop mid-stream keeps partial text copyable & Esc cleans up with zero threads
    stop_gate = threading.Event()
    stop_started = threading.Event()

    def slow_transport(_u: str, _p: dict[str, Any], _ct: float, _rt: float):
        yield _ndjson("Partial insight ")
        stop_started.set()
        stop_gate.wait(timeout=3.0)
        yield _ndjson("never shown", done=True)

    bubble.client = OllamaExplainClient(transport=slow_transport)
    bubble.show_for_request(
        ExplainRequest("Get-WinEvent", "Get-WinEvent -MaxEvents 5", "script_source"),
        QPoint(140, 140),
        bounds_widget=win,
    )
    assert stop_started.wait(timeout=2.0)
    assert _wait_until(qapp, lambda: "Partial insight" in bubble.explanation_text)
    bubble.stop_streaming()
    stop_gate.set()
    assert bubble.is_streaming is False
    assert bubble.stop_btn.isVisible() is False
    assert bubble._flush_timer.isActive() is False
    assert bubble.copy_explanation() == "Partial insight"
    assert _wait_until(qapp, lambda: bubble.active_worker_count == 0)

    # Esc key while streaming dismisses bubble and cancels active worker cleanly
    esc_gate = threading.Event()
    esc_started = threading.Event()

    def esc_transport(_u: str, _p: dict[str, Any], _ct: float, _rt: float):
        esc_started.set()
        esc_gate.wait(timeout=3.0)
        yield _ndjson("after esc", done=True)

    bubble.client = OllamaExplainClient(transport=esc_transport)
    bubble.show_for_request(
        ExplainRequest("dsregcmd", "dsregcmd /status", "playbook_viewer"),
        QPoint(160, 160),
        bounds_widget=win,
    )
    assert esc_started.wait(timeout=2.0)
    esc_event = QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    bubble.keyPressEvent(esc_event)
    esc_gate.set()
    assert bubble.isVisible() is False
    assert bubble._flush_timer.isActive() is False
    assert _wait_until(qapp, lambda: bubble.active_worker_count == 0)


def test_bubble_offline_error_shows_amber_banner_without_crashing(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    def offline_transport(_u, _p, _ct, _rt):
        raise ConnectionRefusedError("refused")

    client = OllamaExplainClient(transport=offline_transport)
    win = shell_window_factory(initial_mode=MODE_SCRIPTS, explain_client=client)
    bubble = win.explain_bubble
    bubble.show_for_request(
        ExplainRequest("0x80070005", "Access denied", "raw_console"),
        QPoint(100, 100),
        bounds_widget=win,
    )
    assert _wait_until(qapp, lambda: not bubble.is_streaming and bubble.active_worker_count == 0)
    assert bubble.error_banner.isVisible() is True
    assert "Ollama offline at 127.0.0.1:11434" in bubble.error_banner.text()
    assert bubble._flush_timer.isActive() is False


# ---------------------------------------------------------------------------
# 3. Optional Live Ollama Smoke Test (skipped unless -m live_ollama)
# ---------------------------------------------------------------------------


@pytest.mark.live_ollama
def test_live_ollama_explain_en_and_fr() -> None:
    client = OllamaExplainClient()
    en_req = ExplainRequest(
        selected_text="dsregcmd /status",
        surrounding_context="Verify Azure AD / Entra ID hybrid join status.",
        source_pane="playbook_viewer",
        language="en",
    )
    en_text = "".join(client.stream_explain(en_req)).strip()
    assert en_text

    fr_req = ExplainRequest(
        selected_text="Event ID 4740",
        surrounding_context="User account locked out on domain controller.",
        source_pane="raw_console",
        language="fr",
    )
    fr_text = "".join(client.stream_explain(fr_req)).strip()
    assert fr_text


# ---------------------------------------------------------------------------
# 4. Zero Sibling Coupling, Layer Boundary & Zero-Blur AST Audit
# ---------------------------------------------------------------------------


def test_ast_isolation_zero_blur_and_no_sibling_coupling() -> None:
    spec_path = REPO_ROOT / "src" / "guideit_master" / "ai" / "ollama_explain_spec.py"
    svc_path = REPO_ROOT / "src" / "guideit_master" / "ai" / "ollama_explain_service.py"

    checked_files = [
        REPO_ROOT / "src" / "guideit_master" / "ai" / "__init__.py",
        spec_path,
        svc_path,
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "__init__.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "explain_technically_bubble.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "explain_context_helper.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "ollama_context_menu.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "import_drafts_dialog.py",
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

    def _imports(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mods.add(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module)
        return mods

    spec_imports = _imports(spec_path)
    assert all(not m.startswith("PySide6") for m in spec_imports)
    assert all(m.split(".")[0] != "sqlite3" for m in spec_imports)

    svc_imports = _imports(svc_path)
    assert all(not m.startswith("PySide6.QtWidgets") for m in svc_imports)
    assert all(not m.startswith("PySide6.QtGui") for m in svc_imports)
    assert all(m.split(".")[0] != "sqlite3" for m in svc_imports)
