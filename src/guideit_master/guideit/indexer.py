"""Atomic SQLite FTS5 index builder for GuideIT playbooks."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from guideit_master.guideit.models import IndexStats, Playbook
from guideit_master.guideit.validator import load_playbook_file
from guideit_master.paths import (
    EffectivePlaybookEntry,
    get_bundle_dir,
    get_guideit_db_path,
    get_playbooks_dir,
    get_taxonomy_bridge_path,
    get_taxonomy_dir,
    get_user_playbooks_dir,
    resolve_effective_playbooks,
)

DEFAULT_DB_RELPATH = Path("data/guideit.db")
SCHEMA_VERSION = "5"


def _build_fts_body(pb: Playbook) -> str:
    """Return playbook body excluding Cross-Subject pivot links so links don't pollute FTS."""
    if not pb.section_order or not pb.sections:
        return pb.body_markdown
    kept: list[str] = []
    for heading in pb.section_order:
        norm_h = " ".join(heading.replace("–", "-").replace("—", "-").split()).lower()
        if norm_h.startswith("cross-subject") or norm_h.startswith("escalation & pivot"):
            continue
        content = pb.sections.get(heading, "").strip()
        if content:
            kept.append(f"## {heading}\n{content}")
    return "\n\n".join(kept) if kept else pb.body_markdown


def _resolve_user_playbooks_dir(
    db_path: Path | None,
    user_playbooks_dir: Path | None,
) -> Path | None:
    """Resolve user_playbooks overlay directory safely without leaking live data into tests."""
    if user_playbooks_dir is not None:
        return user_playbooks_dir.resolve()
    if db_path is not None:
        return (db_path.resolve().parent / "user_playbooks").resolve()
    return get_user_playbooks_dir()


def _discover_playbook_files(root_dir: Path) -> list[Path]:
    """Return sorted bundled playbook Markdown files under playbooks/01..09."""
    playbooks_dir = get_playbooks_dir(root_dir)
    if not playbooks_dir.is_dir():
        return []
    files: list[Path] = []
    for subdir in sorted(playbooks_dir.iterdir()):
        if not subdir.is_dir():
            continue
        for md_file in sorted(subdir.glob("*.md")):
            if md_file.name.lower() == "readme.md":
                continue
            files.append(md_file)
    return files


def _discover_playbook_entries(
    root_dir: Path,
    user_playbooks_dir: Path | None = None,
) -> list[EffectivePlaybookEntry]:
    """Return merged bundled + user_playbooks entries."""
    return resolve_effective_playbooks(root_dir, user_playbooks_dir=user_playbooks_dir)


