"""Pass 2 pytest suite: PII Scrubber (Ctrl+Alt+P) and Smart Entity Extractor (Ctrl+Alt+Q)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QPushButton

from guideit_master.core.entity_extractor import (
    ExtractedEntity,
    ScriptParamCandidate,
    extract_entities,
    format_entities_for_copy,
    rank_matching_script_params,
)
from guideit_master.core.pii_scrubber import (
    PiiScrubOptions,
    format_scrub_summary,
    scrub_html_report,
    scrub_plain_text,
)
from guideit_master.guideit.taxonomy import load_taxonomy
from guideit_master.guideit.validator import _lint_pii_lines
from guideit_master.psstore.services.runner import RunResult
from guideit_master.ui.dialogs.entity_extractor_dialog import EntityExtractorDialog
from guideit_master.ui.dialogs.import_drafts_dialog import ImportPlaybookDraftsDialog
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Pure PII Scrubber Tests
# ---------------------------------------------------------------------------


def test_pii_scrubber_masks_sensitive_values_and_preserves_private_ips_by_default() -> None:
    sample = (
        "User jdoe@acme-client.ca called (514) 555-0199 from 198.51.100.42 (wait real: 45.33.32.156) "
        "and LAN 192.168.1.50 / 10.0.4.21.\n"
        "Tenant: 12345678-90ab-cdef-1234-567890abcdef\n"
        "Auth: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c\n"
        "SAS: https://storage.blob.core.windows.net/logs/a.log?sv=2021&sig=AbCdEfGhIjKlMnOpQrStUvWxYz123456%3D\n"
        "Profile: C:\\Users\\jdoe\\Desktop\\report.txt\n"
        "Safe placeholders: user@contoso.com 127.0.0.1 203.0.113.10 8.8.8.8 00000000-0000-0000-0000-000000000000"
    )

    res = scrub_plain_text(sample)
    assert "jdoe@acme-client.ca" not in res.text
    assert "[REDACTED_EMAIL]" in res.text
    assert "45.33.32.156" not in res.text
    assert "[REDACTED_IP]" in res.text
    # RFC 1918 private IPs preserved by default
    assert "192.168.1.50" in res.text
    assert "10.0.4.21" in res.text
    # GUID, secrets, phone, user path scrubbed
    assert "12345678-90ab-cdef-1234-567890abcdef" not in res.text
    assert "[REDACTED_GUID]" in res.text
    assert "eyJhbGciOi" not in res.text
    assert "AbCdEfGhIjKlMnOpQrStUvWxYz123456" not in res.text
    assert "[REDACTED_SECRET]" in res.text
    assert "(514) 555-0199" not in res.text
    assert "[REDACTED_PHONE]" in res.text
    assert "C:\\Users\\jdoe\\Desktop\\report.txt" not in res.text
    assert "C:\\Users\\<USER>\\Desktop\\report.txt" in res.text
    # Safe placeholders untouched
    assert "user@contoso.com" in res.text
    assert "127.0.0.1" in res.text
    assert "203.0.113.10" in res.text
    assert "8.8.8.8" in res.text
    assert "00000000-0000-0000-0000-000000000000" in res.text
    assert "198.51.100.42" in res.text

    # Idempotency: second pass produces identical text and 0 redactions
    second = scrub_plain_text(res.text)
    assert second.text == res.text
    assert second.total_redactions == 0
    assert format_scrub_summary(second.counts) == "No PII detected"
    assert "email" in format_scrub_summary(res.counts)

    # Strict private IP masking
    strict_res = scrub_plain_text(sample, PiiScrubOptions(scrub_private_ips=True))
    assert "192.168.1.50" not in strict_res.text
    assert "10.0.4.21" not in strict_res.text


def test_scrub_html_report_preserves_css_tags_and_attrs() -> None:
    raw_html = (
        "<!DOCTYPE html><html><head><style>"
        ".glow { color: #00f0ff; background: #0f172a; }"
        "</style></head><body>"
        '<table data-owner="table1">'
        '<tr><td style="color:#38bdf8">alice@clientcorp.org</td>'
        "<td>45.33.32.156</td></tr>"
        "</table>"
        "<pre>C:\\Users\\alice\\AppData\\Temp\\out.log &amp; 12345678-90ab-cdef-1234-567890abcdef</pre>"
        "</body></html>"
    )
    res = scrub_html_report(raw_html)
    assert "#00f0ff" in res.text
    assert "#0f172a" in res.text
    assert 'data-owner="table1"' in res.text
    assert 'style="color:#38bdf8"' in res.text
    assert "alice@clientcorp.org" not in res.text
    assert "45.33.32.156" not in res.text
    assert "12345678-90ab-cdef-1234-567890abcdef" not in res.text
    assert "[REDACTED_EMAIL]" in res.text
    assert "[REDACTED_IP]" in res.text
    assert "[REDACTED_GUID]" in res.text
    # <USER> safely HTML-escaped so markup stays valid
    assert "C:\\Users\\&lt;USER&gt;\\AppData\\Temp\\out.log" in res.text
    assert "<USER>" not in res.text
    assert "</table>" in res.text and "</pre>" in res.text


def test_doc_placeholder_mode_passes_strict_guideit_validator() -> None:
    taxonomy = load_taxonomy(REPO_ROOT)
    dirty = (
        "User: bob@realcustomer.ca\n"
        "Public IP: 45.33.32.156\n"
        "Tenant ID: 98765432-abcd-ef01-2345-6789abcdef01\n"
        "AWS Key: AKIAIOSFODNN7EXAMPLE\n"
        "Note: -----BEGIN RSA PRIVATE KEY-----\n"
    )
    scrubbed = scrub_plain_text(dirty, PiiScrubOptions(use_doc_placeholders=True))
    assert "user@contoso.com" in scrubbed.text
    assert "203.0.113.10" in scrubbed.text
    assert "00000000-0000-0000-0000-000000000000" in scrubbed.text
    issues = _lint_pii_lines(scrubbed.text, "playbooks/03_Windows_Endpoints/test.md", taxonomy)
    assert issues == [], f"Unexpected validator PII issues: {issues}"


# ---------------------------------------------------------------------------
# 2. Pure Smart Entity Extractor & Param Matcher Tests
# ---------------------------------------------------------------------------


def test_entity_extraction_dedup_counts_ps_array_and_filename_exclusions() -> None:
    output = (
        "User jsmith@contoso.com failed sign-in from 10.0.4.21 and 45.33.32.156.\n"
        "Retry by jsmith@contoso.com on host dc01.corp.local (10.0.4.21).\n"
        "TenantId: 12345678-90ab-cdef-1234-567890abcdef\n"
        "Event ID 4740 locked account; Id : 7036 service state changed.\n"
        "Error AADSTS50076 and HRESULT 0x80070005 reported.\n"
        "Docs: https://learn.microsoft.com/en-us/entra/identity/.\n"
        "Ran script Get-AccountLockoutEvents.ps1 via powershell.exe loading kernel32.dll config.json"
    )
    entities = extract_entities(output)
    by_val = {(e.kind, e.value): e for e in entities}

    assert by_val[("email", "jsmith@contoso.com")].count == 2
    assert by_val[("email", "jsmith@contoso.com")].badge == "UPN"
    assert by_val[("ipv4", "10.0.4.21")].count == 2
    assert by_val[("ipv4", "10.0.4.21")].badge == "Private IP"
    assert by_val[("ipv4", "45.33.32.156")].badge == "Public IP"
    assert ("guid", "12345678-90ab-cdef-1234-567890abcdef") in by_val
    assert by_val[("event_id", "4740")].badge == "Event ID"
    assert by_val[("event_id", "7036")].badge == "Event ID"
    assert by_val[("error_code", "AADSTS50076")].badge == "AADSTS"
    assert by_val[("error_code", "0x80070005")].badge == "Hex Error"
    assert ("url", "https://learn.microsoft.com/en-us/entra/identity/") in by_val
    assert ("hostname", "dc01.corp.local") in by_val

    # Zero false positives on script/binary/config filenames
    extracted_vals = {e.value.lower() for e in entities}
    assert "get-accountlockoutevents.ps1" not in extracted_vals
    assert "powershell.exe" not in extracted_vals
    assert "kernel32.dll" not in extracted_vals
    assert "config.json" not in extracted_vals

    # PowerShell 5.1 array quoting escapes single quotes
    quoted = format_entities_for_copy(
        [
            ExtractedEntity("hostname", "pc'lab.local", "Hostname", 1),
            ExtractedEntity("ipv4", "10.0.4.21", "Private IP", 1),
        ],
        as_powershell_array=True,
    )
    assert quoted == "@('pc''lab.local', '10.0.4.21')"


def test_rank_matching_script_params() -> None:
    params = [
        ScriptParamCandidate("IncludeDisabled", "bool"),
        ScriptParamCandidate("EventId", "int", min_val=1, max_val=6000),
        ScriptParamCandidate("SmallCount", "int", min_val=1, max_val=100),
        ScriptParamCandidate("ComputerName", "string"),
        ScriptParamCandidate("UserPrincipalName", "string"),
        ScriptParamCandidate("Note", "string"),
    ]

    email_ent = ExtractedEntity("email", "alice@contoso.com", "UPN", 1)
    email_ranked = rank_matching_script_params(email_ent, params)
    assert email_ranked[0].name == "UserPrincipalName"
    assert all(p.param_type != "bool" for p in email_ranked)

    ip_ent = ExtractedEntity("ipv4", "10.0.4.21", "Private IP", 1)
    ip_ranked = rank_matching_script_params(ip_ent, params)
    assert ip_ranked[0].name == "ComputerName"
    assert all(p.param_type != "bool" for p in ip_ranked)

    ev_ent = ExtractedEntity("event_id", "4740", "Event ID", 1)
    ev_ranked = rank_matching_script_params(ev_ent, params)
    assert ev_ranked[0].name == "EventId"
    # SmallCount (max=100) must be excluded for 4740
    assert all(p.name != "SmallCount" for p in ev_ranked)


# ---------------------------------------------------------------------------
# 3. Native Qt Integration Tests (UnifiedShellWindow + Split View + Drafts)
# ---------------------------------------------------------------------------


def test_report_scrub_toggle_persistence_ctrl_alt_p_and_non_destructive_console(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    win = shell_window_factory(initial_mode=MODE_SCRIPTS)
    console = win.scripts_workspace.console_view
    raw_text = (
        "Account bob@client-tenant.org locked out from 45.33.32.156 "
        "on LAN 10.0.4.21 (GUID 12345678-90ab-cdef-1234-567890abcdef)."
    )
    console.raw_console.setPlainText(raw_text)

    # Enable 🛡️ Scrub PII toggle and confirm persisted in user_state.json
    console.scrub_pii_btn.setChecked(True)
    qapp.processEvents()
    assert win.user_state_service.get_scrub_pii_reports() is True

    # Populate execution result containing sensitive values
    res = RunResult(
        script_id=1,
        duration_ms=125,
        exit_code=0,
        status="pass",
        summary="Checked bob@client-tenant.org from 45.33.32.156",
        data=[{"User": "bob@client-tenant.org", "PublicIP": "45.33.32.156", "LAN": "10.0.4.21"}],
        errors=[],
        raw_output=raw_text,
        raw_json="{}",
        script_title="Sample Diagnostic",
        script_category="System",
    )
    console.display_run_result(res)

    # Copy Ticket Report (Ctrl+Shift+T equivalent)
    win.scripts_workspace._shortcut_copy_report()
    mime = QApplication.clipboard().mimeData()
    assert mime is not None
    assert "bob@client-tenant.org" not in mime.html()
    assert "45.33.32.156" not in mime.html()
    assert "[REDACTED_EMAIL]" in mime.html()
    assert "[REDACTED_IP]" in mime.html()
    assert "10.0.4.21" in mime.html()
    assert "PII Scrubbed" in mime.html()
    assert "bob@client-tenant.org" not in mime.text()
    assert "PII Scrubbed" in mime.text()

    # Save HTML report to tmp_path
    out_file = tmp_path / "scrubbed_report.html"
    saved = console.export_html_report_to_path(out_file)
    assert saved is not None and saved.is_file()
    html_disk = saved.read_text(encoding="utf-8")
    assert "bob@client-tenant.org" not in html_disk
    assert "[REDACTED_EMAIL]" in html_disk
    assert "PII Scrubbed" in html_disk
    assert "background-color: #0f172a" in html_disk

    # Ctrl+Alt+P scrubbed copy leaves Raw Console completely unmutated
    scrub_res = win.copy_scrubbed_active_output()
    assert scrub_res is not None
    assert "bob@client-tenant.org" not in QApplication.clipboard().text()
    assert "[REDACTED_EMAIL]" in QApplication.clipboard().text()
    assert console.raw_console.toPlainText() == raw_text


def test_entity_extractor_dialog_param_injection_and_playbook_search_no_reparent(
    shell_window_factory,
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GUIDEIT_DATA_DIR", str(tmp_path / "isolated_data"))

    win = shell_window_factory(initial_mode=MODE_SCRIPTS)
    # Pick a script with a string target/computer/host parameter
    scripts = win.scripts_workspace.repo.get_all_scripts()
    target_script = next(
        (
            s
            for s in scripts
            if any(
                str(p.get("type", "string")).lower() == "string"
                and any(
                    k in str(p.get("name", "")).lower()
                    for k in ("computer", "host", "target", "server", "ip", "address", "domain")
                )
                for p in (s.params or [])
            )
        ),
        None,
    )
    assert target_script is not None, "Expected at least one script with a host/target string param"
    assert win.scripts_workspace.select_and_preload_script(target_script.relative_path)

    raw_console = win.scripts_workspace.console_view.raw_console
    raw_console.setPlainText(
        "Failed reaching 10.0.4.21 from dc02.corp.local with error AADSTS50076 and Event ID 4740."
    )

    pb_ws = win.playbooks_workspace
    sc_ws = win.scripts_workspace

    for mode in (MODE_SCRIPTS, MODE_SPLIT):
        win.set_mode(mode)
        dlg: EntityExtractorDialog = win.open_entity_extractor(
            initial_source="raw_console",
            exec_dialog=False,
        )
        try:
            assert dlg.sizeHint().height() <= 680
            assert len(dlg.visible_entities) >= 4

            # Click ⚡ Param on the 10.0.4.21 row
            ip_row = next(
                card
                for ent, card in zip(dlg.visible_entities, dlg.row_widgets)
                if ent.value == "10.0.4.21"
            )
            param_btn = ip_row.findChild(QPushButton, "EntityParamButton")
            assert param_btn is not None and param_btn.isEnabled()
            param_btn.click()
            qapp.processEvents()

            vals = win.scripts_workspace.param_form.get_parameter_values()
            assert "10.0.4.21" in [str(v) for v in vals.values()]

            # Click 📖 Playbooks on AADSTS50076 row
            err_row = next(
                card
                for ent, card in zip(dlg.visible_entities, dlg.row_widgets)
                if ent.value == "AADSTS50076"
            )
            pb_btn = err_row.findChild(QPushButton, "EntityPlaybooksButton")
            assert pb_btn is not None
            pb_btn.click()
            qapp.processEvents()

            assert win.playbooks_workspace.search_input.text() == "AADSTS50076"
            assert win.mode_splitter.widget(0) is pb_ws
            assert win.mode_splitter.widget(1) is sc_ws
        finally:
            dlg.close()
            dlg.deleteLater()

    # Shortcuts Ctrl+Alt+P and Ctrl+Alt+Q are registered
    assert "copy_scrubbed_pii" in win.shortcuts
    assert "open_entity_extractor" in win.shortcuts
    assert win.current_mode in (MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT)


def test_import_drafts_dialog_scrub_pii_uses_doc_placeholders_with_single_undo(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    dlg = ImportPlaybookDraftsDialog(
        root_dir=REPO_ROOT,
        user_playbooks_dir=tmp_path / "user_playbooks",
        inbox_dirs=[tmp_path / "empty_inbox"],
    )
    try:
        original = "User alice@realclient.ca connected from 45.33.32.156 (GUID 12345678-90ab-cdef-1234-567890abcdef)."
        dlg.markdown_edit.setReadOnly(False)
        dlg.markdown_edit.setPlainText(original)
        res = dlg.scrub_current_draft_pii()
        assert res is not None and res.total_redactions == 3
        after = dlg.markdown_edit.toPlainText()
        assert "user@contoso.com" in after
        assert "203.0.113.10" in after
        assert "00000000-0000-0000-0000-000000000000" in after

        # Single Ctrl+Z undo restores original text cleanly
        dlg.markdown_edit.undo()
        assert dlg.markdown_edit.toPlainText() == original
    finally:
        dlg.close()
        dlg.deleteLater()


# ---------------------------------------------------------------------------
# 4. Strict Decoupling, Layer Boundary & Zero-Blur AST Check
# ---------------------------------------------------------------------------


def test_pass2_ast_isolation_zero_blur_and_no_sibling_coupling() -> None:
    pure_files = [
        REPO_ROOT / "src" / "guideit_master" / "core" / "pii_scrubber.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "entity_extractor.py",
    ]
    checked_files = [
        *pure_files,
        REPO_ROOT / "src" / "guideit_master" / "services" / "user_state_service.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "services" / "report_service.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "console_view.py",
        REPO_ROOT / "src" / "guideit_master" / "psstore" / "ui" / "launcher_view.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "entity_extractor_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "import_drafts_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "ollama_context_menu.py",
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
