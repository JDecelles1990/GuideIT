"""Lossless Markdown parser, serializer, ID generator, and atomic saver for playbooks."""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Literal

from guideit_master.guideit.frontmatter import extract_sections, parse_frontmatter
from guideit_master.models.playbook_editor_schemas import (
    CANONICAL_SECTIONS,
    DOMAIN_ID_PREFIX,
    DOMAIN_SUBJECT_MAP,
    KNOWN_FRONTMATTER_KEYS,
    OPTIONAL_SECTIONS,
    REQUIRED_SECTIONS,
    PlaybookDraft,
    PlaybookFrontmatter,
)
from guideit_master.paths import (
    get_playbooks_dir,
    get_user_playbooks_dir,
    is_frozen,
    resolve_effective_playbooks,
)

_NORMALIZE_DASH_RE = re.compile(r"\s+")
_NUMERIC_OR_HEX_RE = re.compile(r"^(?:\d+(?:\.\d+)?|0[xX][0-9A-Fa-f]+)$")
_YAML_SPECIAL_CHARS = set(':#[]{},&*!|>\'"%@`')
_CLIENT_EN_RE = re.compile(r"^\s*[-*]\s*\*\*EN:\*\*\s*(.+)$", re.IGNORECASE)
_CLIENT_FR_RE = re.compile(r"^\s*[-*]\s*\*\*FR:\*\*\s*(.+)$", re.IGNORECASE)
_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")

_CANONICAL_BY_NORM: dict[str, str] = {}


def _normalize_heading(heading: str) -> str:
    """Normalize en/em dashes, whitespace, and casing when comparing section headings."""
    cleaned = heading.replace("–", "-").replace("—", "-")
    return _NORMALIZE_DASH_RE.sub(" ", cleaned).strip().lower()


for _sec in CANONICAL_SECTIONS:
    _CANONICAL_BY_NORM[_normalize_heading(_sec)] = _sec


def slugify_title(title: str) -> str:
    """Convert a playbook title to a safe lowercase kebab-case slug."""
    folded = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode("ascii")
    lowered = folded.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    slug = slug[:64].strip("-")
    return slug or "playbook"


def normalize_rel_path(rel_path: str) -> str:
    """Normalize a playbook relative path to ``NN_Domain/filename.md`` POSIX form."""
    cleaned = (rel_path or "").strip().replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if cleaned.startswith("playbooks/"):
        cleaned = cleaned[len("playbooks/") :]
    return cleaned.strip("/")


def _validate_safe_rel_path(rel_path: str) -> str:
    norm = normalize_rel_path(rel_path)
    parts = norm.split("/")
    if (
        not norm
        or norm.startswith("/")
        or len(parts) != 2
        or any(part in ("", ".", "..") for part in parts)
        or not parts[1].endswith(".md")
    ):
        raise ValueError(f"Invalid playbook relative path: {rel_path!r}")
    return norm


def get_subcategory_block_index(
    domain: str,
    subcategory: str,
    *,
    root_dir: Path | None = None,
) -> int | None:
    """Return 1-based subcategory index from ``taxonomy/domains.json``, or ``None`` if unset/unknown."""
    sub_id = (subcategory or "").strip()
    if not sub_id:
        return None
    try:
        from guideit_master.guideit.taxonomy import load_taxonomy

        taxonomy = load_taxonomy(root_dir)
    except Exception:
        return None
    spec = taxonomy.domains_by_folder.get(domain)
    if spec is None:
        return None
    for idx, sub in enumerate(spec.subcategories, start=1):
        if sub.id == sub_id:
            return idx
    return None


