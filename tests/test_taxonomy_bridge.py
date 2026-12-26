"""Tests for guideit.taxonomy.v1 bridge export, triggers, and --domain/--search deep links."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from guideit_master import main as app_main
from guideit_master import paths
from guideit_master.guideit import taxonomy as taxonomy_mod
from guideit_master.guideit import taxonomy_bridge as bridge_mod
from guideit_master.guideit.indexer import build_index
from guideit_master.guideit.taxonomy import load_taxonomy
from guideit_master.ui.shell_window import MODE_PLAYBOOKS
from tools import build_index as build_index_cli

REPO_ROOT = Path(__file__).resolve().parents[1]
_EMAIL_RE = re.compile(r"\S+@\S+")
_GUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SUBJECT_ID_RE = re.compile(r"^\d{2}_[A-Za-z0-9_]+::[a-z0-9]+(?:-[a-z0-9]+)*$")


def _snapshot_tree(root: Path) -> dict[str, tuple[int, int]]:
    snap: dict[str, tuple[int, int]] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            snap[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return snap


def test_taxonomy_reexports_and_helpers() -> None:
    assert taxonomy_mod.TAXONOMY_BRIDGE_SCHEMA == "guideit.taxonomy.v1"
    assert taxonomy_mod.export_taxonomy_bridge_json is bridge_mod.export_taxonomy_bridge_json
    assert taxonomy_mod.slugify_subject_label("DNS, DHCP, Wi-Fi & VolP") == "dns-dhcp-wifi-voip"
    assert (
        taxonomy_mod.slugify_subject_label("Intune Enrollment, Autopilot & Compliance")
        == "intune-enrollment-autopilot-compliance"
    )
    assert bridge_mod.normalize_taxonomy_label("Network VolP Guide") == "Network VoIP Guide"
    assert bridge_mod.sanitize_search_query("  keychain\x00\taccess\n  loop \x07 ") == (
        "keychain access loop"
    )
    assert bridge_mod.sanitize_search_query("compte verrouillé") == "compte verrouillé"


def test_export_schema_counts_pills_keywords_and_macos_general_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))

    bundle_pb_before = _snapshot_tree(REPO_ROOT / "playbooks")
    bundle_tax_before = _snapshot_tree(REPO_ROOT / "taxonomy")

    db_path = tmp_path / "guideit.db"
    stats = build_index(REPO_ROOT, db_path=db_path)

    exported_path = bridge_mod.export_taxonomy_bridge_json(root_dir=REPO_ROOT, db_path=db_path)
    expected_path = (tmp_path / "bridge" / "taxonomy_export.json").resolve()
    assert exported_path == expected_path
    assert exported_path.is_file()
    assert list(exported_path.parent.glob("*.tmp*")) == []

    # Read-only bundle directories remain completely untouched
    assert _snapshot_tree(REPO_ROOT / "playbooks") == bundle_pb_before
    assert _snapshot_tree(REPO_ROOT / "taxonomy") == bundle_tax_before

    raw_text = exported_path.read_text(encoding="utf-8")
    assert "volp" not in raw_text.lower()

    payload = json.loads(raw_text)
    assert payload["schema"] == "guideit.taxonomy.v1"
    assert payload["app"] == "GuideIT Master"
    assert isinstance(payload["generated_at"], str) and "T" in payload["generated_at"]

    domains = payload["domains"]
    assert len(domains) == 9
    assert [d["code"] for d in domains] == [f"{i:02d}" for i in range(1, 10)]
    assert sum(d["playbook_count"] for d in domains) == stats.indexed_count

    seen_subject_ids: set[str] = set()
    by_domain: dict[str, dict] = {}
    for dom in domains:
        by_domain[dom["id"]] = dom
        standard_sum = 0
        for subj in dom["subjects"]:
            sid = subj["id"]
            assert _SUBJECT_ID_RE.match(sid), f"Invalid subject ID: {sid}"
            assert sid.startswith(f"{dom['id']}::")
            assert sid not in seen_subject_ids
            seen_subject_ids.add(sid)

            assert isinstance(subj["label"], str) and subj["label"]
            assert isinstance(subj["pill_label"], str) and subj["pill_label"]
            assert len(subj["pill_label"]) <= 42, f"Pill too long: {subj['pill_label']!r}"

            kws = subj["keywords"]
            assert isinstance(kws, list) and len(kws) > 0
            assert len(kws) <= bridge_mod.MAX_KEYWORDS_PER_SUBJECT
            assert len(kws) == len(set(kws)), f"Duplicate keywords in {sid}"
            for kw in kws:
                assert kw == kw.lower()
                assert kw not in bridge_mod._BRIDGE_STOPWORDS
                assert not _EMAIL_RE.search(kw), f"Email leaked into keywords: {kw}"
                assert not _GUID_RE.search(kw), f"GUID leaked into keywords: {kw}"
                assert not _IPV4_RE.search(kw), f"IPv4 leaked into keywords: {kw}"

            if subj["is_general_tag"]:
                assert sid == "07_macOS_Mobile_MDM::macos"
            else:
                standard_sum += int(subj["playbook_count"])

        assert standard_sum == dom["playbook_count"], (
            f"Domain {dom['id']} playbook_count {dom['playbook_count']} != standard sum {standard_sum}"
        )

    # Check canonical sample IDs and pill labels
    net_subjects = {s["id"]: s for s in by_domain["04_Network_VPN_VoIP"]["subjects"]}
    assert "04_Network_VPN_VoIP::dns-dhcp-wifi-voip" in net_subjects
    assert (
        net_subjects["04_Network_VPN_VoIP::dns-dhcp-wifi-voip"]["pill_label"]
        == "Network › DNS / DHCP / Wi-Fi / VoIP"
    )

    dom07 = by_domain["07_macOS_Mobile_MDM"]
    assert dom07["playbook_count"] == 9
    macos_tag = dom07["subjects"][0]
    assert macos_tag["id"] == "07_macOS_Mobile_MDM::macos"
    assert macos_tag["label"] == "macOS"
    assert macos_tag["pill_label"] == "macOS"
    assert macos_tag["is_general_tag"] is True
    assert macos_tag["playbook_count"] == 6
    for core_kw in ("macos", "macbook", "keychain", "gatekeeper", "filevault", "trousseau"):
        assert core_kw in macos_tag["keywords"]

    dom07_by_id = {s["id"]: s for s in dom07["subjects"]}
    intune_subj = dom07_by_id["07_macOS_Mobile_MDM::intune-enrollment-autopilot-compliance"]
    assert intune_subj["is_general_tag"] is False
    assert intune_subj["pill_label"] == "MDM › Intune / Autopilot / Compliance"
    assert intune_subj["playbook_count"] == 3


def test_frozen_guard_and_atomic_write_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_bundle = tmp_path / "meipass"
    fake_bundle.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)
    monkeypatch.delenv(paths.ENV_BUNDLE_DIR, raising=False)

    with pytest.raises(ValueError, match="read-only bundle dir"):
        bridge_mod.export_taxonomy_bridge_json(
            output_path=fake_bundle / "bridge" / "taxonomy_export.json",
            root_dir=REPO_ROOT,
        )

    # Atomic replace failure cleans up sibling .tmp file
    target = tmp_path / "bridge" / "taxonomy_export.json"
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    with patch("guideit_master.guideit.taxonomy_bridge.os.replace", side_effect=OSError("boom")):
        with pytest.raises(OSError, match="boom"):
            bridge_mod.export_taxonomy_bridge_json(output_path=target, root_dir=REPO_ROOT)
    assert not target.exists()
    assert list(target.parent.glob("*.tmp*")) == []


def test_build_index_cli_exports_taxonomy_bridge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(paths.ENV_DATA_DIR, str(tmp_path))

    rc = build_index_cli.main([])
    assert rc == 0
    out = capsys.readouterr().out
    expected_export = (tmp_path / "bridge" / "taxonomy_export.json").resolve()
    assert expected_export.is_file()
    assert str(expected_export) in out
    assert "9 domains" in out
    assert "28 subjects" in out

    # JSON output mode remains valid JSON with bridge metadata
    rc_json = build_index_cli.main(["--json"])
    assert rc_json == 0
    stats_payload = json.loads(capsys.readouterr().out)
    assert stats_payload["taxonomy_bridge_path"] == str(expected_export)
    assert stats_payload["taxonomy_domain_count"] == 9
    assert stats_payload["taxonomy_subject_count"] == 28


def test_cli_parse_args_deeplink_and_startup_flags() -> None:
    args_full = app_main.parse_args(
        ["--startup", "--domain", "07_macOS_Mobile_MDM", "--search", "keychain"]
    )
    assert args_full.startup is True
    assert args_full.domain == "07_macOS_Mobile_MDM"
    assert args_full.search == "keychain"

    args_code = app_main.parse_args(["--domain", "07", "--search", "  trousseau\x00\nmac  "])
    assert args_code.domain == "07"
    assert args_code.search == "trousseau mac"

    args_subj = app_main.parse_args(["--domain", "07_macOS_Mobile_MDM::macos"])
    assert args_subj.domain == "07_macOS_Mobile_MDM::macos"
    assert args_subj.search is None

    args_empty = app_main.parse_args(["--domain", "   ", "--search", "\x01\x02"])
    assert args_empty.domain is None
    assert args_empty.search is None


def test_resolve_domain_deeplink_variants() -> None:
    tax = load_taxonomy(REPO_ROOT)
    assert bridge_mod.resolve_domain_deeplink("07_macOS_Mobile_MDM", tax) == (
        "07_macOS_Mobile_MDM",
        None,
        None,
    )
    assert bridge_mod.resolve_domain_deeplink("07", tax) == (
        "07_macOS_Mobile_MDM",
        None,
        None,
    )
    assert bridge_mod.resolve_domain_deeplink("07_macOS_Mobile_MDM::macos", tax) == (
        "07_macOS_Mobile_MDM",
        None,
        "macos",
    )
    assert bridge_mod.resolve_domain_deeplink(
        "07_macOS_Mobile_MDM::intune-enrollment-autopilot-compliance", tax
    ) == (
        "07_macOS_Mobile_MDM",
        "intune_autopilot_mdm",
        None,
    )
    assert bridge_mod.resolve_domain_deeplink("99_Unknown", tax) == (None, None, None)


def test_shell_startup_sync_creates_bridge_and_tolerates_permission_errors(
    shell_window_factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    iso_db = tmp_path / "iso_guideit.db"
    build_index(REPO_ROOT, db_path=iso_db)
    expected_bridge = tmp_path / "bridge" / "taxonomy_export.json"
    assert not expected_bridge.exists()

    shell_window_factory(guideit_db=iso_db)
    assert expected_bridge.is_file()
    data = json.loads(expected_bridge.read_text(encoding="utf-8"))
    assert data["schema"] == "guideit.taxonomy.v1"

    # Make it stale by writing invalid JSON and confirm startup refreshes it
    expected_bridge.write_text("{corrupt", encoding="utf-8")
    os.utime(expected_bridge, (1, 1))
    shell_window_factory(guideit_db=iso_db)
    refreshed = json.loads(expected_bridge.read_text(encoding="utf-8"))
    assert refreshed["schema"] == "guideit.taxonomy.v1"

    # PermissionError during export must never block UnifiedShellWindow startup
    with patch(
        "guideit_master.guideit.taxonomy_bridge.export_taxonomy_bridge_json",
        side_effect=PermissionError("read-only"),
    ):
        expected_bridge.unlink()
        win = shell_window_factory(guideit_db=iso_db)
        assert win is not None


def test_shell_window_applies_deeplink_domain_and_search(
    shell_window_factory, qapp, tmp_path: Path
) -> None:
    iso_db = tmp_path / "deeplink_guideit.db"
    build_index(REPO_ROOT, db_path=iso_db)

    # Full domain + search query
    win = shell_window_factory(
        guideit_db=iso_db,
        initial_domain="07_macOS_Mobile_MDM",
        initial_search="keychain",
    )
    qapp.processEvents()
    pb = win.playbooks_workspace
    assert win.current_mode == MODE_PLAYBOOKS
    assert pb.filter_sidebar.current_filters()["domain"] == "07_macOS_Mobile_MDM"
    assert pb.search_input.text() == "keychain"
    assert pb.results_list.selected_playbook_id() == "mdm-002"

    # 2-digit domain code
    win_code = shell_window_factory(guideit_db=iso_db, initial_domain="07")
    qapp.processEvents()
    assert win_code.current_mode == MODE_PLAYBOOKS
    assert win_code.playbooks_workspace.filter_sidebar.current_filters()["domain"] == (
        "07_macOS_Mobile_MDM"
    )

    # General macOS subject ID seeds macOS search
    win_macos = shell_window_factory(
        guideit_db=iso_db,
        initial_domain="07_macOS_Mobile_MDM::macos",
    )
    qapp.processEvents()
    assert win_macos.current_mode == MODE_PLAYBOOKS
    assert win_macos.playbooks_workspace.filter_sidebar.current_filters()["domain"] == (
        "07_macOS_Mobile_MDM"
    )
    assert win_macos.playbooks_workspace.search_input.text() == "macos"

    # Standard subject ID narrows subcategory filter
    win_sub = shell_window_factory(
        guideit_db=iso_db,
        initial_domain="07_macOS_Mobile_MDM::intune-enrollment-autopilot-compliance",
    )
    qapp.processEvents()
    filters_sub = win_sub.playbooks_workspace.filter_sidebar.current_filters()
    assert filters_sub["domain"] == "07_macOS_Mobile_MDM"
    assert filters_sub["subcategory"] == "intune_autopilot_mdm"

    # Invalid domain is ignored gracefully without crash
    win_bad = shell_window_factory(guideit_db=iso_db, initial_domain="99_Invalid")
    qapp.processEvents()
    assert win_bad.current_mode == MODE_PLAYBOOKS
    assert win_bad.playbooks_workspace.filter_sidebar.current_filters()["domain"] is None
