"""Tests for GuideIT Master Useful Tools — Pass A (Overlay Store, Modeless Window & AST Audit)."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from guideit_master.core.resources_store import (
    ALL_CATEGORIES_LABEL,
    DEFAULT_CUSTOM_CATEGORY,
    ResourcesOverlayStore,
    ResourcesViewPrefs,
    ToolResource,
    format_client_copy_text,
    has_query_placeholder,
    resolve_parameterized_url,
    suggest_title_from_url,
    validate_tool_url,
)
from guideit_master.ui.dialogs.resources_dialog import AddEditToolDialog, ResourcesDialog
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_RESOURCES_FILE = REPO_ROOT / "taxonomy" / "resources.json"


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pure_url_and_format_helpers() -> None:
    ok, err = validate_tool_url("https://mxtoolbox.com/SuperTool.aspx")
    assert ok is True and err == ""
    ok, _ = validate_tool_url("http://intranet.corp.local:8080/lookup?q={query}")
    assert ok is True
    ok, _ = validate_tool_url("https://learn.microsoft.com/en-us/search/?terms={query}")
    assert ok is True

    for bad in (
        "",
        "   ",
        "javascript:alert(1)",
        "file:///C:/Windows/System32/cmd.exe",
        "ftp://example.com/tool",
        "https://",
        "https://example.com/has space",
        "https://{query}.example.com/",
        "https://example..com/",
        "https://example.com:notaport/",
    ):
        is_valid, reason = validate_tool_url(bad)
        assert is_valid is False, f"Expected invalid URL: {bad!r}"
        assert reason

    assert suggest_title_from_url("https://mxtoolbox.com/SuperTool.aspx") == "Mxtoolbox"
    assert suggest_title_from_url("https://www.virustotal.com/gui/home") == "Virustotal"
    assert suggest_title_from_url("https://learn.microsoft.com/en-us/graph/") == "Learn Microsoft"
    assert suggest_title_from_url("https://portal.example.co.uk/app") == "Portal Example"

    assert has_query_placeholder("https://example.com/search?q={query}") is True
    assert has_query_placeholder("https://example.com/search") is False

    assert (
        resolve_parameterized_url("https://example.com/s?q={query}", "  a b/c&d=1  ")
        == "https://example.com/s?q=a%20b%2Fc%26d%3D1"
    )
    assert resolve_parameterized_url("https://example.com/s?q={query}", "   ") == "https://example.com/s?q="
    assert resolve_parameterized_url("https://example.com/static", "ignored") == "https://example.com/static"

    sample = ToolResource(
        id="t1",
        title="MXToolbox SuperTool",
        url="https://mxtoolbox.com/SuperTool.aspx",
        category="Email & DNS",
    )
    assert format_client_copy_text(sample) == "MXToolbox SuperTool — https://mxtoolbox.com/SuperTool.aspx"


def test_resources_overlay_store_crud_sort_search_and_backup(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data_a"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(data_dir))
    pre_hash = _sha256_file(BUNDLED_RESOURCES_FILE)

    store = ResourcesOverlayStore(bundle_dir=REPO_ROOT)
    bundled_tools = store.get_all_tools()
    assert len(bundled_tools) == 52
    assert all(t.is_builtin for t in bundled_tools)
    assert len(store.get_all_categories(include_custom_default=False)) == 9
    cats_with_default = store.get_all_categories(include_custom_default=True)
    assert len(cats_with_default) == 10
    assert DEFAULT_CUSTOM_CATEGORY in cats_with_default
    assert not (data_dir / "user_resources.json").exists()

    # Built-in tools cannot be deleted or edited
    first_builtin = bundled_tools[0]
    with pytest.raises(ValueError):
        store.delete_custom_tool(first_builtin.id)
    with pytest.raises(ValueError):
        store.update_custom_tool(first_builtin.id, title="Hacked")

    # Add custom tool with brand-new category and {query} template
    custom = store.add_custom_tool(
        "Teams VoIP Lookup",
        "https://voip.example.com/search?num={query}",
        "VoIP & Telecom",
        when_to_use="Check DID routing and SIP trunk status.",
        how_to_use="Copy phone number first, then click Clipboard.",
        keywords=("sip", "voip", "téléphonie"),
        personal_note="Internal carrier portal",
        is_pinned=True,
    )
    assert not custom.is_builtin
    assert custom.is_pinned is True
    assert custom.category == "VoIP & Telecom"
    assert "VoIP & Telecom" in store.get_all_categories()
    assert (data_dir / "user_resources.json").is_file()

    # Reload in a fresh store instance to prove atomic persistence
    reloaded = ResourcesOverlayStore(bundle_dir=REPO_ROOT)
    fetched = reloaded.get_tool(custom.id)
    assert fetched is not None
    assert fetched.title == "Teams VoIP Lookup"
    assert fetched.personal_note == "Internal carrier portal"

    # Update custom tool
    updated = reloaded.update_custom_tool(
        custom.id,
        title="VoIP SIP Diagnostics",
        when_to_use="Inspect SIP trunks and caller ID.",
        is_pinned=False,
    )
    assert updated.title == "VoIP SIP Diagnostics"
    assert updated.is_pinned is False

    # Accent-insensitive EN/FR search
    fr_hits = reloaded.query_tools(query="telephonie")
    assert [t.id for t in fr_hits] == [custom.id]
    email_hits = reloaded.query_tools(query="courriel")
    assert any("MXToolbox" in t.title for t in email_hits)

    # Pin, hide/unhide, reset hidden, and personal note on built-in
    assert reloaded.toggle_pin(first_builtin.id) is True
    assert reloaded.set_personal_note(first_builtin.id, "Check SPF <= 10 lookups") is not None
    second_builtin = bundled_tools[1]
    reloaded.set_hidden(second_builtin.id, True)
    assert reloaded.hidden_count() == 1
    assert all(t.id != second_builtin.id for t in reloaded.query_tools())
    assert any(t.id == second_builtin.id for t in reloaded.query_tools(show_hidden=True))
    assert reloaded.reset_hidden_builtins() == 1
    assert reloaded.hidden_count() == 0

    # Usage tracking & sorting
    reloaded.record_usage(custom.id, now_iso="2026-12-30T10:00:00+00:00")
    reloaded.record_usage(custom.id, now_iso="2026-12-30T11:00:00+00:00")
    reloaded.record_usage(first_builtin.id, now_iso="2026-12-30T12:00:00+00:00")

    most_used = reloaded.query_tools(sort_mode="most_used")
    assert most_used[0].id == custom.id
    assert most_used[0].use_count == 2
    assert most_used[1].id == first_builtin.id

    recently_used = reloaded.query_tools(sort_mode="recently_used")
    assert recently_used[0].id == first_builtin.id
    assert recently_used[1].id == custom.id

    alpha = reloaded.query_tools(sort_mode="alpha")
    assert [t.title.casefold() for t in alpha] == sorted(t.title.casefold() for t in alpha)

    # View prefs persistence
    reloaded.save_view_prefs(ResourcesViewPrefs(compact_mode=True, sort_mode="most_used"))
    assert ResourcesOverlayStore(bundle_dir=REPO_ROOT).get_view_prefs() == ResourcesViewPrefs(
        compact_mode=True,
        sort_mode="most_used",
    )

    # Export / Import JSON round-trip into isolated second data dir
    backup_path = tmp_path / "tools_backup.json"
    reloaded.export_user_bundle(backup_path)
    assert backup_path.is_file()

    # Append one invalid and one duplicate entry to verify non-destructive validation
    raw_backup = json.loads(backup_path.read_text(encoding="utf-8"))
    raw_backup["custom_tools"].append(
        {"id": "bad-js", "title": "Bad JS", "url": "javascript:alert(1)", "category": "Custom"}
    )
    raw_backup["custom_tools"].append(dict(raw_backup["custom_tools"][0]))
    backup_path.write_text(json.dumps(raw_backup, indent=2), encoding="utf-8")

    data_dir_b = tmp_path / "data_b"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(data_dir_b))
    store_b = ResourcesOverlayStore(bundle_dir=REPO_ROOT)
    imported, skipped = store_b.import_user_bundle(backup_path)
    assert imported == 1
    assert skipped == 2
    imported_tool = store_b.get_tool(custom.id)
    assert imported_tool is not None
    assert imported_tool.title == "VoIP SIP Diagnostics"
    assert store_b.get_tool(first_builtin.id).is_pinned is True  # type: ignore[union-attr]
    assert store_b.get_tool(first_builtin.id).personal_note == "Check SPF <= 10 lookups"  # type: ignore[union-attr]

    # Delete custom tool cleans overlay state
    assert store_b.delete_custom_tool(custom.id) is True
    assert store_b.get_tool(custom.id) is None
    assert store_b.delete_custom_tool("does-not-exist") is False

    # Bundled taxonomy/resources.json is 100% untouched
    assert _sha256_file(BUNDLED_RESOURCES_FILE) == pre_hash


def test_modeless_useful_tools_shell_integration_and_ui_features(
    qapp: QApplication,
    shell_window_factory,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "ui_data"
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(data_dir))
    pre_hash = _sha256_file(BUNDLED_RESOURCES_FILE)

    mock_open_url = MagicMock(return_value=True)
    monkeypatch.setattr(
        "guideit_master.ui.dialogs.resources_dialog.QDesktopServices.openUrl",
        mock_open_url,
    )

    win = shell_window_factory()
    win.show()
    qapp.processEvents()

    # Open Useful Tools modelessly
    tools_win = win.open_resources_dialog()
    qapp.processEvents()
    assert isinstance(tools_win, ResourcesDialog)
    assert tools_win.isVisible() is True
    assert tools_win.isModal() is False

    # UnifiedShellWindow stays interactive while Useful Tools is open
    for mode in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT):
        win.set_mode(mode)
        qapp.processEvents()
        assert win.current_mode == mode
    win._focus_search_input()
    qapp.processEvents()
    assert win.current_mode == MODE_SCRIPTS

    # Second open reuses exact same instance (no duplicate window)
    tools_win_2 = win.open_resources_dialog()
    assert tools_win_2 is tools_win

    # Add Tool with clipboard URL auto-fill + brand-new category
    QApplication.clipboard().setText("https://learn.microsoft.com/en-us/graph/")
    add_dlg = tools_win.open_add_tool_dialog(exec_dialog=False)
    qapp.processEvents()
    assert isinstance(add_dlg, AddEditToolDialog)
    assert add_dlg.url_input.text() == "https://learn.microsoft.com/en-us/graph/"
    assert add_dlg.title_input.text() == "Learn Microsoft"
    assert add_dlg.sizeHint().height() < 620

    add_dlg.category_combo.setCurrentText("VoIP & Telecom")
    add_dlg.pin_checkbox.setChecked(True)
    created_graph = tools_win.apply_add_tool_dialog(add_dlg)
    add_dlg.close()
    qapp.processEvents()

    combo_items = [
        tools_win.category_combo.itemText(i)
        for i in range(tools_win.category_combo.count())
    ]
    assert ALL_CATEGORIES_LABEL in combo_items
    assert "VoIP & Telecom" in combo_items
    assert created_graph.title in tools_win.visible_resource_names()

    # Add a parameterized {query} tool and test ⚡ Clipboard launch
    q_dlg = tools_win.open_add_tool_dialog(exec_dialog=False)
    q_dlg.title_input.setText("IP Lookup Query")
    q_dlg.url_input.setText("https://lookup.example.com/check?ip={query}")
    q_dlg.category_combo.setCurrentText("Network & Subnets")
    q_tool = tools_win.apply_add_tool_dialog(q_dlg)
    q_dlg.close()
    qapp.processEvents()

    assert q_tool.id in tools_win.clipboard_launch_buttons
    QApplication.clipboard().setText("198.51.100.10")
    tools_win.clipboard_launch_buttons[q_tool.id].click()
    qapp.processEvents()
    mock_open_url.assert_called()
    launched_url = mock_open_url.call_args[0][0]
    assert isinstance(launched_url, QUrl)
    assert launched_url.toString() == "https://lookup.example.com/check?ip=198.51.100.10"
    assert tools_win.store.get_tool(q_tool.id).use_count == 1  # type: ignore[union-attr]

    # 📋 Client copy format ("Title — URL")
    tools_win.client_copy_buttons[created_graph.id].click()
    qapp.processEvents()
    assert QApplication.clipboard().text() == (
        "Learn Microsoft — https://learn.microsoft.com/en-us/graph/"
    )

    # ⭐ Pinned filter pill
    tools_win.pinned_filter_btn.setChecked(True)
    qapp.processEvents()
    assert tools_win.visible_resource_names() == ["Learn Microsoft"]
    tools_win.pinned_filter_btn.setChecked(False)
    qapp.processEvents()

    # Compact / Detailed toggle persists across a fresh ResourcesDialog instance
    tools_win.view_mode_btn.setChecked(True)
    qapp.processEvents()
    assert tools_win.store.get_view_prefs().compact_mode is True
    fresh_dlg = ResourcesDialog(root_dir=REPO_ROOT, parent=None)
    qapp.processEvents()
    assert fresh_dlg.view_mode_btn.isChecked() is True
    fresh_dlg.close()
    fresh_dlg.deleteLater()

    # quit_application closes the modeless Useful Tools window cleanly
    mock_app = MagicMock()
    monkeypatch.setattr("guideit_master.ui.shell_window.QApplication.instance", lambda: mock_app)
    win.quit_application()
    assert tools_win.isVisible() is False

    assert _sha256_file(BUNDLED_RESOURCES_FILE) == pre_hash


def test_decoupling_zero_blur_and_no_forbidden_refs() -> None:
    checked_files = [
        REPO_ROOT / "src" / "guideit_master" / "paths.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "resources_store.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
    ]
    ui_only_files = {
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "widgets" / "resources_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
    }
    forbidden_ui_imports = {"sqlite3", "subprocess", "hashlib"}
    forbidden_tokens = (
        "T-Notes",
        "techpad.db",
        r"C:\Dev\T-Notes",
        "QGraphicsBlurEffect",
    )

    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            assert token not in text, f"Forbidden token {token!r} found in {path}"

        tree = ast.parse(text, filename=str(path))
        if path.name == "resources_store.py":
            for node in ast.walk(tree):
                mods = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                )
                for mod in mods:
                    top = mod.split(".")[0]
                    assert top not in {"PySide6", "sqlite3", "subprocess"}
        if path in ui_only_files:
            for node in ast.walk(tree):
                mods = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else ([node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                )
                for mod in mods:
                    top = mod.split(".")[0]
                    assert top not in forbidden_ui_imports, (
                        f"Forbidden import {mod!r} in UI file {path}"
                    )