def compute_next_playbook_id(
    domain: str,
    *,
    subcategory: str = "",
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
    existing_ids: Iterable[str] | None = None,
) -> str:
    """Compute the next organized ``<prefix>-NNN`` ID for a domain and optional subcategory.

    When ``subcategory`` matches the ``k``-th subcategory (1-based) in ``taxonomy/domains.json``,
    allocates sequentially inside the ``k01..k99`` block (e.g., ``id-101``, ``id-201``, ``id-301``).
    When no subcategory is selected, allocates the next sequential ID below ``100`` (falling back
    above all used IDs if ``001..099`` is full).
    """
    prefix = DOMAIN_ID_PREFIX.get(domain)
    if not prefix:
        raise ValueError(f"Unknown domain folder: {domain!r}")

    id_re = re.compile(rf"^{re.escape(prefix)}-(\d+)$", re.IGNORECASE)
    stem_re = re.compile(rf"^{re.escape(prefix)}-(\d+)-", re.IGNORECASE)
    used_nums: set[int] = set()

    for item_id in existing_ids or ():
        match = id_re.match(str(item_id).strip())
        if match:
            used_nums.add(int(match.group(1)))

    try:
        entries = resolve_effective_playbooks(root_dir, user_playbooks_dir=user_playbooks_dir)
    except Exception:
        entries = []

    for entry in entries:
        stem_match = stem_re.match(Path(entry.rel_path).name)
        if stem_match:
            used_nums.add(int(stem_match.group(1)))
            continue
        if entry.rel_path.startswith(f"{domain}/"):
            try:
                raw = entry.full_path.read_text(encoding="utf-8")
                meta, _, _ = parse_frontmatter(raw)
                pb_id = str(meta.get("id", "")).strip()
                m = id_re.match(pb_id)
                if m:
                    used_nums.add(int(m.group(1)))
            except Exception:
                continue

    sub_idx = get_subcategory_block_index(domain, subcategory, root_dir=root_dir)
    if sub_idx is not None:
        low = sub_idx * 100 + 1
        high = sub_idx * 100 + 99
        used_in_block = [n for n in used_nums if low <= n <= high]
        next_num = max(used_in_block) + 1 if used_in_block else low
        if next_num > high:
            next_num = max(used_nums, default=0) + 1
    else:
        used_below_100 = [n for n in used_nums if 1 <= n < 100]
        next_num = max(used_below_100) + 1 if used_below_100 else 1
        if next_num >= 100 or next_num in used_nums:
            next_num = max(used_nums, default=0) + 1

    return f"{prefix}-{next_num:03d}"


def split_client_update_snippets(section_text: str) -> tuple[str, str]:
    """Extract ``(en_text, fr_text)`` from a ``Client Update Snippets (EN / FR)`` body."""
    en_text = ""
    fr_text = ""
    for line in (section_text or "").replace("\r\n", "\n").split("\n"):
        en_match = _CLIENT_EN_RE.match(line)
        if en_match:
            en_text = en_match.group(1).strip()
            continue
        fr_match = _CLIENT_FR_RE.match(line)
        if fr_match:
            fr_text = fr_match.group(1).strip()
    return en_text, fr_text


def format_client_update_snippets(en_text: str, fr_text: str) -> str:
    """Format EN/FR client update strings as canonical PlaybookViewer bullets."""
    lines: list[str] = []
    en_clean = " ".join((en_text or "").replace("\r\n", "\n").splitlines()).strip()
    fr_clean = " ".join((fr_text or "").replace("\r\n", "\n").splitlines()).strip()
    if en_clean:
        lines.append(f"- **EN:** {en_clean}")
    if fr_clean:
        lines.append(f"- **FR:** {fr_clean}")
    return "\n".join(lines)


def _extract_leading_preamble(body_markdown: str) -> str:
    """Capture any non-empty content appearing before the first top-level ``##`` heading."""
    in_fence = False
    fence_marker = ""
    preamble_lines: list[str] = []
    for line in body_markdown.replace("\r\n", "\n").split("\n"):
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_marker = marker
            elif marker == fence_marker:
                in_fence = False
                fence_marker = ""
            preamble_lines.append(line)
            continue
        if not in_fence and _SECTION_HEADING_RE.match(line):
            break
        preamble_lines.append(line)
    return "\n".join(preamble_lines).strip()


def _str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(item) for item in val]
    if val is None or val == "":
        return []
    return [str(val)]


