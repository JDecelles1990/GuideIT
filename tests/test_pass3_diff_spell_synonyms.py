"""Pass 3 pytest suite: Split-View Diff, Bilingual EN/FR Spell-Check, Synonyms, and Packaging."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QMenu

from guideit_master.core.spellcheck_engine import (
    add_custom_dictionary_word,
    find_misspelled_spans,
    load_custom_dictionary,
    match_word_casing,
    suggest_corrections,
)
from guideit_master.core.split_diff_engine import (
    build_unified_diff,
    compute_split_diff,
    resolve_override_baseline_pair,
)
from guideit_master.core.synonyms_engine import BilingualSynonymsEngine
from guideit_master.ui.dialogs.import_drafts_dialog import ImportPlaybookDraftsDialog
from guideit_master.ui.dialogs.split_diff_dialog import SplitDiffDialog
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Pure Split-View Diff Tests
# ---------------------------------------------------------------------------


def test_compute_split_diff_alignment_inline_spans_flags_and_hunks() -> None:
    left = "alpha\nparam([int]$Timeout = 30)\ngamma\nremove_me\nomega"
    right = "alpha\nparam([int]$Timeout = 60)\ngamma\nomega\nadded_line"

    res = compute_split_diff(left, right)
    assert res.is_identical is False
    assert res.summary.changed_lines == 1
    assert res.summary.removed_lines == 1
    assert res.summary.added_lines == 1
    assert len(res.summary.hunk_row_indices) == 3

    replace_row = next(r for r in res.rows if r.kind == "replace")
    assert replace_row.left_line_no == 2 and replace_row.right_line_no == 2
    assert replace_row.left_spans and replace_row.right_spans
    l_diff = "".join(replace_row.left_text[s.start : s.end] for s in replace_row.left_spans)
    r_diff = "".join(replace_row.right_text[s.start : s.end] for s in replace_row.right_spans)
    assert l_diff == "3"
    assert r_diff == "6"

    # Ignore whitespace & case flags
    ws_case = compute_split_diff(
        "Hello   World\nline two",
        "hello world\nLINE TWO",
        ignore_whitespace=True,
        ignore_case=True,
    )
    assert ws_case.is_identical is True
    assert ws_case.summary.hunk_row_indices == ()

    # Unified diff output contains standard headers
    udiff = build_unified_diff(left, right, left_label="base.ps1", right_label="override.ps1")
    assert "--- base.ps1" in udiff
    assert "+++ override.ps1" in udiff
    assert "-param([int]$Timeout = 30)" in udiff
    assert "+param([int]$Timeout = 60)" in udiff


def test_resolve_override_baseline_pair_and_path_traversal_guard(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    data = tmp_path / "data"
    bundled_script = bundle / "powershell_scripts" / "02_Network" / "Test-Port.ps1"
    user_script = data / "user_scripts" / "02_Network" / "Test-Port.ps1"
    bundled_script.parent.mkdir(parents=True, exist_ok=True)
    user_script.parent.mkdir(parents=True, exist_ok=True)
    bundled_script.write_text("# bundled", encoding="utf-8")
    user_script.write_text("# override", encoding="utf-8")

    b_path, u_path = resolve_override_baseline_pair(
        "02_Network/Test-Port.ps1", "script", bundle, data
    )
    assert b_path == bundled_script.resolve()
    assert u_path == user_script.resolve()

    # Path traversal and absolute paths rejected safely
    assert resolve_override_baseline_pair("../secret.ps1", "script", bundle, data) == (None, None)
    assert resolve_override_baseline_pair("02_Network/../../etc/passwd", "script", bundle, data) == (None, None)
    assert resolve_override_baseline_pair("C:/Windows/System32/cmd.exe", "script", bundle, data) == (None, None)
    assert resolve_override_baseline_pair("", "playbook", bundle, data) == (None, None)


# ---------------------------------------------------------------------------
# 2. Pure Spell-Check, Synonyms & MyThes Compiler Tests
# ---------------------------------------------------------------------------


def test_bilingual_spellcheck_it_skipping_french_elisions_and_custom_dict(
    tmp_path: Path,
) -> None:
    sample = (
        "---\n"
        "id: m365-001\n"
        "linked_scripts:\n"
        "  - 03_M365/Get-TeamsDiagnostics.ps1\n"
        "---\n\n"
        "Please verify network connectivty and check l'imprimnte before escalation.\n"
        "Valid French: Vérifier l'erreur et d'acces au serveur.\n"
        "Skip IT tokens: Get-WinEvent $ComputerName AADSTS50076 0x80070005 MFA GPO VLAN "
        "C:\\Windows\\System32 https://learn.microsoft.com psstore://04_Devices/Reset-PrintSpooler.ps1 "
        "`inline_typpo` jsmith@contoso.com 198.51.100.10 12345678-90ab-cdef-1234-567890abcdef\n"
        "```powershell\n"
        "Write-Output 'codeblock_typpo'\n"
        "```\n"
    )
    errors = find_misspelled_spans(sample, mode="bilingual")
    flagged = [e.word for e in errors]
    assert "connectivty" in flagged
    assert "imprimnte" in flagged
    assert "acces" in flagged
    # Valid French & IT tokens must NOT be flagged
    for safe in (
        "verify",
        "erreur",
        "imprimante",
        "inline_typpo",
        "codeblock_typpo",
        "WinEvent",
        "ComputerName",
        "AADSTS",
        "contoso",
        "linked_scripts",
    ):
        assert safe not in flagged, f"Unexpected false positive for '{safe}': {flagged}"

    # French elision offset skips "l'" so highlighted span equals "imprimnte"
    imp_err = next(e for e in errors if e.word == "imprimnte")
    assert sample[imp_err.start : imp_err.end] == "imprimnte"

    # Suggestions preserve casing
    en_sugg = suggest_corrections("connectivty", mode="bilingual", limit=5)
    assert any(s.lower() == "connectivity" for s in en_sugg)
    fr_sugg = suggest_corrections("imprimnte", mode="bilingual", limit=5)
    assert any(s.lower() == "imprimante" for s in fr_sugg)
    assert match_word_casing("URGENT", "critical") == "CRITICAL"
    assert match_word_casing("Error", "failure") == "Failure"

    # Custom dictionary atomic persistence under isolated tmp_path
    dict_path = tmp_path / "custom_dictionary.txt"
    add_custom_dictionary_word("connectivty", dict_path)
    loaded = load_custom_dictionary(dict_path)
    assert "connectivty" in loaded
    errors_after = find_misspelled_spans(sample, mode="bilingual", custom_words=loaded)
    assert "connectivty" not in [e.word for e in errors_after]


def test_synonyms_engine_accent_folding_casing_elision_and_mythes_compiler(
    tmp_path: Path,
) -> None:
    engine = BilingualSynonymsEngine(bundle_dir=REPO_ROOT)

    # Accent-folded French lookup
    fr_syns = engine.lookup_synonyms("probleme", preferred_lang="fr")
    assert fr_syns
    assert any(e.lang == "fr" and e.word.lower() == "incident" for e in fr_syns)

    # Casing preservation for ALL_CAPS word present in dictionary ("URGENT")
    urgent_syns = engine.lookup_synonyms("URGENT", preferred_lang="en")
    assert urgent_syns
    assert all(e.word == e.word.upper() for e in urgent_syns)

    # Elision stripping preserves "l'" outside replace span
    txt = "Consultez l'erreur dans `troubleshoot` et URGENT."
    err_pos = txt.index("erreur") + 2
    target = engine.extract_target(txt, err_pos)
    assert target is not None
    rs, re_, root, prefix = target
    assert txt[rs:re_] == "erreur"
    assert root == "erreur"
    assert prefix == "l'"

    # Inline backtick code skipped
    code_pos = txt.index("troubleshoot") + 3
    assert engine.extract_target(txt, code_pos) is None

    # MyThes v2 .dat compiler round-trip
    spec = importlib.util.spec_from_file_location(
        "build_synonyms_dict",
        REPO_ROOT / "tools" / "build_synonyms_dict.py",
    )
    assert spec is not None and spec.loader is not None
    compiler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(compiler)

    en_dat = tmp_path / "th_en_US_v2.dat"
    en_dat.write_text(
        "UTF-8\n"
        "latency|1\n"
        "(noun)|delay|lag|round-trip time (network)\n",
        encoding="utf-8",
    )
    out_gz = tmp_path / "synonyms_en_fr.json.gz"
    payload = compiler.build_dictionary(en_dat=en_dat, output_path=out_gz)
    assert out_gz.is_file()
    assert "latency" in payload["en"]
    assert "delay" in payload["en"]["latency"]
    assert "round-trip time" in payload["en"]["latency"]


# ---------------------------------------------------------------------------
# 3. Native Qt Tests: SplitDiffDialog, Overrides, Drafts Spell & Synonyms
# ---------------------------------------------------------------------------


def test_script_override_diff_button_dialog_hunks_and_sync_scroll(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_dir = tmp_path / "isolated_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(isolated_dir))

    # Create a real override in user_scripts/ matching a bundled script
    rel_path = "02_Network/Test-PortConnectivity.ps1"
    bundled_file = REPO_ROOT / "powershell_scripts" / rel_path
    override_file = isolated_dir / "user_scripts" / rel_path
    override_file.parent.mkdir(parents=True, exist_ok=True)
    original_src = bundled_file.read_text(encoding="utf-8")
    modified_src = original_src.replace(
        '"TimeoutMs", "type": "int", "default": 3000',
        '"TimeoutMs", "type": "int", "default": 5000',
    ) + "\n# Custom MSP override line\n"
    override_file.write_text(modified_src, encoding="utf-8")

    win = shell_window_factory(
        initial_mode=MODE_SCRIPTS,
        user_scripts_dir=isolated_dir / "user_scripts",
    )
    win.show()
    sc = win.scripts_workspace
    pb = win.playbooks_workspace
    sc.sync_and_refresh(show_toast=False)
    assert sc.select_and_preload_script(rel_path)
    qapp.processEvents()

    # Diff vs Bundled button visible on overridden script (on Script Source tab)
    sc.console_view.setCurrentIndex(2)
    qapp.processEvents()
    assert sc.console_view.diff_vs_bundled_btn.isVisible() is True

    dlg: SplitDiffDialog | None = win.open_active_split_diff(exec_dialog=False)
    assert dlg is not None
    try:
        assert dlg.sizeHint().height() <= 680
        assert dlg.diff_result.is_identical is False
        assert dlg.diff_result.summary.added_lines >= 1
        assert len(dlg.diff_result.summary.hunk_row_indices) >= 1

        # Hunk navigation works cleanly
        row_idx = dlg.jump_next_hunk()
        assert row_idx >= 0

        # Synchronized scroll loop guard works without recursion
        dlg.left_edit.verticalScrollBar().setValue(5)
        qapp.processEvents()
        assert dlg.right_edit.verticalScrollBar().value() == dlg.left_edit.verticalScrollBar().value()

        # Copy unified diff to clipboard
        udiff = dlg.copy_unified_diff()
        assert QApplication.clipboard().text() == udiff
        assert "--- Bundled:" in udiff
    finally:
        dlg.close()
        dlg.deleteLater()

    # Zero widget reparenting across Alt+1 / Alt+2 / Alt+3 and read-only panes have no spell underlines
    for mode in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT):
        win.set_mode(mode)
        assert win.mode_splitter.widget(0) is pb
        assert win.mode_splitter.widget(1) is sc
    assert sc.console_view.raw_console_highlighter.spell_spans == ()
    assert sc.console_view.code_preview_highlighter.spell_spans == ()

    # Non-overridden script shows toast without crashing
    assert sc.select_and_preload_script("01_System/Get-OSInformation.ps1")
    win.set_mode(MODE_SCRIPTS)
    assert sc.console_view.diff_vs_bundled_btn.isVisible() is False
    assert win.open_active_split_diff(exec_dialog=False) is None
    assert "No bundled override" in win.status_bar.currentMessage()


def test_import_drafts_spellcheck_custom_dict_synonyms_and_diff_vs_existing(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_dir = tmp_path / "isolated_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(isolated_dir))
    inbox = isolated_dir / "bridge" / "drafts"
    inbox.mkdir(parents=True, exist_ok=True)
    draft_file = inbox / "draft-printer-test.md"
    draft_content = (
        "---\n"
        "id: prt-draft-001\n"
        "domain: 05_Printers_Devices\n"
        'subject: "Printers & Peripherals"\n'
        "title: Printer Spooler Test\n"
        "tier: L1\n"
        "keywords_en: [spooler]\n"
        "keywords_fr: [spouleur]\n"
        "error_codes: [\"0x0000011b\"]\n"
        "tags: [print_spooler]\n"
        "os: [windows]\n"
        "environment: [local_endpoint]\n"
        "tools: [PowerShell]\n"
        "risk_level: low\n"
        "requires_admin: false\n"
        "last_verified: 2026-11-22\n"
        "---\n\n"
        "## Fast Triage (Under 2 Minutes)\n"
        "Please verify connectivty and troubleshoot l'imprimnte urgent.\n"
    )
    draft_file.write_text(draft_content, encoding="utf-8")

    dlg = ImportPlaybookDraftsDialog(
        root_dir=REPO_ROOT,
        user_playbooks_dir=isolated_dir / "user_playbooks",
        inbox_dirs=[inbox],
    )
    try:
        dlg.show()
        qapp.processEvents()
        dlg.markdown_edit.document().setModified(False)
        dlg.language_tools.scan_now(dlg.markdown_edit)

        # Spell-check flags typos without mutating isModified()
        assert dlg.markdown_edit.document().isModified() is False
        flagged = [e.word for e in dlg.language_tools.error_spans_for(dlg.markdown_edit)]
        assert "connectivty" in flagged
        assert "imprimnte" in flagged
        assert dlg.markdown_highlighter.spell_spans

        # Right-click correction executes in 1 Ctrl+Z undo step
        text_now = dlg.markdown_edit.toPlainText()
        typo_idx = text_now.index("connectivty")
        cur = dlg.markdown_edit.textCursor()
        cur.setPosition(typo_idx + 2)
        dlg.markdown_edit.setTextCursor(cur)
        menu: QMenu = dlg.language_tools.build_context_menu(dlg.markdown_edit)
        corr_action = next(
            (
                a
                for a in menu.actions()
                if isinstance(a.data(), tuple)
                and a.data()[0] == "spell_replace"
                and a.data()[1].lower() == "connectivity"
            ),
            None,
        )
        assert corr_action is not None
        corr_action.trigger()
        qapp.processEvents()
        assert "connectivity" in dlg.markdown_edit.toPlainText()
        dlg.markdown_edit.undo()
        assert "connectivty" in dlg.markdown_edit.toPlainText()

        # Add to Custom Dictionary writes strictly to isolated GUIDEIT_DATA_DIR
        dlg.language_tools.add_to_custom_dictionary("imprimnte")
        custom_dict_file = isolated_dir / "custom_dictionary.txt"
        assert custom_dict_file.is_file()
        assert "imprimnte" in custom_dict_file.read_text(encoding="utf-8")

        # Shift+F7 SynonymsPopup replaces in 1 Ctrl+Z undo step
        syn_idx = dlg.markdown_edit.toPlainText().index("troubleshoot")
        cur = dlg.markdown_edit.textCursor()
        cur.setPosition(syn_idx + 2)
        dlg.markdown_edit.setTextCursor(cur)
        opened = dlg.language_tools.trigger_synonyms_popup(dlg.markdown_edit)
        assert opened is True
        assert dlg.language_tools.synonyms_popup.isVisible() is True
        before_syn = dlg.markdown_edit.toPlainText()
        assert dlg.language_tools.synonyms_popup.accept_current() is True
        after_syn = dlg.markdown_edit.toPlainText()
        assert after_syn != before_syn
        dlg.markdown_edit.undo()
        assert dlg.markdown_edit.toPlainText() == before_syn

        # Diff vs Existing opens SplitDiffDialog cleanly
        diff_dlg = dlg.open_diff_vs_existing(exec_dialog=False)
        assert diff_dlg is not None
        try:
            assert diff_dlg.sizeHint().height() <= 680
            assert diff_dlg.baseline_combo is not None
        finally:
            diff_dlg.close()
            diff_dlg.deleteLater()
    finally:
        dlg.close()
        dlg.deleteLater()


# ---------------------------------------------------------------------------
# 4. Packaging Spec & Decoupling AST Audit
# ---------------------------------------------------------------------------


def test_pass3_spec_and_ast_isolation_audit() -> None:
    spec_text = (REPO_ROOT / "guideit_master.spec").read_text(encoding="utf-8")
    assert 'collect_data_files("spellchecker")' in spec_text
    assert "assets/dictionaries/synonyms_en_fr.json.gz" in spec_text
    assert "assets/dictionaries/synonyms_msp_overlay.json" in spec_text
    assert '"tools.build_synonyms_dict"' in spec_text

    pure_files = [
        REPO_ROOT / "src" / "guideit_master" / "core" / "split_diff_engine.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "spellcheck_engine.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "synonyms_engine.py",
    ]
    checked_files = [
        *pure_files,
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "split_diff_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "synonyms_popup.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "widgets" / "pane_power_tools.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "import_drafts_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "playbook_editor.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "playbook_viewer.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "main_window.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "console_view.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "launcher_view.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
        REPO_ROOT / "src" / "guideit_master" / "services" / "user_state_service.py",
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
