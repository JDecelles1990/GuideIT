"""Pure-Python offline bilingual (EN/FR) synonyms engine for Playbook/Draft editors.

Zero PySide6 and zero sqlite3 dependencies. Loads compressed dictionary assets
safely via get_bundle_dir() so frozen PyInstaller bundles stay read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import json
from pathlib import Path
import re
from typing import Literal
import unicodedata

from guideit_master.core.spellcheck_engine import (
    compute_excluded_ranges,
    match_word_casing,
)
from guideit_master.paths import get_bundle_dir

SynonymLang = Literal["en", "fr"]
SynonymFilterMode = Literal["bilingual", "en", "fr"]

_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)*")
_FR_ELISION_PREFIX_RE = re.compile(
    r"^(?:jusqu|lorsqu|puisqu|qu|[ldnsjcmt])['’]",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SynonymEntry:
    """Single bilingual synonym suggestion tagged with its source language."""

    word: str
    lang: SynonymLang


def _fold_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _is_in_ranges(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    for rs, re_ in ranges:
        if re_ <= start:
            continue
        if rs >= end:
            break
        if start < re_ and end > rs:
            return True
    return False


class BilingualSynonymsEngine:
    """Lazy-loaded offline EN/FR synonyms engine with accent folding and MSP overlay."""

    def __init__(self, bundle_dir: Path | None = None) -> None:
        self._bundle_dir = bundle_dir
        self._loaded = False
        self._en: dict[str, list[str]] = {}
        self._fr: dict[str, list[str]] = {}
        self._en_folded: dict[str, list[str]] = {}
        self._fr_folded: dict[str, list[str]] = {}

    def _dict_dir(self) -> Path:
        base = self._bundle_dir if self._bundle_dir is not None else get_bundle_dir()
        return base / "assets" / "dictionaries"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        dict_dir = self._dict_dir()
        gz_path = dict_dir / "synonyms_en_fr.json.gz"
        overlay_path = dict_dir / "synonyms_msp_overlay.json"

        payload: dict[str, dict[str, list[str]]] = {"en": {}, "fr": {}}
        if gz_path.is_file():
            try:
                with gzip.open(gz_path, "rb") as gz:
                    raw = json.loads(gz.read().decode("utf-8"))
                if isinstance(raw.get("en"), dict):
                    payload["en"] = raw["en"]
                if isinstance(raw.get("fr"), dict):
                    payload["fr"] = raw["fr"]
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
        elif overlay_path.is_file():
            try:
                raw = json.loads(overlay_path.read_text(encoding="utf-8"))
                if isinstance(raw.get("en"), dict):
                    payload["en"] = raw["en"]
                if isinstance(raw.get("fr"), dict):
                    payload["fr"] = raw["fr"]
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass

        self._en = {str(k).lower(): [str(v) for v in vs] for k, vs in payload["en"].items()}
        self._fr = {str(k).lower(): [str(v) for v in vs] for k, vs in payload["fr"].items()}
        self._en_folded = {}
        for key, vals in self._en.items():
            fk = _fold_accents(key)
            self._en_folded.setdefault(fk, []).extend(vals)
        self._fr_folded = {}
        for key, vals in self._fr.items():
            fk = _fold_accents(key)
            self._fr_folded.setdefault(fk, []).extend(vals)

    def has_word(self, word: str) -> bool:
        """Return True when the word exists in EN or FR synonym tables (accent-insensitive)."""
        self._ensure_loaded()
        lower = (word or "").strip().lower()
        if not lower:
            return False
        folded = _fold_accents(lower)
        return (
            lower in self._en
            or lower in self._fr
            or folded in self._en_folded
            or folded in self._fr_folded
        )

    def extract_target(
        self,
        text: str,
        offset: int,
    ) -> tuple[int, int, str, str] | None:
        """Extract ``(replace_start, replace_end, root_word, elision_prefix)`` at offset.

        Skips YAML frontmatter, fenced/inline code blocks, URLs, paths, cmdlets,
        $Variables, GUIDs, IPv4s, hex codes, and unknown ALL_CAPS acronyms.
        """
        if not text or offset < 0 or offset > len(text):
            return None

        excluded = compute_excluded_ranges(text)
        line_start = text.rfind("\n", 0, offset)
        line_start = 0 if line_start < 0 else line_start + 1
        line_end = text.find("\n", offset)
        line_end = len(text) if line_end < 0 else line_end
        line = text[line_start:line_end]
        if not line:
            return None

        local_offset = offset - line_start
        for m in _WORD_RE.finditer(line):
            start, end = m.span()
            # Accept cursor inside word or immediately at its trailing boundary.
            if not (start <= local_offset <= end):
                continue
            abs_start = line_start + start
            abs_end = line_start + end
            if _is_in_ranges(abs_start, abs_end, excluded):
                return None

            raw_word = m.group(0)
            elision_match = _FR_ELISION_PREFIX_RE.match(raw_word)
            if elision_match:
                prefix = raw_word[: elision_match.end()]
                root = raw_word[elision_match.end() :]
                root_start = abs_start + elision_match.end()
            else:
                prefix = ""
                root = raw_word
                root_start = abs_start

            if len(root) < 2 or "'" in root or "’" in root:
                return None
            if any(ch.isdigit() for ch in root):
                return None
            # Allow ALL_CAPS words like "URGENT" when present in dictionary, skip acronyms like "GPO".
            if root.isupper() and not self.has_word(root):
                return None
            return root_start, abs_end, root, prefix
        return None

    def lookup_synonyms(
        self,
        word: str,
        *,
        preferred_lang: SynonymFilterMode = "bilingual",
        max_results: int = 10,
    ) -> list[SynonymEntry]:
        """Look up bilingual EN/FR synonyms with accent folding and casing preservation."""
        self._ensure_loaded()
        clean = (word or "").strip()
        if not clean or max_results <= 0:
            return []

        elision_match = _FR_ELISION_PREFIX_RE.match(clean)
        root = clean[elision_match.end() :] if elision_match else clean
        if not root:
            return []

        lower = root.lower()
        folded = _fold_accents(lower)

        def _candidates_for(lang: SynonymLang) -> list[str]:
            exact_map = self._en if lang == "en" else self._fr
            fold_map = self._en_folded if lang == "en" else self._fr_folded
            if lower in exact_map:
                return list(exact_map[lower])
            return list(fold_map.get(folded, ()))

        lang_order: tuple[SynonymLang, ...]
        if preferred_lang == "en":
            lang_order = ("en", "fr")
        elif preferred_lang == "fr":
            lang_order = ("fr", "en")
        else:
            lang_order = ("en", "fr")

        results: list[SynonymEntry] = []
        seen: set[tuple[str, SynonymLang]] = set()
        for lang in lang_order:
            for raw_syn in _candidates_for(lang):
                if raw_syn.lower() == lower or _fold_accents(raw_syn) == folded:
                    continue
                cased = match_word_casing(root, raw_syn)
                dedup = (cased.lower(), lang)
                if dedup in seen:
                    continue
                seen.add(dedup)
                results.append(SynonymEntry(word=cased, lang=lang))
                if len(results) >= max_results:
                    return results

        return results
