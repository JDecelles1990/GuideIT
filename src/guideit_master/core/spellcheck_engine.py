"""Pure-Python IT-safe bilingual (EN/FR) spell-checking engine.

Zero PySide6 and zero sqlite3 dependencies. Wraps pyspellchecker with strict
Markdown/PowerShell/YAML skipping, French elision handling, and user-writable
custom dictionary persistence strictly under get_user_data_dir().
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
import re
from typing import Literal

from spellchecker import SpellChecker

from guideit_master.paths import get_user_data_dir

SpellCheckMode = Literal["bilingual", "en", "fr"]

CUSTOM_DICTIONARY_FILENAME = "custom_dictionary.txt"
MAX_SPELL_LINE_CHARS = 500

# Built-in EN/FR MSP & IT terms so real playbooks don't drown in false positives.
_BUILTIN_IT_WHITELIST: frozenset[str] = frozenset(
    {
        "powershell",
        "cmdlet",
        "cmdlets",
        "entra",
        "intune",
        "autopilot",
        "bitlocker",
        "onedrive",
        "sharepoint",
        "outlook",
        "teams",
        "defender",
        "purview",
        "azure",
        "kerberos",
        "ntlm",
        "spooler",
        "spouleur",
        "playbook",
        "playbooks",
        "workstation",
        "endpoint",
        "endpoints",
        "helpdesk",
        "runbook",
        "remediation",
        "remédiation",
        "triage",
        "telemetry",
        "télémétrie",
        "subdomain",
        "subcategory",
        "frontmatter",
        "hostname",
        "hostnames",
        "username",
        "usernames",
        "mailbox",
        "mailboxes",
        "domain",
        "domains",
        "tenant",
        "tenants",
        "subnet",
        "subnets",
        "gateway",
        "firewall",
        "pare-feu",
        "proxy",
        "proxies",
        "whitelist",
        "allowlist",
        "blacklist",
        "blocklist",
        "quarantine",
        "phishing",
        "hameçonnage",
        "ransomware",
        "rançongiciel",
        "malware",
        "maliciel",
        "lockout",
        "lockouts",
        "verrouillage",
        "déverrouillage",
        "contoso",
        "fabrikam",
        "halopsa",
        "mxtoolbox",
        "virustotal",
        "netsh",
        "ipconfig",
        "nslookup",
        "dsregcmd",
        "nltest",
        "gpresult",
        "klist",
        "repadmin",
        "vssadmin",
        "dism",
        "pnputil",
        "winget",
        "sysprep",
        "regedit",
        "eventlog",
        "winrm",
        "smb",
        "rdp",
        "ssh",
        "ldap",
        "ldaps",
        "kerb",
        "spn",
        "adfs",
        "oauth",
        "oidc",
        "saml",
        "jwt",
        "mfa",
        "sspr",
        "mdm",
        "gpo",
        "rsop",
        "dhcp",
        "dns",
        "apipa",
        "nat",
        "vlan",
        "vpn",
        "ipsec",
        "voip",
        "tls",
        "ssl",
        "spf",
        "dkim",
        "dmarc",
        "autodiscover",
        "quickbooks",
        "acomba",
        "sage",
        "adobe",
        "macos",
        "keychain",
        "systemd",
        "ubuntu",
        "debian",
        "centos",
        "redhat",
        "linux",
        "vmware",
        "hyperv",
        "proxmox",
        "courriel",
        "courriels",
        "billet",
        "billets",
        "poste",
        "postes",
        "réseau",
        "réseaux",
        "infonuagique",
        "dépannage",
        "dépanner",
        "redémarrage",
        "redémarrer",
        "redémarrez",
        "reinitialisation",
        "réinitialisation",
        "réinitialiser",
        "réinitialisez",
        "authentification",
        "synchronisation",
        "vérification",
        "vérifier",
        "vérifiez",
        "déploiement",
        "connectivité",
        "connectivite",
        "imprimante",
        "imprimantes",
        "périphérique",
        "périphériques",
        "certificat",
        "certificats",
        "serveur",
        "serveurs",
        "identifiant",
        "identifiants",
        "autorisation",
        "autorisations",
        "reprise",
        "sauvegarde",
        "sauvegardes",
        "messagerie",
        "navigateur",
        "pare",
        "feu",
        "téléversement",
        "téléchargement",
        "téléphone",
        "mot",
        "passe",
        "accès",
        "problème",
        "problèmes",
        "contournement",
        "contourner",
        "escalade",
        "escalader",
        "correctif",
        "correctifs",
        "journaux",
        "journal",
        "bogue",
        "panne",
        "pannes",
        "diagnostic",
        "diagnostics",
        "paramètre",
        "paramètres",
        "répertoire",
        "utilisateur",
        "utilisateurs",
        "compte",
        "comptes",
        "verrouillé",
        "verrouillée",
        "désactivé",
        "expiré",
        "expirée",
        "invalide",
        "conforme",
        "non",
        "mis",
        "à",
        "jour",
        "déployer",
        "installer",
        "désinstaller",
        "supprimer",
        "modifier",
        "configurer",
        "relancer",
        "exécuter",
        "analyser",
        "tester",
        "valider",
        "confirmer",
        "merci",
        "bonjour",
        "salutations",
        "cordialement",
        "client",
        "clients",
        "équipe",
        "technique",
        "impact",
        "statut",
        "résolu",
        "résolue",
        "résolution",
        "en",
        "cours",
        "oui",
        "pas",
        "nous",
        "vous",
        "votre",
        "notre",
        "suite",
        "veuillez",
    }
)

_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|\Z)")
_FENCED_CODE_RE = re.compile(r"```[\s\S]*?(?:```|\Z)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_LINK_TARGET_RE = re.compile(r"\]\([^)\n]+\)")
_URL_RE = re.compile(r"(?:https?|psstore|guideit)://[^\s<>\"'`)]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WIN_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|\\\\|\bHKLM\\|\bHKCU\\|\bHKCR\\)[^\s\"'`<>|]+", re.IGNORECASE)
_UNIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9])/(?:[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]*")
_CMDLET_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*-[A-Za-z][A-Za-z0-9-]*\b")
_PS_VAR_RE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_:]*")
_GUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HEX_RE = re.compile(r"\b0[xX][0-9a-fA-F]+\b")
_YAML_KEY_LINE_RE = re.compile(r"^[ \t]*[A-Za-z_][A-Za-z0-9_]*[ \t]*:")
_UNDERSCORE_TOKEN_RE = re.compile(r"\b[A-Za-z0-9]+_[A-Za-z0-9_]+\b")
_ANGLE_PLACEHOLDER_RE = re.compile(r"<[A-Za-z0-9_-]+>")

_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)*")
_FR_ELISION_PREFIX_RE = re.compile(
    r"^(?:jusqu|lorsqu|puisqu|qu|[ldnsjcmt])['’]",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SpellErrorSpan:
    """Character span of a misspelled word in editor plain text."""

    start: int
    end: int
    word: str


@lru_cache(maxsize=2)
def _get_checker(language: Literal["en", "fr"]) -> SpellChecker:
    return SpellChecker(language=language)


def get_custom_dictionary_path(data_dir: Path | None = None) -> Path:
    """Return writable custom dictionary path strictly under get_user_data_dir()."""
    base = data_dir.resolve() if data_dir is not None else get_user_data_dir()
    return (base / CUSTOM_DICTIONARY_FILENAME).resolve()


def load_custom_dictionary(path: Path | None = None) -> frozenset[str]:
    """Load lowercase custom dictionary words from disk, tolerating missing/empty files."""
    dict_path = path.resolve() if path is not None else get_custom_dictionary_path()
    if not dict_path.is_file():
        return frozenset()
    try:
        raw = dict_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return frozenset()
    words = {
        line.strip().lower()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    return frozenset(words)


def add_custom_dictionary_word(word: str, path: Path | None = None) -> frozenset[str]:
    """Atomically persist a new word to the writable user custom dictionary."""
    clean = (word or "").strip().lower()
    dict_path = path.resolve() if path is not None else get_custom_dictionary_path()
    existing = set(load_custom_dictionary(dict_path))
    if not clean:
        return frozenset(existing)
    if clean in existing and dict_path.is_file():
        return frozenset(existing)

    existing.add(clean)
    dict_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dict_path.with_name(f"{dict_path.name}.tmp")
    payload = "\n".join(sorted(existing)) + "\n"
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, dict_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return frozenset(existing)


def match_word_casing(original: str, replacement: str) -> str:
    """Apply the original word's casing pattern (UPPER, Title, lower) to replacement."""
    if not original or not replacement:
        return replacement
    if original.isupper() and len(original) > 1:
        return replacement.upper()
    if original[0].isupper() and original[1:].islower():
        return replacement[0].upper() + replacement[1:]
    if original.islower():
        return replacement.lower()
    return replacement


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    spans.sort()
    merged = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            if e > pe:
                merged[-1] = (ps, e)
        else:
            merged.append((s, e))
    return merged