def parse_playbook_md(
    raw_text: str,
    source_rel_path: str | None = None,
    is_override: bool = False,
    source: Literal["bundled", "user", "new"] = "bundled",
) -> PlaybookDraft:
    """Parse raw Markdown playbook text losslessly into a ``PlaybookDraft``.

    Unknown YAML frontmatter keys are preserved inside ``draft.frontmatter.extra_frontmatter``.
    Unrecognized ``##`` sections (and any preamble before the first ``##``) are preserved
    verbatim inside ``draft.extra_markdown``.
    """
    meta, body_markdown, _ = parse_frontmatter(raw_text)

    extra_fm: dict[str, Any] = {
        key: val for key, val in meta.items() if key not in KNOWN_FRONTMATTER_KEYS
    }

    domain = str(meta.get("domain", "01_Identity_AD_Entra")).strip()
    if domain not in DOMAIN_SUBJECT_MAP:
        raise ValueError(f"Unsupported domain folder in frontmatter: {domain!r}")

    subject = str(meta.get("subject", "") or "").strip() or DOMAIN_SUBJECT_MAP[domain]
    tier = str(meta.get("tier", "L1")).strip()
    if tier not in ("L1", "L2", "L3"):
        tier = "L1"
    risk_level = str(meta.get("risk_level", "low")).strip()
    if risk_level not in ("low", "medium", "high"):
        risk_level = "low"

    fm = PlaybookFrontmatter(
        id=str(meta.get("id", f"{DOMAIN_ID_PREFIX[domain]}-001")).strip(),
        domain=domain,  # type: ignore[arg-type]
        subject=subject,
        subcategory=str(meta.get("subcategory", "") or "").strip(),
        title=str(meta.get("title", "")).strip() or "Untitled Playbook",
        tier=tier,  # type: ignore[arg-type]
        keywords_en=_str_list(meta.get("keywords_en")),
        keywords_fr=_str_list(meta.get("keywords_fr")),
        error_codes=_str_list(meta.get("error_codes")),
        tags=_str_list(meta.get("tags")),
        os=_str_list(meta.get("os")),
        environment=_str_list(meta.get("environment")),
        tools=_str_list(meta.get("tools")),
        risk_level=risk_level,  # type: ignore[arg-type]
        requires_admin=bool(meta.get("requires_admin", False)),
        last_verified=str(meta.get("last_verified", "")).strip(),
        related_ids=_str_list(meta.get("related_ids")),
        linked_scripts=_str_list(meta.get("linked_scripts")),
        extra_frontmatter=extra_fm,
    )

    order, raw_sections = extract_sections(body_markdown)
    canonical_sections: dict[str, str] = {}
    extra_blocks: list[str] = []

    preamble = _extract_leading_preamble(body_markdown)
    if preamble:
        extra_blocks.append(preamble)

    for heading in order:
        content = raw_sections.get(heading, "")
        canonical_key = _CANONICAL_BY_NORM.get(_normalize_heading(heading))
        if canonical_key is not None:
            if canonical_key in canonical_sections and canonical_sections[canonical_key]:
                canonical_sections[canonical_key] = (
                    f"{canonical_sections[canonical_key]}\n\n{content}".strip()
                )
            else:
                canonical_sections[canonical_key] = content.strip()
        else:
            block = f"## {heading}\n{content}".rstrip()
            extra_blocks.append(block)

    norm_rel = normalize_rel_path(source_rel_path) if source_rel_path else None
    return PlaybookDraft(
        frontmatter=fm,
        sections=canonical_sections,
        extra_markdown="\n\n".join(extra_blocks).strip(),
        source_rel_path=norm_rel,
        is_override=bool(is_override),
        source=source,
    )


