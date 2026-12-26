"""Tests for versioned SKILL.md workflows, Ollama prompt injection, and PowerShell Script Editor."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from guideit_master.guideit.ui.widgets.playbook_editor import PlaybookEditorForm
from guideit_master.models.playbook_editor_schemas import PlaybookDraft, PlaybookFrontmatter
from guideit_master.psstore.services import script_authoring_service as ps_author
from guideit_master.psstore.services.script_authoring_service import (
    build_starter_script_template,
    extract_script_from_ai_output,
    save_script_file,
    validate_script_content,
    validate_script_filename,
)
from guideit_master.services.catalog_context_builder import CatalogContextBuilder
from guideit_master.services.playbook_ollama_service import OllamaConfig, PlaybookOllamaService
from guideit_master.services.skill_document_service import (
    SKILL_PLAYBOOK_FORM,
    SKILL_POWERSHELL_SCRIPT,
    SkillDocumentService,
)
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT
from guideit_master.ui.skill_editor_dialog import SkillEditorDialog

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. SkillDocumentService & Version History
# ---------------------------------------------------------------------------


def test_skill_document_service_version_history_diff_restore_revert(tmp_path: Path) -> None:
    user_skills = tmp_path / "user_skills"
    svc = SkillDocumentService(root_dir=REPO_ROOT, user_skills_dir=user_skills)

    # Defaults load from bundled templates/skills/
    pb_default = svc.get_active_content(SKILL_PLAYBOOK_FORM)
    ps_default = svc.get_active_content(SKILL_POWERSHELL_SCRIPT)
    assert "Canonical GuideIT" in pb_default
    assert ".PSSTORE_META" in ps_default
    assert svc.is_customized(SKILL_PLAYBOOK_FORM) is False
    assert svc.list_versions(SKILL_PLAYBOOK_FORM) == []

    # Save v001 and v002
    v1 = svc.save_content(SKILL_PLAYBOOK_FORM, pb_default + "\n\n## Custom Rule Alpha\n", note="Rule alpha")
    assert v1.version_id == "v001"
    assert svc.is_customized(SKILL_PLAYBOOK_FORM) is True

    v2 = svc.save_content(SKILL_PLAYBOOK_FORM, pb_default + "\n\n## Custom Rule Beta\n", note="Rule beta")
    assert v2.version_id == "v002"
    versions = svc.list_versions(SKILL_PLAYBOOK_FORM)
    assert [v.version_id for v in versions] == ["v002", "v001"]

    # Bundled template stays completely untouched
    assert "Custom Rule Beta" not in svc.get_bundled_content(SKILL_PLAYBOOK_FORM)

    # Diff detects change between v002 (active) and v001
    diff_text = svc.compute_diff(
        svc.get_active_content(SKILL_PLAYBOOK_FORM),
        svc.read_version(SKILL_PLAYBOOK_FORM, "v001"),
        from_label="Active",
        to_label="v001",
    )
    assert "-## Custom Rule Beta" in diff_text
    assert "+## Custom Rule Alpha" in diff_text

    # Non-destructive restore creates v003 matching v001
    v3 = svc.restore_version(SKILL_PLAYBOOK_FORM, "v001")
    assert v3.version_id == "v003"
    assert "Custom Rule Alpha" in svc.get_active_content(SKILL_PLAYBOOK_FORM)
    assert "Restored from v001" in v3.note

    # Export writes exact active text
    exported = svc.export_to_path(SKILL_PLAYBOOK_FORM, tmp_path / "exported-SKILL.md")
    assert exported.read_text(encoding="utf-8") == svc.get_active_content(SKILL_PLAYBOOK_FORM)

    # Revert removes override while preserving history
    assert svc.revert_to_bundled(SKILL_PLAYBOOK_FORM) is True
    assert svc.is_customized(SKILL_PLAYBOOK_FORM) is False
    assert svc.get_active_content(SKILL_PLAYBOOK_FORM) == pb_default
    assert [v.version_id for v in svc.list_versions(SKILL_PLAYBOOK_FORM)] == ["v003", "v002", "v001"]


# ---------------------------------------------------------------------------
# 2. Ollama Prompt Injection of Active Playbook SKILL.md
# ---------------------------------------------------------------------------


def test_ollama_service_injects_active_playbook_skill_into_prompts(tmp_path: Path) -> None:
    user_skills = tmp_path / "user_skills"
    skill_svc = SkillDocumentService(root_dir=REPO_ROOT, user_skills_dir=user_skills)
    marker = "CUSTOM_SKILL_MARKER_FR_CA_TONE_42"
    skill_svc.save_content(
        SKILL_PLAYBOOK_FORM,
        skill_svc.get_bundled_content(SKILL_PLAYBOOK_FORM) + f"\n\n# Note\n{marker}\n",
        note="Inject custom rule",
    )

    captured_payloads: list[dict] = []

    def fake_transport(method: str, url: str, payload: dict | None, timeout_s: float):
        assert method == "POST"
        assert url.endswith("/api/chat")
        assert payload is not None
        captured_payloads.append(payload)
        if "draft" in payload["messages"][1]["content"]:
            content = json.dumps(
                {
                    "rewritten_markdown": "1. Run read-only check on `PC-LAB-01`.",
                    "checklist_additions": [],
                    "pii_warnings": [],
                }
            )
        else:
            content = json.dumps(
                {
                    "title": "Sample Draft",
                    "domain": "01_Identity_AD_Entra",
                    "tier": "L1",
                    "risk_level": "low",
                    "tags": ["account_lockout"],
                    "sections": {"Fast Triage (Under 2 Minutes)": "Check user status."},
                    "playbook_links": [],
                    "script_links": [],
                    "pii_warnings": [],
                }
            )
        return 200, {"message": {"content": content}}

    builder = CatalogContextBuilder(
        guideit_db_path=tmp_path / "missing_guideit.db",
        psstore_db_path=tmp_path / "missing_psstore.db",
        root_dir=REPO_ROOT,
    )
    ollama = PlaybookOllamaService(
        config=OllamaConfig(),
        context_builder=builder,
        skill_service=skill_svc,
        transport=fake_transport,
    )

    draft = PlaybookDraft(
        frontmatter=PlaybookFrontmatter(
            id="id-101",
            domain="01_Identity_AD_Entra",
            title="Test Lockout",
        ),
        sections={"Fast Triage (Under 2 Minutes)": "User locked out."},
        source="new",
    )
    ollama.enhance_section(draft, "Fast Triage (Under 2 Minutes)")
    ollama.draft_from_notes("User jsmith@example.com locked out on PC-LAB-01.")

    assert len(captured_payloads) == 2
    for req in captured_payloads:
        assert req["stream"] is False
        assert req["think"] is False
        assert "format" in req
        assert marker in req["messages"][0]["content"]


# ---------------------------------------------------------------------------
# 3. Playbook Editor SkillActionBar + Dialog + Paste AI Markdown
# ---------------------------------------------------------------------------


def test_playbook_editor_skill_bar_dialog_and_paste_markdown(
    tmp_path: Path, qapp, monkeypatch
) -> None:
    user_pb = tmp_path / "user_playbooks"
    user_skills = tmp_path / "user_skills"
    skill_svc = SkillDocumentService(root_dir=REPO_ROOT, user_skills_dir=user_skills)

    editor = PlaybookEditorForm(
        root_dir=REPO_ROOT,
        user_playbooks_dir=user_pb,
        skill_service=skill_svc,
    )
    editor.load_new_draft()

    # Copy SKILL.md
    copied = editor.skill_action_bar.copy_skill()
    assert QApplication.clipboard().text() == copied
    assert "Canonical GuideIT" in copied

    # Download SKILL.md
    dest = tmp_path / "dl-playbook-skill.md"
    monkeypatch.setattr(
        "guideit_master.ui.skill_editor_dialog.QFileDialog.getSaveFileName",
        lambda *_a, **_kw: (str(dest), "Markdown Files (*.md)"),
    )
    saved = editor.skill_action_bar.download_skill()
    assert saved == dest
    assert dest.read_text(encoding="utf-8") == copied

    # Edit dialog: save v001, then restore bundled
    dlg = SkillEditorDialog(SKILL_PLAYBOOK_FORM, skill_svc, parent=editor)
    dlg.note_input.setText("UI test rev 1")
    dlg.editor.setPlainText(copied + "\n\n## UI Custom Hint\n")
    entry = dlg._on_save_clicked()
    assert entry is not None and entry.version_id == "v001"
    assert dlg.was_modified is True
    editor.skill_action_bar.refresh_badge()
    assert "Customized (1v)" in editor.skill_action_bar.state_badge.text()

    # Select bundled default (last row) and restore
    dlg.history_list.setCurrentRow(dlg.history_list.count() - 1)
    dlg._on_restore_clicked()
    assert len(skill_svc.list_versions(SKILL_PLAYBOOK_FORM)) == 2
    assert "UI Custom Hint" not in skill_svc.get_active_content(SKILL_PLAYBOOK_FORM)
    dlg.close()

    # Paste fenced Canonical GuideIT Markdown -> fills all fields + auto-ID
    fenced_ai_md = """```markdown
---
id: "prt-999"
domain: "05_Printers_Devices"
subject: "Printers & Peripherals"
subcategory: "bluetooth_docks_displays"
title: "USB-C Dock External Display Flicker"
tier: L2
keywords_en:
  - "usb-c dock monitor flicker"
keywords_fr:
  - "ecran clignote station accueil"
error_codes:
  - "CODE_43"
tags:
  - usb_c_dock
  - display_flicker
os:
  - windows
environment:
  - local_endpoint
tools:
  - Device Manager
risk_level: low
requires_admin: false
last_verified: "2026-12-21"
related_ids: []
linked_scripts: []
---

## Fast Triage (Under 2 Minutes)
1. Confirm if flicker occurs on `PC-LAB-01` directly via HDMI vs through the dock.

## Read-Only Diagnostics (L1-L2)
1. Check display driver version in Device Manager.

## Deep-Dive Investigation (L3)
1. Review DisplayLink / Thunderbolt event logs.

## Remediation (Confirm Before Running)
- **[REMEDIATION — CONFIRM BEFORE RUNNING]** Power-cycle the dock and reseat USB-C cable.

## Verification & Post-Fix Checks
1. Confirm stable dual monitors with `jsmith@example.com`.

## Client Update Snippets (EN / FR)
- **EN:** We reset the dock connection and verified your external display is stable.
- **FR:** Nous avons réinitialisé la station d'accueil et confirmé la stabilité de votre écran externe.
```"""

    applied = editor.apply_pasted_markdown(fenced_ai_md, confirm_if_dirty=False)
    assert applied is True
    assert editor.domain_combo.currentData() == "05_Printers_Devices"
    assert editor.subcategory_combo.currentData() == "bluetooth_docks_displays"
    # Auto-ID assigns 200-series block for subcategory #2 (not AI's prt-999)
    assert editor.id_input.text().startswith("prt-2")
    assert editor.title_input.text() == "USB-C Dock External Display Flicker"
    assert "display_flicker" in editor._tags
    assert "monitor flicker" in editor.keywords_en_input.text()
    assert "station accueil" in editor.keywords_fr_input.text()
    assert "PC-LAB-01" in editor.section_edits["Fast Triage (Under 2 Minutes)"].toPlainText()
    assert "external display is stable" in editor.client_en_edit.toPlainText()
    assert "station d'accueil" in editor.client_fr_edit.toPlainText()
    assert editor.has_blocking_errors is False


# ---------------------------------------------------------------------------
# 4. PowerShell Authoring Service & ScriptsWorkspaceWidget Editor UI
# ---------------------------------------------------------------------------


def test_script_authoring_validation_rules_and_filename() -> None:
    good = build_starter_script_template(title="Valid Check", synopsis="Valid script.")
    res = validate_script_content(good, run_ast=False)
    assert res.passed is True
    assert res.errors == []

    # Fence extraction
    assert extract_script_from_ai_output(f"```powershell\n{good}\n```").strip() == good.strip()

    # Invalid cases
    assert validate_script_content("Write-Output 'hi'").passed is False
    assert any("exit" in e.lower() for e in validate_script_content(good.replace("$status = 'pass'", "exit 1\n$status = 'pass'")).errors)
    assert any("#Requires" in e for e in validate_script_content(good.replace("[CmdletBinding()]", "#Requires -Version 5.1\n[CmdletBinding()]")).errors)
    assert any("Read-Host" in e for e in validate_script_content(good.replace("Target = $TargetName", "$x = Read-Host 't'\n            Target = $TargetName")).errors)
    assert any("missing or mismatched" in e.lower() for e in validate_script_content(good.replace("[string]$TargetName", "[int]$WrongName")).errors)

    # Filename checks
    assert validate_script_filename("Get-ServiceHealth.ps1")[0] is True
    assert validate_script_filename("../Evil.ps1")[0] is False
    assert validate_script_filename("script.txt")[0] is False


def test_scripts_workspace_new_edit_revert_frozen_and_mode_switch(
    shell_window_factory, qapp, monkeypatch
) -> None:
    win = shell_window_factory()
    win.show()
    sc = win.scripts_workspace
    win.set_mode(MODE_SCRIPTS)
    qapp.processEvents()

    # + New opens ScriptEditorWidget on right_stack index 1
    sc.catalog_view.new_script_btn.click()
    qapp.processEvents()
    assert sc.right_stack.currentIndex() == 1
    assert sc.is_editing_script is True

    # Invalid script (contains exit 1 in json mode) hard-blocks Save
    bad_ps = build_starter_script_template(title="Bad Exit").replace(
        "$status = 'pass'", "exit 1\n$status = 'pass'"
    )
    sc.script_editor.apply_pasted_script(f"```powershell\n{bad_ps}\n```", confirm_if_dirty=False)
    assert sc.script_editor.has_blocking_errors is True
    assert sc.script_editor.save_btn.isEnabled() is False

    # Valid script clears errors and saves to user_scripts/99_Custom/Get-CustomQa.ps1
    good_ps = build_starter_script_template(
        title="Custom QA Check",
        synopsis="Checks QA state.",
    )
    sc.script_editor.filename_input.setText("Get-CustomQa.ps1")
    idx_custom = sc.script_editor.category_combo.findData("99_Custom")
    sc.script_editor.category_combo.setCurrentIndex(idx_custom)
    sc.script_editor.apply_pasted_script(f"```powershell\n{good_ps}\n```", confirm_if_dirty=False)
    assert sc.script_editor.has_blocking_errors is False
    assert sc.script_editor.save_btn.isEnabled() is True

    sc.script_editor._on_save_clicked()
    qapp.processEvents()

    assert sc.right_stack.currentIndex() == 0
    saved_rec = sc.repo.get_script_by_path("99_Custom/Get-CustomQa.ps1")
    assert saved_rec is not None
    assert saved_rec.source == "user"
    assert sc._current_script is not None
    assert sc._current_script.relative_path == "99_Custom/Get-CustomQa.ps1"
    assert sc.source_chip.isVisible() is True

    # Toggle Alt+1 / Alt+2 / Alt+3 while editor is open -> zero reparenting/errors
    sc.open_new_script_editor()
    parent_before = sc.right_stack.parent()
    for mode in (MODE_PLAYBOOKS, MODE_SPLIT, MODE_SCRIPTS):
        win.set_mode(mode)
        qapp.processEvents()
        assert sc.right_stack.parent() is parent_before
    sc.close_script_editor(force=True)

    # Edit bundled script -> creates override in user_scripts/ -> Revert restores bundled
    bundled_rel = "01_System/Get-OSInformation.ps1"
    assert sc.select_and_preload_script(bundled_rel) is True
    orig_code = sc.clipboard_service.get_raw_script(bundled_rel)
    sc.open_edit_script_editor()
    qapp.processEvents()
    assert sc.right_stack.currentIndex() == 1
    sc.script_editor.code_edit.setPlainText(orig_code + "\n# User override marker\n")
    sc.script_editor._on_save_clicked()
    qapp.processEvents()
    overridden = sc.repo.get_script_by_path(bundled_rel)
    assert overridden is not None and overridden.source == "user"

    # Revert override via QMessageBox Yes
    monkeypatch.setattr(
        "guideit_master.psstore.ui.launcher_view.QMessageBox.question",
        lambda *_a, **_kw: QMessageBox.StandardButton.Yes,
    )
    sc._on_script_editor_revert(bundled_rel)
    qapp.processEvents()
    restored = sc.repo.get_script_by_path(bundled_rel)
    assert restored is not None and restored.source == "bundled"

    # Frozen mode blocks repo target writes even if requested directly
    tmp_bundle = sc.scanner.scripts_dir.parent
    fake_bundle_scripts = tmp_bundle / "powershell_scripts" / "99_Custom" / "No-Write.ps1"
    assert not fake_bundle_scripts.exists()
    monkeypatch.setattr(ps_author, "is_frozen", lambda: True)
    saved_path, rel = save_script_file(
        "99_Custom",
        "Get-FrozenSafe.ps1",
        good_ps,
        target="repo",
        root_dir=tmp_bundle,
        user_scripts_dir=sc.scanner.user_scripts_dir,
    )
    assert saved_path.parent.parent == sc.scanner.user_scripts_dir.resolve()
    assert rel == "99_Custom/Get-FrozenSafe.ps1"


# ---------------------------------------------------------------------------
# 5. FilterSidebar No-Overlap & Shortcuts Tooltip Regression Test
# ---------------------------------------------------------------------------


def test_filter_sidebar_no_overlap_and_shortcuts_in_tooltip(qapp) -> None:
    from PySide6.QtWidgets import QLabel

    from guideit_master.guideit.taxonomy import load_taxonomy
    from guideit_master.guideit.ui.widgets.filter_sidebar import FilterSidebar

    tax = load_taxonomy(REPO_ROOT)
    sidebar = FilterSidebar()
    facets = {
        "domains": list(tax.domains_by_folder.keys()),
        "os": ["windows", "macos", "linux"],
        "environments": ["hybrid_ad", "m365"],
        "risk_levels": ["low", "medium", "high"],
    }
    dom_counts = {d: 5 for d in facets["domains"]}
    sub_counts = {
        (d, s.id): 2
        for d, spec in tax.domains_by_folder.items()
        for s in spec.subcategories
    }
    sidebar.populate_facets(facets, tax.domains_by_folder, dom_counts, sub_counts, 45)

    for size in ((260, 520), (260, 620)):
        sidebar.resize(*size)
        sidebar.show()
        qapp.processEvents()
        assert sidebar.domain_tree.geometry().bottom() < sidebar.os_label.geometry().top()
        assert sidebar.os_label.geometry().bottom() < sidebar.os_combo.geometry().top()

    tip = sidebar.shortcuts_hint_btn.toolTip()
    for shortcut in ("Ctrl+K", "Ctrl+T", "F5", "Ctrl+R"):
        assert shortcut in tip

    for lbl in sidebar.findChildren(QLabel):
        assert not lbl.text().startswith("Shortcuts:")
    sidebar.close()
