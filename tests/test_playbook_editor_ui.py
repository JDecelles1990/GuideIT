"""Offscreen PySide6 end-to-end tests for Playbook Editor Pass 2 UI."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

from guideit_master import paths
from guideit_master.guideit.indexer import build_index
from guideit_master.guideit.search import get_playbook_by_id, search_playbooks
from guideit_master.models.playbook_editor_schemas import REQUIRED_SECTIONS
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parents[1]


def _setup_isolated_env(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(data_dir))
    bundle_dir = tmp_path / "bundle"
    for folder in ("playbooks", "powershell_scripts", "taxonomy", "templates", "docs"):
        shutil.copytree(REPO_ROOT / folder, bundle_dir / folder)
    db_path = data_dir / "guideit.db"
    build_index(bundle_dir, db_path=db_path, user_playbooks_dir=data_dir / "user_playbooks")
    return bundle_dir, data_dir, db_path


def _fill_valid_new_playbook(editor, title: str = "New Custom Playbook") -> None:
    editor.title_input.setText(title)
    editor.keywords_en_input.setText("custom symptom, unique diagnostic")
    editor.keywords_fr_input.setText("symptome personnalise, diagnostic unique")
    editor.last_verified_input.setText(date.today().isoformat())
    editor.tools_input.setText("PowerShell")
    editor.tag_input.setText("account_lockout")
    editor._add_tag_from_input()
    for sec in REQUIRED_SECTIONS:
        editor.section_edits[sec].setPlainText(f"Valid steps for {sec}.")
    editor.client_en_edit.setPlainText("We resolved the custom issue.")
    editor.client_fr_edit.setPlainText("Nous avons résolu le problème personnalisé.")


def test_new_playbook_flow_save_and_fts_refresh(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor

    reindexed_events = []
    win.event_bus.playbooks_reindexed.connect(lambda: reindexed_events.append(True))

    # Open New Playbook editor (Ctrl+N target)
    win._shortcut_new_playbook()
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 1
    assert editor.is_dirty is False

    # Changing domain auto-updates ID prefix
    net_idx = editor.domain_combo.findData("04_Network_VPN_VoIP")
    editor.domain_combo.setCurrentIndex(net_idx)
    qapp.processEvents()
    new_id = editor.id_input.text().strip()
    assert new_id.startswith("net-")

    _fill_valid_new_playbook(editor, "Custom DNS Timeout Recovery")
    issues = editor.run_validation_now()
    assert [i for i in issues if i.severity == "error"] == []
    assert editor.compliance_pill_btn.property("status") == "ok"
    assert editor.save_btn.isEnabled() is True

    # Save writes to GUIDEIT_DATA_DIR/user_playbooks/, updates FTS5, refreshes catalog, returns to viewer
    assert editor.trigger_save() is True
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 0
    assert pw.viewer.current_playbook_id == new_id
    assert len(reindexed_events) >= 1

    saved_files = list((data_dir / "user_playbooks" / "04_Network_VPN_VoIP").glob(f"{new_id}-*.md"))
    assert len(saved_files) == 1
    res = search_playbooks(db_path, "Custom DNS Timeout Recovery", root_dir=bundle_dir)
    assert res.hits and res.hits[0].id == new_id


def test_edit_override_and_revert_to_bundled_flow(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor

    pw.navigate_to_playbook("id-001")
    qapp.processEvents()
    orig_title = str(pw.viewer.current_record["title"])

    # Open Edit Playbook (Ctrl+E target)
    win._shortcut_edit_playbook()
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 1
    assert editor.id_input.text() == "id-001"
    for sec in REQUIRED_SECTIONS:
        assert editor.section_edits[sec].toPlainText().strip() != ""
    assert editor.revert_btn.isVisible() is False

    # Edit title and save override
    editor.title_input.setText(f"{orig_title} (Local Override)")
    assert editor.trigger_save() is True
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 0
    assert pw.viewer.current_record["is_override"] is True
    assert pw.viewer.findChild(QLabel, "overrideBadge") is not None
    assert "Local Override" in str(pw.viewer.current_record["title"])
    override_file = data_dir / "user_playbooks" / "01_Identity_AD_Entra" / "id-001-account-lockout.md"
    assert override_file.is_file()

    # Re-open editor -> Revert button is now visible
    pw.open_edit_playbook_editor("id-001")
    qapp.processEvents()
    assert editor.revert_btn.isVisible() is True
    assert editor.mode_badge.text() == "Editing Override"

    # Mock QMessageBox.question -> Yes to revert
    monkeypatch.setattr(
        "guideit_master.guideit.ui.main_window.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    editor.revert_btn.click()
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 0
    assert not override_file.exists()
    assert pw.viewer.findChild(QLabel, "overrideBadge") is None
    reloaded = get_playbook_by_id(db_path, "id-001")
    assert reloaded is not None
    assert reloaded["is_override"] is False
    assert reloaded["title"] == orig_title


def test_live_pii_and_broken_link_gate_blocks_save(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor

    pw.open_new_playbook_editor("01_Identity_AD_Entra")
    _fill_valid_new_playbook(editor, "PII Gate Validation Test")
    editor.run_validation_now()
    assert editor.save_btn.isEnabled() is True

    # Real email triggers 500ms debounced compliance error and disables Save
    editor.section_edits["Read-Only Diagnostics (L1-L2)"].setPlainText(
        "Contact john.smith@acme-corp.example for details."
    )
    assert editor._validation_timer.isActive() is True
    for _ in range(40):
        QTest.qWait(50)
        qapp.processEvents()
        if not editor._validation_timer.isActive():
            break
    assert not editor._validation_timer.isActive()
    assert editor.save_btn.isEnabled() is False
    assert editor.compliance_pill_btn.property("status") == "err"
    assert any(i.code == "PII_EMAIL" for i in editor.last_issues)

    # Clicking compliance pill expands issue list
    editor.compliance_pill_btn.click()
    qapp.processEvents()
    assert editor.issues_panel.isVisible() is True
    assert "PII_EMAIL" in editor.issues_panel.toPlainText()

    # Replace with approved placeholder clears PII error and re-enables Save
    editor.section_edits["Read-Only Diagnostics (L1-L2)"].setPlainText(
        "Contact jsmith@example.com for details."
    )
    editor.run_validation_now()
    assert editor.save_btn.isEnabled() is True
    assert editor.compliance_pill_btn.property("status") == "ok"

    # Broken linked_scripts entry disables Save; removing it re-enables Save
    editor.script_combo.setEditText("99_Missing/Does-Not-Exist.ps1")
    editor._add_script_from_picker()
    editor.run_validation_now()
    assert editor.save_btn.isEnabled() is False
    assert any(i.code == "BROKEN_LINKED_SCRIPT" for i in editor.last_issues)

    editor._remove_linked_script("99_Missing/Does-Not-Exist.ps1")
    editor.run_validation_now()
    assert editor.save_btn.isEnabled() is True
    assert editor.compliance_pill_btn.property("status") == "ok"


def test_dirty_state_guard_and_split_view_stability(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor_parent_before = editor.parent()
    pw_parent_before = pw.parent()

    pw.open_edit_playbook_editor("id-001")
    editor.title_input.setText("Dirty Unsaved Edit")
    assert editor.is_dirty is True

    # Cancel choice keeps editing
    mock_q = MagicMock(return_value=QMessageBox.StandardButton.Cancel)
    monkeypatch.setattr("guideit_master.guideit.ui.main_window.QMessageBox.question", mock_q)
    assert pw.request_cancel_editor() is False
    assert pw.right_stack.currentIndex() == 1
    mock_q.assert_called_once()

    # Selecting another playbook from left catalog invokes dirty guard and stays on index 1 on Cancel
    pw._on_result_selected("win-001")
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 1
    assert mock_q.call_count == 2

    # Mode switching Alt+1 / Alt+2 / Alt+3 never reparents widgets
    for mode in (MODE_SPLIT, MODE_SCRIPTS, MODE_PLAYBOOKS, MODE_SPLIT):
        win.set_mode(mode)
        qapp.processEvents()
        assert editor.parent() is editor_parent_before
        assert pw.parent() is pw_parent_before
        assert pw.right_stack.currentIndex() == 1

    # Discard choice exits editor cleanly
    mock_discard = MagicMock(return_value=QMessageBox.StandardButton.Discard)
    monkeypatch.setattr("guideit_master.guideit.ui.main_window.QMessageBox.question", mock_discard)
    assert pw.request_cancel_editor() is True
    assert pw.right_stack.currentIndex() == 0
    assert editor.is_dirty is False


def test_shortcut_safety_native_edit_keys_and_ctrl_s(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor

    # Confirm global Ctrl+S stays bound to report export
    ctrl_s_keys = [k.toString() for k in win.shortcuts["save_html_report"].keys()]
    assert "Ctrl+S" in ctrl_s_keys
    assert editor.save_shortcut.key().toString() == "Ctrl+Shift+S"

    pw.open_new_playbook_editor()
    qapp.processEvents()
    focused_sections: list[str] = []
    editor.focused_section_changed.connect(focused_sections.append)

    triage_edit = editor.section_edits["Fast Triage (Under 2 Minutes)"]
    triage_edit.setFocus()
    triage_edit.setPlainText("hello world")
    qapp.processEvents()
    assert "Fast Triage (Under 2 Minutes)" in focused_sections

    # Ctrl+A selects all, Ctrl+Z undoes inside the section box
    QTest.keyClick(triage_edit, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    assert triage_edit.textCursor().selectedText() == "hello world"

    QTest.keyClick(triage_edit, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(triage_edit, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert "hello world" in triage_edit.toPlainText()

    triage_edit.insertPlainText(" extra")
    QTest.keyClick(triage_edit, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert not triage_edit.toPlainText().endswith(" extra")


def test_auto_playbook_id_tracks_domain_subcategory_and_toggle(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, db_path = _setup_isolated_env(tmp_path, monkeypatch)
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        playbooks_root_dir=bundle_dir,
        guideit_db=db_path,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor

    # + New starts with Auto checked and Playbook ID read-only
    pw.open_new_playbook_editor("04_Network_VPN_VoIP")
    qapp.processEvents()
    assert editor.auto_id_cb.isVisible() is True
    assert editor.auto_id_cb.isChecked() is True
    assert editor.id_input.isReadOnly() is True
    assert editor.id_input.text().startswith("net-0")

    # Switching subcategory selects corresponding 1xx / 2xx / 3xx block
    for sub_id, expected in (
        ("dns_dhcp_wifi_voip", "net-101"),
        ("smb_vpn_tunnels", "net-201"),
        ("ethernet_proxy_filtering", "net-301"),
    ):
        idx = editor.subcategory_combo.findData(sub_id)
        assert idx >= 0
        editor.subcategory_combo.setCurrentIndex(idx)
        qapp.processEvents()
        assert editor.id_input.text() == expected
        assert f"net-{expected.split('-')[1][0]}xx" in editor.subcategory_combo.currentText()

    # Unchecking Auto unlocks manual editing; re-checking restores auto ID
    editor.auto_id_cb.setChecked(False)
    qapp.processEvents()
    assert editor.id_input.isReadOnly() is False
    editor.id_input.setText("net-999")
    editor.auto_id_cb.setChecked(True)
    qapp.processEvents()
    assert editor.id_input.isReadOnly() is True
    assert editor.id_input.text() == "net-301"

    # Sidebar-selected subcategory pre-populates + New with matching domain/subcat block ID
    editor.mark_saved()
    pw.request_cancel_editor()
    tree = pw.filter_sidebar.domain_tree
    printers_domain_item = tree.topLevelItem(5)  # 05_Printers_Devices
    assert printers_domain_item is not None
    tree.setCurrentItem(printers_domain_item.child(1))  # 2nd subcategory -> prt-201
    qapp.processEvents()
    pw.open_new_playbook_editor()
    qapp.processEvents()
    assert editor.domain_combo.currentData() == "05_Printers_Devices"
    assert editor.subcategory_combo.currentData() == "bluetooth_docks_displays"
    assert editor.id_input.text() == "prt-201"
