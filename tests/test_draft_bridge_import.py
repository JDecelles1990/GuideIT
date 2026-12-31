"""Unit, overlay-indexing, native Qt UI, and decoupling tests for bridge/drafts/ import."""

from __future__ import annotations

import ast
import json
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QGraphicsBlurEffect

from guideit_master import paths
from guideit_master.guideit.draft_bridge import (
    assign_next_canonical_playbook_id,
    discard_draft,
    promote_draft_to_library,
    resolve_draft_inbox_dirs,
    scan_playbook_drafts,
)
from guideit_master.guideit.frontmatter import parse_frontmatter
from guideit_master.guideit.indexer import build_index
from guideit_master.guideit.search import search_playbooks
from guideit_master.ui.shell_window import MODE_PLAYBOOKS, MODE_SCRIPTS, MODE_SPLIT

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_draft_md(
    *,
    draft_id: str = "m365-draft-auth-loop",
    domain: str = "02_M365_Email_Collab",
    subject: str = "Microsoft 365 / Email & Collaboration",
    title: str = "Outlook Modern Auth Loop Investigation",
    extra_email: str = "jsmith@example.com",
    extra_ip: str = "198.51.100.10",
    linked_scripts: str = "[]",
    unique_keyword: str = "zebrabridgeauth99",
    include_all_sections: bool = True,
    source: str = "companion",
    created_at: str = "2026-12-29T12:00:00Z",
) -> str:
    sections = (
        f"## Fast Triage (Under 2 Minutes)\n"
        f"- Confirm if `{extra_email}` sees repeated prompts from `{extra_ip}` ({unique_keyword}).\n\n"
        f"## Read-Only Diagnostics (L1-L2)\n"
        f"- Check sign-in logs and cached Office credentials.\n\n"
        f"## Deep-Dive Investigation (L3)\n"
        f"- Inspect Conditional Access token lifetime policies.\n\n"
        f"## Remediation (Confirm Before Running)\n"
        f"- [REMEDIATION — CONFIRM BEFORE RUNNING] Clear cached WAM tokens and re-authenticate.\n\n"
        f"## Verification & Post-Fix Checks\n"
        f"- Confirm Outlook stays connected across restart.\n"
        if include_all_sections
        else f"## Fast Triage (Under 2 Minutes)\n- Only triage section present ({unique_keyword}).\n"
    )
    bridge_lines = ""
    if source:
        bridge_lines += f"source: {source}\n"
    if created_at:
        bridge_lines += f"created_at: \"{created_at}\"\n"

    return (
        f"---\n"
        f"id: {draft_id}\n"
        f"domain: {domain}\n"
        f'subject: "{subject}"\n'
        f"title: {title}\n"
        f"tier: L2\n"
        f"keywords_en: [outlook auth loop, {unique_keyword}]\n"
        f"keywords_fr: [boucle authentification outlook]\n"
        f'error_codes: ["AADSTS50173"]\n'
        f"tags: [outlook_auth, token_refresh]\n"
        f"os: [windows]\n"
        f"environment: [m365]\n"
        f"tools: [PowerShell]\n"
        f"risk_level: low\n"
        f"requires_admin: false\n"
        f"last_verified: 2026-12-29\n"
        f"related_ids: []\n"
        f"linked_scripts: {linked_scripts}\n"
        f"{bridge_lines}"
        f"---\n\n"
        f"{sections}"
    )


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return snap


def test_scan_assign_promote_valid_draft_and_archive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    inbox = paths.get_draft_inbox_dir(create=True)
    user_pb_root = paths.get_user_playbooks_dir()

    draft_name = "02_M365_Email_Collab__m365-draft-auth-loop.md"
    draft_file = inbox / draft_name
    draft_file.write_text(_make_draft_md(), encoding="utf-8")

    # Ignored files: hidden, .tmp, and processed/ subfolder
    (inbox / ".hidden.md").write_text(_make_draft_md(draft_id="m365-draft-hidden"), encoding="utf-8")
    (inbox / "partial.md.tmp").write_text("incomplete", encoding="utf-8")
    processed_dir = inbox / "processed"
    processed_dir.mkdir()
    (processed_dir / "old.md").write_text(_make_draft_md(draft_id="m365-draft-old"), encoding="utf-8")

    items = scan_playbook_drafts(root_dir=REPO_ROOT)
    assert len(items) == 1
    item = items[0]
    assert item.filename == draft_name
    assert item.draft_id == "m365-draft-auth-loop"
    assert item.domain_id == "02_M365_Email_Collab"
    assert item.is_valid is True
    assert item.validation_errors == ()

    expected_next = assign_next_canonical_playbook_id("02_M365_Email_Collab", ["m365-001", "m365-041"])
    assert expected_next == "m365-042"

    promoted = promote_draft_to_library(
        draft_file,
        item.raw_markdown,
        item.domain_id,
        target_root=user_pb_root,
        archive_source=True,
        root_dir=REPO_ROOT,
    )
    assert promoted.is_file()
    assert promoted.parent == (user_pb_root / "02_M365_Email_Collab").resolve()
    assert not draft_file.exists()
    assert (processed_dir / draft_name).is_file()

    meta, _, _ = parse_frontmatter(promoted.read_text(encoding="utf-8"))
    assert str(meta["id"]).startswith("m365-")
    assert "draft" not in str(meta["id"])
    assert "source" not in meta
    assert "created_at" not in meta
    assert promoted.name.startswith(f"{meta['id']}-")
    assert scan_playbook_drafts(root_dir=REPO_ROOT) == []