def _compute_source_hash(
    root_dir: Path,
    entries: list[EffectivePlaybookEntry],
) -> str:
    """Compute a deterministic SHA-256 digest of all indexed playbooks and taxonomy files."""
    hasher = hashlib.sha256()
    taxonomy_dir = get_taxonomy_dir(root_dir)
    tax_files = sorted(taxonomy_dir.glob("*.json")) if taxonomy_dir.is_dir() else []
    for entry in entries:
        hasher.update(f"{entry.source}:{int(entry.is_override)}:{entry.rel_path}".encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(entry.full_path.read_bytes())
        hasher.update(b"\0")
    for path in tax_files:
        rel = path.relative_to(root_dir).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(path.read_bytes())
        hasher.update(b"\0")
    return hasher.hexdigest()


def compute_corpus_hash(
    root_dir: Path | None = None,
    *,
    user_playbooks_dir: Path | None = None,
    db_path: Path | None = None,
) -> str:
    """Compute deterministic SHA-256 digest of effective playbooks/ and taxonomy/."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    effective_user_dir = _resolve_user_playbooks_dir(db_path, user_playbooks_dir)
    entries = _discover_playbook_entries(resolved_root, effective_user_dir)
    return _compute_source_hash(resolved_root, entries)


def _upsert_playbook_rows(conn: sqlite3.Connection, pb: Playbook) -> None:
    """Insert or replace one playbook row and its FTS5 document inside an open transaction."""
    conn.execute("DELETE FROM playbooks_fts WHERE id = ?", (pb.id,))
    conn.execute("DELETE FROM playbooks WHERE id = ? OR path = ?", (pb.id, pb.path))
    conn.execute(
        """
        INSERT INTO playbooks (
            id, path, domain, subject, subcategory, title, tier, risk_level,
            requires_admin, last_verified, os_json, environment_json,
            tags_json, error_codes_json, keywords_en_json, keywords_fr_json,
            tools_json, related_ids_json, linked_scripts_json,
            triage_summary, body_markdown, source, is_override, file_path
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pb.id,
            pb.path,
            pb.domain,
            pb.subject,
            pb.subcategory,
            pb.title,
            pb.tier,
            pb.risk_level,
            1 if pb.requires_admin else 0,
            pb.last_verified,
            json.dumps(pb.os, ensure_ascii=False),
            json.dumps(pb.environment, ensure_ascii=False),
            json.dumps(pb.tags, ensure_ascii=False),
            json.dumps(pb.error_codes, ensure_ascii=False),
            json.dumps(pb.keywords_en, ensure_ascii=False),
            json.dumps(pb.keywords_fr, ensure_ascii=False),
            json.dumps(pb.tools, ensure_ascii=False),
            json.dumps(pb.related_ids, ensure_ascii=False),
            json.dumps(pb.linked_scripts, ensure_ascii=False),
            pb.triage_summary,
            pb.body_markdown,
            pb.source or "bundled",
            1 if pb.is_override else 0,
            pb.file_path or "",
        ),
    )
    conn.execute(
        """
        INSERT INTO playbooks_fts (
            id, error_codes, tags, keywords_en, keywords_fr, title, tools, body
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            pb.id,
            " ".join(pb.error_codes),
            " ".join(pb.tags),
            " | ".join(pb.keywords_en),
            " | ".join(pb.keywords_fr),
            pb.title,
            " | ".join(pb.tools),
            _build_fts_body(pb),
        ),
    )


def _refresh_index_meta(
    conn: sqlite3.Connection,
    resolved_root: Path,
    effective_user_dir: Path | None,
) -> None:
    count = int(conn.execute("SELECT COUNT(*) FROM playbooks").fetchone()[0])
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    source_hash = _compute_source_hash(
        resolved_root,
        _discover_playbook_entries(resolved_root, effective_user_dir),
    )
    conn.executemany(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
        [
            ("schema_version", SCHEMA_VERSION),
            ("built_at", built_at),
            ("playbook_count", str(count)),
            ("source_hash", source_hash),
        ],
    )


def build_index(
    root_dir: Path | None = None,
    db_path: Path | None = None,
    *,
    user_playbooks_dir: Path | None = None,
    refresh_taxonomy_bridge: bool = False,
) -> IndexStats:
    """Parse all effective playbooks and atomically rebuild the SQLite FTS5 database."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    target_db = db_path.resolve() if db_path is not None else get_guideit_db_path()
    target_db.parent.mkdir(parents=True, exist_ok=True)
    effective_user_dir = _resolve_user_playbooks_dir(db_path, user_playbooks_dir)

    entries = _discover_playbook_entries(resolved_root, effective_user_dir)
    playbooks: list[Playbook] = [
        load_playbook_file(
            resolved_root,
            entry.full_path,
            rel_path_override=entry.rel_path,
            source=entry.source,
            is_override=entry.is_override,
        )
        for entry in entries
    ]
    source_hash = _compute_source_hash(resolved_root, entries)
    built_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    tmp_db = target_db.with_name(f".{target_db.name}.tmp.{os.getpid()}")
    if tmp_db.exists():
        tmp_db.unlink()

    try:
        with closing(sqlite3.connect(str(tmp_db))) as conn:
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.executescript(
                """
                CREATE TABLE index_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE playbooks (
                    id TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    subcategory TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    requires_admin INTEGER NOT NULL,
                    last_verified TEXT NOT NULL,
                    os_json TEXT NOT NULL,
                    environment_json TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    error_codes_json TEXT NOT NULL,
                    keywords_en_json TEXT NOT NULL,
                    keywords_fr_json TEXT NOT NULL,
                    tools_json TEXT NOT NULL,
                    related_ids_json TEXT NOT NULL,
                    linked_scripts_json TEXT NOT NULL DEFAULT '[]',
                    triage_summary TEXT NOT NULL,
                    body_markdown TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT 'bundled',
                    is_override INTEGER NOT NULL DEFAULT 0,
                    file_path TEXT NOT NULL DEFAULT ''
                );

                CREATE VIRTUAL TABLE playbooks_fts USING fts5(
                    id,
                    error_codes,
                    tags,
                    keywords_en,
                    keywords_fr,
                    title,
                    tools,
                    body,
                    tokenize = "unicode61 remove_diacritics 2"
                );
                """
            )

            conn.executemany(
                "INSERT INTO index_meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", SCHEMA_VERSION),
                    ("built_at", built_at),
                    ("playbook_count", str(len(playbooks))),
                    ("source_hash", source_hash),
                ],
            )

            for pb in playbooks:
                _upsert_playbook_rows(conn, pb)

            conn.commit()

        os.replace(tmp_db, target_db)
    except Exception:
        if tmp_db.exists():
            tmp_db.unlink()
        raise

    if refresh_taxonomy_bridge:
        from guideit_master.guideit.taxonomy_bridge import export_taxonomy_bridge_json

        export_taxonomy_bridge_json(
            output_path=get_taxonomy_bridge_path(data_dir=target_db.parent),
            root_dir=resolved_root,
            db_path=target_db,
            user_playbooks_dir=effective_user_dir,
        )

    return IndexStats(
        db_path=str(target_db),
        indexed_count=len(playbooks),
        built_at=built_at,
        source_hash=source_hash,
    )