def _escape_double_quoted(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _format_yaml_scalar(value: Any, *, force_quote: bool = False) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if not text:
        return '""'
    needs_quote = force_quote
    if not needs_quote:
        if text != text.strip():
            needs_quote = True
        elif text.lower() in ("true", "false", "null", "none", "~", "yes", "no"):
            needs_quote = True
        elif _NUMERIC_OR_HEX_RE.match(text):
            needs_quote = True
        elif any(ch in text for ch in ("\n", "\r", "\t", '"', "\\")):
            needs_quote = True
        elif any(ch in _YAML_SPECIAL_CHARS for ch in text) and (
            ": " in text
            or " #" in text
            or text.startswith(tuple(_YAML_SPECIAL_CHARS))
            or text.endswith(":")
            or text.startswith("- ")
        ):
            needs_quote = True
        elif '"' in text or "'" in text:
            needs_quote = True
    if needs_quote:
        return _escape_double_quoted(text)
    return text


def _emit_yaml_field(lines: list[str], key: str, value: Any, *, force_quote: bool = False) -> None:
    if isinstance(value, list):
        if not value:
            lines.append(f"{key}: []")
            return
        lines.append(f"{key}:")
        for item in value:
            lines.append(f"  - {_format_yaml_scalar(item, force_quote=(key == 'error_codes' and _NUMERIC_OR_HEX_RE.match(str(item)) is not None))}")
        return
    if isinstance(value, bool):
        lines.append(f"{key}: {'true' if value else 'false'}")
        return
    lines.append(f"{key}: {_format_yaml_scalar(value, force_quote=force_quote)}")


def serialize_playbook_md(draft: PlaybookDraft) -> str:
    """Serialize a ``PlaybookDraft`` into strict schema-compliant Markdown with YAML frontmatter."""
    fm = draft.frontmatter
    yaml_lines: list[str] = ["---"]
    _emit_yaml_field(yaml_lines, "id", fm.id)
    _emit_yaml_field(yaml_lines, "domain", fm.domain)
    _emit_yaml_field(
        yaml_lines,
        "subject",
        fm.subject or DOMAIN_SUBJECT_MAP[fm.domain],
        force_quote=True,
    )
    if fm.subcategory.strip():
        _emit_yaml_field(yaml_lines, "subcategory", fm.subcategory.strip())
    _emit_yaml_field(yaml_lines, "title", fm.title)
    _emit_yaml_field(yaml_lines, "tier", fm.tier)
    _emit_yaml_field(yaml_lines, "keywords_en", fm.keywords_en)
    _emit_yaml_field(yaml_lines, "keywords_fr", fm.keywords_fr)
    _emit_yaml_field(yaml_lines, "error_codes", fm.error_codes)
    _emit_yaml_field(yaml_lines, "tags", fm.tags)
    _emit_yaml_field(yaml_lines, "os", fm.os)
    _emit_yaml_field(yaml_lines, "environment", fm.environment)
    _emit_yaml_field(yaml_lines, "tools", fm.tools)
    _emit_yaml_field(yaml_lines, "risk_level", fm.risk_level)
    _emit_yaml_field(yaml_lines, "requires_admin", fm.requires_admin)
    _emit_yaml_field(yaml_lines, "last_verified", fm.last_verified)
    if fm.related_ids:
        _emit_yaml_field(yaml_lines, "related_ids", fm.related_ids)
    else:
        _emit_yaml_field(yaml_lines, "related_ids", [])
    if fm.linked_scripts:
        _emit_yaml_field(yaml_lines, "linked_scripts", fm.linked_scripts)
    else:
        _emit_yaml_field(yaml_lines, "linked_scripts", [])

    for key, val in fm.extra_frontmatter.items():
        if key in KNOWN_FRONTMATTER_KEYS:
            continue
        _emit_yaml_field(yaml_lines, key, val)

    yaml_lines.append("---")

    body_parts: list[str] = []
    for heading in REQUIRED_SECTIONS:
        content = draft.sections.get(heading, "").strip()
        if content:
            body_parts.append(f"## {heading}\n{content}")
        else:
            body_parts.append(f"## {heading}")

    for heading in OPTIONAL_SECTIONS:
        content = draft.sections.get(heading, "").strip()
        if content:
            body_parts.append(f"## {heading}\n{content}")

    extra_md = (draft.extra_markdown or "").strip()
    if extra_md:
        body_parts.append(extra_md)

    return "\n".join(yaml_lines) + "\n\n" + "\n\n".join(body_parts) + "\n"


def resolve_draft_rel_path(draft: PlaybookDraft) -> str:
    """Resolve the canonical ``NN_Domain/<id>-<slug>.md`` relative path for a draft."""
    fm = draft.frontmatter
    if draft.source_rel_path:
        candidate = normalize_rel_path(draft.source_rel_path)
        parts = candidate.split("/")
        if (
            len(parts) == 2
            and parts[0] == fm.domain
            and parts[1].startswith(f"{fm.id}-")
            and parts[1].endswith(".md")
        ):
            return candidate
    return f"{fm.domain}/{fm.id}-{slugify_title(fm.title)}.md"


def save_playbook_draft(
    draft: PlaybookDraft,
    *,
    target: Literal["user", "repo"] = "user",
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> tuple[Path, str, bool]:
    """Atomically write ``draft`` to user overlay (default) or repo ``playbooks/``.

    Returns ``(dest_path, rel_path, is_override)``.
    """
    if target == "repo" and is_frozen():
        raise PermissionError(
            "Cannot write directly to bundled playbooks/ when running as a frozen executable."
        )
    if target not in ("user", "repo"):
        raise ValueError(f"Invalid save target: {target!r}")

    rel_path = _validate_safe_rel_path(resolve_draft_rel_path(draft))
    bundled_root = get_playbooks_dir(root_dir)

    if target == "user":
        base_dir = (
            user_playbooks_dir.resolve()
            if user_playbooks_dir is not None
            else get_user_playbooks_dir()
        )
        is_override = (bundled_root / rel_path).is_file()
    else:
        base_dir = bundled_root
        is_override = False

    dest_path = (base_dir / rel_path).resolve()
    if not dest_path.is_relative_to(base_dir.resolve()):
        raise ValueError(f"Refusing to write outside target directory: {dest_path}")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    rendered = serialize_playbook_md(draft)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(rendered, encoding="utf-8", newline="\n")
        os.replace(tmp_path, dest_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    return dest_path, rel_path, is_override


def revert_playbook_override(
    rel_path: str,
    *,
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> Path:
    """Remove a user overlay file and return the underlying bundled playbook path."""
    norm_rel = _validate_safe_rel_path(rel_path)
    bundled_root = get_playbooks_dir(root_dir)
    bundled_path = (bundled_root / norm_rel).resolve()
    if not bundled_path.is_relative_to(bundled_root.resolve()):
        raise ValueError(f"Path traversal rejected: {rel_path!r}")
    if not bundled_path.is_file():
        raise FileNotFoundError(
            f"No bundled playbook exists for '{norm_rel}'; cannot revert."
        )

    effective_user_dir = (
        user_playbooks_dir.resolve()
        if user_playbooks_dir is not None
        else get_user_playbooks_dir()
    )
    override_path = (effective_user_dir / norm_rel).resolve()
    if not override_path.is_relative_to(effective_user_dir):
        raise ValueError(f"Path traversal rejected: {rel_path!r}")
    if override_path.is_file():
        override_path.unlink()
    return bundled_path


def apply_reciprocal_playbook_links(
    source_playbook_id: str,
    target_playbook_ids: Iterable[str],
    *,
    target_mode: Literal["user_overlay", "repo"] = "user_overlay",
    root_dir: Path | None = None,
    user_playbooks_dir: Path | None = None,
    db_path: Path | None = None,
) -> list[Path]:
    """Append ``source_playbook_id`` into ``related_ids`` of each target playbook safely.

    Always forces ``user_overlay`` when running frozen so ``_MEIPASS`` is never mutated.
    When ``db_path`` is provided, calls ``upsert_playbook_in_index(...)`` for each updated file.
    """
    src_id = (source_playbook_id or "").strip()
    if not src_id:
        return []

    unique_targets: list[str] = []
    seen: set[str] = set()
    for raw_id in target_playbook_ids:
        tid = str(raw_id or "").strip()
        if not tid or tid == src_id or tid in seen:
            continue
        seen.add(tid)
        unique_targets.append(tid)
    if not unique_targets:
        return []

    effective_mode: Literal["user_overlay", "repo"] = (
        "user_overlay" if is_frozen() else target_mode
    )
    save_target: Literal["user", "repo"] = "repo" if effective_mode == "repo" else "user"

    entries = resolve_effective_playbooks(
        root_dir=root_dir,
        user_playbooks_dir=user_playbooks_dir,
    )
    entries_by_id: dict[str, tuple[str, Path, bool, str]] = {}
    for entry in entries:
        try:
            raw_text = entry.full_path.read_text(encoding="utf-8")
            meta, _, _ = parse_frontmatter(raw_text)
            pb_id = str(meta.get("id", "")).strip()
        except Exception:
            continue
        if pb_id:
            entries_by_id[pb_id] = (entry.rel_path, entry.full_path, entry.is_override, entry.source)

    updated_paths: list[Path] = []
    for target_id in unique_targets:
        found = entries_by_id.get(target_id)
        if found is None:
            continue
        rel_path, full_path, is_ovr, src_kind = found
        draft = parse_playbook_md(
            full_path.read_text(encoding="utf-8"),
            source_rel_path=rel_path,
            is_override=is_ovr,
            source="user" if src_kind == "user" else "bundled",
        )
        if src_id in draft.frontmatter.related_ids:
            continue
        draft.frontmatter.related_ids.append(src_id)
        dest_path, saved_rel, saved_is_override = save_playbook_draft(
            draft,
            target=save_target,
            root_dir=root_dir,
            user_playbooks_dir=user_playbooks_dir,
        )
        if db_path is not None:
            from guideit_master.guideit.indexer import upsert_playbook_in_index

            upsert_playbook_in_index(
                db_path,
                dest_path,
                rel_path=saved_rel,
                source="user" if save_target == "user" else "bundled",
                is_override=saved_is_override,
                root_dir=root_dir,
                user_playbooks_dir=user_playbooks_dir,
            )
        updated_paths.append(dest_path)
    return updated_paths
