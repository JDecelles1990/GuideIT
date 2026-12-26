"""Offline mocked unit & Qt worker tests for Playbook Editor Pass 3 AI backend."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QEventLoop, QTimer

from guideit_master import paths
from guideit_master.guideit.indexer import build_index
from guideit_master.models.playbook_editor_schemas import (
    REQUIRED_SECTIONS,
    BilingualClientUpdateResponse,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookDraft,
    PlaybookFrontmatter,
    SuggestMetadataAndLinksResponse,
)
from guideit_master.psstore.repositories.catalog_repo import CatalogRepo, ScriptRecord
from guideit_master.services.catalog_context_builder import (
    CatalogContextBuilder,
    format_manifests_compact,
)
from guideit_master.services.playbook_ollama_service import (
    ENV_OLLAMA_MODEL,
    ENV_OLLAMA_URL,
    OllamaConfig,
    OllamaOfflineError,
    OllamaResponseError,
    OllamaTimeoutError,
    PlaybookOllamaService,
)
from guideit_master.ui.playbook_ollama_worker import OllamaWorkerManager

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_sample_draft(
    pb_id: str = "id-001",
    *,
    related_ids: list[str] | None = None,
    linked_scripts: list[str] | None = None,
) -> PlaybookDraft:
    return PlaybookDraft(
        frontmatter=PlaybookFrontmatter(
            id=pb_id,
            domain="01_Identity_AD_Entra",
            title="Account Lockout Triage",
            tier="L2",
            keywords_en=["account locked", "bad password"],
            keywords_fr=["compte verrouille"],
            tags=["account_lockout"],
            os=["windows"],
            environment=["hybrid_ad"],
            tools=["PowerShell"],
            risk_level="low",
            requires_admin=True,
            related_ids=related_ids if related_ids is not None else ["m365-001"],
            linked_scripts=(
                linked_scripts
                if linked_scripts is not None
                else ["06_AD_Identity/Get-AccountLockoutEvents.ps1"]
            ),
        ),
        sections={sec: f"Details for {sec}." for sec in REQUIRED_SECTIONS},
        source="bundled",
    )


def _setup_isolated_dbs(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(data_dir))
    guideit_db = data_dir / "guideit.db"
    psstore_db = data_dir / "powershell_store.db"
    build_index(REPO_ROOT, db_path=guideit_db, user_playbooks_dir=data_dir / "user_playbooks")

    repo = CatalogRepo(db_path=psstore_db)
    repo.upsert_script(
        ScriptRecord(
            relative_path="06_AD_Identity/Get-AccountLockoutEvents.ps1",
            category="AD_Identity",
            filename="Get-AccountLockoutEvents.ps1",
            title="Get Account Lockout Events",
            synopsis="Queries Security Event Log 4740 and 4625 lockouts.",
            risk_level="read_only",
            requires_admin=True,
            params=[
                {"name": "Username", "type": "string", "default": ""},
                {"name": "HoursBack", "type": "int", "default": 24, "min": 1, "max": 168},
            ],
            sha256="abc123",
        )
    )
    repo.upsert_script(
        ScriptRecord(
            relative_path="04_Devices/Reset-PrintSpooler.ps1",
            category="Devices",
            filename="Reset-PrintSpooler.ps1",
            title="Reset Print Spooler",
            synopsis="Restarts Print Spooler and clears stuck queue files.",
            risk_level="remediation",
            requires_admin=True,
            params=[{"name": "ClearQueueFiles", "type": "bool", "default": True}],
            sha256="def456",
        )
    )
    repo.upsert_script(
        ScriptRecord(
            relative_path="01_System/Get-OSInformation.ps1",
            category="System",
            filename="Get-OSInformation.ps1",
            title="Get OS Information",
            synopsis="Collects Windows OS edition, build, and uptime.",
            risk_level="read_only",
            requires_admin=False,
            params=[{"name": "Detailed", "type": "bool", "default": True}],
            sha256="ghi789",
        )
    )
    return data_dir, guideit_db, psstore_db


def test_manifest_compression_scaling_pinning_and_params(tmp_path: Path, monkeypatch) -> None:
    _data_dir, guideit_db, psstore_db = _setup_isolated_dbs(tmp_path, monkeypatch)
    builder = CatalogContextBuilder(
        guideit_db_path=guideit_db,
        psstore_db_path=psstore_db,
        root_dir=REPO_ROOT,
    )
    draft = _make_sample_draft(
        pb_id="id-001",
        related_ids=["win-001"],
        linked_scripts=["06_AD_Identity/Get-AccountLockoutEvents.ps1"],
    )

    # Full manifest (under threshold) excludes self
    pb_full = builder.build_playbook_manifest(draft, max_items=120)
    assert pb_full
    assert all(item.id != "id-001" for item in pb_full)
    assert any(item.id == "win-001" for item in pb_full)

    sc_full = builder.build_script_manifest(draft, max_items=80)
    assert len(sc_full) == 3

    pb_text, sc_text = format_manifests_compact(pb_full[:3], sc_full)
    for line in pb_text.splitlines():
        assert len(line.split(" | ")) == 5
    for line in sc_text.splitlines():
        assert len(line.split(" | ")) == 5
        assert "admin:" in line

    # Simulated over-threshold FTS5 pre-filter pins related_ids and linked_scripts
    pb_filtered = builder.build_playbook_manifest(draft, max_items=5, filtered_limit=4)
    assert "win-001" in [i.id for i in pb_filtered]
    assert "id-001" not in [i.id for i in pb_filtered]
    assert len(pb_filtered) <= 5

    sc_filtered = builder.build_script_manifest(draft, max_items=1, filtered_limit=1)
    assert "06_AD_Identity/Get-AccountLockoutEvents.ps1" in [s.path for s in sc_filtered]
    assert len(sc_filtered) <= 2

    # Full .PSSTORE_META parameter details fetched only for linked scripts
    details = builder.get_linked_script_param_details(
        ["06_AD_Identity/Get-AccountLockoutEvents.ps1"]
    )
    assert len(details) == 1
    assert details[0]["path"] == "06_AD_Identity/Get-AccountLockoutEvents.ps1"
    assert [p["name"] for p in details[0]["params"]] == ["Username", "HoursBack"]
    assert details[0]["params"][1]["max"] == 168

    # Existing taxonomy snapshot includes DB tags and keyword_map entries
    snap = builder.get_existing_taxonomy_snapshot()
    assert "account_lockout" in snap["tags"]
    assert len(snap["keyword_map_entries"]) > 0


def test_ollama_config_env_overrides_and_payload_contract(tmp_path: Path, monkeypatch) -> None:
    _data_dir, guideit_db, psstore_db = _setup_isolated_dbs(tmp_path, monkeypatch)
    monkeypatch.setenv(ENV_OLLAMA_URL, "http://127.0.0.1:19999/")
    monkeypatch.setenv(ENV_OLLAMA_MODEL, "qwen3.5:4b")
    cfg = OllamaConfig.from_env()
    assert cfg.base_url == "http://127.0.0.1:19999"
    assert cfg.model == "qwen3.5:4b"
    assert cfg.num_ctx == 16384
    assert cfg.temperature == 0.2
    assert cfg.keep_alive == "10m"

    captured: list[tuple[str, str, dict[str, Any] | None, float]] = []

    def _mock_transport(method: str, url: str, payload: dict[str, Any] | None, timeout: float):
        captured.append((method, url, payload, timeout))
        return 200, {
            "model": "qwen3.5:4b",
            "prompt_eval_count": 420,
            "eval_count": 88,
            "message": {
                "content": json.dumps(
                    {
                        "rewritten_markdown": "Run read-only lockout query for jsmith@example.com.",
                        "checklist_additions": ["Check PDC Emulator Event 4740"],
                        "pii_warnings": [],
                    }
                )
            },
        }

    svc = PlaybookOllamaService(
        config=OllamaConfig(),
        context_builder=CatalogContextBuilder(
            guideit_db_path=guideit_db,
            psstore_db_path=psstore_db,
            root_dir=REPO_ROOT,
        ),
        transport=_mock_transport,
    )
    resp = svc.enhance_section(
        _make_sample_draft(),
        "Read-Only Diagnostics (L1-L2)",
        "Keep it crisp",
    )
    assert isinstance(resp, EnhanceSectionResponse)
    assert len(captured) == 1
    method, url, payload, timeout = captured[0]
    assert method == "POST"
    assert url == "http://127.0.0.1:11434/api/chat"
    assert timeout == 45.0
    assert payload is not None
    assert payload["model"] == "qwen3.5:4b"
    assert payload["stream"] is False
    assert payload["think"] is False
    assert payload["keep_alive"] == "10m"
    assert payload["options"] == {"num_ctx": 16384, "temperature": 0.2}
    assert payload["format"] == EnhanceSectionResponse.model_json_schema()
    assert svc.last_usage["prompt_eval_count"] == 420
    assert svc.last_usage["eval_count"] == 88


def test_zero_hallucination_filtering_and_risk_section_coercion(
    tmp_path: Path, monkeypatch
) -> None:
    _data_dir, guideit_db, psstore_db = _setup_isolated_dbs(tmp_path, monkeypatch)

    def _mock_transport(method: str, url: str, payload: dict[str, Any] | None, timeout: float):
        assert payload is not None
        assert payload["format"] == SuggestMetadataAndLinksResponse.model_json_schema()
        content = {
            "suggested_tags": ["account_lockout"],
            "bilingual_keywords": {"locked out": ["compte verrouillé"]},
            "playbook_links": [
                {"playbook_id": "m365-001", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Valid"},
                {"playbook_id": "m365-001", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Duplicate"},
                {"playbook_id": "id-001", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Self link"},
                {"playbook_id": "fake-999", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Hallucinated"},
            ],
            "script_links": [
                {
                    "script_path": "04_Devices/Reset-PrintSpooler.ps1",
                    "target_section": "Read-Only Diagnostics (L1-L2)",  # Wrong: remediation!
                    "suggested_params": {"ClearQueueFiles": True, "BogusParam": "dropme"},
                    "reason": "Remediation script wrongly placed in read-only",
                },
                {
                    "script_path": "04_Devices/Reset-PrintSpooler.ps1",
                    "target_section": "Remediation (Confirm Before Running)",
                    "suggested_params": {},
                    "reason": "Duplicate script",
                },
                {
                    "script_path": "01_System/Get-OSInformation.ps1",
                    "target_section": "Remediation (Confirm Before Running)",  # Wrong: read_only!
                    "suggested_params": {"Detailed": False, "FakeSwitch": True},
                    "reason": "Read-only script placed in remediation",
                },
                {
                    "script_path": "06_AD_Identity/Get-AccountLockoutEvents.ps1",
                    "target_section": "Verification & Post-Fix Checks",  # Allowed for read_only
                    "suggested_params": {"HoursBack": 12},
                    "reason": "Verify no new lockouts",
                },
                {
                    "script_path": "99_Ghost/Invoke-Imaginary.ps1",
                    "target_section": "Read-Only Diagnostics (L1-L2)",
                    "suggested_params": {},
                    "reason": "Hallucinated script",
                },
            ],
        }
        return 200, {"message": {"content": json.dumps(content)}}

    svc = PlaybookOllamaService(
        context_builder=CatalogContextBuilder(
            guideit_db_path=guideit_db,
            psstore_db_path=psstore_db,
            root_dir=REPO_ROOT,
        ),
        transport=_mock_transport,
    )
    resp = svc.suggest_metadata_and_links(_make_sample_draft(pb_id="id-001"))

    assert [p.playbook_id for p in resp.playbook_links] == ["m365-001"]
    assert [s.script_path for s in resp.script_links] == [
        "04_Devices/Reset-PrintSpooler.ps1",
        "01_System/Get-OSInformation.ps1",
        "06_AD_Identity/Get-AccountLockoutEvents.ps1",
    ]
    reset_link, os_link, verify_link = resp.script_links
    # Remediation coerced to Remediation section and bogus param stripped
    assert reset_link.target_section == "Remediation (Confirm Before Running)"
    assert reset_link.suggested_params == {"ClearQueueFiles": True}
    # Read-only coerced out of Remediation section to Read-Only Diagnostics
    assert os_link.target_section == "Read-Only Diagnostics (L1-L2)"
    assert os_link.suggested_params == {"Detailed": False}
    # Read-only allowed to remain in Verification & Post-Fix Checks
    assert verify_link.target_section == "Verification & Post-Fix Checks"
    assert verify_link.suggested_params == {"HoursBack": 12}


def test_pii_warning_gate_on_ai_outputs(tmp_path: Path, monkeypatch) -> None:
    _data_dir, guideit_db, psstore_db = _setup_isolated_dbs(tmp_path, monkeypatch)
    builder = CatalogContextBuilder(
        guideit_db_path=guideit_db,
        psstore_db_path=psstore_db,
        root_dir=REPO_ROOT,
    )

    def _mock_enhance(_m, _u, _p, _t):
        return 200, {
            "message": {
                "content": json.dumps(
                    {
                        "rewritten_markdown": "Reach john.smith@acme-corp.example from 45.33.32.156 today",
                        "checklist_additions": [],
                        "pii_warnings": [],
                    }
                )
            }
        }

    svc = PlaybookOllamaService(context_builder=builder, transport=_mock_enhance)
    resp = svc.enhance_section(_make_sample_draft(), "Read-Only Diagnostics (L1-L2)")
    joined = "\n".join(resp.pii_warnings)
    assert "PII_EMAIL" in joined
    assert "PII_PUBLIC_IP" in joined

    def _mock_clean_bilingual(_m, _u, _p, _t):
        return 200, {
            "message": {
                "content": json.dumps(
                    {
                        "client_update_en": "We unlocked the account for jsmith@example.com from 198.51.100.10.",
                        "client_update_fr": "Nous avons déverrouillé le compte pour jsmith@example.com (198.51.100.10).",
                    }
                )
            }
        }

    clean_svc = PlaybookOllamaService(context_builder=builder, transport=_mock_clean_bilingual)
    bilingual = clean_svc.generate_bilingual_updates(_make_sample_draft())
    assert isinstance(bilingual, BilingualClientUpdateResponse)
    assert bilingual.pii_warnings == []


def test_health_check_operations_and_failure_modes(tmp_path: Path, monkeypatch) -> None:
    _data_dir, guideit_db, psstore_db = _setup_isolated_dbs(tmp_path, monkeypatch)
    builder = CatalogContextBuilder(
        guideit_db_path=guideit_db,
        psstore_db_path=psstore_db,
        root_dir=REPO_ROOT,
    )

    # Online + model installed
    svc_ok = PlaybookOllamaService(
        context_builder=builder,
        transport=lambda m, u, p, t: (200, {"models": [{"name": "qwen3.5:4b"}]}),
    )
    h1 = svc_ok.check_health()
    assert h1.available is True and h1.model_installed is True and h1.error is None

    # Online + model missing
    svc_missing = PlaybookOllamaService(
        context_builder=builder,
        transport=lambda m, u, p, t: (200, {"models": [{"name": "llama3:8b"}]}),
    )
    h2 = svc_missing.check_health()
    assert h2.available is True and h2.model_installed is False

    # Connection refused -> never raises
    def _refused(_m, _u, _p, _t):
        raise ConnectionRefusedError("Connection refused")

    svc_down = PlaybookOllamaService(context_builder=builder, transport=_refused)
    h3 = svc_down.check_health()
    assert h3.available is False and h3.model_installed is False and h3.error

    # draft_from_notes happy path + PII scan + link filtering
    def _mock_draft(_m, _u, payload, _t):
        assert payload["format"] == DraftFromNotesResponse.model_json_schema()
        return 200, {
            "message": {
                "content": json.dumps(
                    {
                        "title": "VPN Disconnect Triage",
                        "domain": "04_Network_VPN_VoIP",
                        "tier": "L2",
                        "risk_level": "low",
                        "tags": ["vpn_tunnel"],
                        "sections": {
                            "Fast Triage (Under 2 Minutes)": "Check user real@victim.example now",
                        },
                        "playbook_links": [
                            {"playbook_id": "net-001", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Related"},
                            {"playbook_id": "nope-000", "target_section": "Fast Triage (Under 2 Minutes)", "reason": "Drop"},
                        ],
                        "script_links": [],
                    }
                )
            }
        }

    svc_draft = PlaybookOllamaService(context_builder=builder, transport=_mock_draft)
    draft_resp = svc_draft.draft_from_notes("VPN keeps dropping for user")
    assert [p.playbook_id for p in draft_resp.playbook_links] == ["net-001"]
    assert any("PII_EMAIL" in w for w in draft_resp.pii_warnings)

    # Error hierarchy checks
    with pytest.raises(OllamaOfflineError):
        svc_down.generate_bilingual_updates(_make_sample_draft())

    def _timeout(_m, _u, _p, _t):
        raise TimeoutError("timed out")

    with pytest.raises(OllamaTimeoutError):
        PlaybookOllamaService(context_builder=builder, transport=_timeout).generate_bilingual_updates(
            _make_sample_draft()
        )

    def _http_500(_m, _u, _p, _t):
        return 500, {"error": "boom"}

    with pytest.raises(OllamaResponseError):
        PlaybookOllamaService(context_builder=builder, transport=_http_500).generate_bilingual_updates(
            _make_sample_draft()
        )

    def _bad_json(_m, _u, _p, _t):
        return 200, {"message": {"content": "{not valid json"}}

    with pytest.raises(OllamaResponseError):
        PlaybookOllamaService(context_builder=builder, transport=_bad_json).generate_bilingual_updates(
            _make_sample_draft()
        )


def test_ollama_worker_manager_lifecycle_and_stale_cancellation(qapp) -> None:
    manager = OllamaWorkerManager()
    try:
        # Happy path
        loop = QEventLoop()
        finished: list[tuple[str, object]] = []
        manager.task_finished.connect(lambda tid, res: (finished.append((tid, res)), loop.quit()))
        tid1 = manager.submit(lambda: "ok-value")
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
        assert finished == [(tid1, "ok-value")]

        # Error path
        err_loop = QEventLoop()
        failed: list[tuple[str, str]] = []
        manager.task_failed.connect(lambda tid, err: (failed.append((tid, err)), err_loop.quit()))

        def _boom():
            raise OllamaOfflineError("offline boom")

        tid2 = manager.submit(_boom)
        QTimer.singleShot(3000, err_loop.quit)
        err_loop.exec()
        assert len(failed) == 1
        assert failed[0][0] == tid2
        assert "offline boom" in failed[0][1]

        # Stale task cancellation: slow task superseded by fast task must be dropped silently
        release = threading.Event()
        stale_results: list[tuple[str, object]] = []
        race_loop = QEventLoop()

        def _on_fin(tid: str, res: object) -> None:
            stale_results.append((tid, res))
            if res == "fresh":
                race_loop.quit()

        manager.task_finished.connect(_on_fin)
        slow_id = manager.submit(lambda: (release.wait(2.0), "stale")[1])
        fresh_id = manager.submit(lambda: "fresh")
        assert slow_id != fresh_id
        release.set()
        QTimer.singleShot(3000, race_loop.quit)
        race_loop.exec()
        manager.shutdown(timeout_ms=3000)
        qapp.processEvents()
        # Only fresh result emitted; stale slow result dropped
        assert stale_results == [(fresh_id, "fresh")]
    finally:
        manager.shutdown(timeout_ms=3000)
