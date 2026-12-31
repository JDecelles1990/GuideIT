"""Pure-Python regex find, line extraction, and smart token occurrence engine.

Zero PySide6 and zero sqlite3 dependencies so all logic can be unit-tested in isolation.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
import re

_TOKEN_RE = re.compile(
    r"(?:\$[A-Za-z_][A-Za-z0-9_:]*|0[xX][0-9A-Fa-f]+|[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*)"
)
_FULL_TOKEN_RE = re.compile(rf"^{_TOKEN_RE.pattern}$")


@dataclass(frozen=True, slots=True)
class FindOptions:
    """Configuration for deterministic in-pane find and line extraction."""

    query: str
    case_sensitive: bool = False
    whole_word: bool = False
    use_regex: bool = False


@dataclass(frozen=True, slots=True)
class FindMatch:
    """Single match span paired with its 1-based line number."""

    start: int
    end: int
    line_number: int


@dataclass(frozen=True, slots=True)
class FindResult:
    """Result envelope for find_matches(), surfacing regex syntax errors safely."""

    matches: tuple[FindMatch, ...]
    error: str | None = None


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _compile_find_pattern(options: FindOptions) -> tuple[re.Pattern[str] | None, str | None]:
    """Compile a FindOptions query into a regex pattern or return (None, error_msg)."""
    query = options.query
    if not query:
        return None, None

    raw = query if options.use_regex else re.escape(query)
    if options.whole_word:
        if options.use_regex:
            raw = rf"\b(?:{raw})\b"
        else:
            left = r"\b" if _is_word_char(query[0]) else r"(?<!\w)"
            right = r"\b" if _is_word_char(query[-1]) else r"(?!\w)"
            raw = f"{left}{raw}{right}"

    flags = re.MULTILINE | (0 if options.case_sensitive else re.IGNORECASE)
    try:
        return re.compile(raw, flags), None
    except re.error as exc:
        return None, str(exc)


def find_matches(
    text: str,
    options: FindOptions,
    *,
    max_matches: int = 5000,
) -> FindResult:
    """Return deterministic match spans and 1-based line numbers without raising on bad regex."""
    pattern, error = _compile_find_pattern(options)
    if error is not None:
        return FindResult((), error)
    if pattern is None or not text or max_matches <= 0:
        return FindResult((), None)

    line_starts = [0]
    for idx, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(idx + 1)

    matches: list[FindMatch] = []
    for m in pattern.finditer(text):
        start, end = m.span()
        if start == end:
            # Skip zero-length matches to guard safely against patterns like ^ or a*.
            continue
        line_number = bisect_right(line_starts, start)
        matches.append(FindMatch(start=start, end=end, line_number=line_number))
        if len(matches) >= max_matches:
            break

    return FindResult(tuple(matches), None)


def extract_lines(
    text: str,
    options: FindOptions,
    *,
    invert: bool = False,
    include_line_numbers: bool = False,
) -> tuple[str, int]:
    """Extract matching (or non-matching when invert=True) lines from text.

    Returns ``(extracted_text, matched_line_count)``. Invalid regex or empty query returns ``("", 0)``.
    """
    pattern, error = _compile_find_pattern(options)
    if error is not None or pattern is None or not text:
        return "", 0

    kept: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        hit = pattern.search(line) is not None
        if (not hit) if invert else hit:
            if include_line_numbers:
                kept.append(f"{line_no}: {line}")
            else:
                kept.append(line)

    return "\n".join(kept), len(kept)


def is_single_occurrence_token(text: str) -> bool:
    """Return True if text is a single eligible identifier/variable/cmdlet/hex token."""
    if not text or len(text) < 2 or len(text) > 120:
        return False
    if any(ch.isspace() for ch in text):
        return False
    return _FULL_TOKEN_RE.fullmatch(text) is not None


def extract_token_at_offset(text: str, offset: int) -> str | None:
    """Extract the identifier, PowerShell variable, cmdlet, hex code, or Event ID at offset."""
    if not text or offset < 0 or offset > len(text):
        return None

    line_start = text.rfind("\n", 0, offset)
    line_start = 0 if line_start < 0 else line_start + 1
    line_end = text.find("\n", offset)
    line_end = len(text) if line_end < 0 else line_end

    line = text[line_start:line_end]
    if not line:
        return None
    local_offset = offset - line_start

    for m in _TOKEN_RE.finditer(line):
        start, end = m.span()
        if start <= local_offset < end or (local_offset == len(line) and end == local_offset):
            token = m.group(0)
            if 2 <= len(token) <= 120:
                return token
            return None
    return None


def find_occurrence_spans(
    text: str,
    token: str,
    *,
    max_matches: int = 400,
    case_sensitive: bool = False,
) -> tuple[tuple[int, int], ...]:
    """Find whole-token occurrences of token across text for non-destructive highlighting."""
    if not text or not token or max_matches <= 0:
        return ()
    if len(token) < 2 or len(token) > 120:
        return ()
    if any(ch.isspace() for ch in token):
        return ()

    escaped = re.escape(token)
    if "-" in token:
        left, right = r"(?<![A-Za-z0-9_$-])", r"(?![A-Za-z0-9_-])"
    elif token.startswith("$"):
        left, right = r"(?<![A-Za-z0-9_$])", r"(?![A-Za-z0-9_])"
    else:
        left, right = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(f"{left}{escaped}{right}", flags)
    except re.error:
        return ()

    spans: list[tuple[int, int]] = []
    for m in pattern.finditer(text):
        start, end = m.span()
        if start == end:
            continue
        spans.append((start, end))
        if len(spans) >= max_matches:
            break

    return tuple(spans)
