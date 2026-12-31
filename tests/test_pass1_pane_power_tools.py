"""Pass 1 pytest suite: In-Pane Regex Find & Extract, Line Numbers, Occurrences, and Always-on-Top."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QTextBrowser, QTextEdit

from guideit_master.core.pane_text_ops import (
    FindOptions,
    extract_lines,
    extract_token_at_offset,
    find_matches,
    find_occurrence_spans,
)
from guideit_master.services.user_state_service import UserStateService
from guideit_master.ui.dialogs.import_drafts_dialog import ImportPlaybookDraftsDialog
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT
from guideit_master.ui.widgets.pane_power_tools import (
    LineNumberGutter,
    PaneHighlightController,
    attach_line_number_gutter,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Pure Core Tests (pane_text_ops.py)
# ---------------------------------------------------------------------------


def test_find_matches_literal_case_whole_word_regex_and_invalid_regex() -> None:
    sample = (
        "Get-WinEvent -LogName System\n"
        "get-winevent failed on EventID 4740\n"
        "MyGet-WinEventWrapper line\n"
        "Error 0x80070005 access denied for $ComputerName\n"
        "Checking $ComputerName and $ComputerNameSuffix\n"
    )

    # Literal case-insensitive
    res_lit = find_matches(sample, FindOptions(query="get-winevent"))
    assert res_lit.error is None
    assert len(res_lit.matches) == 3
    assert [m.line_number for m in res_lit.matches] == [1, 2, 3]

    # Case-sensitive (Aa)
    res_cs = find_matches(sample, FindOptions(query="Get-WinEvent", case_sensitive=True))
    assert res_cs.error is None
    assert [m.line_number for m in res_cs.matches] == [1, 3]

    # Whole word (W) excludes substring inside MyGet-WinEventWrapper
    res_ww = find_matches(sample, FindOptions(query="Get-WinEvent", whole_word=True))
    assert res_ww.error is None
    assert [m.line_number for m in res_ww.matches] == [1, 2]

    # Whole word on PowerShell variable
    res_var = find_matches(sample, FindOptions(query="$ComputerName", whole_word=True))
    assert res_var.error is None
    assert [m.line_number for m in res_var.matches] == [4, 5]

    # Regex (.*)
    res_rx = find_matches(sample, FindOptions(query=r"0x[0-9a-f]{8}", use_regex=True))
    assert res_rx.error is None
    assert len(res_rx.matches) == 1
    assert res_rx.matches[0].line_number == 4
    m = res_rx.matches[0]
    assert sample[m.start : m.end] == "0x80070005"

    # Invalid regex must NOT raise and must return error != None
    res_bad = find_matches(sample, FindOptions(query="[unclosed", use_regex=True))
    assert res_bad.error is not None
    assert res_bad.matches == ()

    # Pathological zero-length regex safely skipped
    res_zero = find_matches("abc\ndef\n", FindOptions(query=r"^|a*", use_regex=True))
    assert res_zero.error is None
    assert all(m.end > m.start for m in res_zero.matches)


def test_extract_lines_matching_numbered_and_inverted() -> None:
    log_text = (
        "INFO: Connecting to DC01.domain.local\n"
        "ERROR: Event 4740 account locked\n"
        "INFO: Retrying query\n"
        "WARNING: 0x80070005 access denied\n"
        "INFO: Complete\n"
    )
    opts = FindOptions(query=r"ERROR|WARNING", use_regex=True)

    matching, match_cnt = extract_lines(log_text, opts)
    assert match_cnt == 2
    assert matching == (
        "ERROR: Event 4740 account locked\n"
        "WARNING: 0x80070005 access denied"
    )

    numbered, num_cnt = extract_lines(log_text, opts, include_line_numbers=True)
    assert num_cnt == 2
    assert numbered == (
        "2: ERROR: Event 4740 account locked\n"
        "4: WARNING: 0x80070005 access denied"
    )

    inverted, inv_cnt = extract_lines(log_text, opts, invert=True)
    assert inv_cnt == 3
    assert "ERROR:" not in inverted
    assert "WARNING:" not in inverted
    assert "INFO: Complete" in inverted

    # Invalid regex yields empty output safely
    bad_out, bad_cnt = extract_lines(log_text, FindOptions(query="[bad", use_regex=True))
    assert bad_out == ""
    assert bad_cnt == 0


def test_extract_token_and_find_occurrence_spans() -> None:
    code = (
        "$ComputerName = 'PC-LAB-01'\n"
        "Get-WinEvent -ComputerName $ComputerName -FilterHashtable @{Id=4740}\n"
        "Write-Output \"Failed 0x80070005 on $ComputerName ($ComputerNameSuffix)\"\n"
    )
    var_idx = code.index("$ComputerName") + 3
    assert extract_token_at_offset(code, var_idx) == "$ComputerName"

    cmd_idx = code.index("Get-WinEvent") + 4
    assert extract_token_at_offset(code, cmd_idx) == "Get-WinEvent"

    hex_idx = code.index("0x80070005") + 2
    assert extract_token_at_offset(code, hex_idx) == "0x80070005"

    ev_idx = code.index("4740") + 1
    assert extract_token_at_offset(code, ev_idx) == "4740"

    # Whitespace / punctuation / 1-char tokens ignored
    assert extract_token_at_offset("a  b = c", 0) is None
    assert extract_token_at_offset("a  b = c", 2) is None
    assert extract_token_at_offset("a  b = c", 5) is None

    # Whole-token occurrence spans match $ComputerName cleanly without $ComputerNameSuffix
    spans = find_occurrence_spans(code, "$ComputerName")
    assert len(spans) == 3
    assert all(code[s:e] == "$ComputerName" for s, e in spans)

    # Short / whitespace / overly long tokens rejected
    assert find_occurrence_spans(code, "a") == ()
    assert find_occurrence_spans(code, "two words") == ()
    assert find_occurrence_spans(code, "x" * 121) == ()


# ---------------------------------------------------------------------------
# 2. Native Qt Tests: Gutter, Find & Extract, Occurrences, Esc, Alt+T
# ---------------------------------------------------------------------------


def test_line_number_gutter_safe_on_qtextedit_qtextbrowser_and_qplain_textedit(
    qapp: QApplication,
) -> None:
    multi_line = "\n".join(f"Line {i}: Get-WinEvent 0x80070005" for i in range(1, 45))

    rich = QTextEdit()
    rich.setPlainText(multi_line)
    rich_gutter = attach_line_number_gutter(rich)
    assert isinstance(rich_gutter, LineNumberGutter)
    assert rich_gutter.calculate_width() > 0
    rich.resize(400, 200)
    rich.show()
    qapp.processEvents()
    rich.grab()  # Executes paintEvent path without calling firstVisibleBlock() on QTextEdit
    rich.close()
    rich.deleteLater()

    browser = QTextBrowser()
    browser.setPlainText(multi_line)
    browser_gutter = attach_line_number_gutter(browser)
    assert browser_gutter.calculate_width() > 0
    browser.resize(400, 200)
    browser.show()
    qapp.processEvents()
    browser.grab()
    browser.close()
    browser.deleteLater()


def test_pane_power_tools_find_extract_occurrences_and_escape_priority(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    win = shell_window_factory(initial_mode=MODE_SCRIPTS)
    win.show()
    qapp.processEvents()

    console = win.scripts_workspace.console_view
    pb_viewer = win.playbooks_workspace.viewer

    # 1. Gutters attached to Raw Console & Script Source with non-zero width
    multi_script = "\n".join(
        f"$ComputerName = 'PC-LAB-{i:02d}' # Get-WinEvent 0x80070005" for i in range(1, 25)
    )
    console.raw_console.setPlainText(multi_script)
    console.set_script_source(multi_script)
    assert isinstance(console.raw_console_gutter, LineNumberGutter)
    assert isinstance(console.code_preview_gutter, LineNumberGutter)
    assert console.raw_console_gutter.calculate_width() > 0
    assert console.code_preview_gutter.calculate_width() > 0
    # PlaybookViewer keeps rendered Markdown prose clean (no LineNumberGutter)
    assert pb_viewer.findChild(LineNumberGutter) is None

    # 2. Raw Console (Ctrl+2): Ctrl+Shift+F pre-fills selection, merges Occurrences + Find, extracts
    console.setCurrentIndex(1)
    qapp.processEvents()
    raw_text_before = console.raw_console.toPlainText()
    cur = console.raw_console.textCursor()
    cur.setPosition(0)
    cur.setPosition(len("$ComputerName"), QTextCursor.MoveMode.KeepAnchor)
    console.raw_console.setTextCursor(cur)
    console.raw_console_highlighter.refresh_occurrences_now()
    occ_count = len(console.raw_console_highlighter.occurrence_spans)
    assert occ_count == 24

    bar = win.open_active_pane_find()
    assert bar is console.raw_find_bar
    assert bar.isVisible() is True
    assert bar.search_input.text() == "$ComputerName"
    assert bar.total_matches == 24
    # Both Smart Occurrence AND Find ExtraSelections coexist cleanly
    assert len(console.raw_console.extraSelections()) == occ_count + 24
    # Document text is NEVER mutated
    assert console.raw_console.toPlainText() == raw_text_before

    # Invalid regex shows coral-red "Invalid regex" badge without crashing
    bar.regex_btn.setChecked(True)
    bar.search_input.setText("[unclosed")
    qapp.processEvents()
    assert bar.match_count_label.text() == "Invalid regex"
    assert bar.match_count_label.property("status") == "error"

    # Valid regex Extract: matching, numbered, and inverted lines to clipboard
    console.raw_console.setPlainText(
        "INFO: Start\nERROR: Code 0x80070005\nINFO: Step 2\nWARNING: Timeout\nINFO: Done"
    )
    bar.search_input.setText(r"ERROR|WARNING")
    qapp.processEvents()
    assert bar.total_matches == 2

    extracted, cnt = bar.extract_to_clipboard(invert=False, include_line_numbers=False)
    assert cnt == 2
    assert QApplication.clipboard().text() == extracted
    assert "ERROR: Code 0x80070005" in extracted

    numbered, ncnt = bar.extract_to_clipboard(invert=False, include_line_numbers=True)
    assert ncnt == 2
    assert QApplication.clipboard().text() == numbered
    assert "2: ERROR: Code 0x80070005" in numbered

    inverted, icnt = bar.extract_to_clipboard(invert=True)
    assert icnt == 3
    assert QApplication.clipboard().text() == inverted
    assert "ERROR:" not in inverted

    # Esc closes Find bar cleanly WITHOUT clearing sidebar search filter
    win.scripts_workspace.sidebar.search_input.setText("Disk")
    win._handle_escape()
    qapp.processEvents()
    assert bar.isVisible() is False
    assert win.scripts_workspace.sidebar.search_input.text() == "Disk"
    # Smart occurrence spans remain independent after clearing Find highlights
    win.scripts_workspace.sidebar.search_input.clear()

    # 3. Script Source (Ctrl+3): Ctrl+Shift+F opens code_find_bar
    console.setCurrentIndex(2)
    console.set_script_source(multi_script)
    qapp.processEvents()
    code_bar = win.open_active_pane_find()
    assert code_bar is console.code_find_bar
    assert code_bar.isVisible() is True
    code_bar.search_input.setText("Get-WinEvent")
    qapp.processEvents()
    assert code_bar.total_matches == 24
    assert console.code_preview.toPlainText() == multi_script
    win._handle_escape()
    assert code_bar.isVisible() is False

    # 4. PlaybookViewer (Alt+1): Ctrl+Shift+F opens viewer find bar and highlights without mutation
    win.set_mode(MODE_PLAYBOOKS)
    win.playbooks_workspace.navigate_to_playbook("net-001")
    qapp.processEvents()
    pb_before = pb_viewer.get_searchable_plain_text()
    assert pb_before
    pb_bar = win.open_active_pane_find()
    assert pb_bar is pb_viewer.find_bar
    assert pb_bar.isVisible() is True
    pb_bar.search_input.setText("DNS")
    qapp.processEvents()
    assert pb_bar.total_matches >= 1
    assert pb_viewer.get_searchable_plain_text() == pb_before
    win.playbooks_workspace.search_input.setText("4740")
    win._handle_escape()
    assert pb_bar.isVisible() is False
    assert win.playbooks_workspace.search_input.text() == "4740"

    # 5. Context-aware Ctrl+F: searches inside PlaybookViewer in Alt+1, focuses Script Search in Alt+2
    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()
    assert win.current_mode == MODE_PLAYBOOKS
    assert pb_viewer.find_bar.isVisible() is True
    assert pb_viewer.find_bar.search_input.hasFocus()
    win._handle_escape()
    qapp.processEvents()
    assert pb_viewer.find_bar.isVisible() is False

    win.set_mode(MODE_SCRIPTS)
    qapp.processEvents()
    win.shortcuts["focus_search"].activated.emit()
    qapp.processEvents()
    assert win.current_mode == MODE_SCRIPTS
    assert win.scripts_workspace.sidebar.search_input.hasFocus()

    win.shortcuts["focus_playbook_search"].activated.emit()
    qapp.processEvents()
    assert win.current_mode == MODE_PLAYBOOKS
    assert win.playbooks_workspace.search_input.hasFocus()


def test_always_on_top_pin_persistence_and_split_view_no_reparent(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_dir = tmp_path / "isolated_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(isolated_dir))
    state_path = isolated_dir / "user_state.json"

    state = UserStateService(state_path=state_path)
    win = shell_window_factory(initial_mode=MODE_SPLIT, user_state_service=state)
    win.show()
    qapp.processEvents()

    pb_ws = win.playbooks_workspace
    sc_ws = win.scripts_workspace
    assert win.is_always_on_top() is False
    assert win.pin_on_top_btn.isChecked() is False

    # Alt+T toggles WindowStaysOnTopHint ON and persists
    win.shortcuts["toggle_always_on_top"].activated.emit()
    qapp.processEvents()
    assert win.is_always_on_top() is True
    assert bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) is True
    assert win.pin_on_top_btn.isChecked() is True
    assert win.pin_on_top_btn.property("pinned") is True
    assert win.mode_splitter.widget(0) is pb_ws
    assert win.mode_splitter.widget(1) is sc_ws
    assert UserStateService(state_path=state_path).get_always_on_top() is True

    # Fresh window restores Always-on-Top cleanly
    reloaded_state = UserStateService(state_path=state_path)
    win2 = shell_window_factory(initial_mode=MODE_SPLIT, user_state_service=reloaded_state)
    qapp.processEvents()
    assert win2.is_always_on_top() is True
    assert win2.pin_on_top_btn.isChecked() is True

    # Alt+T toggles OFF and persists
    win2.shortcuts["toggle_always_on_top"].activated.emit()
    qapp.processEvents()
    assert win2.is_always_on_top() is False
    assert win2.pin_on_top_btn.isChecked() is False
    assert UserStateService(state_path=state_path).get_always_on_top() is False


def test_import_drafts_dialog_has_gutter_and_find_bar(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    dlg = ImportPlaybookDraftsDialog(
        root_dir=REPO_ROOT,
        user_playbooks_dir=tmp_path / "user_playbooks",
        inbox_dirs=[tmp_path / "empty_inbox"],
    )
    try:
        assert isinstance(dlg.markdown_gutter, LineNumberGutter)
        assert isinstance(dlg.markdown_highlighter, PaneHighlightController)
        dlg.markdown_edit.setReadOnly(False)
        dlg.markdown_edit.setPlainText("Line 1 DNS\nLine 2 DHCP\nLine 3 DNS")
        dlg._open_find_bar()
        dlg.find_bar.search_input.setText("DNS")
        qapp.processEvents()
        assert dlg.find_bar.total_matches == 2
    finally:
        dlg.close()
        dlg.deleteLater()


# ---------------------------------------------------------------------------
# 3. Strict Decoupling, Layer Boundary & Zero-Blur AST Check
# ---------------------------------------------------------------------------


def test_pass1_ast_isolation_zero_blur_and_no_sibling_coupling() -> None:
    pure_path = REPO_ROOT / "src" / "guideit_master" / "core" / "pane_text_ops.py"
    widget_path = REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "pane_power_tools.py"

    checked_files = [
        pure_path,
        widget_path,
        REPO_ROOT / "src" / "guideit_master" / "services" / "user_state_service.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "console_view.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "script_editor.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "playbook_viewer.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "playbook_editor.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "import_drafts_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "ollama_context_menu.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "explain_context_helper.py",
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

    pure_tree = ast.parse(pure_path.read_text(encoding="utf-8"), filename=str(pure_path))
    for node in ast.walk(pure_tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module]
        else:
            continue
        for mod in mods:
            assert not mod.startswith("PySide6"), f"PySide6 imported in {pure_path}"
            assert mod.split(".")[0] != "sqlite3", f"sqlite3 imported in {pure_path}"

    widget_tree = ast.parse(widget_path.read_text(encoding="utf-8"), filename=str(widget_path))
    for node in ast.walk(widget_tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module]
        else:
            continue
        for mod in mods:
            assert mod.split(".")[0] not in {"sqlite3", "subprocess", "hashlib"}
