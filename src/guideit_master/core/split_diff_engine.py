"""Pure-Python side-by-side split-view diff engine with intra-line character spans.

Zero PySide6 and zero sqlite3 dependencies. Uses stdlib difflib.SequenceMatcher
with ``autojunk=False`` for accurate, deterministic IT config/script/playbook diffs.
"""

from __future__ import annotations

from dataclasses import dataclass
import difflib
from pathlib import Path
from typing import Literal

DiffKind = Literal["equal", "insert", "delete", "replace"]
InlineKind = Literal["insert", "delete", "replace"]


@dataclass(frozen=True, slots=True)
class InlineDiffSpan:
    """Character span highlight inside a single line of a replace diff row."""

    start: int
    end: int
    kind: InlineKind


@dataclass(frozen=True, slots=True)
class AlignedDiffRow:
    """Single side-by-side aligned row pairing baseline (left) and override/draft (right)."""

    left_line_no: int | None
    left_text: str
    left_spans: tuple[InlineDiffSpan, ...]
    right_line_no: int | None
    right_text: str
    right_spans: tuple[InlineDiffSpan, ...]
    kind: DiffKind


@dataclass(frozen=True, slots=True)
class DiffSummary:
    """Aggregate delta metrics and contiguous hunk row indices for navigation."""

    added_lines: int
    removed_lines: int
    changed_lines: int
    hunk_row_indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SplitDiffResult:
    """Complete aligned split-diff result ready for UI rendering."""

    rows: tuple[AlignedDiffRow, ...]
    summary: DiffSummary
    is_identical: bool


def _normalize_line(
    line: str,
    *,
    ignore_whitespace: bool,
    ignore_case: bool,
) -> str:
    norm = " ".join(line.split()) if ignore_whitespace else line
    if ignore_case:
        norm = norm.lower()
    return norm


def _compute_inline_spans(
    left_line: str,
    right_line: str,
    *,
    ignore_case: bool,
) -> tuple[tuple[InlineDiffSpan, ...], tuple[InlineDiffSpan, ...]]:
    cmp_left = left_line.lower() if ignore_case else left_line
    cmp_right = right_line.lower() if ignore_case else right_line

    matcher = difflib.SequenceMatcher(None, cmp_left, cmp_right, autojunk=False)
    left_spans: list[InlineDiffSpan] = []
    right_spans: list[InlineDiffSpan] = []
    left_len = len(left_line)
    right_len = len(right_line)

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "replace":
            s1, e1 = max(0, min(i1, left_len)), max(0, min(i2, left_len))
            s2, e2 = max(0, min(j1, right_len)), max(0, min(j2, right_len))
            if e1 > s1:
                left_spans.append(InlineDiffSpan(s1, e1, "replace"))
            if e2 > s2:
                right_spans.append(InlineDiffSpan(s2, e2, "replace"))
        elif tag == "delete":
            s1, e1 = max(0, min(i1, left_len)), max(0, min(i2, left_len))
            if e1 > s1:
                left_spans.append(InlineDiffSpan(s1, e1, "delete"))
        elif tag == "insert":
            s2, e2 = max(0, min(j1, right_len)), max(0, min(j2, right_len))
            if e2 > s2:
                right_spans.append(InlineDiffSpan(s2, e2, "insert"))

    return tuple(left_spans), tuple(right_spans)


