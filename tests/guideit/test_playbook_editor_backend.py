"""Backend unit & integration tests for Playbook Editor Pass 1 modules."""

from __future__ import annotations

import shutil
import sys
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from guideit_master.guideit.indexer import (
    build_index,
    remove_or_restore_playbook_in_index,
    upsert_playbook_in_index,
)
from guideit_master.guideit.playbook_serializer import (
    compute_next_playbook_id,
    parse_playbook_md,
    revert_playbook_override,
    save_playbook_draft,
    serialize_playbook_md,
    slugify_title,
)
from guideit_master.guideit.search import get_playbook_by_id, search_playbooks
from guideit_master.guideit.validator import validate_draft
from guideit_master.models.playbook_editor_schemas import (
    DOMAIN_ID_PREFIX,
    REQUIRED_SECTIONS,
    BilingualClientUpdateResponse,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookDraft,
    PlaybookFrontmatter,
    PlaybookLinkSuggestion,
    ScriptLinkSuggestion,
    SuggestMetadataAndLinksResponse,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_valid_draft(domain: str = "01_Identity_AD_Entra", pb_id: str = "id-900") -> PlaybookDraft:
    fm = PlaybookFrontmatter(
        id=pb_id,
        domain=domain,  # type: ignore[arg-type]
        title="Sample Valid Playbook",
        tier="L1",
        keywords_en=["sample issue", "test lockout"],
        keywords_fr=["probleme test", "verrouillage test"],
        error_codes=["4740"],
        tags=["account_lockout"],
        os=["windows"],
        environment=["local_endpoint"],
        tools=["PowerShell"],
        risk_level="low",
        requires_admin=False,
        last_verified=date.today().isoformat(),
        related_ids=["id-001"],
        linked_scripts=["01_System/Get-OSInformation.ps1"],
    )
    sections = {sec: f"Test content for {sec}." for sec in REQUIRED_SECTIONS}
    sections["Client Update Snippets (EN / FR)"] = (
        "- **EN:** We resolved your test issue.\n- **FR:** Nous avons résolu votre problème."
    )
    return PlaybookDraft(frontmatter=fm, sections=sections, source="new")


def test_pydantic_schemas_and_strict_ollama_models() -> None:
    assert len(DOMAIN_ID_PREFIX) == 9
    assert DOMAIN_ID_PREFIX["01_Identity_AD_Entra"] == "id"
    assert DOMAIN_ID_PREFIX["09_Apps_LOB"] == "app"

    fm = PlaybookFrontmatter(
        id="id-099",
        domain="01_Identity_AD_Entra",
        title="Auto Subject Fill",
    )
    assert fm.subject == "Identity / AD & Entra ID"

    with pytest.raises(ValidationError):
        EnhanceSectionResponse(rewritten_markdown="ok", unexpected_key="boom")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        PlaybookLinkSuggestion(playbook_id="id-001", target_section="Fast Triage", reason="ok", extra=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        ScriptLinkSuggestion(
            script_path="01_System/Get-OSInformation.ps1",
            target_section="Read-Only Diagnostics (L1-L2)",
            reason="ok",
            extra=1,  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        SuggestMetadataAndLinksResponse(unexpected=True)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        BilingualClientUpdateResponse(
            client_update_en="This is a valid English client update message.",
            client_update_fr="Ceci est un message client valide en français.",
            foo="bar",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        DraftFromNotesResponse(
            title="Test",
            domain="01_Identity_AD_Entra",
            tier="L1",
            risk_level="low",
            extra=True,  # type: ignore[call-arg]
        )


def test_lossless_round_trip_preserves_unknown_frontmatter_and_headings() -> None:
    raw = """---
id: id-042
domain: 01_Identity_AD_Entra
subject: "Identity / AD & Entra ID"
title: Round Trip Test
tier: L2
keywords_en:
  - round trip
keywords_fr:
  - aller retour
error_codes:
  - "4740"
tags:
  - account_lockout
os:
  - windows
environment:
  - on_prem_ad
tools:
  - PowerShell
risk_level: low
requires_admin: true
last_verified: 2026-11-22
related_ids: []
linked_scripts: []
custom_owner: tier3-team
---

## Fast Triage (Under 2 Minutes)
Ask scoping questions.

## Read-Only Diagnostics (L1-L2)
Run read-only checks.

## Deep-Dive Investigation (L3)
Check logs.

## Remediation (Confirm Before Running)
**[REMEDIATION — CONFIRM BEFORE RUNNING]** Fix step.

## Verification & Post-Fix Checks
Verify recovery.

## Legacy Vendor Appendix
Keep this verbatim.
"""
    draft = parse_playbook_md(raw, source_rel_path="01_Identity_AD_Entra/id-042-round-trip-test.md")
    assert draft.frontmatter.extra_frontmatter == {"custom_owner": "tier3-team"}
    assert "## Legacy Vendor Appendix" in draft.extra_markdown
    assert "Keep this verbatim." in draft.extra_markdown

    serialized = serialize_playbook_md(draft)
    reparsed = parse_playbook_md(serialized, source_rel_path=draft.source_rel_path)
    assert reparsed.frontmatter.extra_frontmatter == {"custom_owner": "tier3-team"}
    assert "## Legacy Vendor Appendix" in reparsed.extra_markdown
    assert reparsed.sections["Fast Triage (Under 2 Minutes)"] == "Ask scoping questions."
    assert reparsed.frontmatter.error_codes == ["4740"]


def test_compute_next_id_save_frozen_guard_and_revert(tmp_path: Path, monkeypatch) -> None:
    bundle = tmp_path / "bundle"
    for folder in ("playbooks", "taxonomy"):
        shutil.copytree(REPO_ROOT / folder, bundle / folder)
    user_pb_dir = tmp_path / "user_playbooks"

    next_id = compute_next_playbook_id("01_Identity_AD_Entra", root_dir=bundle, user_playbooks_dir=user_pb_dir)
    assert next_id.startswith("id-")

    assert slugify_title("Café Wi-Fi: Can't Connect!") == "cafe-wi-fi-can-t-connect"

    # Save new draft to user overlay
    draft = _make_valid_draft(pb_id=next_id)
    dest, rel_path, is_override = save_playbook_draft(
        draft, target="user", root_dir=bundle, user_playbooks_dir=user_pb_dir
    )
    assert dest.is_file()
    assert is_override is False
    assert rel_path.startswith(f"01_Identity_AD_Entra/{next_id}-")

    # Save override of bundled id-001
    bundled_id001 = bundle / "playbooks" / "01_Identity_AD_Entra" / "id-001-account-lockout.md"
    ovr_draft = parse_playbook_md(
        bundled_id001.read_text(encoding="utf-8"),
        source_rel_path="01_Identity_AD_Entra/id-001-account-lockout.md",
    )
    ovr_draft.frontmatter.title = "Account Lockout Overridden"
    ovr_dest, ovr_rel, ovr_flag = save_playbook_draft(
        ovr_draft, target="user", root_dir=bundle, user_playbooks_dir=user_pb_dir
    )
    assert ovr_dest.is_file()
    assert ovr_flag is True
    assert ovr_rel == "01_Identity_AD_Entra/id-001-account-lockout.md"

    # Revert removes override and returns bundled path
    restored = revert_playbook_override(ovr_rel, root_dir=bundle, user_playbooks_dir=user_pb_dir)
    assert restored == bundled_id001.resolve()
    assert not ovr_dest.exists()

    # Frozen mode blocks writing to repo
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    with pytest.raises(PermissionError):
        save_playbook_draft(draft, target="repo", root_dir=bundle, user_playbooks_dir=user_pb_dir)


def test_validate_draft_catches_pii_broken_links_and_missing_sections(tmp_path: Path) -> None:
    db_path = tmp_path / "guideit.db"
    build_index(REPO_ROOT, db_path=db_path)

    clean = _make_valid_draft()
    issues = validate_draft(clean, root_dir=REPO_ROOT, db_path=db_path)
    assert [i for i in issues if i.severity == "error"] == []

    bad = _make_valid_draft()
    bad.frontmatter.linked_scripts = ["99_Missing/Fake-Script.ps1"]
    bad.frontmatter.related_ids = ["id-9999"]
    bad.sections["Fast Triage (Under 2 Minutes)"] = ""
    bad.sections["Read-Only Diagnostics (L1-L2)"] = (
        "Email john.smith@acme-corp.example ip 45.33.32.156 guid 12345678-1234-1234-1234-123456789abc"
    )
    bad_issues = validate_draft(bad, root_dir=REPO_ROOT, db_path=db_path)
    codes = {i.code for i in bad_issues if i.severity == "error"}
    assert "PII_EMAIL" in codes
    assert "PII_PUBLIC_IP" in codes
    assert "PII_GUID" in codes
    assert "BROKEN_LINKED_SCRIPT" in codes
    assert "BROKEN_RELATED_ID" in codes
    assert "MISSING_SECTION" in codes


def test_incremental_fts5_upsert_and_restore(tmp_path: Path) -> None:
    db_path = tmp_path / "guideit.db"
    user_pb_dir = tmp_path / "user_playbooks"
    build_index(REPO_ROOT, db_path=db_path, user_playbooks_dir=user_pb_dir)

    draft = _make_valid_draft(pb_id="id-901")
    draft.frontmatter.title = "Quantum Kerberos Diagnostic"
    dest, rel_path, is_override = save_playbook_draft(
        draft, target="user", root_dir=REPO_ROOT, user_playbooks_dir=user_pb_dir
    )
    upsert_playbook_in_index(
        db_path,
        dest,
        rel_path=rel_path,
        source="user",
        is_override=is_override,
        root_dir=REPO_ROOT,
        user_playbooks_dir=user_pb_dir,
    )
    hit = search_playbooks(db_path, "Quantum Kerberos", root_dir=REPO_ROOT)
    assert hit.hits and hit.hits[0].id == "id-901"
    rec = get_playbook_by_id(db_path, "id-901")
    assert rec is not None and rec["source"] == "user" and rec["is_override"] is False

    # Remove user-only playbook
    dest.unlink()
    restored = remove_or_restore_playbook_in_index(
        db_path,
        rel_path,
        playbook_id="id-901",
        root_dir=REPO_ROOT,
        user_playbooks_dir=user_pb_dir,
    )
    assert restored is None
    assert get_playbook_by_id(db_path, "id-901") is None

    # Override bundled id-001 then restore
    orig = get_playbook_by_id(db_path, "id-001")
    assert orig is not None
    orig_title = orig["title"]
    ovr_draft = parse_playbook_md(
        (REPO_ROOT / "playbooks" / "01_Identity_AD_Entra" / "id-001-account-lockout.md").read_text(
            encoding="utf-8"
        ),
        source_rel_path="01_Identity_AD_Entra/id-001-account-lockout.md",
    )
    ovr_draft.frontmatter.title = "Temp Override Title"
    o_dest, o_rel, o_flag = save_playbook_draft(
        ovr_draft, target="user", root_dir=REPO_ROOT, user_playbooks_dir=user_pb_dir
    )
    upsert_playbook_in_index(
        db_path,
        o_dest,
        rel_path=o_rel,
        source="user",
        is_override=o_flag,
        root_dir=REPO_ROOT,
        user_playbooks_dir=user_pb_dir,
    )
    assert get_playbook_by_id(db_path, "id-001")["is_override"] is True

    revert_playbook_override(o_rel, root_dir=REPO_ROOT, user_playbooks_dir=user_pb_dir)
    restored_pb = remove_or_restore_playbook_in_index(
        db_path,
        o_rel,
        playbook_id="id-001",
        root_dir=REPO_ROOT,
        user_playbooks_dir=user_pb_dir,
    )
    assert restored_pb is not None
    assert restored_pb.title == orig_title
    assert get_playbook_by_id(db_path, "id-001")["is_override"] is False


def test_compute_next_playbook_id_subcategory_blocks(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    for folder in ("playbooks", "taxonomy"):
        shutil.copytree(REPO_ROOT / folder, bundle / folder)
    user_pb_dir = tmp_path / "user_playbooks"

    # Uncategorized allocates next available ID below 100 (existing id-001..id-010 -> id-011)
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
        )
        == "id-011"
    )

    # Subcategory blocks in 01_Identity_AD_Entra: 1xx, 2xx, 3xx
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="lockout_mfa_recovery",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
        )
        == "id-101"
    )
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="ad_gpo_hybrid_sync",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
        )
        == "id-201"
    )
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="entra_apps_conditional_access",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
        )
        == "id-301"
    )

    # 4th subcategory in 08_Servers_Cloud_Infra -> srv-401
    assert (
        compute_next_playbook_id(
            "08_Servers_Cloud_Infra",
            subcategory="cloud_azure_gcp_docker",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
        )
        == "srv-401"
    )

    # Sequential increment within block does not interfere with <100 IDs
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="ad_gpo_hybrid_sync",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
            existing_ids=["id-201", "id-202"],
        )
        == "id-203"
    )
    assert (
        compute_next_playbook_id(
            "01_Identity_AD_Entra",
            subcategory="",
            root_dir=bundle,
            user_playbooks_dir=user_pb_dir,
            existing_ids=["id-201", "id-202"],
        )
        == "id-011"
    )