def test_dirty_drafts_rejected_pii_ip_broken_script_and_missing_sections(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    inbox = paths.get_draft_inbox_dir(create=True)
    user_pb_root = paths.get_user_playbooks_dir()

    cases = [
        ("email", _make_draft_md(extra_email="ceo@realclient.ca"), "PII_EMAIL"),
        ("ip", _make_draft_md(extra_ip="45.33.32.156"), "PII_PUBLIC_IP"),
        (
            "script",
            _make_draft_md(linked_scripts='["99_Fake/No-SuchScript.ps1"]'),
            "BROKEN_LINKED_SCRIPT",
        ),
        ("sections", _make_draft_md(include_all_sections=False), "MISSING_SECTION"),
    ]

    for label, content, expected_code in cases:
        draft_file = inbox / f"dirty-{label}.md"
        draft_file.write_text(content, encoding="utf-8")

        scanned = [i for i in scan_playbook_drafts(root_dir=REPO_ROOT) if i.file_path == draft_file.resolve()]
        assert len(scanned) == 1
        assert scanned[0].is_valid is False
        assert any(expected_code in err for err in scanned[0].validation_errors), (
            f"Expected {expected_code} in {scanned[0].validation_errors}"
        )

        with pytest.raises(ValueError) as exc_info:
            promote_draft_to_library(
                draft_file,
                content,
                "02_M365_Email_Collab",
                target_root=user_pb_root,
                archive_source=True,
                root_dir=REPO_ROOT,
            )
        assert expected_code in str(exc_info.value)
        assert draft_file.is_file(), f"Dirty draft '{label}' must remain unarchived"
        assert list(user_pb_root.rglob("*.md")) == []


def test_path_traversal_discard_and_frozen_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    inbox = paths.get_draft_inbox_dir(create=True)
    user_pb_root = paths.get_user_playbooks_dir()
    valid_md = _make_draft_md()

    # Traversal domain_id rejected
    with pytest.raises(ValueError, match="canonical domain"):
        promote_draft_to_library(
            inbox / "dummy.md",
            valid_md,
            "../escape",
            target_root=user_pb_root,
            archive_source=False,
            root_dir=REPO_ROOT,
        )

    # Traversal target_filename sanitized safely inside user_playbooks/<domain_id>/
    promoted = promote_draft_to_library(
        Path("../../escape.md"),
        valid_md,
        "02_M365_Email_Collab",
        target_root=user_pb_root,
        archive_source=False,
        target_filename="../../escape.md",
        root_dir=REPO_ROOT,
    )
    assert promoted.resolve().is_relative_to((user_pb_root / "02_M365_Email_Collab").resolve())
    assert ".." not in promoted.name

    # discard_draft soft-moves to processed/ without unlinking (collision-safe)
    d1 = inbox / "dismiss-me.md"
    d1.write_text(valid_md, encoding="utf-8")
    arch1 = discard_draft(d1)
    assert arch1.parent == (inbox / "processed").resolve()
    assert arch1.is_file()
    assert not d1.exists()

    d1.write_text(valid_md, encoding="utf-8")
    arch2 = discard_draft(d1)
    assert arch2.parent == (inbox / "processed").resolve()
    assert arch2.is_file()
    assert arch2 != arch1

    # Frozen bundle write protection
    fake_bundle = tmp_path / "meipass_bundle"
    fake_bundle.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)
    monkeypatch.delenv(paths.ENV_BUNDLE_DIR, raising=False)
    with pytest.raises(ValueError, match="read-only bundle directory"):
        promote_draft_to_library(
            inbox / "none.md",
            valid_md,
            "02_M365_Email_Collab",
            target_root=fake_bundle / "playbooks",
            archive_source=False,
            root_dir=REPO_ROOT,
        )