def compute_excluded_ranges(text: str) -> list[tuple[int, int]]:
    """Return merged [start, end) ranges to skip for Markdown, YAML, and IT tokens."""
    spans: list[tuple[int, int]] = []
    for regex in (
        _FRONTMATTER_RE,
        _FENCED_CODE_RE,
        _INLINE_CODE_RE,
        _MD_LINK_TARGET_RE,
        _URL_RE,
        _EMAIL_RE,
        _WIN_PATH_RE,
        _UNIX_PATH_RE,
        _GUID_RE,
        _IPV4_RE,
        _HEX_RE,
        _PS_VAR_RE,
        _CMDLET_RE,
        _UNDERSCORE_TOKEN_RE,
        _ANGLE_PLACEHOLDER_RE,
    ):
        for m in regex.finditer(text):
            spans.append(m.span())

    # Skip YAML-style key prefixes on individual lines (e.g. "linked_scripts:").
    line_start = 0
    for line in text.splitlines(keepends=True):
        m = _YAML_KEY_LINE_RE.match(line)
        if m:
            spans.append((line_start + m.start(), line_start + m.end()))
        line_start += len(line)

    return _merge_spans(spans)


def _is_in_ranges(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    for rs, re_ in ranges:
        if re_ <= start:
            continue
        if rs >= end:
            break
        if start < re_ and end > rs:
            return True
    return False


def _should_skip_token(token: str) -> bool:
    if len(token) < 2:
        return True
    if any(ch.isdigit() for ch in token):
        return True
    # ALL_CAPS acronyms (MFA, GPO, VLAN, DKIM, AADSTS, etc.)
    if token.isupper():
        return True
    # camelCase or PascalCase identifiers (e.g., PowerShell, BitLocker, OneDrive, iPhone)
    if any(ch.isupper() for ch in token[1:]):
        return True
    return False


def _strip_french_elision(raw: str, start: int) -> tuple[str, int]:
    m = _FR_ELISION_PREFIX_RE.match(raw)
    if m:
        prefix_len = m.end()
        remainder = raw[prefix_len:]
        if remainder:
            return remainder, start + prefix_len
    return raw, start


def _is_known_word(word_lower: str, mode: SpellCheckMode) -> bool:
    if word_lower in _BUILTIN_IT_WHITELIST:
        return True
    if mode in ("bilingual", "en"):
        if word_lower in _get_checker("en"):
            return True
    if mode in ("bilingual", "fr"):
        if word_lower in _get_checker("fr"):
            return True
    return False


def find_misspelled_spans(
    text: str,
    *,
    mode: SpellCheckMode = "bilingual",
    custom_words: frozenset[str] = frozenset(),
    session_ignored: frozenset[str] = frozenset(),
) -> list[SpellErrorSpan]:
    """Scan text and return IT/Markdown-safe misspelled word spans."""
    if not text:
        return []

    excluded = compute_excluded_ranges(text)
    lower_custom = {w.lower() for w in custom_words}
    lower_ignored = {w.lower() for w in session_ignored}

    errors: list[SpellErrorSpan] = []
    line_offset = 0
    for line in text.splitlines(keepends=True):
        if len(line) > MAX_SPELL_LINE_CHARS:
            line_offset += len(line)
            continue

        for m in _WORD_RE.finditer(line):
            raw_start = line_offset + m.start()
            raw_end = line_offset + m.end()
            if _is_in_ranges(raw_start, raw_end, excluded):
                continue

            raw_word = m.group(0)
            word, adj_start = _strip_french_elision(raw_word, raw_start)
            # If the word still contains internal apostrophes (e.g. "don't", "c'est"), skip compound contractions
            if "'" in word or "’" in word:
                continue
            if _should_skip_token(word):
                continue

            lower = word.lower()
            if lower in lower_custom or lower in lower_ignored:
                continue
            if _is_known_word(lower, mode):
                continue

            errors.append(SpellErrorSpan(start=adj_start, end=raw_end, word=word))

        line_offset += len(line)

    return errors


def suggest_corrections(
    word: str,
    *,
    mode: SpellCheckMode = "bilingual",
    limit: int = 5,
) -> list[str]:
    """Return up to ``limit`` ranked spelling suggestions preserving input casing."""
    clean = (word or "").strip()
    if not clean or limit <= 0:
        return []
    stripped, _ = _strip_french_elision(clean, 0)
    lower = stripped.lower()

    languages: tuple[Literal["en", "fr"], ...]
    if mode == "en":
        languages = ("en",)
    elif mode == "fr":
        languages = ("fr",)
    else:
        languages = ("en", "fr")

    ranked: list[str] = []
    seen: set[str] = set()
    for lang in languages:
        checker = _get_checker(lang)
        cands = checker.candidates(lower) or set()
        # Sort by word frequency descending for sensible ranking.
        sorted_cands = sorted(
            cands,
            key=lambda c: checker.word_frequency.dictionary.get(c, 0),
            reverse=True,
        )
        for cand in sorted_cands:
            if not cand or cand.lower() == lower:
                continue
            cased = match_word_casing(stripped, cand)
            key = cased.lower()
            if key in seen:
                continue
            seen.add(key)
            ranked.append(cased)
            if len(ranked) >= limit:
                return ranked

    return ranked
