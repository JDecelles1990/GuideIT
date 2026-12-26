"""Token-efficient SQLite manifest & taxonomy context builder for Playbook Ollama AI.

Stays strictly free of ``sqlite3`` and ``PySide6`` imports by delegating persistence
reads to ``guideit_master.guideit.search`` and ``CatalogRepo``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from guideit_master.guideit.search import (
    get_all_playbook_ids as _repo_get_all_playbook_ids,
    list_facets,
    query_playbook_manifest_rows,
)
from guideit_master.guideit.taxonomy import normalize_text
from guideit_master.models.playbook_editor_schemas import (
    PlaybookDraft,
    PlaybookManifestItem,
    ScriptManifestItem,
)
from guideit_master.paths import (
    get_bundle_dir,
    get_guideit_db_path,
    get_psstore_db_path,
    get_taxonomy_dir,
)
from guideit_master.psstore.repositories.catalog_repo import CatalogRepo, ScriptRecord

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_.\-]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "not",
        "are",
        "under",
        "before",
        "after",
        "into",
        "your",
        "les",
        "des",
        "une",
        "pour",
        "dans",
        "avec",
        "sur",
        "par",
        "pas",
    }
)


def _one_line(text: str, max_len: int = 140) -> str:
    """Collapse whitespace/newlines and replace pipe chars so lines stay strictly delimited."""
    cleaned = " ".join((text or "").replace("|", "/").splitlines()).strip()
    if len(cleaned) > max_len:
        return cleaned[: max(0, max_len - 3)].rstrip() + "..."
    return cleaned


def _extract_fts_tokens(
    draft: PlaybookDraft,
    focused_section: str | None = None,
    *,
    max_tokens: int = 14,
) -> list[str]:
    """Extract safe normalized FTS5 OR tokens from draft title, domain, and focused section."""
    parts = [draft.frontmatter.title, draft.frontmatter.domain.replace("_", " ")]
    if draft.frontmatter.tags:
        parts.append(" ".join(t.replace("_", " ") for t in draft.frontmatter.tags))
    if focused_section and focused_section in draft.sections:
        parts.append(draft.sections[focused_section][:600])
    else:
        for heading in (
            "Fast Triage (Under 2 Minutes)",
            "Read-Only Diagnostics (L1-L2)",
        ):
            val = draft.sections.get(heading, "")
            if val:
                parts.append(val[:300])

    norm = normalize_text(" ".join(parts))
    seen: list[str] = []
    for tok in _TOKEN_RE.findall(norm):
        if tok in _STOPWORDS or tok in seen:
            continue
        seen.append(tok)
        if len(seen) >= max_tokens:
            break
    return seen


def _build_safe_fts_or_query(tokens: list[str]) -> str:
    return " OR ".join(f'"{t.strip(chr(34))}"' for t in tokens if t.strip())


def format_manifests_compact(
    playbooks: list[PlaybookManifestItem],
    scripts: list[ScriptManifestItem],
) -> tuple[str, str]:
    """Serialize manifests into single pipe-delimited lines for token-bounded prompts."""
    pb_lines = [
        " | ".join(
            [
                _one_line(p.id, 32),
                _one_line(p.domain, 40),
                _one_line(p.title, 100),
                ",".join(_one_line(t, 40) for t in p.tags),
                _one_line(p.scope, 140),
            ]
        )
        for p in playbooks
    ]
    sc_lines = [
        " | ".join(
            [
                _one_line(s.path, 96),
                _one_line(s.risk, 20),
                f"admin:{'true' if s.admin else 'false'}",
                ",".join(_one_line(name, 40) for name in s.params),
                _one_line(s.summary, 140),
            ]
        )
        for s in scripts
    ]
    return "\n".join(pb_lines), "\n".join(sc_lines)


def _record_to_script_item(rec: ScriptRecord) -> ScriptManifestItem:
    params = rec.params or []
    param_names = [str(p.get("name", "")).strip() for p in params if isinstance(p, dict) and p.get("name")]
    risk = str(rec.risk_level or "read_only")
    if risk not in ("read_only", "remediation"):
        risk = "read_only"
    return ScriptManifestItem(
        path=str(rec.relative_path).replace("\\", "/"),
        risk=risk,  # type: ignore[arg-type]
        admin=bool(rec.requires_admin),
        params=param_names,
        summary=_one_line(str(rec.synopsis or ""), 140),
    )


class CatalogContextBuilder:
    """Reads bounded manifests and taxonomy snapshots via persistence repositories."""

    def __init__(
        self,
        *,
        guideit_db_path: Path | None = None,
        psstore_db_path: Path | None = None,
        root_dir: Path | None = None,
    ) -> None:
        self._guideit_db_path = guideit_db_path.resolve() if guideit_db_path is not None else None
        self._psstore_db_path = psstore_db_path.resolve() if psstore_db_path is not None else None
        self._root_dir = root_dir.resolve() if root_dir is not None else None

    @property
    def guideit_db_path(self) -> Path:
        return self._guideit_db_path if self._guideit_db_path is not None else get_guideit_db_path()

    @property
    def psstore_db_path(self) -> Path:
        return self._psstore_db_path if self._psstore_db_path is not None else get_psstore_db_path()

    @property
    def root_dir(self) -> Path:
        return self._root_dir if self._root_dir is not None else get_bundle_dir()

    def _get_catalog_repo(self) -> CatalogRepo | None:
        db_path = self.psstore_db_path
        if not db_path.is_file():
            return None
        return CatalogRepo(db_path=db_path)

    @staticmethod
    def format_manifests_compact(
        playbooks: list[PlaybookManifestItem],
        scripts: list[ScriptManifestItem],
    ) -> tuple[str, str]:
        return format_manifests_compact(playbooks, scripts)

    def build_playbook_manifest(
        self,
        draft: PlaybookDraft,
        max_items: int = 120,
        filtered_limit: int = 30,
        focused_section: str | None = None,
    ) -> list[PlaybookManifestItem]:
        """Build a bounded playbook manifest from ``guideit.db``, excluding the draft itself."""
        tokens = _extract_fts_tokens(draft, focused_section)
        fts_expr = _build_safe_fts_or_query(tokens)
        rows = query_playbook_manifest_rows(
            self.guideit_db_path,
            exclude_id=(draft.frontmatter.id or "").strip(),
            max_items=max_items,
            filtered_limit=filtered_limit,
            fts_expr=fts_expr,
            pinned_ids=list(draft.frontmatter.related_ids or []),
        )
        return [
            PlaybookManifestItem(
                id=str(row["id"]),
                domain=str(row["domain"]),
                title=_one_line(str(row["title"]), 100),
                tags=[str(t) for t in row.get("tags", [])],
                scope=_one_line(str(row.get("triage_summary", "")), 140),
            )
            for row in rows
        ]

    def build_script_manifest(
        self,
        draft: PlaybookDraft,
        max_items: int = 80,
        filtered_limit: int = 25,
        focused_section: str | None = None,
    ) -> list[ScriptManifestItem]:
        """Build a bounded PowerShell script manifest from ``powershell_store.db``."""
        repo = self._get_catalog_repo()
        if repo is None:
            return []

        all_scripts = sorted(repo.get_all_scripts(), key=lambda s: s.relative_path.replace("\\", "/"))
        if len(all_scripts) <= max_items:
            return [_record_to_script_item(rec) for rec in all_scripts]

        pinned_paths = [
            p.strip().replace("\\", "/")
            for p in (draft.frontmatter.linked_scripts or [])
            if p.strip()
        ]
        items_by_path: dict[str, ScriptManifestItem] = {}
        if pinned_paths:
            for rel, rec in repo.get_scripts_by_paths(pinned_paths).items():
                norm_rel = rel.replace("\\", "/")
                items_by_path[norm_rel] = _record_to_script_item(rec)

        tokens = _extract_fts_tokens(draft, focused_section)
        fts_expr = _build_safe_fts_or_query(tokens)
        matched_records: list[ScriptRecord] = []
        if fts_expr:
            matched_records = [
                rec for rec, _score in repo.search_scripts_fts(fts_expr, limit=max(0, int(filtered_limit)))
            ]
        if not matched_records:
            matched_records = all_scripts[: max(0, int(filtered_limit))]

        for rec in matched_records:
            item = _record_to_script_item(rec)
            items_by_path.setdefault(item.path, item)

        ordered: list[ScriptManifestItem] = []
        seen: set[str] = set()
        for rel in pinned_paths:
            if rel in items_by_path and rel not in seen:
                ordered.append(items_by_path[rel])
                seen.add(rel)
        for rel in sorted(items_by_path.keys()):
            if rel not in seen:
                ordered.append(items_by_path[rel])
                seen.add(rel)
        return ordered

    def get_linked_script_param_details(self, linked_scripts: list[str]) -> list[dict[str, Any]]:
        """Fetch full ``.PSSTORE_META`` parameter definitions for scripts linked to the draft."""
        normalized = [p.strip().replace("\\", "/") for p in linked_scripts if p.strip()]
        if not normalized:
            return []
        repo = self._get_catalog_repo()
        if repo is None:
            return []

        unique_paths = list(dict.fromkeys(normalized))
        by_path = {
            k.replace("\\", "/"): v for k, v in repo.get_scripts_by_paths(unique_paths).items()
        }
        details: list[dict[str, Any]] = []
        for path in unique_paths:
            rec = by_path.get(path)
            if rec is None:
                continue
            details.append(
                {
                    "path": path,
                    "risk": str(rec.risk_level or "read_only"),
                    "admin": bool(rec.requires_admin),
                    "synopsis": str(rec.synopsis or ""),
                    "params": [p for p in (rec.params or []) if isinstance(p, dict)],
                }
            )
        return details

    def get_existing_taxonomy_snapshot(self) -> dict[str, Any]:
        """Return deduplicated tags from ``guideit.db`` and EN/FR entries from ``keyword_map.json``."""
        tags: set[str] = set()
        if self.guideit_db_path.is_file():
            try:
                facets = list_facets(self.guideit_db_path)
                tags.update(str(t).strip() for t in facets.get("tags", []) if str(t).strip())
            except Exception:
                pass

        keyword_entries: list[dict[str, Any]] = []
        kw_path = get_taxonomy_dir(self.root_dir) / "keyword_map.json"
        if kw_path.is_file():
            try:
                raw_kw = json.loads(kw_path.read_text(encoding="utf-8"))
                for entry in raw_kw.get("entries", []):
                    if not isinstance(entry, dict):
                        continue
                    entry_tags = [str(t) for t in entry.get("tags", []) if str(t).strip()]
                    tags.update(entry_tags)
                    keyword_entries.append(
                        {
                            "phrases": [str(p) for p in entry.get("phrases", [])[:6]],
                            "tags": entry_tags,
                            "domains": [str(d) for d in entry.get("domains", [])],
                        }
                    )
            except (OSError, json.JSONDecodeError):
                pass

        return {
            "tags": sorted(tags),
            "keyword_map_entries": keyword_entries[:80],
        }

    def get_all_playbook_ids(self) -> set[str]:
        """Return all indexed playbook IDs from ``guideit.db``."""
        return _repo_get_all_playbook_ids(self.guideit_db_path)

    def get_script_metadata_map(self) -> dict[str, dict[str, Any]]:
        """Return ``{relative_path: {risk, admin, param_names}}`` from ``powershell_store.db``."""
        repo = self._get_catalog_repo()
        if repo is None:
            return {}
        meta: dict[str, dict[str, Any]] = {}
        for rec in repo.get_all_scripts():
            rel = str(rec.relative_path).replace("\\", "/")
            param_names = {
                str(p.get("name", "")).strip()
                for p in (rec.params or [])
                if isinstance(p, dict) and p.get("name")
            }
            risk = str(rec.risk_level or "read_only")
            meta[rel] = {
                "risk": risk if risk in ("read_only", "remediation") else "read_only",
                "admin": bool(rec.requires_admin),
                "param_names": param_names,
            }
        return meta
