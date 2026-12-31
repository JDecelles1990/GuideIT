"""Pure-Python bridge scanner, strict validator wrapper, and atomic promoter for drafts."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

from guideit_master.guideit.frontmatter import FrontmatterError, parse_frontmatter
from guideit_master.guideit.playbook_serializer import slugify_title
from guideit_master.guideit.taxonomy import load_taxonomy
from guideit_master.guideit.validator import (
    is_draft_playbook_id,
    validate_playbook_markdown,
)
from guideit_master.models.playbook_editor_schemas import DOMAIN_ID_PREFIX, DOMAIN_SUBJECT_MAP
from guideit_master.paths import (
    APP_NAME,
    ENV_DATA_DIR,
    get_bundle_dir,
    get_draft_inbox_dir,
    is_frozen,
    resolve_effective_playbooks,
)

DEFAULT_FALLBACK_DOMAIN = "03_Windows_Endpoints"
_BRIDGE_STRIP_KEYS: frozenset[str] = frozenset({"source", "created_at"})
_TOP_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):")
_STEM_ID_RE = re.compile(r"^([a-z0-9]+-\d{3,})(?:-|$)", re.IGNORECASE)
_SAFE_FILENAME_RE = re.compile(r"^[a-z0-9]+-[a-z0-9-]+\.md$")


@dataclass(frozen=True, slots=True)
class ImportedDraftItem:
    """Immutable metadata and validation snapshot for one pending draft file."""

    file_path: Path
    filename: str
    draft_id: str
    title: str
    domain_id: str
    source: str
    created_at: str
    raw_markdown: str
    validation_errors: tuple[str, ...]
    validation_warnings: tuple[str, ...]
    is_valid: bool


def resolve_draft_inbox_dirs() -> list[Path]:
    """Return deduplicated inbox directories to scan for pending playbook drafts.

    Always includes ``get_user_data_dir() / "bridge" / "drafts"``.
    When running from source (not frozen) with ``GUIDEIT_DATA_DIR`` unset, also includes
    ``%LOCALAPPDATA%\\GuideIT_Master\\bridge\\drafts`` if it exists and is distinct.
    """
    primary = get_draft_inbox_dir()
    dirs: list[Path] = [primary]
    seen: set[Path] = {primary}

    if not os.environ.get(ENV_DATA_DIR) and not is_frozen():
        local_app_data = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        secondary = (Path(local_app_data) / APP_NAME / "bridge" / "drafts").resolve()
        if secondary not in seen and secondary.is_dir():
            seen.add(secondary)
            dirs.append(secondary)

    return dirs


def assign_next_canonical_playbook_id(domain_id: str, existing_ids: Iterable[str]) -> str:
    """Compute the next unused ``<prefix>-NNN`` ID for a canonical domain."""
    prefix = DOMAIN_ID_PREFIX.get(domain_id)
    if not prefix:
        raise ValueError(f"Unknown canonical domain: {domain_id!r}")

    id_re = re.compile(rf"^{re.escape(prefix)}-(\d+)$", re.IGNORECASE)
    used_nums: set[int] = set()
    for raw_id in existing_ids:
        cleaned = str(raw_id or "").strip()
        match = id_re.match(cleaned)
        if match:
            used_nums.add(int(match.group(1)))

    next_num = max(used_nums, default=0) + 1
    return f"{prefix}-{next_num:03d}"


def collect_existing_playbook_ids(
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> set[str]:
    """Collect all playbook IDs across bundled ``playbooks/`` and writable ``user_playbooks/``."""
    ids: set[str] = set()
    try:
        entries = resolve_effective_playbooks(
            root_dir=root_dir,
            user_playbooks_dir=user_playbooks_dir,
        )
    except Exception:
        return ids

    for entry in entries:
        matched_id = ""
        try:
            raw_text = entry.full_path.read_text(encoding="utf-8")
            meta, _, _ = parse_frontmatter(raw_text)
            raw_id = meta.get("id")
            if isinstance(raw_id, str) and raw_id.strip():
                matched_id = raw_id.strip()
        except Exception:
            matched_id = ""

        if not matched_id:
            stem_match = _STEM_ID_RE.match(Path(entry.rel_path).stem)
            if stem_match:
                matched_id = stem_match.group(1).lower()

        if matched_id:
            ids.add(matched_id)
    return ids


def _escape_double_quoted(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


def rewrite_draft_frontmatter(
    raw_markdown: str,
    *,
    new_id: str | None = None,
    new_domain: str | None = None,
    new_subject: str | None = None,
    strip_bridge_fields: bool = False,
    ensure_defaults: dict[str, str] | None = None,
) -> str:
    """Safely update YAML frontmatter keys in place without altering the Markdown body."""
    normalized = raw_markdown.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    if not lines or lines[0].strip() != "---":
        return raw_markdown

    close_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            close_idx = idx
            break
    if close_idx is None:
        return raw_markdown

    updates: dict[str, str] = {}
    if new_id is not None:
        updates["id"] = new_id
    if new_domain is not None:
        updates["domain"] = new_domain
    if new_subject is not None:
        updates["subject"] = _escape_double_quoted(new_subject)

    fm_lines = lines[1:close_idx]
    out_fm: list[str] = []
    seen_keys: set[str] = set()
    skipping_indented = False

    for line in fm_lines:
        if skipping_indented:
            if line.startswith(" ") or line.startswith("\t"):
                continue
            skipping_indented = False

        match = _TOP_KEY_RE.match(line)
        if match:
            key = match.group(1)
            if strip_bridge_fields and key in _BRIDGE_STRIP_KEYS:
                skipping_indented = True
                continue
            seen_keys.add(key)
            if key in updates:
                out_fm.append(f"{key}: {updates[key]}")
                continue
        out_fm.append(line)

    # Insert any requested keys that were absent from the original frontmatter
    inserted: list[str] = []
    for key in ("id", "domain", "subject"):
        if key in updates and key not in seen_keys:
            inserted.append(f"{key}: {updates[key]}")
            seen_keys.add(key)

    if ensure_defaults:
        for key, formatted_val in ensure_defaults.items():
            if key not in seen_keys:
                inserted.append(f"{key}: {formatted_val}")
                seen_keys.add(key)

    final_fm = inserted + out_fm
    body = "\n".join(lines[close_idx + 1 :])
    if body:
        return "---\n" + "\n".join(final_fm) + "\n---\n" + body
    return "---\n" + "\n".join(final_fm) + "\n---\n"


def prepare_draft_for_editor(
    raw_markdown: str,
    *,
    domain_id: str,
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> str:
    """Normalize a draft's frontmatter so it opens cleanly in PlaybookEditorForm."""
    effective_domain = domain_id if domain_id in DOMAIN_SUBJECT_MAP else DEFAULT_FALLBACK_DOMAIN
    prefix = DOMAIN_ID_PREFIX[effective_domain]
    subject = DOMAIN_SUBJECT_MAP[effective_domain]

    cur_id = ""
    try:
        meta, _, _ = parse_frontmatter(raw_markdown)
        raw_id = meta.get("id")
        if isinstance(raw_id, str):
            cur_id = raw_id.strip()
    except FrontmatterError:
        return raw_markdown

    canonical_re = re.compile(rf"^{re.escape(prefix)}-\d{{3,}}$")
    if not cur_id or is_draft_playbook_id(cur_id) or not canonical_re.match(cur_id):
        existing_ids = collect_existing_playbook_ids(
            root_dir=root_dir,
            user_playbooks_dir=user_playbooks_dir,
        )
        new_id = assign_next_canonical_playbook_id(effective_domain, existing_ids)
    else:
        new_id = cur_id

    return rewrite_draft_frontmatter(
        raw_markdown,
        new_id=new_id,
        new_domain=effective_domain,
        new_subject=subject,
        strip_bridge_fields=True,
        ensure_defaults={
            "tier": "L1",
            "risk_level": "low",
            "last_verified": date.today().isoformat(),
        },
    )


