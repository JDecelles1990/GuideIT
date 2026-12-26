"""Offscreen PySide6 tests for Playbook Editor Pass 4 AI drawer, chips, modal & reciprocal links."""

from __future__ import annotations

import shutil
import sys
import threading
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox, QPushButton

from guideit_master import paths
from guideit_master.guideit.indexer import build_index
from guideit_master.guideit.search import get_playbook_by_id, search_playbooks
from guideit_master.guideit.ui.widgets.draft_from_notes_dialog import DraftFromNotesDialog
from guideit_master.models.playbook_editor_schemas import (
    REQUIRED_SECTIONS,
    BilingualClientUpdateResponse,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookLinkSuggestion,
    ScriptLinkSuggestion,
    SuggestMetadataAndLinksResponse,
)
from guideit_master.psstore.repositories.catalog_repo import CatalogRepo, ScriptRecord
from guideit_master.services.playbook_ollama_service import (
    OllamaConfig,
    OllamaHealthStatus,
)
from guideit_master.ui.shell_window import MODE_PLAYBOOKS

REPO_ROOT = Path(__file__).resolve().parents[1]


class _FakeOllamaService:
    """Deterministic in-memory stand-in for PlaybookOllamaService (zero HTTP calls)."""

    def __init__(self) -> None:
        self.config = OllamaConfig()
        self.context_builder = None
        self.health = OllamaHealthStatus(
            available=True,
            model_installed=True,
            installed_models=["qwen3.5:4b"],
            error=None,
        )
        self.enhance_resp = EnhanceSectionResponse(
            rewritten_markdown="Improved L1 step checking jsmith@example.com.",
            checklist_additions=["Verify Event 4740"],
            pii_warnings=[],
        )
        self.suggest_resp = SuggestMetadataAndLinksResponse()
        self.bilingual_resp = BilingualClientUpdateResponse(
            client_update_en="We resolved the issue on your workstation and verified access.",
            client_update_fr="Nous avons résolu le problème sur votre poste et vérifié l'accès.",
            pii_warnings=[],
        )
        self.draft_resp = DraftFromNotesResponse(
            title="Drafted VPN Timeout Fix",
            domain="04_Network_VPN_VoIP",
            tier="L2",
            risk_level="low",
            tags=["vpn_tunnel"],
            sections={
                "Fast Triage (Under 2 Minutes)": "Confirm if VPN drops on Wi-Fi only.",
                "Read-Only Diagnostics (L1-L2)": "Check adapter status and DNS.",
            },
            playbook_links=[
                PlaybookLinkSuggestion(
                    playbook_id="net-001",
                    target_section="Fast Triage (Under 2 Minutes)",
                    reason="Related DNS/VPN triage",
                )
            ],
            script_links=[
                ScriptLinkSuggestion(
                    script_path="02_Network/Get-NetworkSnapshot.ps1",
                    target_section="Read-Only Diagnostics (L1-L2)",
                    suggested_params={},
                    reason="Read-only network snapshot",
                )
            ],
            pii_warnings=[],
        )
        self.enhance_gate: threading.Event | None = None

    def check_health(self) -> OllamaHealthStatus:
        return self.health

    def enhance_section(self, draft, focused_section, user_instruction=""):
        if self.enhance_gate is not None:
            self.enhance_gate.wait(2.0)
        return self.enhance_resp

    def suggest_metadata_and_links(self, draft, focused_section=None):
        return self.suggest_resp

    def generate_bilingual_updates(self, draft):
        return self.bilingual_resp

    def draft_from_notes(self, raw_notes):
        return self.draft_resp


