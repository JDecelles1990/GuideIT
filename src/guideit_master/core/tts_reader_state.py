"""Pure-Python offline TTS reader state, speakable offset mapping, and language detection.

Zero PySide6 and zero sqlite3 dependencies so offset mapping and position memory
are 100% unit-testable without audio hardware or Qt event loops.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal

TtsLanguage = Literal["en", "fr"]
TtsPlaybackState = Literal["idle", "playing", "paused"]

TTS_SPEED_STEPS: tuple[float, ...] = (0.85, 1.0, 1.15, 1.25, 1.5)

_FR_STOP_WORDS: frozenset[str] = frozenset(
    {
        "vérifier",
        "verifier",
        "compte",
        "utilisateur",
        "réseau",
        "reseau",
        "courriel",
        "billet",
        "avec",
        "pour",
        "dans",
        "être",
        "avoir",
        "les",
        "des",
        "une",
        "est",
        "sur",
        "par",
        "vous",
        "nous",
        "votre",
        "notre",
        "pas",
        "plus",
        "sans",
        "sous",
        "vers",
        "redémarrer",
        "redemarrer",
        "imprimante",
        "erreur",
        "panne",
        "accès",
        "acces",
        "résolu",
        "merci",
        "bonjour",
        "veuillez",
        "client",
        "spouleur",
        "paramètre",
        "dépannage",
    }
)

_EN_STOP_WORDS: frozenset[str] = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "check",
        "verify",
        "account",
        "user",
        "network",
        "email",
        "ticket",
        "before",
        "after",
        "error",
        "issue",
        "restart",
        "printer",
        "access",
        "confirm",
        "running",
        "please",
        "thank",
        "hello",
        "status",
        "service",
        "device",
    }
)

_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+")
_FR_ACCENTS_RE = re.compile(r"[éèêëàâäîïôöùûüçÉÈÊËÀÂÄÎÏÔÖÙÛÜÇ]")


def normalize_speed_multiplier(mult: float) -> float:
    """Snap an arbitrary speed multiplier to the nearest supported TTS preset."""
    try:
        val = float(mult)
    except (TypeError, ValueError):
        return 1.0
    return min(TTS_SPEED_STEPS, key=lambda step: abs(step - val))


def next_speed_multiplier(current: float) -> float:
    """Cycle to the next speed preset in TTS_SPEED_STEPS."""
    norm = normalize_speed_multiplier(current)
    idx = TTS_SPEED_STEPS.index(norm)
    return TTS_SPEED_STEPS[(idx + 1) % len(TTS_SPEED_STEPS)]


def format_speed_label(mult: float) -> str:
    """Format a speed preset cleanly for the compact FloatingTtsPill button."""
    norm = normalize_speed_multiplier(mult)
    if norm == int(norm):
        return f"{norm:.1f}x"
    return f"{norm:g}x"


def rate_multiplier_to_qt_rate(mult: float) -> float:
    """Map a speed multiplier cleanly into Qt QTextToSpeech's [-1.0, 1.0] setRate range."""
    norm = normalize_speed_multiplier(mult)
    mapped = norm - 1.0
    return max(-1.0, min(1.0, round(mapped, 4)))


@dataclass(frozen=True, slots=True)
class SpeakableMap:
    """Speakable plain text paired with an exact index-to-document-offset table."""

    speakable_text: str
    start_doc_offset: int
    index_to_doc_pos: tuple[int, ...]
    total_doc_chars: int

    def map_speakable_span(self, start: int, length: int) -> tuple[int, int] | None:
        """Map a sayingWord(start, length) callback span back to exact (doc_start, doc_end)."""
        n = len(self.index_to_doc_pos)
        if n == 0 or length <= 0:
            return None
        if start < 0 or start >= n:
            return None
        end_idx = min(n - 1, start + length - 1)
        doc_start = self.index_to_doc_pos[start]
        doc_end = self.index_to_doc_pos[end_idx] + 1
        if doc_end <= doc_start:
            return None
        return doc_start, doc_end


def build_speakable_text_map(
    raw_doc_text: str,
    start_doc_offset: int = 0,
) -> SpeakableMap:
    """Strip non-speakable ``\\ufffc`` object chars and normalize ``\\u2029``/``\\r`` -> ``\\n``.

    Preserves exact character offsets into ``raw_doc_text`` starting at ``start_doc_offset``.
    """
    total = len(raw_doc_text)
    safe_start = max(0, min(int(start_doc_offset), total))
    chars: list[str] = []
    positions: list[int] = []

    for doc_pos in range(safe_start, total):
        ch = raw_doc_text[doc_pos]
        if ch == "\ufffc":
            continue
        if ch == "\r":
            # Skip CR inside CRLF so LF maps cleanly; map standalone CR to newline.
            if doc_pos + 1 < total and raw_doc_text[doc_pos + 1] == "\n":
                continue
            chars.append("\n")
            positions.append(doc_pos)
            continue
        if ch == "\u2029":
            chars.append("\n")
            positions.append(doc_pos)
            continue
        chars.append(ch)
        positions.append(doc_pos)

    return SpeakableMap(
        speakable_text="".join(chars),
        start_doc_offset=safe_start,
        index_to_doc_pos=tuple(positions),
        total_doc_chars=total,
    )


def compute_progress_percent(doc_offset: int, total_chars: int) -> int:
    """Compute bounded integer playback percentage [0..100]."""
    if total_chars <= 0:
        return 0
    clamped = max(0, min(int(doc_offset), int(total_chars)))
    return int(round((clamped / total_chars) * 100))


@dataclass(frozen=True, slots=True)
class TtsBookmark:
    """Per-playbook reading bookmark preserved across navigation and Split View switches."""

    doc_offset: int
    total_chars: int
    language: TtsLanguage


class TtsPositionMemory:
    """In-memory per-playbook TTS position store."""

    def __init__(self) -> None:
        self._bookmarks: dict[str, TtsBookmark] = {}

    def save(
        self,
        playbook_id: str,
        doc_offset: int,
        total_chars: int,
        language: TtsLanguage,
    ) -> None:
        key = (playbook_id or "").strip()
        if not key:
            return
        safe_total = max(0, int(total_chars))
        safe_offset = max(0, min(int(doc_offset), safe_total))
        self._bookmarks[key] = TtsBookmark(
            doc_offset=safe_offset,
            total_chars=safe_total,
            language=language,
        )

    def get(self, playbook_id: str) -> TtsBookmark | None:
        return self._bookmarks.get((playbook_id or "").strip())

    def clear(self, playbook_id: str) -> None:
        self._bookmarks.pop((playbook_id or "").strip(), None)

    def has_resume_position(self, playbook_id: str) -> bool:
        bm = self.get(playbook_id)
        if bm is None:
            return False
        return 0 < bm.doc_offset < max(1, bm.total_chars)


def detect_preferred_tts_language(text: str) -> TtsLanguage:
    """Detect whether a playbook snippet should default to 'fr' or 'en' voice."""
    if not text or not text.strip():
        return "en"

    words = [w.lower() for w in _WORD_RE.findall(text)]
    if not words:
        return "en"

    fr_hits = sum(1 for w in words if w in _FR_STOP_WORDS)
    en_hits = sum(1 for w in words if w in _EN_STOP_WORDS)
    accent_hits = len(_FR_ACCENTS_RE.findall(text))

    fr_score = fr_hits * 2 + accent_hits
    en_score = en_hits * 2
    return "fr" if fr_score > en_score and fr_score >= 3 else "en"
