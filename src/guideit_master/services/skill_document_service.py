"""Versioned SKILL.md overlay manager using writable user_skills/ storage.

Strictly stdlib-only (no sqlite3, no PySide6) so services layer boundaries hold.
Never writes to ``get_bundle_dir()`` / ``_MEIPASS``.
"""

from __future__ import annotations

import difflib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from guideit_master.paths import get_bundled_skills_dir, get_user_skills_dir

SKILL_PLAYBOOK_FORM = "playbook_form_skill"
SKILL_POWERSHELL_SCRIPT = "powershell_script_skill"


@dataclass(frozen=True, slots=True)
class SkillSpec:
    """Static definition of a bundled editable SKILL.md template."""

    skill_id: str
    display_name: str
    download_filename: str
    description: str


SKILL_SPECS: dict[str, SkillSpec] = {
    SKILL_PLAYBOOK_FORM: SkillSpec(
        skill_id=SKILL_PLAYBOOK_FORM,
        display_name="Playbook SKILL.md",
        download_filename="playbook-form-SKILL.md",
        description=(
            "Guides external AI tools and local Ollama to format raw troubleshooting notes "
            "into Canonical GuideIT Markdown ready for the + New Playbook form."
        ),
    ),
    SKILL_POWERSHELL_SCRIPT: SkillSpec(
        skill_id=SKILL_POWERSHELL_SCRIPT,
        display_name="PowerShell SKILL.md",
        download_filename="powershell-script-SKILL.md",
        description=(
            "Guides AI tools to author Windows PowerShell 5.1 scripts compliant with "
            "PowerShellStore .PSSTORE_META, parameter injection, and multi-script batch rules."
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class SkillVersionEntry:
    """Single saved revision entry in a skill's version history."""

    version_id: str
    timestamp: str
    note: str
    filename: str
    size_bytes: int
    is_bundled_baseline: bool = False


@dataclass(frozen=True, slots=True)
class SkillDocumentState:
    """Snapshot of a skill's active content, override status, and version history."""

    skill_id: str
    display_name: str
    download_filename: str
    content: str
    is_customized: bool
    bundled_content: str
    versions: list[SkillVersionEntry]


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        os.replace(str(tmp_path), str(target))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class SkillDocumentService:
    """Manages bundled default SKILL.md templates with writable user version history."""

    def __init__(
        self,
        *,
        root_dir: Path | None = None,
        user_skills_dir: Path | None = None,
    ) -> None:
        self.root_dir = root_dir.resolve() if root_dir is not None else None
        self._explicit_user_dir = (
            user_skills_dir.resolve() if user_skills_dir is not None else None
        )

    def _user_root(self) -> Path:
        if self._explicit_user_dir is not None:
            self._explicit_user_dir.mkdir(parents=True, exist_ok=True)
            return self._explicit_user_dir
        return get_user_skills_dir()

    def _skill_user_dir(self, skill_id: str) -> Path:
        self.get_spec(skill_id)
        return self._user_root() / skill_id

    def _active_override_path(self, skill_id: str) -> Path:
        return self._skill_user_dir(skill_id) / "SKILL.md"

    def _history_dir(self, skill_id: str) -> Path:
        return self._skill_user_dir(skill_id) / "history"

    def _history_index_path(self, skill_id: str) -> Path:
        return self._history_dir(skill_id) / "index.json"

    def _bundled_path(self, skill_id: str) -> Path:
        self.get_spec(skill_id)
        candidate = get_bundled_skills_dir(self.root_dir) / skill_id / "SKILL.md"
        if candidate.is_file() or self.root_dir is None:
            return candidate
        fallback = get_bundled_skills_dir(None) / skill_id / "SKILL.md"
        return fallback if fallback.is_file() else candidate

    @staticmethod
    def get_spec(skill_id: str) -> SkillSpec:
        spec = SKILL_SPECS.get(skill_id)
        if spec is None:
            raise KeyError(f"Unknown skill_id: {skill_id!r}")
        return spec

    def get_bundled_content(self, skill_id: str) -> str:
        path = self._bundled_path(skill_id)
        if not path.is_file():
            raise FileNotFoundError(f"Bundled SKILL.md not found: {path}")
        return path.read_text(encoding="utf-8")

    def is_customized(self, skill_id: str) -> bool:
        return self._active_override_path(skill_id).is_file()

    def get_active_content(self, skill_id: str) -> str:
        override = self._active_override_path(skill_id)
        if override.is_file():
            return override.read_text(encoding="utf-8")
        try:
            return self.get_bundled_content(skill_id)
        except FileNotFoundError:
            return ""

    def _read_index_raw(self, skill_id: str) -> list[dict[str, Any]]:
        index_path = self._history_index_path(skill_id)
        if not index_path.is_file():
            return []
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def _write_index_raw(self, skill_id: str, entries: list[dict[str, Any]]) -> None:
        index_path = self._history_index_path(skill_id)
        payload = json.dumps(entries, indent=2, ensure_ascii=False)
        _atomic_write_text(index_path, payload + "\n")

    def list_versions(self, skill_id: str) -> list[SkillVersionEntry]:
        """Return saved user revisions newest-first."""
        raw_entries = self._read_index_raw(skill_id)
        versions: list[SkillVersionEntry] = []
        for item in raw_entries:
            vid = str(item.get("version_id") or "").strip()
            fname = str(item.get("filename") or "").strip()
            if not vid or not fname:
                continue
            versions.append(
                SkillVersionEntry(
                    version_id=vid,
                    timestamp=str(item.get("timestamp") or ""),
                    note=str(item.get("note") or ""),
                    filename=fname,
                    size_bytes=int(item.get("size_bytes") or 0),
                    is_bundled_baseline=False,
                )
            )
        versions.reverse()
        return versions

    def get_state(self, skill_id: str) -> SkillDocumentState:
        spec = self.get_spec(skill_id)
        try:
            bundled = self.get_bundled_content(skill_id)
        except FileNotFoundError:
            bundled = ""
        override = self._active_override_path(skill_id)
        customized = override.is_file()
        content = override.read_text(encoding="utf-8") if customized else bundled
        return SkillDocumentState(
            skill_id=spec.skill_id,
            display_name=spec.display_name,
            download_filename=spec.download_filename,
            content=content,
            is_customized=customized,
            bundled_content=bundled,
            versions=self.list_versions(skill_id),
        )

    def _next_version_number(self, raw_entries: list[dict[str, Any]]) -> int:
        max_num = 0
        for item in raw_entries:
            vid = str(item.get("version_id") or "")
            if vid.startswith("v") and vid[1:].isdigit():
                max_num = max(max_num, int(vid[1:]))
        return max_num + 1

    def save_content(self, skill_id: str, content: str, note: str = "") -> SkillVersionEntry:
        """Atomically save active SKILL.md override and append an immutable version snapshot."""
        self.get_spec(skill_id)
        normalized = (content or "").replace("\r\n", "\n")
        if not normalized.strip():
            raise ValueError("SKILL.md content cannot be empty.")

        now = datetime.now(timezone.utc)
        raw_entries = self._read_index_raw(skill_id)
        next_num = self._next_version_number(raw_entries)
        version_id = f"v{next_num:03d}"
        stamp_file = now.strftime("%Y%m%d_%H%M%S")
        stamp_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        snap_filename = f"{version_id}_{stamp_file}.md"
        clean_note = " ".join((note or "").strip().split()) or "Manual edit"

        snap_path = self._history_dir(skill_id) / snap_filename
        _atomic_write_text(snap_path, normalized)
        _atomic_write_text(self._active_override_path(skill_id), normalized)

        size_bytes = len(normalized.encode("utf-8"))
        entry_dict = {
            "version_id": version_id,
            "timestamp": stamp_iso,
            "note": clean_note,
            "filename": snap_filename,
            "size_bytes": size_bytes,
        }
        raw_entries.append(entry_dict)
        self._write_index_raw(skill_id, raw_entries)

        return SkillVersionEntry(
            version_id=version_id,
            timestamp=stamp_iso,
            note=clean_note,
            filename=snap_filename,
            size_bytes=size_bytes,
            is_bundled_baseline=False,
        )

    def read_version(self, skill_id: str, version_id: str) -> str:
        """Return text of ``version_id`` (or bundled template when ``version_id == 'bundled'``)."""
        if version_id == "bundled":
            return self.get_bundled_content(skill_id)
        raw_entries = self._read_index_raw(skill_id)
        for item in raw_entries:
            if str(item.get("version_id")) == version_id:
                fname = str(item.get("filename") or "")
                snap_path = self._history_dir(skill_id) / fname
                if not snap_path.resolve().is_relative_to(self._history_dir(skill_id).resolve()):
                    raise ValueError(f"Unsafe history snapshot filename: {fname!r}")
                if not snap_path.is_file():
                    raise FileNotFoundError(f"History snapshot missing: {snap_path}")
                return snap_path.read_text(encoding="utf-8")
        raise KeyError(f"Version {version_id!r} not found for skill {skill_id!r}")

    def restore_version(self, skill_id: str, version_id: str) -> SkillVersionEntry:
        """Restore a historical version (or 'bundled') non-destructively as a new head revision."""
        restored_text = self.read_version(skill_id, version_id)
        label = "bundled default" if version_id == "bundled" else version_id
        return self.save_content(skill_id, restored_text, note=f"Restored from {label}")

    def revert_to_bundled(self, skill_id: str) -> bool:
        """Remove active user override while preserving saved history snapshots."""
        override = self._active_override_path(skill_id)
        if not override.is_file():
            return False
        override.unlink()
        return True

    def export_to_path(self, skill_id: str, destination: Path) -> Path:
        """Atomically export active SKILL.md content to ``destination``."""
        dest = Path(destination).resolve()
        content = self.get_active_content(skill_id)
        _atomic_write_text(dest, content)
        return dest

    @staticmethod
    def compute_diff(
        old_text: str,
        new_text: str,
        *,
        from_label: str = "Active",
        to_label: str = "Selected",
    ) -> str:
        """Return a readable unified diff between two SKILL.md versions."""
        old_lines = (old_text or "").splitlines()
        new_lines = (new_text or "").splitlines()
        diff = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=from_label,
                tofile=to_label,
                lineterm="",
            )
        )
        return "\n".join(diff) if diff else "(No differences)"
