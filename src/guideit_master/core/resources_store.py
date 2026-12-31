"""Pure-Python writable overlay store for GuideIT Master Useful Tools.

Merges read-only bundled entries from ``taxonomy/resources.json`` with writable
user custom tools, categories, pins, hidden flags, personal notes, usage stats,
and view preferences stored atomically in ``user_resources.json`` under the
writable user data directory (respecting ``GUIDEIT_DATA_DIR``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

from guideit_master.paths import get_bundle_dir, get_taxonomy_dir, get_user_resources_path

logger = logging.getLogger(__name__)

USER_RESOURCES_SCHEMA_VERSION = 1
DEFAULT_CUSTOM_CATEGORY = "Custom"
ALL_CATEGORIES_LABEL = "All Categories"

SortMode = Literal["pinned_default", "most_used", "recently_used", "alpha"]
VALID_SORT_MODES: tuple[SortMode, ...] = (
    "pinned_default",
    "most_used",
    "recently_used",
    "alpha",
)

_SECOND_LEVEL_TLDS = frozenset({"co", "com", "org", "net", "gov", "ac", "edu"})
_HOST_CHARS_RE = re.compile(r"^[A-Za-z0-9.\-:]+$")
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class ToolResource:
    """Unified immutable representation of a bundled or user-defined Useful Tool."""

    id: str
    title: str
    url: str
    category: str
    when_to_use: str = ""
    how_to_use: str = ""
    keywords: tuple[str, ...] = ()
    is_builtin: bool = True
    is_pinned: bool = False
    is_hidden: bool = False
    personal_note: str = ""
    use_count: int = 0
    last_used_at: str = ""


@dataclass(frozen=True, slots=True)
class ResourcesViewPrefs:
    """Persisted presentation preferences for the Useful Tools window."""

    compact_mode: bool = False
    sort_mode: SortMode = "pinned_default"
    window_geometry: tuple[int, int, int, int] | None = None
    always_on_top: bool = False


_UNSET: Any = object()


def _parse_window_geometry(raw: Any) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        x, y, w, h = (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    return (x, y, w, h)


def normalize_search_text(text: str) -> str:
    """Lowercase text, strip Unicode diacritics, and normalize punctuation/whitespace."""
    cleaned = str(text or "").replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    decomposed = unicodedata.normalize("NFKD", cleaned)
    ascii_ish = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(ascii_ish.lower().split())


def make_builtin_tool_id(name: str, existing_ids: set[str] | None = None) -> str:
    """Generate a deterministic slug ID for a bundled tool entry."""
    slug = _SLUG_NON_ALNUM_RE.sub("-", normalize_search_text(name)).strip("-")
    base = f"builtin-{slug}" if slug else "builtin-tool"
    if existing_ids is None or base not in existing_ids:
        return base
    suffix = 2
    while f"{base}-{suffix}" in existing_ids:
        suffix += 1
    return f"{base}-{suffix}"


def _make_custom_tool_id() -> str:
    return f"custom-{uuid.uuid4().hex[:12]}"


def validate_tool_url(url: str) -> tuple[bool, str]:
    """Validate an HTTP/HTTPS tool URL (allowing ``{query}`` in path/query/fragment)."""
    cleaned = str(url or "").strip()
    if not cleaned:
        return False, "URL is required."
    if _CONTROL_OR_SPACE_RE.search(cleaned):
        return False, "URL must not contain spaces or control characters."

    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return False, "URL could not be parsed."

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return False, "URL must start with http:// or https://."

    try:
        _ = parsed.port
    except ValueError:
        return False, "URL contains an invalid port number."

    hostname = parsed.hostname
    if not hostname:
        return False, "URL must include a valid host name."
    if "{" in hostname or "}" in hostname:
        return False, "The {query} placeholder is only allowed in the URL path or query."
    if hostname.startswith(".") or hostname.endswith(".") or ".." in hostname:
        return False, "URL host name is invalid."
    if not _HOST_CHARS_RE.match(hostname):
        return False, "URL host name contains invalid characters."
    return True, ""


def suggest_title_from_url(url: str) -> str:
    """Derive a clean human-readable title from a URL hostname."""
    cleaned = str(url or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return ""

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        return ""

    # Preserve raw IP addresses as-is
    if ":" in hostname or all(ch.isdigit() or ch == "." for ch in hostname):
        return hostname

    if hostname.startswith("www."):
        hostname = hostname[4:]

    parts = [p for p in hostname.split(".") if p]
    if len(parts) >= 2:
        orig_tld = parts[-1]
        parts = parts[:-1]
        if len(parts) >= 2 and len(orig_tld) == 2 and parts[-1] in _SECOND_LEVEL_TLDS:
            parts = parts[:-1]

    raw_label = " ".join(parts).replace("-", " ").replace("_", " ")
    tokens = [tok for tok in raw_label.split() if tok]
    if not tokens:
        return hostname
    return " ".join(tok.capitalize() for tok in tokens)


def has_query_placeholder(url: str) -> bool:
    """Return True iff the URL template contains the ``{query}`` placeholder."""
    return "{query}" in str(url or "")


def resolve_parameterized_url(url_template: str, query_text: str) -> str:
    """Substitute trimmed, URL-encoded ``query_text`` into ``{query}`` safely."""
    template = str(url_template or "").strip()
    if "{query}" not in template:
        return template
    cleaned = str(query_text or "").strip()
    encoded = quote(cleaned, safe="") if cleaned else ""
    return template.replace("{query}", encoded)


def format_client_copy_text(tool: ToolResource) -> str:
    """Format a tool entry cleanly for pasting into tickets, Teams, or client emails."""
    return f"{tool.title} \u2014 {tool.url}"


def _clean_keywords(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    else:
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for item in items:
        tok = str(item).strip()
        if not tok:
            continue
        key = tok.casefold()
        if key not in seen:
            seen.add(key)
            result.append(tok)
    return tuple(result)


def _normalize_sort_mode(raw: Any) -> SortMode:
    val = str(raw or "").strip().lower()
    if val in VALID_SORT_MODES:
        return val  # type: ignore[return-value]
    return "pinned_default"


def _normalize_category(raw: Any, fallback: str = DEFAULT_CUSTOM_CATEGORY) -> str:
    cleaned = " ".join(str(raw or "").split())
    return cleaned if cleaned else fallback


def _atomic_write_json(target_path: Path, payload: dict[str, Any]) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target_path.parent),
        prefix=f".{target_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ResourcesOverlayStore:
    """File-backed writable overlay store atop immutable ``taxonomy/resources.json``."""

    def __init__(
        self,
        bundle_dir: Path | None = None,
        user_data_dir: Path | None = None,
        *,
        user_resources_path: Path | None = None,
    ) -> None:
        self.bundle_dir = (bundle_dir if bundle_dir is not None else get_bundle_dir()).resolve()
        self.bundled_resources_path = (
            get_taxonomy_dir(self.bundle_dir) / "resources.json"
        ).resolve()
        if user_resources_path is not None:
            self.user_resources_path = user_resources_path.resolve()
        else:
            self.user_resources_path = get_user_resources_path(data_dir=user_data_dir)

        self._bundled_tools: list[ToolResource] = []
        self._custom_tools: list[dict[str, Any]] = []
        self._pinned_ids: set[str] = set()
        self._hidden_ids: set[str] = set()
        self._personal_notes: dict[str, str] = {}
        self._usage: dict[str, dict[str, Any]] = {}
        self._view_prefs = ResourcesViewPrefs()

        self.reload()

    def reload(self) -> None:
        """Reload bundled tools and user overlay state from disk."""
        self._bundled_tools = self._load_bundled_tools()
        self._load_overlay()

    def _load_bundled_tools(self) -> list[ToolResource]:
        if not self.bundled_resources_path.is_file():
            return []
        try:
            raw = json.loads(self.bundled_resources_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "Could not read bundled resources at %s (%s).",
                self.bundled_resources_path,
                exc,
            )
            return []

        entries = raw.get("resources", []) if isinstance(raw, dict) else []
        if not isinstance(entries, list):
            return []

        tools: list[ToolResource] = []
        used_ids: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("name", "")).strip()
            url = str(entry.get("url", "")).strip()
            if not title or not url:
                continue
            tool_id = make_builtin_tool_id(title, used_ids)
            used_ids.add(tool_id)
            tools.append(
                ToolResource(
                    id=tool_id,
                    title=title,
                    url=url,
                    category=_normalize_category(entry.get("category"), fallback="General"),
                    when_to_use=str(entry.get("when_to_use", "")).strip(),
                    how_to_use=str(entry.get("instructions", "")).strip(),
                    keywords=_clean_keywords(entry.get("tags", ())),
                    is_builtin=True,
                )
            )
        return tools

    def _load_overlay(self) -> None:
        self._custom_tools = []
        self._pinned_ids = set()
        self._hidden_ids = set()
        self._personal_notes = {}
        self._usage = {}
        self._view_prefs = ResourcesViewPrefs()

        if not self.user_resources_path.is_file():
            return

        try:
            raw = json.loads(self.user_resources_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "Malformed or unreadable user resources at %s (%s); using empty overlay.",
                self.user_resources_path,
                exc,
            )
            return

        if not isinstance(raw, dict):
            return

        raw_custom = raw.get("custom_tools", [])
        seen_ids: set[str] = set()
        if isinstance(raw_custom, list):
            for entry in raw_custom:
                if not isinstance(entry, dict):
                    continue
                tid = str(entry.get("id", "")).strip()
                title = str(entry.get("title", "")).strip()
                url = str(entry.get("url", "")).strip()
                if not tid or not title or tid in seen_ids:
                    continue
                ok, _err = validate_tool_url(url)
                if not ok:
                    continue
                seen_ids.add(tid)
                self._custom_tools.append(
                    {
                        "id": tid,
                        "title": title,
                        "url": url,
                        "category": _normalize_category(entry.get("category")),
                        "when_to_use": str(entry.get("when_to_use", "")).strip(),
                        "how_to_use": str(entry.get("how_to_use", "")).strip(),
                        "keywords": list(_clean_keywords(entry.get("keywords", ()))),
                        "personal_note": str(entry.get("personal_note", "")).strip(),
                    }
                )

        raw_pinned = raw.get("pinned_ids", [])
        if isinstance(raw_pinned, list):
            self._pinned_ids = {str(x).strip() for x in raw_pinned if str(x).strip()}

        raw_hidden = raw.get("hidden_ids", [])
        if isinstance(raw_hidden, list):
            self._hidden_ids = {str(x).strip() for x in raw_hidden if str(x).strip()}

        raw_notes = raw.get("personal_notes", {})
        if isinstance(raw_notes, dict):
            for k, v in raw_notes.items():
                tid = str(k).strip()
                note = str(v or "").strip()
                if tid and note:
                    self._personal_notes[tid] = note

        raw_usage = raw.get("usage", {})
        if isinstance(raw_usage, dict):
            for k, v in raw_usage.items():
                tid = str(k).strip()
                if not tid or not isinstance(v, dict):
                    continue
                try:
                    count = max(0, int(v.get("use_count", 0)))
                except (TypeError, ValueError):
                    count = 0
                last_used = str(v.get("last_used_at", "")).strip()
                if count > 0 or last_used:
                    self._usage[tid] = {
                        "use_count": count,
                        "last_used_at": last_used,
                    }

        raw_prefs = raw.get("view_prefs", {})
        if isinstance(raw_prefs, dict):
            self._view_prefs = ResourcesViewPrefs(
                compact_mode=bool(raw_prefs.get("compact_mode", False)),
                sort_mode=_normalize_sort_mode(raw_prefs.get("sort_mode", "pinned_default")),
                window_geometry=_parse_window_geometry(raw_prefs.get("window_geometry")),
                always_on_top=bool(raw_prefs.get("always_on_top", False)),
            )

    def _serialize_view_prefs(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "compact_mode": bool(self._view_prefs.compact_mode),
            "sort_mode": self._view_prefs.sort_mode,
            "always_on_top": bool(self._view_prefs.always_on_top),
        }
        if self._view_prefs.window_geometry is not None:
            payload["window_geometry"] = list(self._view_prefs.window_geometry)
        return payload

    def _serialize_overlay(self) -> dict[str, Any]:
        return {
            "schema_version": USER_RESOURCES_SCHEMA_VERSION,
            "custom_tools": self._custom_tools,
            "pinned_ids": sorted(self._pinned_ids),
            "hidden_ids": sorted(self._hidden_ids),
            "personal_notes": dict(sorted(self._personal_notes.items())),
            "usage": dict(sorted(self._usage.items())),
            "view_prefs": self._serialize_view_prefs(),
        }

    def _save_overlay(self) -> None:
        _atomic_write_json(self.user_resources_path, self._serialize_overlay())

    def _canonicalize_category(self, category: str) -> str:
        cleaned = _normalize_category(category)
        for existing in self.get_all_categories(include_custom_default=True):
            if existing.casefold() == cleaned.casefold():
                return existing
        return cleaned

    def _builtin_id_set(self) -> set[str]:
        return {tool.id for tool in self._bundled_tools}

    def _find_custom_dict(self, tool_id: str) -> dict[str, Any] | None:
        for entry in self._custom_tools:
            if entry["id"] == tool_id:
                return entry
        return None

    def _hydrate_builtin(self, tool: ToolResource) -> ToolResource:
        usage = self._usage.get(tool.id, {})
        return ToolResource(
            id=tool.id,
            title=tool.title,
            url=tool.url,
            category=tool.category,
            when_to_use=tool.when_to_use,
            how_to_use=tool.how_to_use,
            keywords=tool.keywords,
            is_builtin=True,
            is_pinned=tool.id in self._pinned_ids,
            is_hidden=tool.id in self._hidden_ids,
            personal_note=self._personal_notes.get(tool.id, ""),
            use_count=int(usage.get("use_count", 0)),
            last_used_at=str(usage.get("last_used_at", "")),
        )

    def _hydrate_custom(self, entry: dict[str, Any]) -> ToolResource:
        tid = str(entry["id"])
        usage = self._usage.get(tid, {})
        note = self._personal_notes.get(tid, str(entry.get("personal_note", "")).strip())
        return ToolResource(
            id=tid,
            title=str(entry["title"]),
            url=str(entry["url"]),
            category=str(entry["category"]),
            when_to_use=str(entry.get("when_to_use", "")).strip(),
            how_to_use=str(entry.get("how_to_use", "")).strip(),
            keywords=_clean_keywords(entry.get("keywords", ())),
            is_builtin=False,
            is_pinned=tid in self._pinned_ids,
            is_hidden=tid in self._hidden_ids,
            personal_note=note,
            use_count=int(usage.get("use_count", 0)),
            last_used_at=str(usage.get("last_used_at", "")),
        )

    def get_all_tools(self) -> list[ToolResource]:
        """Return all bundled and custom tools hydrated with overlay state."""
        items = [self._hydrate_builtin(t) for t in self._bundled_tools]
        items.extend(self._hydrate_custom(e) for e in self._custom_tools)
        return items

    def get_tool(self, tool_id: str) -> ToolResource | None:
        """Look up a single bundled or custom tool by ID."""
        for tool in self._bundled_tools:
            if tool.id == tool_id:
                return self._hydrate_builtin(tool)
        custom = self._find_custom_dict(tool_id)
        if custom is not None:
            return self._hydrate_custom(custom)
        return None

    def get_all_categories(self, include_custom_default: bool = False) -> list[str]:
        """Return deduplicated sorted category labels across bundled and custom tools."""
        by_key: dict[str, str] = {}
        for tool in self._bundled_tools:
            key = tool.category.casefold()
            if key not in by_key:
                by_key[key] = tool.category
        for entry in self._custom_tools:
            cat = _normalize_category(entry.get("category"))
            key = cat.casefold()
            if key not in by_key:
                by_key[key] = cat
        if include_custom_default:
            custom_key = DEFAULT_CUSTOM_CATEGORY.casefold()
            if custom_key not in by_key:
                by_key[custom_key] = DEFAULT_CUSTOM_CATEGORY
        return sorted(by_key.values(), key=lambda s: s.casefold())

    def add_custom_tool(
        self,
        title: str,
        url: str,
        category: str = DEFAULT_CUSTOM_CATEGORY,
        *,
        when_to_use: str = "",
        how_to_use: str = "",
        keywords: tuple[str, ...] | list[str] | str = (),
        personal_note: str = "",
        is_pinned: bool = False,
    ) -> ToolResource:
        """Validate, persist, and return a newly added custom tool."""
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("Title is required.")
        clean_url = str(url or "").strip()
        ok, err = validate_tool_url(clean_url)
        if not ok:
            raise ValueError(err)

        tid = _make_custom_tool_id()
        existing_ids = self._builtin_id_set() | {e["id"] for e in self._custom_tools}
        while tid in existing_ids:
            tid = _make_custom_tool_id()

        clean_note = str(personal_note or "").strip()
        entry = {
            "id": tid,
            "title": clean_title,
            "url": clean_url,
            "category": self._canonicalize_category(category),
            "when_to_use": str(when_to_use or "").strip(),
            "how_to_use": str(how_to_use or "").strip(),
            "keywords": list(_clean_keywords(keywords)),
            "personal_note": clean_note,
        }
        self._custom_tools.append(entry)
        if clean_note:
            self._personal_notes[tid] = clean_note
        if is_pinned:
            self._pinned_ids.add(tid)
        self._save_overlay()
        return self._hydrate_custom(entry)

    def update_custom_tool(
        self,
        tool_id: str,
        *,
        title: str | None = None,
        url: str | None = None,
        category: str | None = None,
        when_to_use: str | None = None,
        how_to_use: str | None = None,
        keywords: tuple[str, ...] | list[str] | str | None = None,
        personal_note: str | None = None,
        is_pinned: bool | None = None,
    ) -> ToolResource:
        """Update an existing custom tool in place. Refuses built-in tools."""
        if tool_id in self._builtin_id_set():
            raise ValueError("Cannot edit a built-in tool; use personal notes instead.")
        entry = self._find_custom_dict(tool_id)
        if entry is None:
            raise ValueError(f"Unknown custom tool ID: {tool_id}")

        if title is not None:
            clean_title = str(title).strip()
            if not clean_title:
                raise ValueError("Title is required.")
            entry["title"] = clean_title
        if url is not None:
            clean_url = str(url).strip()
            ok, err = validate_tool_url(clean_url)
            if not ok:
                raise ValueError(err)
            entry["url"] = clean_url
        if category is not None:
            entry["category"] = self._canonicalize_category(category)
        if when_to_use is not None:
            entry["when_to_use"] = str(when_to_use).strip()
        if how_to_use is not None:
            entry["how_to_use"] = str(how_to_use).strip()
        if keywords is not None:
            entry["keywords"] = list(_clean_keywords(keywords))
        if personal_note is not None:
            clean_note = str(personal_note).strip()
            entry["personal_note"] = clean_note
            if clean_note:
                self._personal_notes[tool_id] = clean_note
            else:
                self._personal_notes.pop(tool_id, None)
        if is_pinned is not None:
            if is_pinned:
                self._pinned_ids.add(tool_id)
            else:
                self._pinned_ids.discard(tool_id)

        self._save_overlay()
        return self._hydrate_custom(entry)

    def delete_custom_tool(self, tool_id: str) -> bool:
        """Delete a custom tool and its overlay metadata. Refuses built-in tools."""
        if tool_id in self._builtin_id_set():
            raise ValueError("Cannot delete a built-in tool.")
        before = len(self._custom_tools)
        self._custom_tools = [e for e in self._custom_tools if e["id"] != tool_id]
        if len(self._custom_tools) == before:
            return False
        self._pinned_ids.discard(tool_id)
        self._hidden_ids.discard(tool_id)
        self._personal_notes.pop(tool_id, None)
        self._usage.pop(tool_id, None)
        self._save_overlay()
        return True

    def toggle_pin(self, tool_id: str) -> bool:
        """Toggle pin state for any bundled or custom tool; returns new pinned state."""
        if self.get_tool(tool_id) is None:
            raise ValueError(f"Unknown tool ID: {tool_id}")
        if tool_id in self._pinned_ids:
            self._pinned_ids.discard(tool_id)
            new_state = False
        else:
            self._pinned_ids.add(tool_id)
            new_state = True
        self._save_overlay()
        return new_state

    def set_hidden(self, tool_id: str, hidden: bool) -> bool:
        """Hide or unhide a tool in the overlay; returns the resulting hidden state."""
        if self.get_tool(tool_id) is None:
            raise ValueError(f"Unknown tool ID: {tool_id}")
        flag = bool(hidden)
        if flag:
            self._hidden_ids.add(tool_id)
        else:
            self._hidden_ids.discard(tool_id)
        self._save_overlay()
        return flag

    def reset_hidden_builtins(self) -> int:
        """Unhide all hidden built-in tools; returns the count restored."""
        builtin_ids = self._builtin_id_set()
        hidden_builtins = self._hidden_ids & builtin_ids
        if not hidden_builtins:
            return 0
        self._hidden_ids -= hidden_builtins
        self._save_overlay()
        return len(hidden_builtins)

    def hidden_count(self) -> int:
        """Return count of currently hidden tools (built-in or custom)."""
        valid_ids = self._builtin_id_set() | {e["id"] for e in self._custom_tools}
        return len(self._hidden_ids & valid_ids)

    def pinned_count(self, include_hidden: bool = False) -> int:
        """Return count of currently pinned tools."""
        return sum(
            1
            for tool in self.get_all_tools()
            if tool.is_pinned and (include_hidden or not tool.is_hidden)
        )

    def set_personal_note(self, tool_id: str, note: str) -> ToolResource:
        """Set or clear a personal note for any bundled or custom tool."""
        tool = self.get_tool(tool_id)
        if tool is None:
            raise ValueError(f"Unknown tool ID: {tool_id}")
        clean_note = str(note or "").strip()
        if clean_note:
            self._personal_notes[tool_id] = clean_note
        else:
            self._personal_notes.pop(tool_id, None)
        custom = self._find_custom_dict(tool_id)
        if custom is not None:
            custom["personal_note"] = clean_note
        self._save_overlay()
        refreshed = self.get_tool(tool_id)
        assert refreshed is not None
        return refreshed

    def record_usage(self, tool_id: str, now_iso: str | None = None) -> ToolResource:
        """Increment usage counter and update ISO-8601 UTC ``last_used_at`` timestamp."""
        if self.get_tool(tool_id) is None:
            raise ValueError(f"Unknown tool ID: {tool_id}")
        prev = self._usage.get(tool_id, {})
        count = int(prev.get("use_count", 0)) + 1
        timestamp = str(now_iso).strip() if now_iso is not None else _utc_now_iso()
        self._usage[tool_id] = {
            "use_count": count,
            "last_used_at": timestamp,
        }
        self._save_overlay()
        refreshed = self.get_tool(tool_id)
        assert refreshed is not None
        return refreshed

    def get_view_prefs(self) -> ResourcesViewPrefs:
        """Return persisted compact/sort view preferences."""
        return self._view_prefs

    def save_view_prefs(
        self,
        prefs: ResourcesViewPrefs | None = None,
        *,
        compact_mode: bool | None = None,
        sort_mode: SortMode | None = None,
        window_geometry: tuple[int, int, int, int] | None | Any = _UNSET,
        always_on_top: bool | None = None,
    ) -> ResourcesViewPrefs:
        """Persist compact/sort/geometry/always-on-top view preferences atomically."""
        if prefs is not None:
            new_compact = bool(prefs.compact_mode)
            new_sort = _normalize_sort_mode(prefs.sort_mode)
            new_geom = _parse_window_geometry(prefs.window_geometry)
            new_pin = bool(prefs.always_on_top)
        else:
            new_compact = (
                self._view_prefs.compact_mode if compact_mode is None else bool(compact_mode)
            )
            new_sort = (
                self._view_prefs.sort_mode
                if sort_mode is None
                else _normalize_sort_mode(sort_mode)
            )
            new_geom = (
                self._view_prefs.window_geometry
                if window_geometry is _UNSET
                else _parse_window_geometry(window_geometry)
            )
            new_pin = (
                self._view_prefs.always_on_top if always_on_top is None else bool(always_on_top)
            )
        self._view_prefs = ResourcesViewPrefs(
            compact_mode=new_compact,
            sort_mode=new_sort,
            window_geometry=new_geom,
            always_on_top=new_pin,
        )
        self._save_overlay()
        return self._view_prefs

    def query_tools(
        self,
        *,
        query: str = "",
        category: str | None = None,
        pinned_only: bool = False,
        show_hidden: bool = False,
        sort_mode: SortMode | None = None,
    ) -> list[ToolResource]:
        """Filter and sort tools with accent-insensitive EN/FR substring search."""
        cat_filter = str(category or "").strip()
        apply_cat = bool(cat_filter and cat_filter.casefold() != ALL_CATEGORIES_LABEL.casefold())
        norm_tokens = normalize_search_text(query).split()
        effective_sort = (
            _normalize_sort_mode(sort_mode)
            if sort_mode is not None
            else self._view_prefs.sort_mode
        )

        matched: list[ToolResource] = []
        for tool in self.get_all_tools():
            if not show_hidden and tool.is_hidden:
                continue
            if pinned_only and not tool.is_pinned:
                continue
            if apply_cat and tool.category.casefold() != cat_filter.casefold():
                continue
            if norm_tokens:
                haystack = normalize_search_text(
                    " ".join(
                        (
                            tool.title,
                            tool.url,
                            tool.category,
                            tool.when_to_use,
                            tool.how_to_use,
                            " ".join(tool.keywords),
                            tool.personal_note,
                        )
                    )
                )
                if not all(tok in haystack for tok in norm_tokens):
                    continue
            matched.append(tool)

        if effective_sort == "most_used":
            matched.sort(key=lambda t: (-t.use_count, not t.is_pinned, t.title.casefold()))
        elif effective_sort == "recently_used":
            matched.sort(key=lambda t: (not t.is_pinned, t.title.casefold()))
            matched.sort(key=lambda t: t.last_used_at, reverse=True)
        elif effective_sort == "alpha":
            matched.sort(key=lambda t: (t.title.casefold(), t.category.casefold()))
        else:
            matched.sort(key=lambda t: (not t.is_pinned, t.category.casefold(), t.title.casefold()))

        return matched

    def export_user_bundle(self, dest_path: Path) -> Path:
        """Export custom tools, pins, notes, hidden flags, and view prefs to a JSON backup."""
        target = Path(dest_path).resolve()
        payload = {
            "schema_version": USER_RESOURCES_SCHEMA_VERSION,
            "exported_at": _utc_now_iso(),
            "custom_tools": self._custom_tools,
            "pinned_ids": sorted(self._pinned_ids),
            "hidden_ids": sorted(self._hidden_ids),
            "personal_notes": dict(sorted(self._personal_notes.items())),
            "view_prefs": self._serialize_view_prefs(),
        }
        _atomic_write_json(target, payload)
        return target

    def import_user_bundle(self, src_path: Path) -> tuple[int, int]:
        """Non-destructively merge a JSON backup into the user overlay.

        Returns ``(imported_count, skipped_count)`` for custom tool entries.
        Validates URLs and skips duplicate IDs or duplicate case-insensitive URLs.
        Never modifies bundled ``taxonomy/resources.json``.
        """
        source = Path(src_path).resolve()
        raw = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Backup JSON must be an object.")

        existing_ids = self._builtin_id_set() | {e["id"] for e in self._custom_tools}
        existing_urls = {t.url.strip().casefold() for t in self._bundled_tools} | {
            str(e["url"]).strip().casefold() for e in self._custom_tools
        }

        imported = 0
        skipped = 0
        raw_tools = raw.get("custom_tools", [])
        if isinstance(raw_tools, list):
            for entry in raw_tools:
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                title = str(entry.get("title", "")).strip()
                url = str(entry.get("url", "")).strip()
                if not title:
                    skipped += 1
                    continue
                ok, _err = validate_tool_url(url)
                if not ok:
                    skipped += 1
                    continue
                tid = str(entry.get("id", "")).strip() or _make_custom_tool_id()
                url_key = url.casefold()
                if tid in existing_ids or url_key in existing_urls:
                    skipped += 1
                    continue
                note = str(entry.get("personal_note", "")).strip()
                new_entry = {
                    "id": tid,
                    "title": title,
                    "url": url,
                    "category": self._canonicalize_category(
                        str(entry.get("category", DEFAULT_CUSTOM_CATEGORY))
                    ),
                    "when_to_use": str(entry.get("when_to_use", "")).strip(),
                    "how_to_use": str(entry.get("how_to_use", "")).strip(),
                    "keywords": list(_clean_keywords(entry.get("keywords", ()))),
                    "personal_note": note,
                }
                self._custom_tools.append(new_entry)
                existing_ids.add(tid)
                existing_urls.add(url_key)
                if note:
                    self._personal_notes[tid] = note
                imported += 1

        all_valid_ids = self._builtin_id_set() | {e["id"] for e in self._custom_tools}
        raw_pinned = raw.get("pinned_ids", [])
        if isinstance(raw_pinned, list):
            for pid in raw_pinned:
                clean_id = str(pid).strip()
                if clean_id in all_valid_ids:
                    self._pinned_ids.add(clean_id)

        raw_hidden = raw.get("hidden_ids", [])
        if isinstance(raw_hidden, list):
            for hid in raw_hidden:
                clean_id = str(hid).strip()
                if clean_id in all_valid_ids:
                    self._hidden_ids.add(clean_id)

        raw_notes = raw.get("personal_notes", {})
        if isinstance(raw_notes, dict):
            for nid, note_val in raw_notes.items():
                clean_id = str(nid).strip()
                clean_note = str(note_val or "").strip()
                if clean_id in all_valid_ids and clean_note and clean_id not in self._personal_notes:
                    self._personal_notes[clean_id] = clean_note
                    custom = self._find_custom_dict(clean_id)
                    if custom is not None and not custom.get("personal_note"):
                        custom["personal_note"] = clean_note

        self._save_overlay()
        return imported, skipped