def validate_draft_markdown(
    raw_markdown: str,
    *,
    rel_path: str = "draft.md",
    domain_id: str | None = None,
    allow_draft_id: bool = True,
    root_dir: Path | None = None,
    ps_scripts_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Run strict single-playbook validation and return ``(errors, warnings)`` tuples."""
    issues = validate_playbook_markdown(
        raw_markdown,
        rel_path=rel_path,
        expected_domain=domain_id,
        allow_draft_id=allow_draft_id,
        root_dir=root_dir,
        ps_scripts_dir=ps_scripts_dir,
        user_scripts_dir=user_scripts_dir,
    )
    errors: list[str] = []
    warnings: list[str] = []
    for issue in issues:
        loc = f" (line {issue.line})" if issue.line else ""
        formatted = f"[{issue.code}]{loc} {issue.message}"
        if issue.severity == "error":
            errors.append(formatted)
        else:
            warnings.append(formatted)
    return tuple(errors), tuple(warnings)


def scan_playbook_drafts(
    dirs: Iterable[Path] | None = None,
    *,
    root_dir: Path | None = None,
    ps_scripts_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> list[ImportedDraftItem]:
    """Scan inbox directories non-recursively for pending ``*.md`` drafts, newest-first."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    taxonomy = load_taxonomy(resolved_root)
    valid_domains = set(taxonomy.domains_by_folder.keys())

    target_dirs = list(dirs) if dirs is not None else resolve_draft_inbox_dirs()
    deduped_dirs: list[Path] = []
    seen_dirs: set[Path] = set()
    for d in target_dirs:
        resolved_d = Path(d).resolve()
        if resolved_d not in seen_dirs:
            seen_dirs.add(resolved_d)
            deduped_dirs.append(resolved_d)

    items_with_mtime: list[tuple[float, str, ImportedDraftItem]] = []
    seen_files: set[Path] = set()

    for inbox_dir in deduped_dirs:
        if not inbox_dir.is_dir():
            continue
        for entry in inbox_dir.iterdir():
            if not entry.is_file():
                continue
            name = entry.name
            if name.startswith(".") or name.lower().endswith(".tmp"):
                continue
            if entry.suffix.lower() != ".md":
                continue
            resolved_file = entry.resolve()
            if resolved_file in seen_files:
                continue
            seen_files.add(resolved_file)

            try:
                stat = resolved_file.stat()
                raw_markdown = resolved_file.read_text(encoding="utf-8")
            except OSError:
                continue

            extra_warnings: list[str] = []
            draft_id = resolved_file.stem
            title = resolved_file.stem
            domain_id = DEFAULT_FALLBACK_DOMAIN
            source = "external"
            created_at = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
                timespec="seconds"
            )

            try:
                meta, _, _ = parse_frontmatter(raw_markdown)
                raw_id = meta.get("id")
                if isinstance(raw_id, str) and raw_id.strip():
                    draft_id = raw_id.strip()
                raw_title = meta.get("title")
                if isinstance(raw_title, str) and raw_title.strip():
                    title = raw_title.strip()
                raw_domain = meta.get("domain")
                raw_domain_str = str(raw_domain).strip() if isinstance(raw_domain, str) else ""
                if raw_domain_str in valid_domains:
                    domain_id = raw_domain_str
                else:
                    domain_id = DEFAULT_FALLBACK_DOMAIN
                    extra_warnings.append(
                        f"Unknown or missing domain '{raw_domain_str}'; defaulted to '{DEFAULT_FALLBACK_DOMAIN}'."
                    )
                raw_source = meta.get("source")
                if isinstance(raw_source, str) and raw_source.strip():
                    source = raw_source.strip()
                raw_created = meta.get("created_at")
                if isinstance(raw_created, str) and raw_created.strip():
                    created_at = raw_created.strip()
            except FrontmatterError:
                domain_id = DEFAULT_FALLBACK_DOMAIN
                extra_warnings.append(
                    f"Could not parse frontmatter; defaulted domain to '{DEFAULT_FALLBACK_DOMAIN}'."
                )

            errors, warnings = validate_draft_markdown(
                raw_markdown,
                rel_path=name,
                domain_id=None,
                allow_draft_id=True,
                root_dir=resolved_root,
                ps_scripts_dir=ps_scripts_dir,
                user_scripts_dir=user_scripts_dir,
            )
            all_warnings = tuple(extra_warnings) + warnings
            item = ImportedDraftItem(
                file_path=resolved_file,
                filename=name,
                draft_id=draft_id,
                title=title,
                domain_id=domain_id,
                source=source,
                created_at=created_at,
                raw_markdown=raw_markdown,
                validation_errors=errors,
                validation_warnings=all_warnings,
                is_valid=(len(errors) == 0),
            )
            items_with_mtime.append((stat.st_mtime, name.lower(), item))

    items_with_mtime.sort(key=lambda tup: (-tup[0], tup[1]))
    return [tup[2] for tup in items_with_mtime]