def upsert_playbook_in_index(
    db_path: Path,
    file_path: Path,
    *,
    rel_path: str | None = None,
    source: str = "user",
    is_override: bool = False,
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
    refresh_taxonomy_bridge: bool = False,
) -> Playbook:
    """Incrementally upsert one playbook file into ``playbooks`` and ``playbooks_fts``."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    target_db = db_path.resolve()
    effective_user_dir = _resolve_user_playbooks_dir(db_path, user_playbooks_dir)

    if not target_db.is_file():
        build_index(resolved_root, db_path=target_db, user_playbooks_dir=effective_user_dir)

    pb = load_playbook_file(
        resolved_root,
        file_path,
        rel_path_override=rel_path,
        source=source,
        is_override=is_override,
    )
    with closing(sqlite3.connect(str(target_db))) as conn:
        _upsert_playbook_rows(conn, pb)
        _refresh_index_meta(conn, resolved_root, effective_user_dir)
        conn.commit()

    if refresh_taxonomy_bridge:
        from guideit_master.guideit.taxonomy_bridge import export_taxonomy_bridge_json

        export_taxonomy_bridge_json(
            output_path=get_taxonomy_bridge_path(data_dir=target_db.parent),
            root_dir=resolved_root,
            db_path=target_db,
            user_playbooks_dir=effective_user_dir,
        )
    return pb


def remove_or_restore_playbook_in_index(
    db_path: Path,
    rel_path: str,
    *,
    playbook_id: str | None = None,
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> Playbook | None:
    """Restore bundled playbook in FTS5 if it exists; otherwise remove the entry."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    target_db = db_path.resolve()
    effective_user_dir = _resolve_user_playbooks_dir(db_path, user_playbooks_dir)
    norm_short = rel_path.strip().replace("\\", "/").lstrip("/")
    if norm_short.startswith("playbooks/"):
        norm_short = norm_short[len("playbooks/") :]
    canonical_path = f"playbooks/{norm_short}"

    bundled_path = (get_playbooks_dir(resolved_root) / norm_short).resolve()
    if bundled_path.is_file():
        return upsert_playbook_in_index(
            target_db,
            bundled_path,
            rel_path=norm_short,
            source="bundled",
            is_override=False,
            root_dir=resolved_root,
            user_playbooks_dir=effective_user_dir,
        )

    if not target_db.is_file():
        return None

    with closing(sqlite3.connect(str(target_db))) as conn:
        ids_to_delete: set[str] = set()
        if playbook_id:
            ids_to_delete.add(playbook_id)
        for row in conn.execute(
            "SELECT id FROM playbooks WHERE path = ?",
            (canonical_path,),
        ).fetchall():
            ids_to_delete.add(str(row[0]))
        for pid in ids_to_delete:
            conn.execute("DELETE FROM playbooks_fts WHERE id = ?", (pid,))
            conn.execute("DELETE FROM playbooks WHERE id = ?", (pid,))
        conn.execute("DELETE FROM playbooks WHERE path = ?", (canonical_path,))
        _refresh_index_meta(conn, resolved_root, effective_user_dir)
        conn.commit()
    return None
