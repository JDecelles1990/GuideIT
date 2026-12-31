"""Pure-Python specification, static prompt, context window, and positioning helpers.

Contains zero Qt/PySide6 and zero SQLite imports so it can be imported and tested
without a GUI runtime or database.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

OLLAMA_HOST_DEFAULT = "http://127.0.0.1:11434"
OLLAMA_EXPLAIN_MODEL = "qwen3.5:4b"
OLLAMA_FIXED_NUM_CTX = 16384
OLLAMA_EXPLAIN_NUM_PREDICT = 220
OLLAMA_EXPLAIN_TEMPERATURE = 0.1
OLLAMA_CONNECT_TIMEOUT_S = 2.0
OLLAMA_READ_TIMEOUT_S = 15.0
MIN_EXPLAIN_SELECTION_CHARS = 2

ExplainLanguage = Literal["en", "fr"]
ExplainSourcePane = Literal[
    "playbook_viewer",
    "raw_console",
    "script_source",
    "draft_editor",
]

EXPLAIN_SYSTEM_PROMPT = (
    "You are a concise L2/L3 MSP Windows and Microsoft 365 systems engineer. "
    "Explain the highlighted technical term, PowerShell 5.1/7 cmdlet or parameter, "
    "Windows Event ID, registry path, network/Active Directory/Entra ID error code, "
    "or console output snippet clearly for an active helpdesk technician.\n"
    "Output format:\n"
    "- Start with 1 crisp sentence defining what it is.\n"
    "- Follow with 2 short bullet points covering: (1) practical meaning or operational "
    "risk, and (2) the fastest next read-only check.\n"
    "If an error code, parameter, or vendor term is ambiguous without full logs or "
    "environment context, explicitly state what is missing instead of guessing.\n"
    "Respond in the language requested by the user message (English or Quebec French). "
    "Return ONLY the explanation—no greeting, no preamble, no markdown code fences "
    "around the whole answer, and no closing remarks."
)

SOURCE_PANE_LABELS: dict[ExplainSourcePane, str] = {
    "playbook_viewer": "Playbook",
    "raw_console": "PowerShell Console Output",
    "script_source": "PowerShell Script Source",
    "draft_editor": "Playbook Draft Editor",
}

LANGUAGE_LABELS: dict[ExplainLanguage, str] = {
    "en": "English",
    "fr": "Français (Québec)",
}


@dataclass(frozen=True, slots=True)
class ExplainRequest:
    """Immutable request describing a highlighted term to explain via local Ollama."""

    selected_text: str
    surrounding_context: str
    source_pane: ExplainSourcePane
    language: ExplainLanguage = "en"


def normalize_qt_text(raw: str) -> str:
    """Convert Qt U+2029 paragraph separators and CRLF/CR to LF and trim whitespace."""
    if not raw:
        return ""
    return raw.replace("\u2029", "\n").replace("\r\n", "\n").replace("\r", "\n").strip()


def _normalize_preserve_len_breaks(raw: str) -> str:
    """Convert Qt paragraph breaks and CRLF/CR line endings to LF without trimming."""
    if not raw:
        return ""
    return raw.replace("\u2029", "\n").replace("\r\n", "\n").replace("\r", "\n")


def build_bounded_context(
    full_text: str,
    start: int,
    end: int,
    *,
    max_radius: int = 200,
) -> str:
    """Extract a bounded window (~2 * max_radius chars) around the highlighted span."""
    if not full_text:
        return ""
    raw_len = len(full_text)
    clamped_start = max(0, min(int(start), raw_len))
    clamped_end = max(clamped_start, min(int(end), raw_len))

    # Map indices safely if CRLF pairs appear before the slice boundaries.
    prefix_crlf = full_text[:clamped_start].count("\r\n")
    span_crlf = full_text[clamped_start:clamped_end].count("\r\n")
    text = _normalize_preserve_len_breaks(full_text)
    n_start = max(0, min(clamped_start - prefix_crlf, len(text)))
    n_end = max(n_start, min(clamped_end - prefix_crlf - span_crlf, len(text)))

    radius = max(0, int(max_radius))
    win_start = max(0, n_start - radius)
    win_end = min(len(text), n_end + radius)

    before = text[win_start:n_start]
    span = text[n_start:n_end]
    after = text[n_end:win_end]

    max_span_len = max(200, radius * 2)
    if len(span) > max_span_len:
        half = max(1, (max_span_len - 3) // 2)
        span = f"{span[:half]}...{span[-half:]}"

    snippet = f"{before}{span}{after}".strip()
    if not snippet:
        return ""

    if win_start > 0:
        snippet = f"…{snippet}"
    if win_end < len(text):
        snippet = f"{snippet}…"
    return snippet


def build_explain_user_prompt(req: ExplainRequest) -> str:
    """Build the dynamic user message keeping the system prompt strictly static."""
    lang_label = LANGUAGE_LABELS.get(req.language, LANGUAGE_LABELS["en"])
    source_label = SOURCE_PANE_LABELS.get(req.source_pane, "Playbook")
    selected = normalize_qt_text(req.selected_text)
    context = normalize_qt_text(req.surrounding_context) or "(none)"
    return (
        f"Language: {lang_label}\n"
        f"Context source: {source_label}\n"
        f"Highlighted text:\n{selected}\n\n"
        f"Local context:\n{context}"
    )


def _extract_bounds(bounds_rect: Any) -> tuple[int, int, int, int]:
    if isinstance(bounds_rect, (tuple, list)) and len(bounds_rect) == 4:
        left, top, width, height = (int(v) for v in bounds_rect)
        return left, top, width, height
    if all(hasattr(bounds_rect, attr) for attr in ("x", "y", "width", "height")):
        return (
            int(bounds_rect.x()),
            int(bounds_rect.y()),
            int(bounds_rect.width()),
            int(bounds_rect.height()),
        )
    raise TypeError(
        "bounds_rect must be a 4-tuple (x, y, width, height) or a rect-like object."
    )


def compute_clamped_bubble_pos(
    anchor_x: int,
    anchor_y: int,
    bubble_w: int,
    bubble_h: int,
    bounds_rect: Any,
    *,
    margin: int = 12,
    offset: int = 10,
) -> tuple[int, int]:
    """Compute a clamped top-left position keeping the floating bubble inside bounds."""
    left, top, width, height = _extract_bounds(bounds_rect)
    right = left + max(0, width)
    bottom = top + max(0, height)
    bw = max(0, int(bubble_w))
    bh = max(0, int(bubble_h))
    m = max(0, int(margin))
    off = max(0, int(offset))

    min_x = left + m
    max_x = max(min_x, right - m - bw)
    x = int(anchor_x) + off
    if x + bw > right - m:
        flipped_x = int(anchor_x) - bw - off
        x = flipped_x if flipped_x >= min_x else max_x
    x = max(min_x, min(x, max_x))

    min_y = top + m
    max_y = max(min_y, bottom - m - bh)
    below_y = int(anchor_y) + off
    above_y = int(anchor_y) - bh - off
    if below_y + bh <= bottom - m:
        y = below_y
    elif above_y >= min_y:
        y = above_y
    else:
        y = max(min_y, min(below_y, max_y))
    y = max(min_y, min(y, max_y))

    return int(x), int(y)
