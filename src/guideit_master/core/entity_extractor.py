"""Pure-Python smart entity extractor and PowerShell script parameter matcher.

Zero PySide6 and zero SQLite imports so extraction and parameter scoring stay
decoupled from UI widgets and independently testable.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

EntityKind = Literal[
    "email",
    "ipv4",
    "guid",
    "event_id",
    "error_code",
    "url",
    "hostname",
]

_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])"
)
_GUID_RE = re.compile(
    r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b"
)
_IPV4_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?!\d|\.\d)")
_EVENT_ID_RE = re.compile(
    r"\b(?:Event\s*ID|EventID|\bId)\s*[:=#]?\s*(\d{1,5})\b",
    re.IGNORECASE,
)
_AADSTS_RE = re.compile(r"\b(AADSTS\d{5,})\b", re.IGNORECASE)
_HEX_ERROR_RE = re.compile(r"\b(0[xX][0-9a-fA-F]{8})\b")
_HOSTNAME_RE = re.compile(
    r"(?<![A-Za-z0-9@._/-])([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+)(?![A-Za-z0-9@._/-])"
)

_IGNORED_EXTENSIONS: frozenset[str] = frozenset(
    {
        "ps1",
        "psm1",
        "psd1",
        "exe",
        "dll",
        "sys",
        "msi",
        "msp",
        "json",
        "log",
        "txt",
        "xml",
        "csv",
        "md",
        "html",
        "htm",
        "zip",
        "7z",
        "tar",
        "gz",
        "pdf",
        "py",
        "pyc",
        "evtx",
        "db",
        "sqlite",
        "ini",
        "cfg",
        "conf",
        "reg",
        "bat",
        "cmd",
        "vbs",
        "png",
        "jpg",
        "jpeg",
        "svg",
        "ico",
        "yaml",
        "yml",
        "toml",
    }
)

_IGNORED_HOSTNAME_EXACT: frozenset[str] = frozenset(
    {
        "system.object",
        "system.string",
        "system.int32",
        "system.boolean",
        "system.exception",
        "microsoft.powershell",
    }
)


@dataclass(frozen=True, slots=True)
class ExtractedEntity:
    """Immutable deduplicated diagnostic entity extracted from text."""

    kind: EntityKind
    value: str
    badge: str
    count: int


@dataclass(frozen=True, slots=True)
class ScriptParamCandidate:
    """Typed .PSSTORE_META script parameter descriptor for compatibility scoring."""

    name: str
    param_type: Literal["string", "int", "bool"]
    min_val: int | None = None
    max_val: int | None = None


def _is_subnet_mask(ip: ipaddress.IPv4Address) -> bool:
    val = int(ip)
    if val == 0:
        return True
    inverted = (~val) & 0xFFFFFFFF
    return (inverted & (inverted + 1)) == 0


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    s, e = span
    return any(s < oe and e > os for os, oe in occupied)


def _strip_url_trailing(url: str) -> str:
    return url.rstrip(".,);:]}>!?'\"")


def extract_entities(text: str) -> tuple[ExtractedEntity, ...]:
    """Extract, normalize, and deduplicate operational IT entities preserving first-seen order."""
    if not text:
        return ()

    raw_hits: list[tuple[int, EntityKind, str, str, str]] = []
    occupied_spans: list[tuple[int, int]] = []

    # 1. URLs (occupy span so embedded hostnames/emails aren't double-counted)
    for m in _URL_RE.finditer(text):
        cleaned = _strip_url_trailing(m.group(0))
        if not cleaned or len(cleaned) < 10:
            continue
        end = m.start() + len(cleaned)
        occupied_spans.append((m.start(), end))
        raw_hits.append((m.start(), "url", cleaned, "URL", cleaned.lower()))

    # 2. Emails / UPNs
    for m in _EMAIL_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        val = m.group(1)
        occupied_spans.append(span)
        raw_hits.append((span[0], "email", val, "UPN", val.lower()))

    # 3. GUIDs
    for m in _GUID_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        val = m.group(1).lower()
        occupied_spans.append(span)
        raw_hits.append((span[0], "guid", val, "GUID", val))

    # 4. IPv4 addresses
    for m in _IPV4_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        ip_str = m.group(1)
        prefix_char = text[span[0] - 1] if span[0] > 0 else ""
        if prefix_char.lower() == "v":
            continue
        try:
            addr = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if ip_str == "0.0.0.0" or _is_subnet_mask(addr):
            continue
        if addr.is_loopback:
            badge = "Loopback"
        elif addr.is_private or addr.is_link_local:
            badge = "Private IP"
        else:
            badge = "Public IP"
        occupied_spans.append(span)
        raw_hits.append((span[0], "ipv4", ip_str, badge, ip_str))

    # 5. Windows Event IDs
    for m in _EVENT_ID_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        ev_id = m.group(1).lstrip("0") or "0"
        raw_hits.append((m.start(), "event_id", ev_id, "Event ID", ev_id))

    # 6. Error Codes (AADSTS + 32-bit hex)
    for m in _AADSTS_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        code = m.group(1).upper()
        occupied_spans.append(span)
        raw_hits.append((span[0], "error_code", code, "AADSTS", code))

    for m in _HEX_ERROR_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        code = "0x" + m.group(1)[2:].upper()
        occupied_spans.append(span)
        raw_hits.append((span[0], "error_code", code, "Hex Error", code.lower()))

    # 7. Conservative Hostnames / FQDNs (outside URL/email/IP spans)
    for m in _HOSTNAME_RE.finditer(text):
        span = m.span(1)
        if _overlaps(span, occupied_spans):
            continue
        host = m.group(1)
        lower = host.lower()
        if lower in _IGNORED_HOSTNAME_EXACT:
            continue
        labels = lower.split(".")
        if len(labels) < 2:
            continue
        tld = labels[-1]
        if tld.isdigit() or len(tld) < 2:
            continue
        if tld in _IGNORED_EXTENSIONS:
            continue
        if all(lbl.isdigit() for lbl in labels):
            continue
        # Reject PowerShell/dotNet type-like names starting with uppercase method calls
        if host.startswith(("Microsoft.", "System.", "Windows.")):
            continue
        occupied_spans.append(span)
        raw_hits.append((span[0], "hostname", host, "Hostname", lower))

    # Sort by first appearance in text, then deduplicate while counting occurrences.
    raw_hits.sort(key=lambda item: item[0])
    seen: dict[tuple[EntityKind, str], tuple[str, str, int]] = {}
    order: list[tuple[EntityKind, str]] = []
    for _pos, kind, value, badge, norm_key in raw_hits:
        dedup_key = (kind, norm_key)
        if dedup_key not in seen:
            seen[dedup_key] = (value, badge, 1)
            order.append(dedup_key)
        else:
            first_val, first_badge, prev_count = seen[dedup_key]
            seen[dedup_key] = (first_val, first_badge, prev_count + 1)

    return tuple(
        ExtractedEntity(
            kind=key[0],
            value=seen[key][0],
            badge=seen[key][1],
            count=seen[key][2],
        )
        for key in order
    )


def format_entities_for_copy(
    entities: Sequence[ExtractedEntity],
    *,
    as_powershell_array: bool = False,
) -> str:
    """Format extracted entities as newline-separated text or a PowerShell 5.1 @(...) array."""
    if not entities:
        return "@()" if as_powershell_array else ""
    if not as_powershell_array:
        return "\n".join(e.value for e in entities)
    escaped = ["'" + e.value.replace("'", "''") + "'" for e in entities]
    return "@(" + ", ".join(escaped) + ")"


def score_script_param_match(
    entity: ExtractedEntity,
    param: ScriptParamCandidate,
) -> int | None:
    """Return compatibility score (higher is better), or None when incompatible."""
    ptype = param.param_type
    if ptype == "bool":
        return None

    name_lower = param.name.lower()

    if ptype == "int":
        if entity.kind != "event_id":
            return None
        try:
            int_val = int(entity.value)
        except ValueError:
            return None
        if param.min_val is not None and int_val < param.min_val:
            return None
        if param.max_val is not None and int_val > param.max_val:
            return None
        if any(tok in name_lower for tok in ("event", "eventid")):
            return 100
        if "id" in name_lower:
            return 80
        return 35

    # string parameter scoring
    kind = entity.kind
    if kind == "email":
        if any(tok in name_lower for tok in ("userprincipalname", "upn", "email", "mail")):
            return 100
        if any(tok in name_lower for tok in ("user", "mailbox", "identity", "account")):
            return 85
        return 10

    if kind in ("ipv4", "hostname"):
        if any(
            tok in name_lower
            for tok in ("computer", "host", "target", "server", "ip", "address")
        ):
            return 100
        if any(tok in name_lower for tok in ("domain", "dc", "node", "endpoint")):
            return 80
        return 10

    if kind == "guid":
        if any(tok in name_lower for tok in ("guid", "tenant", "object", "app", "group")):
            return 100
        if "id" in name_lower:
            return 80
        return 10

    if kind == "event_id":
        if any(tok in name_lower for tok in ("event", "eventid")):
            return 90
        if any(tok in name_lower for tok in ("id", "log")):
            return 70
        return 10

    if kind == "url":
        if any(tok in name_lower for tok in ("url", "uri", "endpoint", "site")):
            return 100
        return 10

    if kind == "error_code":
        if any(tok in name_lower for tok in ("error", "code", "filter", "query", "search", "pattern")):
            return 95
        return 10

    return 10


def rank_matching_script_params(
    entity: ExtractedEntity,
    params: Sequence[ScriptParamCandidate],
) -> list[ScriptParamCandidate]:
    """Filter compatible script params and return them ranked best-first."""
    scored: list[tuple[int, int, ScriptParamCandidate]] = []
    for idx, param in enumerate(params):
        score = score_script_param_match(entity, param)
        if score is not None:
            scored.append((-score, idx, param))
    scored.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in scored]
