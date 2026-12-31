"""Persistent JSON-backed user favorites and MRU recents state service."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from guideit_master.paths import get_user_state_path

logger = logging.getLogger(__name__)

MAX_RECENT_ITEMS = 8
STATE_SCHEMA_VERSION = 1
VALID_FX_MODES: tuple[str, ...] = ("full", "subtle", "off")
VALID_SPELLCHECK_MODES: tuple[str, ...] = ("bilingual", "en", "fr")


def _normalize_fx_mode(mode: Any) -> str:
    val = str(mode or "").strip().lower()
    return val if val in VALID_FX_MODES else "full"


def _normalize_spellcheck_mode(mode: Any) -> str:
    val = str(mode or "").strip().lower()
    return val if val in VALID_SPELLCHECK_MODES else "bilingual"


@dataclass
class UserState:
    """In-memory representation of pinned favorites, recents, and UI FX preference."""

    favorite_playbooks: list[str] = field(default_factory=list)
    recent_playbooks: list[str] = field(default_factory=list)
    favorite_scripts: list[str] = field(default_factory=list)
    recent_scripts: list[str] = field(default_factory=list)
    fx_mode: str = "full"
    scrub_pii_reports: bool = False
    always_on_top: bool = False
    spellcheck_enabled: bool = True
    spellcheck_mode: str = "bilingual"
    fx_glass_context_menu_enabled: bool = True
    fx_backdrop_ripple_enabled: bool = True
    tts_speed_multiplier: float = 1.0


def _normalize_playbook_id(playbook_id: str) -> str:
    return str(playbook_id).strip()


def _normalize_script_path(relative_path: str) -> str:
    return str(relative_path).strip().replace("\\", "/").lstrip("/")


def _clean_string_list(
    raw_items: Any,
    *,
    is_script: bool,
    limit: int | None = None,
) -> list[str]:
    if not isinstance(raw_items, list):
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            continue
        norm = _normalize_script_path(item) if is_script else _normalize_playbook_id(item)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        cleaned.append(norm)
        if limit is not None and len(cleaned) >= limit:
            break
    return cleaned


class UserStateService:
    """Manages pinned favorites and MRU recents persisted to user_state.json."""

    def __init__(
        self,
        state_path: Path | None = None,
        *,
        max_recents: int = MAX_RECENT_ITEMS,
    ) -> None:
        self.state_path = (
            state_path.resolve() if state_path is not None else get_user_state_path()
        )
        self.max_recents = max(1, int(max_recents))
        self._state = UserState()
        self.load()

    def load(self) -> UserState:
        """Load state from disk, falling back gracefully on missing or malformed JSON."""
        if not self.state_path.is_file():
            self._state = UserState()
            return self._state

        try:
            raw_text = self.state_path.read_text(encoding="utf-8")
            raw_data = json.loads(raw_text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "Malformed or unreadable user state at %s (%s); using empty state.",
                self.state_path,
                exc,
            )
            self._state = UserState()
            return self._state

        if not isinstance(raw_data, dict):
            logger.warning(
                "Expected JSON object in %s, got %s; using empty state.",
                self.state_path,
                type(raw_data).__name__,
            )
            self._state = UserState()
            return self._state

        self._state = UserState(
            favorite_playbooks=_clean_string_list(
                raw_data.get("favorite_playbooks"), is_script=False
            ),
            recent_playbooks=_clean_string_list(
                raw_data.get("recent_playbooks"),
                is_script=False,
                limit=self.max_recents,
            ),
            favorite_scripts=_clean_string_list(
                raw_data.get("favorite_scripts"), is_script=True
            ),
            recent_scripts=_clean_string_list(
                raw_data.get("recent_scripts"),
                is_script=True,
                limit=self.max_recents,
            ),
            fx_mode=_normalize_fx_mode(raw_data.get("fx_mode")),
            scrub_pii_reports=bool(raw_data.get("scrub_pii_reports", False)),
            always_on_top=bool(raw_data.get("always_on_top", False)),
            spellcheck_enabled=bool(raw_data.get("spellcheck_enabled", True)),
            spellcheck_mode=_normalize_spellcheck_mode(raw_data.get("spellcheck_mode")),
            fx_glass_context_menu_enabled=bool(
                raw_data.get("fx_glass_context_menu_enabled", True)
            ),
            fx_backdrop_ripple_enabled=bool(
                raw_data.get("fx_backdrop_ripple_enabled", True)
            ),
            tts_speed_multiplier=float(raw_data.get("tts_speed_multiplier", 1.0) or 1.0),
        )
        return self._state

    def save(self) -> None:
        """Persist state atomically via sibling .tmp file and os.replace()."""
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_path.with_name(f"{self.state_path.name}.tmp")
        payload = {
            "schema_version": STATE_SCHEMA_VERSION,
            "favorite_playbooks": list(self._state.favorite_playbooks),
            "recent_playbooks": list(self._state.recent_playbooks),
            "favorite_scripts": list(self._state.favorite_scripts),
            "recent_scripts": list(self._state.recent_scripts),
            "fx_mode": _normalize_fx_mode(self._state.fx_mode),
            "scrub_pii_reports": bool(self._state.scrub_pii_reports),
            "always_on_top": bool(self._state.always_on_top),
            "spellcheck_enabled": bool(self._state.spellcheck_enabled),
            "spellcheck_mode": _normalize_spellcheck_mode(self._state.spellcheck_mode),
            "fx_glass_context_menu_enabled": bool(self._state.fx_glass_context_menu_enabled),
            "fx_backdrop_ripple_enabled": bool(self._state.fx_backdrop_ripple_enabled),
            "tts_speed_multiplier": float(self._state.tts_speed_multiplier),
        }
        try:
            with tmp_path.open("w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, self.state_path)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def get_favorite_playbooks(self) -> list[str]:
        return list(self._state.favorite_playbooks)

    def get_recent_playbooks(self) -> list[str]:
        return list(self._state.recent_playbooks)

    def get_favorite_scripts(self) -> list[str]:
        return list(self._state.favorite_scripts)

    def get_recent_scripts(self) -> list[str]:
        return list(self._state.recent_scripts)

    def get_fx_mode(self) -> str:
        return _normalize_fx_mode(self._state.fx_mode)

    def get_scrub_pii_reports(self) -> bool:
        return bool(self._state.scrub_pii_reports)

    def set_scrub_pii_reports(self, enabled: bool) -> bool:
        normalized = bool(enabled)
        if self._state.scrub_pii_reports != normalized or not self.state_path.is_file():
            self._state.scrub_pii_reports = normalized
            self.save()
        return normalized

    def get_always_on_top(self) -> bool:
        return bool(self._state.always_on_top)

    def set_always_on_top(self, enabled: bool) -> bool:
        normalized = bool(enabled)
        if self._state.always_on_top != normalized or not self.state_path.is_file():
            self._state.always_on_top = normalized
            self.save()
        return normalized

    def get_spellcheck_enabled(self) -> bool:
        return bool(self._state.spellcheck_enabled)

    def set_spellcheck_enabled(self, enabled: bool) -> bool:
        normalized = bool(enabled)
        if self._state.spellcheck_enabled != normalized or not self.state_path.is_file():
            self._state.spellcheck_enabled = normalized
            self.save()
        return normalized

    def get_spellcheck_mode(self) -> str:
        return _normalize_spellcheck_mode(self._state.spellcheck_mode)

    def set_spellcheck_mode(self, mode: str) -> str:
        normalized = _normalize_spellcheck_mode(mode)
        if self._state.spellcheck_mode != normalized or not self.state_path.is_file():
            self._state.spellcheck_mode = normalized
            self.save()
        return normalized

    def get_fx_glass_context_menu_enabled(self) -> bool:
        return bool(self._state.fx_glass_context_menu_enabled)

    def set_fx_glass_context_menu_enabled(self, enabled: bool) -> bool:
        normalized = bool(enabled)
        if self._state.fx_glass_context_menu_enabled != normalized or not self.state_path.is_file():
            self._state.fx_glass_context_menu_enabled = normalized
            self.save()
        return normalized

    def get_fx_backdrop_ripple_enabled(self) -> bool:
        return bool(self._state.fx_backdrop_ripple_enabled)

    def set_fx_backdrop_ripple_enabled(self, enabled: bool) -> bool:
        normalized = bool(enabled)
        if self._state.fx_backdrop_ripple_enabled != normalized or not self.state_path.is_file():
            self._state.fx_backdrop_ripple_enabled = normalized
            self.save()
        return normalized

    def get_tts_speed_multiplier(self) -> float:
        try:
            return float(self._state.tts_speed_multiplier)
        except (TypeError, ValueError):
            return 1.0

    def set_tts_speed_multiplier(self, multiplier: float) -> float:
        normalized = float(multiplier)
        if self._state.tts_speed_multiplier != normalized or not self.state_path.is_file():
            self._state.tts_speed_multiplier = normalized
            self.save()
        return normalized

    def set_fx_mode(self, mode: str) -> str:
        normalized = _normalize_fx_mode(mode)
        if self._state.fx_mode != normalized or not self.state_path.is_file():
            self._state.fx_mode = normalized
            self.save()
        return normalized

    def is_favorite_playbook(self, playbook_id: str) -> bool:
        norm = _normalize_playbook_id(playbook_id)
        return bool(norm and norm in self._state.favorite_playbooks)

    def is_favorite_script(self, relative_path: str) -> bool:
        norm = _normalize_script_path(relative_path)
        return bool(norm and norm in self._state.favorite_scripts)

    def set_favorite_playbook(self, playbook_id: str, pinned: bool) -> bool:
        norm = _normalize_playbook_id(playbook_id)
        if not norm:
            return False
        changed = False
        if pinned:
            if norm not in self._state.favorite_playbooks:
                self._state.favorite_playbooks.append(norm)
                changed = True
        else:
            if norm in self._state.favorite_playbooks:
                self._state.favorite_playbooks.remove(norm)
                changed = True
        if changed:
            self.save()
        return pinned

    def toggle_favorite_playbook(self, playbook_id: str) -> bool:
        norm = _normalize_playbook_id(playbook_id)
        if not norm:
            return False
        new_state = norm not in self._state.favorite_playbooks
        return self.set_favorite_playbook(norm, new_state)

    def record_recent_playbook(self, playbook_id: str) -> list[str]:
        norm = _normalize_playbook_id(playbook_id)
        if not norm:
            return self.get_recent_playbooks()
        if (
            self._state.recent_playbooks
            and self._state.recent_playbooks[0] == norm
            and len(self._state.recent_playbooks) <= self.max_recents
        ):
            return self.get_recent_playbooks()
        updated = [norm] + [p for p in self._state.recent_playbooks if p != norm]
        self._state.recent_playbooks = updated[: self.max_recents]
        self.save()
        return self.get_recent_playbooks()

    def set_favorite_script(self, relative_path: str, pinned: bool) -> bool:
        norm = _normalize_script_path(relative_path)
        if not norm:
            return False
        changed = False
        if pinned:
            if norm not in self._state.favorite_scripts:
                self._state.favorite_scripts.append(norm)
                changed = True
        else:
            if norm in self._state.favorite_scripts:
                self._state.favorite_scripts.remove(norm)
                changed = True
        if changed:
            self.save()
        return pinned

    def toggle_favorite_script(self, relative_path: str) -> bool:
        norm = _normalize_script_path(relative_path)
        if not norm:
            return False
        new_state = norm not in self._state.favorite_scripts
        return self.set_favorite_script(norm, new_state)

    def record_recent_script(self, relative_path: str) -> list[str]:
        norm = _normalize_script_path(relative_path)
        if not norm:
            return self.get_recent_scripts()
        if (
            self._state.recent_scripts
            and self._state.recent_scripts[0] == norm
            and len(self._state.recent_scripts) <= self.max_recents
        ):
            return self.get_recent_scripts()
        updated = [norm] + [s for s in self._state.recent_scripts if s != norm]
        self._state.recent_scripts = updated[: self.max_recents]
        self.save()
        return self.get_recent_scripts()
