"""Centralized PyInstaller-aware path resolver for GuideIT Master."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

APP_NAME = "GuideIT_Master"
ENV_BUNDLE_DIR = "GUIDEIT_BUNDLE_DIR"
ENV_DATA_DIR = "GUIDEIT_DATA_DIR"


def is_frozen() -> bool:
    """Return True when running inside a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


def get_bundle_dir() -> Path:
    """Return the root directory containing read-only bundled assets.

    Order of precedence:
    1. GUIDEIT_BUNDLE_DIR environment variable (for tests/CLI overrides).
    2. sys._MEIPASS when frozen by PyInstaller.
    3. Repository root directory (parent of src/) during source execution.
    """
    env_override = os.environ.get(ENV_BUNDLE_DIR)
    if env_override:
        return Path(env_override).resolve()
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return Path(__file__).resolve().parents[2]


def get_user_data_dir() -> Path:
    """Return the writable directory for SQLite databases, logs, and user custom scripts.

    Order of precedence:
    1. GUIDEIT_DATA_DIR environment variable (for isolated pytest tmp_path runs).
    2. %LOCALAPPDATA%\\GuideIT_Master when frozen as a packaged Windows executable.
    3. <repo_root>\\data during local developer execution.
    """
    env_override = os.environ.get(ENV_DATA_DIR)
    if env_override:
        path = Path(env_override).resolve()
    elif is_frozen():
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = (Path(local_app_data) / APP_NAME).resolve()
    else:
        path = (get_bundle_dir() / "data").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


# --- Read-Only Bundled Assets ---
def get_playbooks_dir(root_dir: Path | None = None) -> Path:
    return ((root_dir or get_bundle_dir()) / "playbooks").resolve()


def get_taxonomy_dir(root_dir: Path | None = None) -> Path:
    return ((root_dir or get_bundle_dir()) / "taxonomy").resolve()


def get_templates_dir(root_dir: Path | None = None) -> Path:
    return ((root_dir or get_bundle_dir()) / "templates").resolve()


def get_bundled_skills_dir(root_dir: Path | None = None) -> Path:
    """Return the read-only directory holding bundled default SKILL.md templates."""
    return (get_templates_dir(root_dir) / "skills").resolve()


def get_ps_scripts_dir(root_dir: Path | None = None) -> Path:
    return ((root_dir or get_bundle_dir()) / "powershell_scripts").resolve()


# --- Writable Local User Data ---
def get_guideit_db_path(data_dir: Path | None = None) -> Path:
    return ((data_dir or get_user_data_dir()) / "guideit.db").resolve()


def get_psstore_db_path(data_dir: Path | None = None) -> Path:
    return ((data_dir or get_user_data_dir()) / "powershell_store.db").resolve()


def get_user_custom_scripts_dir(data_dir: Path | None = None) -> Path:
    """Return the writable directory for user custom scripts overlaid atop bundled scripts."""
    custom_dir = ((data_dir or get_user_data_dir()) / "user_scripts").resolve()
    custom_dir.mkdir(parents=True, exist_ok=True)
    return custom_dir


def get_user_playbooks_dir(data_dir: Path | None = None) -> Path:
    """Return the writable directory for user custom playbooks overlaid atop bundled playbooks."""
    user_pb_dir = ((data_dir or get_user_data_dir()) / "user_playbooks").resolve()
    user_pb_dir.mkdir(parents=True, exist_ok=True)
    return user_pb_dir


def get_user_skills_dir(data_dir: Path | None = None) -> Path:
    """Return the writable directory for customized SKILL.md files and version history."""
    user_skills = ((data_dir or get_user_data_dir()) / "user_skills").resolve()
    user_skills.mkdir(parents=True, exist_ok=True)
    return user_skills


@dataclass(frozen=True, slots=True)
class EffectivePlaybookEntry:
    """Resolved playbook entry after merging bundled playbooks/ with user_playbooks/."""

    rel_path: str
    full_path: Path
    source: Literal["bundled", "user"]
    is_override: bool
    bundled_path: Path | None


def _scan_playbook_tree(base_dir: Path) -> dict[str, Path]:
    """Scan a playbooks root for NN_Domain/*.md files (skipping readme.md)."""
    found: dict[str, Path] = {}
    if not base_dir.is_dir():
        return found
    for subdir in sorted(base_dir.iterdir()):
        if not subdir.is_dir():
            continue
        for md_file in sorted(subdir.glob("*.md")):
            if md_file.name.lower() == "readme.md":
                continue
            rel = f"{subdir.name}/{md_file.name}"
            found[rel] = md_file.resolve()
    return found


def resolve_effective_playbooks(
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> list[EffectivePlaybookEntry]:
    """Merge read-only bundled playbooks/ with writable user_playbooks/.

    When a file in user_playbooks/ shares the same relative path ``NN_Domain/file.md``
    as a bundled playbook, the user file takes precedence and is flagged
    ``is_override=True``. Never writes to ``get_bundle_dir()`` or ``_MEIPASS``.
    """
    bundled_dir = get_playbooks_dir(root_dir)
    bundled_map = _scan_playbook_tree(bundled_dir)

    if user_playbooks_dir is not None:
        effective_user_dir = user_playbooks_dir.resolve()
    else:
        effective_user_dir = get_user_playbooks_dir()
    user_map = _scan_playbook_tree(effective_user_dir) if effective_user_dir.is_dir() else {}

    all_rel_paths = sorted(set(bundled_map.keys()) | set(user_map.keys()))
    entries: list[EffectivePlaybookEntry] = []
    for rel_path in all_rel_paths:
        bundled_path = bundled_map.get(rel_path)
        user_path = user_map.get(rel_path)
        if user_path is not None:
            entries.append(
                EffectivePlaybookEntry(
                    rel_path=rel_path,
                    full_path=user_path,
                    source="user",
                    is_override=bundled_path is not None,
                    bundled_path=bundled_path,
                )
            )
        elif bundled_path is not None:
            entries.append(
                EffectivePlaybookEntry(
                    rel_path=rel_path,
                    full_path=bundled_path,
                    source="bundled",
                    is_override=False,
                    bundled_path=bundled_path,
                )
            )
    return entries


def get_logs_dir(data_dir: Path | None = None) -> Path:
    logs_dir = ((data_dir or get_user_data_dir()) / "logs").resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def get_user_state_path(data_dir: Path | None = None) -> Path:
    """Return the writable JSON path storing pinned favorites and MRU recents."""
    return ((data_dir or get_user_data_dir()) / "user_state.json").resolve()


def get_user_resources_path(data_dir: Path | None = None) -> Path:
    """Return the writable JSON path storing custom Useful Tools, pins, notes, and view prefs."""
    return ((data_dir or get_user_data_dir()) / "user_resources.json").resolve()


def get_taxonomy_bridge_path(data_dir: Path | None = None) -> Path:
    """Return the writable bridge path for the exported guideit.taxonomy.v1 JSON."""
    bridge_dir = ((data_dir or get_user_data_dir()) / "bridge").resolve()
    return (bridge_dir / "taxonomy_export.json").resolve()


def get_draft_inbox_dir(data_dir: Path | None = None, *, create: bool = False) -> Path:
    """Return the writable bridge/drafts directory for pending external playbook drafts."""
    drafts_dir = ((data_dir or get_user_data_dir()) / "bridge" / "drafts").resolve()
    if create:
        drafts_dir.mkdir(parents=True, exist_ok=True)
    return drafts_dir