def sanitize_promoted_filename(
    canonical_id: str,
    title: str,
    raw_filename: str | None = None,
) -> str:
    """Build a strictly safe lowercase kebab-case ``<id>-<slug>.md`` filename."""
    clean_id = re.sub(r"[^a-z0-9-]+", "-", (canonical_id or "").strip().lower()).strip("-")
    if not clean_id:
        raise ValueError(f"Invalid canonical playbook ID: {canonical_id!r}")

    slug_candidate = slugify_title(title or "")
    if (not title or slug_candidate == "playbook") and raw_filename:
        base_name = Path(raw_filename.replace("\\", "/")).name
        stem = base_name[:-3] if base_name.lower().endswith(".md") else base_name
        if "__" in stem:
            stem = stem.split("__", 1)[1]
        stem = re.sub(r"^[a-z0-9]+-draft-", "", stem, flags=re.IGNORECASE)
        stem = re.sub(r"^[a-z0-9]+-\d+-", "", stem, flags=re.IGNORECASE)
        slug_candidate = slugify_title(stem.replace("_", "-"))

    slug_candidate = re.sub(r"[^a-z0-9]+", "-", slug_candidate.lower()).strip("-")
    slug_candidate = slug_candidate[:64].strip("-") or "playbook"

    filename = f"{clean_id}-{slug_candidate}.md"
    if not _SAFE_FILENAME_RE.match(filename) or "/" in filename or "\\" in filename or ".." in filename:
        filename = f"{clean_id}-playbook.md"
    return filename