def test_resolve_draft_inbox_dirs_env_isolation_and_dev_ergonomics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # When GUIDEIT_DATA_DIR is set, scan strictly that directory only
    iso_dir = tmp_path / "iso"
    fake_localappdata = tmp_path / "fake_localappdata"
    secondary_dir = fake_localappdata / paths.APP_NAME / "bridge" / "drafts"
    secondary_dir.mkdir(parents=True)

    monkeypatch.setenv(paths.ENV_DATA_DIR, str(iso_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_localappdata))
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    assert resolve_draft_inbox_dirs() == [(iso_dir / "bridge" / "drafts").resolve()]

    # In dev mode without GUIDEIT_DATA_DIR, append distinct existing %LOCALAPPDATA% inbox
    monkeypatch.delenv(paths.ENV_DATA_DIR, raising=False)
    dirs = resolve_draft_inbox_dirs()
    assert (paths.get_bundle_dir() / "data" / "bridge" / "drafts").resolve() in dirs
    assert secondary_dir.resolve() in dirs
    assert len(dirs) == len(set(dirs))


def test_user_playbooks_overlay_fts5_and_taxonomy_sync(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    bundle_before = _snapshot_tree(REPO_ROOT / "playbooks")

    db_path = tmp_path / "guideit.db"
    base_stats = build_index(REPO_ROOT, db_path=db_path, refresh_taxonomy_bridge=True)
    bridge_path = paths.get_taxonomy_bridge_path(data_dir=tmp_path)
    base_payload = json.loads(bridge_path.read_text(encoding="utf-8"))
    base_m365_count = next(
        d["playbook_count"] for d in base_payload["domains"] if d["id"] == "02_M365_Email_Collab"
    )

    inbox = paths.get_draft_inbox_dir(create=True)
    draft_file = inbox / "02_M365_Email_Collab__m365-draft-overlay-test.md"
    unique_kw = "quantumbusybox771"
    draft_file.write_text(_make_draft_md(unique_keyword=unique_kw), encoding="utf-8")

    promoted = promote_draft_to_library(
        draft_file,
        draft_file.read_text(encoding="utf-8"),
        "02_M365_Email_Collab",
        target_root=paths.get_user_playbooks_dir(),
        archive_source=True,
        root_dir=REPO_ROOT,
    )
    assert promoted.is_file()

    new_stats = build_index(REPO_ROOT, db_path=db_path, refresh_taxonomy_bridge=True)
    assert new_stats.indexed_count == base_stats.indexed_count + 1

    hits = search_playbooks(db_path, unique_kw, root_dir=REPO_ROOT)
    assert any(unique_kw in h.triage_summary or "Outlook Modern Auth Loop" in h.title for h in hits.hits)

    updated_payload = json.loads(bridge_path.read_text(encoding="utf-8"))
    new_m365_count = next(
        d["playbook_count"] for d in updated_payload["domains"] if d["id"] == "02_M365_Email_Collab"
    )
    assert new_m365_count == base_m365_count + 1
    assert _snapshot_tree(REPO_ROOT / "playbooks") == bundle_before


def _wait_until(qapp, predicate, timeout_ms: int = 5000) -> bool:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    if predicate():
        return True
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    qapp.processEvents()
    return bool(predicate())


def test_shell_live_draft_badge_dialog_validation_promote_and_split_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shell_window_factory, qapp
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    iso_db = tmp_path / "guideit.db"
    base_stats = build_index(REPO_ROOT, db_path=iso_db, refresh_taxonomy_bridge=True)

    win = shell_window_factory(guideit_db=iso_db, initial_mode=MODE_PLAYBOOKS)
    win.resize(1280, 720)
    win.show()
    qapp.processEvents()

    pb = win.playbooks_workspace
    assert pb.import_drafts_btn.text() == "📥 Drafts (0)"
    assert pb.import_drafts_btn.property("has_drafts") == "false"

    inbox = paths.get_draft_inbox_dir(create=True)
    dirty_draft = inbox / "02_M365_Email_Collab__m365-draft-live-ui.md"
    dirty_draft.write_text(
        _make_draft_md(extra_email="ceo@realclient.ca", unique_keyword="livebadgeprobe88"),
        encoding="utf-8",
    )

    updated = _wait_until(
        qapp,
        lambda: pb.import_drafts_btn.text() == "📥 Import Drafts (1)",
        timeout_ms=5000,
    )
    assert updated, (
        f"Expected live watcher badge update, got {pb.import_drafts_btn.text()!r}; "
        f"watched={pb.draft_watcher.directories()}; inbox={inbox}; exists={dirty_draft.is_file()}"
    )
    assert pb.import_drafts_btn.property("has_drafts") == "true"

    dlg = pb.open_import_drafts_dialog(exec_dialog=False)
    try:
        qapp.processEvents()
        assert dlg.sizeHint().height() <= 680
        assert dlg.findChildren(QGraphicsBlurEffect) == []
        assert dlg.promote_btn.isEnabled() is False

        # Fix PII leak inside editable Markdown preview -> Promote enables immediately
        fixed_text = dlg.markdown_edit.toPlainText().replace("ceo@realclient.ca", "jsmith@example.com")
        dlg.markdown_edit.setPlainText(fixed_text)
        errors, _ = dlg.validate_current_now()
        assert errors == ()
        assert dlg.promote_btn.isEnabled() is True

        dlg.promote_btn.click()
        qapp.processEvents()
    finally:
        dlg.close()

    assert pb.import_drafts_btn.text() == "📥 Drafts (0)"
    assert pb.import_drafts_btn.property("has_drafts") == "false"
    promoted_id = pb.viewer.current_playbook_id
    assert promoted_id.startswith("m365-")

    # Taxonomy bridge JSON refreshed with incremented playbook count
    bridge_data = json.loads(paths.get_taxonomy_bridge_path(data_dir=tmp_path).read_text(encoding="utf-8"))
    total_exported = sum(d["playbook_count"] for d in bridge_data["domains"])
    assert total_exported == base_stats.indexed_count + 1

    # Mode cycling preserves permanent splitter parenting (zero reparenting)
    for mode in (MODE_SCRIPTS, MODE_SPLIT, MODE_PLAYBOOKS):
        win.set_mode(mode)
        qapp.processEvents()
        assert win.playbooks_workspace.parentWidget() is win.mode_splitter
        assert win.scripts_workspace.parentWidget() is win.mode_splitter


def test_open_in_playbook_editor_from_draft_dialog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shell_window_factory, qapp
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))
    iso_db = tmp_path / "guideit.db"
    build_index(REPO_ROOT, db_path=iso_db)

    inbox = paths.get_draft_inbox_dir(create=True)
    draft_file = inbox / "02_M365_Email_Collab__m365-draft-editor-handoff.md"
    draft_file.write_text(
        _make_draft_md(title="Draft Hand-Off To Editor"),
        encoding="utf-8",
    )

    win = shell_window_factory(guideit_db=iso_db, initial_mode=MODE_PLAYBOOKS)
    pb = win.playbooks_workspace
    dlg = pb.open_import_drafts_dialog(exec_dialog=False)
    try:
        qapp.processEvents()
        assert dlg.open_in_editor_btn.isEnabled() is True
        dlg.open_in_editor_btn.click()
        qapp.processEvents()
    finally:
        dlg.close()

    assert pb.right_stack.currentIndex() == 1
    assert pb.editor.title_input.text() == "Draft Hand-Off To Editor"
    assert pb.editor.id_input.text().startswith("m365-")