def _wait_until(qapp, predicate, timeout_ms: int = 3000) -> bool:
    for _ in range(max(1, timeout_ms // 25)):
        qapp.processEvents()
        if predicate():
            return True
        QTest.qWait(25)
    qapp.processEvents()
    return predicate()


def _setup_isolated_env(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(data_dir))
    bundle_dir = tmp_path / "bundle"
    for folder in ("playbooks", "powershell_scripts", "taxonomy", "templates", "docs"):
        shutil.copytree(REPO_ROOT / folder, bundle_dir / folder)
    guideit_db = data_dir / "guideit.db"
    ps_db = data_dir / "powershell_store.db"
    build_index(bundle_dir, db_path=guideit_db, user_playbooks_dir=data_dir / "user_playbooks")
    repo = CatalogRepo(db_path=ps_db)
    repo.upsert_script(
        ScriptRecord(
            relative_path="02_Network/Get-NetworkSnapshot.ps1",
            category="Network",
            filename="Get-NetworkSnapshot.ps1",
            title="Get Network Snapshot",
            synopsis="Read-only network snapshot.",
            risk_level="read_only",
            requires_admin=False,
            params=[],
            sha256="net123",
        )
    )
    repo.upsert_script(
        ScriptRecord(
            relative_path="04_Devices/Reset-PrintSpooler.ps1",
            category="Devices",
            filename="Reset-PrintSpooler.ps1",
            title="Reset Print Spooler",
            synopsis="Restarts Print Spooler.",
            risk_level="remediation",
            requires_admin=True,
            params=[{"name": "ClearQueueFiles", "type": "bool", "default": True}],
            sha256="prt456",
        )
    )
    return bundle_dir, data_dir, guideit_db, ps_db


def _fill_valid_new_playbook(editor, title: str = "Manual Offline Playbook") -> None:
    editor.title_input.setText(title)
    editor.keywords_en_input.setText("offline test symptom")
    editor.keywords_fr_input.setText("symptome test hors ligne")
    editor.last_verified_input.setText(date.today().isoformat())
    editor.tools_input.setText("PowerShell")
    editor.tag_input.setText("account_lockout")
    editor._add_tag_from_input()
    for sec in REQUIRED_SECTIONS:
        editor.section_edits[sec].setPlainText(f"Steps for {sec}.")


def test_offline_parity_disables_ai_keeps_manual_editor_working(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    fake_svc.health = OllamaHealthStatus(
        available=False, model_installed=False, installed_models=[], error="Connection refused"
    )
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor("01_Identity_AD_Entra")
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.text() == "Ollama offline")
    assert editor.ollama_status_pill.property("status") == "offline"
    assert editor.ai_suggest_btn.isEnabled() is False
    assert editor.ai_draft_notes_btn.isEnabled() is False
    assert editor.ai_bilingual_btn.isEnabled() is False
    assert all(not b.isEnabled() for b in editor.section_enhance_buttons.values())

    # Manual creation, save, and FTS5 search remain 100% functional
    _fill_valid_new_playbook(editor, "Offline Manual Verification Guide")
    new_id = editor.id_input.text().strip()
    assert editor.trigger_save() is True
    qapp.processEvents()
    assert pw.right_stack.currentIndex() == 0
    hits = search_playbooks(guideit_db, "Offline Manual Verification", root_dir=bundle_dir)
    assert hits.hits and hits.hits[0].id == new_id


def test_per_section_enhance_diff_pii_banner_append_replace_and_undo(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    fake_svc.enhance_resp = EnhanceSectionResponse(
        rewritten_markdown="New improved line for jsmith@example.com.",
        checklist_additions=["Check Event ID 4740"],
        pii_warnings=["[PII_EMAIL] Potential real email detected."],
    )
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor()
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")

    sec = "Fast Triage (Under 2 Minutes)"
    edit = editor.section_edits[sec]
    edit.setPlainText("Original triage step.")

    # Dismiss leaves text untouched
    editor.trigger_enhance_section(sec)
    assert _wait_until(qapp, lambda: editor.ai_drawer.isVisible())
    assert editor.ai_drawer_pii_banner.isVisible() is True
    assert "PII_EMAIL" in editor.ai_drawer_pii_banner.text()
    editor.ai_dismiss_btn.click()
    assert edit.toPlainText() == "Original triage step."

    # Append appends cleanly
    editor.trigger_enhance_section(sec)
    assert _wait_until(qapp, lambda: editor.ai_drawer.isVisible())
    editor.ai_append_btn.click()
    assert "Original triage step." in edit.toPlainText()
    assert "New improved line" in edit.toPlainText()

    # Replace replaces only focused section and Ctrl+Z reverses in one step
    prev_text = edit.toPlainText()
    editor.trigger_enhance_section(sec)
    assert _wait_until(qapp, lambda: editor.ai_drawer.isVisible())
    editor.ai_replace_btn.click()
    assert edit.toPlainText() == "New improved line for jsmith@example.com."

    edit.setFocus()
    QTest.keyClick(edit, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert edit.toPlainText() == prev_text


def test_suggest_tags_and_links_chips_badges_dedup_and_psstore_insert(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    fake_svc.suggest_resp = SuggestMetadataAndLinksResponse(
        suggested_tags=["account_lockout", "kerberos_auth"],
        bilingual_keywords={"locked out": ["compte verrouillé"]},
        playbook_links=[
            PlaybookLinkSuggestion(
                playbook_id="m365-001",
                target_section="Fast Triage (Under 2 Minutes)",
                reason="Outlook auth loop",
            )
        ],
        script_links=[
            ScriptLinkSuggestion(
                script_path="02_Network/Get-NetworkSnapshot.ps1",
                target_section="Read-Only Diagnostics (L1-L2)",
                suggested_params={},
                reason="Inspect adapter",
            ),
            ScriptLinkSuggestion(
                script_path="04_Devices/Reset-PrintSpooler.ps1",
                target_section="Remediation (Confirm Before Running)",
                suggested_params={"ClearQueueFiles": True},
                reason="Reset stuck spooler",
            ),
        ],
    )
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor()
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")
    editor._tags = ["account_lockout"]
    editor._render_tag_pills()

    editor.trigger_suggest_metadata_and_links()
    assert _wait_until(qapp, lambda: editor.ai_chips_panel.isVisible())

    # Insert remediation script reference -> lands in Remediation section with confirmation prefix
    editor._insert_psstore_reference(fake_svc.suggest_resp.script_links[1])
    rem_text = editor.section_edits["Remediation (Confirm Before Running)"].toPlainText()
    assert "REMEDIATION — CONFIRM BEFORE RUNNING" in rem_text
    assert "psstore://04_Devices/Reset-PrintSpooler.ps1" in rem_text

    # Accept All adds unique tags/links without duplicates
    editor.ai_chips_accept_all_btn.click()
    qapp.processEvents()
    assert editor._tags.count("account_lockout") == 1
    assert "kerberos_auth" in editor._tags
    assert "m365-001" in editor._related_ids
    assert "02_Network/Get-NetworkSnapshot.ps1" in editor._linked_scripts
    assert editor._linked_scripts.count("04_Devices/Reset-PrintSpooler.ps1") == 1


def test_reciprocal_link_applied_on_save_only_and_frozen_never_touches_bundle(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    bundled_target = bundle_dir / "playbooks" / "02_M365_Email_Collab" / "m365-001-outlook-auth-loop.md"
    orig_bundled_text = bundled_target.read_text(encoding="utf-8")

    fake_svc = _FakeOllamaService()
    fake_svc.suggest_resp = SuggestMetadataAndLinksResponse(
        playbook_links=[
            PlaybookLinkSuggestion(
                playbook_id="m365-001",
                target_section="Fast Triage (Under 2 Minutes)",
                reason="Outlook auth link",
            )
        ]
    )
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    # Simulate frozen mode to prove _MEIPASS / bundle is never mutated
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_dir), raising=False)

    pw.open_new_playbook_editor("01_Identity_AD_Entra")
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")
    _fill_valid_new_playbook(editor, "Reciprocal Link Source Playbook")
    src_id = editor.id_input.text().strip()

    editor.reciprocal_link_cb.setChecked(True)
    editor.trigger_suggest_metadata_and_links()
    assert _wait_until(qapp, lambda: editor.ai_chips_panel.isVisible())
    editor.ai_chips_accept_all_btn.click()

    # Target overlay MUST NOT exist before Save!
    user_target = data_dir / "user_playbooks" / "02_M365_Email_Collab" / "m365-001-outlook-auth-loop.md"
    assert not user_target.exists()
    assert src_id in editor.queued_reciprocal_ids or "m365-001" in editor.queued_reciprocal_ids

    # Save creates source + reciprocal target in user_playbooks/ only
    assert editor.trigger_save() is True
    qapp.processEvents()
    assert user_target.is_file()
    assert src_id in user_target.read_text(encoding="utf-8")
    assert bundled_target.read_text(encoding="utf-8") == orig_bundled_text

    reloaded_target = get_playbook_by_id(guideit_db, "m365-001")
    assert reloaded_target is not None
    assert src_id in reloaded_target["related_ids"]
    assert reloaded_target["is_override"] is True


def test_bilingual_client_update_generator_apply_both_and_fr_only(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor()
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")

    editor.client_en_edit.setPlainText("Existing EN")
    editor.trigger_generate_bilingual_updates()
    assert _wait_until(qapp, lambda: editor.ai_drawer.isVisible())
    editor.ai_apply_fr_btn.click()
    assert editor.client_en_edit.toPlainText() == "Existing EN"
    assert "résolu" in editor.client_fr_edit.toPlainText()

    editor.trigger_generate_bilingual_updates()
    assert _wait_until(qapp, lambda: editor.ai_drawer.isVisible())
    editor.ai_apply_both_btn.click()
    assert "resolved" in editor.client_en_edit.toPlainText()
    assert "résolu" in editor.client_fr_edit.toPlainText()


def test_draft_from_notes_modal_populates_form_routes_links_and_confirms_dirty(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor()
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")

    # Dialog generates DraftFromNotesResponse asynchronously
    dlg = DraftFromNotesDialog(editor.ollama_worker, parent=editor)
    dlg.notes_edit.setPlainText("User VPN drops every 10 minutes on Wi-Fi.")
    dlg.trigger_generate()
    assert _wait_until(qapp, lambda: dlg.result_response is not None)
    resp = dlg.result_response

    # Dirty editor prompts confirmation; No aborts replacement
    editor.title_input.setText("Existing Unsaved Title")
    mock_no = MagicMock(return_value=QMessageBox.StandardButton.No)
    monkeypatch.setattr("guideit_master.guideit.ui.widgets.playbook_editor.QMessageBox.question", mock_no)
    assert editor.apply_draft_from_notes(resp) is False
    assert editor.title_input.text() == "Existing Unsaved Title"
    mock_no.assert_called_once()

    # Yes populates form and routes link suggestions into review chips
    monkeypatch.setattr(
        "guideit_master.guideit.ui.widgets.playbook_editor.QMessageBox.question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    assert editor.apply_draft_from_notes(resp) is True
    assert editor.title_input.text() == "Drafted VPN Timeout Fix"
    assert "vpn_tunnel" in editor._tags
    assert editor.ai_chips_panel.isVisible() is True
    assert "net-001" not in editor._related_ids  # Routed to review chips, not silently linked!


def test_ai_cancellation_stale_drop_and_worker_shutdown(
    tmp_path: Path, monkeypatch, shell_window_factory, qapp
) -> None:
    bundle_dir, _data_dir, guideit_db, ps_db = _setup_isolated_env(tmp_path, monkeypatch)
    fake_svc = _FakeOllamaService()
    gate = threading.Event()
    fake_svc.enhance_gate = gate

    win = shell_window_factory(
        scripts_dir=bundle_dir / "powershell_scripts",
        db_path=ps_db,
        playbooks_root_dir=bundle_dir,
        guideit_db=guideit_db,
        initial_mode=MODE_PLAYBOOKS,
    )
    win.show()
    pw = win.playbooks_workspace
    editor = pw.editor
    editor.set_ollama_service(fake_svc)

    pw.open_new_playbook_editor()
    assert _wait_until(qapp, lambda: editor.ollama_status_pill.property("status") == "ok")

    editor.trigger_enhance_section("Fast Triage (Under 2 Minutes)")
    assert editor.ai_cancel_btn.isVisible() is True

    # Cancel mid-flight and release gate -> late completion must be dropped silently
    editor.cancel_active_ai()
    gate.set()
    QTest.qWait(100)
    qapp.processEvents()
    assert editor.ai_drawer.isVisible() is False
    assert editor.ai_cancel_btn.isVisible() is False

    # Clean shutdown leaves zero errors or dangling threads
    editor.shutdown_ai_worker()