def _unique_collision_path(target_path: Path, *, sep: str = "_") -> Path:
    if not target_path.exists():
        return target_path
    stem = target_path.stem
    suffix = target_path.suffix
    counter = 1
    while True:
        candidate = target_path.with_name(f"{stem}{sep}{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _archive_draft_file(draft_path: Path) -> Path:
    """Move a draft non-destructively into its sibling ``processed/`` directory."""
    resolved_src = draft_path.resolve()
    processed_dir = (resolved_src.parent / "processed").resolve()
    processed_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(resolved_src.name.replace("\\", "/")).name
    dest = _unique_collision_path(processed_dir / safe_name, sep="_")
    os.replace(resolved_src, dest)
    return dest


def discard_draft(draft_path: Path) -> Path:
    """Soft-dismiss a pending draft by moving it into ``processed/`` (never unlinks)."""
    resolved = draft_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Draft file not found: {resolved}")
    return _archive_draft_file(resolved)


def promote_draft_to_library(
    draft_path: Path,
    edited_markdown: str,
    domain_id: str,
    *,
    target_root: Path,
    archive_source: bool = True,
    auto_assign_id: bool = True,
    target_filename: str | None = None,
    root_dir: Path | None = None,
    ps_scripts_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> Path:
    """Validate strictly, assign canonical ID, write atomically, and optionally archive draft."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    taxonomy = load_taxonomy(resolved_root)
    domain_spec = taxonomy.domains_by_folder.get(domain_id)
    if domain_spec is None:
        raise ValueError(f"Invalid or unknown canonical domain: {domain_id!r}")

    resolved_target_root = target_root.resolve()
    if is_frozen():
        bundle_root = get_bundle_dir()
        if resolved_target_root.is_relative_to(bundle_root):
            raise ValueError(
                f"Refusing to write promoted playbook into read-only bundle directory: {resolved_target_root}"
            )

    safe_rel_label = Path(str(draft_path).replace("\\", "/")).name or "draft.md"

    # Parse frontmatter first to align domain/subject if user picked a target domain in the UI
    candidate_markdown = edited_markdown
    title = ""
    cur_id = ""
    try:
        meta, _, _ = parse_frontmatter(edited_markdown)
        raw_title = meta.get("title")
        if isinstance(raw_title, str):
            title = raw_title.strip()
        raw_id = meta.get("id")
        if isinstance(raw_id, str):
            cur_id = raw_id.strip()
        cur_domain = str(meta.get("domain", "") or "").strip()
        if cur_domain != domain_id:
            candidate_markdown = rewrite_draft_frontmatter(
                edited_markdown,
                new_domain=domain_id,
                new_subject=domain_spec.subject,
            )
    except FrontmatterError:
        candidate_markdown = edited_markdown

    # Pre-validate strictly (never silences PII, schema, sections, or BROKEN_LINKED_SCRIPT)
    pre_errors, _ = validate_draft_markdown(
        candidate_markdown,
        rel_path=safe_rel_label,
        domain_id=domain_id,
        allow_draft_id=auto_assign_id,
        root_dir=resolved_root,
        ps_scripts_dir=ps_scripts_dir,
        user_scripts_dir=user_scripts_dir,
    )
    if pre_errors:
        raise ValueError("Draft failed strict validation:\n- " + "\n- ".join(pre_errors))

    canonical_re = re.compile(rf"^{re.escape(domain_spec.prefix)}-\d{{3,}}$")
    if auto_assign_id and (
        not cur_id or is_draft_playbook_id(cur_id) or not canonical_re.match(cur_id)
    ):
        existing_ids = collect_existing_playbook_ids(
            root_dir=resolved_root,
            user_playbooks_dir=resolved_target_root,
        )
        canonical_id = assign_next_canonical_playbook_id(domain_id, existing_ids)
    else:
        canonical_id = cur_id

    final_markdown = rewrite_draft_frontmatter(
        candidate_markdown,
        new_id=canonical_id,
        new_domain=domain_id,
        new_subject=domain_spec.subject,
        strip_bridge_fields=True,
    )

    # Final strict validation with canonical ID enforced
    final_errors, _ = validate_draft_markdown(
        final_markdown,
        rel_path=safe_rel_label,
        domain_id=domain_id,
        allow_draft_id=False,
        root_dir=resolved_root,
        ps_scripts_dir=ps_scripts_dir,
        user_scripts_dir=user_scripts_dir,
    )
    if final_errors:
        raise ValueError("Draft failed strict validation:\n- " + "\n- ".join(final_errors))

    dest_dir = (resolved_target_root / domain_id).resolve()
    if not dest_dir.is_relative_to(resolved_target_root):
        raise ValueError(f"Refusing to write outside target directory: {dest_dir}")

    safe_name = sanitize_promoted_filename(
        canonical_id,
        title,
        raw_filename=target_filename or safe_rel_label,
    )
    dest_path = _unique_collision_path((dest_dir / safe_name).resolve(), sep="-")
    if not dest_path.is_relative_to(dest_dir):
        raise ValueError(f"Path traversal rejected: {dest_path}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(final_markdown, encoding="utf-8", newline="\n")
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    if archive_source and Path(draft_path).is_file():
        _archive_draft_file(Path(draft_path))

    return dest_path