def test_zero_sibling_coupling_ast_and_source_scan() -> None:
    forbidden_tokens = [
        "".join(["t", "-", "notes"]),
        "".join(["tech", "pad", ".db"]),
        "".join(["c:\\dev\\", "t", "-", "notes"]),
    ]
    checked_files = [
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "draft_bridge.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "__init__.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "dialogs" / "import_drafts_dialog.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "validator.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "indexer.py",
        REPO_ROOT / "src" / "guideit_master" / "paths.py",
        REPO_ROOT / "src" / "guideit_master" / "core" / "event_bus.py",
        REPO_ROOT / "src" / "guideit_master" / "guideit" / "ui" / "main_window.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "shell_window.py",
        REPO_ROOT / "src" / "guideit_master" / "ui" / "unified_theme.py",
        REPO_ROOT / "README.md",
        REPO_ROOT / "references" / "shortcuts.md",
    ]
    for fpath in checked_files:
        text = fpath.read_text(encoding="utf-8")
        lowered = text.lower()
        for tok in forbidden_tokens:
            assert tok not in lowered, f"Forbidden sibling reference {tok!r} found in {fpath}"
        if fpath.suffix == ".py":
            tree = ast.parse(text, filename=str(fpath))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    val_low = node.value.lower()
                    for tok in forbidden_tokens:
                        assert tok not in val_low, (
                            f"Forbidden sibling string constant {tok!r} in {fpath}"
                        )