def compute_split_diff(
    left_text: str,
    right_text: str,
    *,
    ignore_whitespace: bool = False,
    ignore_case: bool = False,
) -> SplitDiffResult:
    """Compute side-by-side aligned rows with intra-line spans and hunk indices."""
    left_lines = left_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if left_text else []
    right_lines = right_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if right_text else []

    cmp_left = [
        _normalize_line(ln, ignore_whitespace=ignore_whitespace, ignore_case=ignore_case)
        for ln in left_lines
    ]
    cmp_right = [
        _normalize_line(ln, ignore_whitespace=ignore_whitespace, ignore_case=ignore_case)
        for ln in right_lines
    ]

    matcher = difflib.SequenceMatcher(None, cmp_left, cmp_right, autojunk=False)
    rows: list[AlignedDiffRow] = []
    added = 0
    removed = 0
    changed = 0

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                rows.append(
                    AlignedDiffRow(
                        left_line_no=i1 + offset + 1,
                        left_text=left_lines[i1 + offset],
                        left_spans=(),
                        right_line_no=j1 + offset + 1,
                        right_text=right_lines[j1 + offset],
                        right_spans=(),
                        kind="equal",
                    )
                )
        elif tag == "delete":
            for idx in range(i1, i2):
                removed += 1
                rows.append(
                    AlignedDiffRow(
                        left_line_no=idx + 1,
                        left_text=left_lines[idx],
                        left_spans=(),
                        right_line_no=None,
                        right_text="",
                        right_spans=(),
                        kind="delete",
                    )
                )
        elif tag == "insert":
            for idx in range(j1, j2):
                added += 1
                rows.append(
                    AlignedDiffRow(
                        left_line_no=None,
                        left_text="",
                        left_spans=(),
                        right_line_no=idx + 1,
                        right_text=right_lines[idx],
                        right_spans=(),
                        kind="insert",
                    )
                )
        elif tag == "replace":
            left_count = i2 - i1
            right_count = j2 - j1
            paired = min(left_count, right_count)
            for offset in range(paired):
                l_idx = i1 + offset
                r_idx = j1 + offset
                l_text = left_lines[l_idx]
                r_text = right_lines[r_idx]
                l_spans, r_spans = _compute_inline_spans(
                    l_text,
                    r_text,
                    ignore_case=ignore_case,
                )
                changed += 1
                rows.append(
                    AlignedDiffRow(
                        left_line_no=l_idx + 1,
                        left_text=l_text,
                        left_spans=l_spans,
                        right_line_no=r_idx + 1,
                        right_text=r_text,
                        right_spans=r_spans,
                        kind="replace",
                    )
                )
            for idx in range(i1 + paired, i2):
                removed += 1
                rows.append(
                    AlignedDiffRow(
                        left_line_no=idx + 1,
                        left_text=left_lines[idx],
                        left_spans=(),
                        right_line_no=None,
                        right_text="",
                        right_spans=(),
                        kind="delete",
                    )
                )
            for idx in range(j1 + paired, j2):
                added += 1
                rows.append(
                    AlignedDiffRow(
                        left_line_no=None,
                        left_text="",
                        left_spans=(),
                        right_line_no=idx + 1,
                        right_text=right_lines[idx],
                        right_spans=(),
                        kind="insert",
                    )
                )

    hunks: list[int] = []
    in_hunk = False
    for row_idx, row in enumerate(rows):
        if row.kind != "equal":
            if not in_hunk:
                hunks.append(row_idx)
                in_hunk = True
        else:
            in_hunk = False

    is_identical = added == 0 and removed == 0 and changed == 0
    return SplitDiffResult(
        rows=tuple(rows),
        summary=DiffSummary(
            added_lines=added,
            removed_lines=removed,
            changed_lines=changed,
            hunk_row_indices=tuple(hunks),
        ),
        is_identical=is_identical,
    )


def build_unified_diff(
    left_text: str,
    right_text: str,
    *,
    left_label: str = "Baseline",
    right_label: str = "Override",
) -> str:
    """Build a standard unified diff string suitable for clipboard paste into tickets/PRs."""
    left_lines = left_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    right_lines = right_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    diff_lines = difflib.unified_diff(
        left_lines,
        right_lines,
        fromfile=left_label,
        tofile=right_label,
        lineterm="",
    )
    return "\n".join(diff_lines)


def _safe_child_path(root: Path, relative_path: str) -> Path | None:
    raw = (relative_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw:
        return None
    parts = [p for p in raw.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return None
    root_resolved = root.resolve()
    candidate = (root_resolved / Path(*parts)).resolve()
    try:
        if not candidate.is_relative_to(root_resolved):
            return None
    except ValueError:
        return None
    return candidate


def resolve_override_baseline_pair(
    relative_path: str,
    kind: Literal["script", "playbook"],
    bundle_dir: Path,
    user_data_dir: Path,
) -> tuple[Path | None, Path | None]:
    """Resolve (bundled_path, override_path) safely, rejecting path traversal."""
    if kind == "script":
        bundled_root = bundle_dir / "powershell_scripts"
        user_root = user_data_dir / "user_scripts"
    elif kind == "playbook":
        bundled_root = bundle_dir / "playbooks"
        user_root = user_data_dir / "user_playbooks"
    else:
        return None, None

    bundled_candidate = _safe_child_path(bundled_root, relative_path)
    user_candidate = _safe_child_path(user_root, relative_path)
    if bundled_candidate is None or user_candidate is None:
        return None, None

    bundled_path = bundled_candidate if bundled_candidate.is_file() else None
    override_path = user_candidate if user_candidate.is_file() else None
    return bundled_path, override_path
