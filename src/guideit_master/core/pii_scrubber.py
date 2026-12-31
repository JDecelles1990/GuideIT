"""Pure-Python multi-tenant PII scrubber for plain text and HTML ticket reports.

Zero PySide6 and zero SQLite imports so scrubbing stays strictly decoupled from
the presentation layer and aligns with GuideIT's strict validator allowlists.
"""

from __future__ import annotations

import html
import ipaddress
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Mapping

# Mirrors taxonomy/schema.json allowed_placeholder_email_domains
ALLOWED_PLACEHOLDER_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "contoso.com",
        "fabrikam.com",
        "contoso.onmicrosoft.com",
        "tenant.onmicrosoft.com",
        "domain.local",
        "corp.local",
    }
)

# Mirrors taxonomy/schema.json allowed_public_dns_ips
ALLOWED_PUBLIC_DNS_IPS: frozenset[str] = frozenset(
    {
        "1.1.1.1",
        "1.0.0.1",
        "8.8.8.8",
        "8.8.4.4",
        "9.9.9.9",
    }
)

# Always-safe non-routable / RFC 5737 documentation / multicast IPv4 networks
_ALWAYS_SAFE_IPV4_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)

# Private / link-local / CGNAT IPv4 networks (preserved by default for LAN triage)
_PRIVATE_IPV4_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])"
)
_IPV4_RE = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?!\d|\.\d)")
_GUID_RE = re.compile(
    r"\b([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})\b"
)
_USER_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z]:([\\/])Users\2)([^\\/:*?\"<>|\r\n]+)"
)
_SAFE_USER_FOLDERS: frozenset[str] = frozenset(
    {
        "<user>",
        "public",
        "default",
        "default user",
        "all users",
        "codexsandboxoffline",
    }
)

_PEM_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----(?:[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----)?"
)
_JWT_RE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)
_BEARER_RE = re.compile(r"\b(Bearer\s+)([A-Za-z0-9._~+/=-]{16,})")
_AZURE_SAS_SIG_RE = re.compile(r"([?&]sig=)([A-Za-z0-9%+/=_-]{12,})", re.IGNORECASE)
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_GITHUB_TOKEN_RE = re.compile(r"\bghp_[A-Za-z0-9]{20,}\b")
_SLACK_TOKEN_RE = re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")
_SECRET_ASSIGN_RE = re.compile(
    r"((?:api[_-]?key|client[_-]?secret|access[_-]?token|auth[_-]?token|refresh[_-]?token|secret[_-]?key|password|passwd|pwd)\s*[:=]\s*[\"']?)([^\s\"'&,;<>]{6,})([\"']?)",
    re.IGNORECASE,
)

# Phone patterns avoiding dates (YYYY-MM-DD), GUIDs, Event IDs, and IPv4 addresses.
_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9+\-(])("
    r"\+?1[-.\s]\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}"
    r"|\(\d{3}\)[-.\s]?\d{3}[-.\s]\d{4}"
    r"|\d{3}[-.]\d{3}[-.]\d{4}"
    r"|\+\d{1,3}[-.\s](?:\(\d{1,4}\)|\d{1,4})(?:[-.\s]\d{2,4}){2,4}"
    r")(?![A-Za-z0-9\-])"
)

_ALREADY_REDACTED_MARKERS = (
    "[REDACTED",
    "<REDACTED",
    "***",
)


@dataclass(frozen=True, slots=True)
class PiiScrubOptions:
    """Configuration controlling which PII classes are masked and placeholder format."""

    scrub_emails: bool = True
    scrub_public_ips: bool = True
    scrub_private_ips: bool = False
    scrub_guids: bool = True
    scrub_secrets: bool = True
    scrub_phones: bool = True
    scrub_user_paths: bool = True
    extra_terms: tuple[str, ...] = ()
    use_doc_placeholders: bool = False


@dataclass(frozen=True, slots=True)
class PiiScrubResult:
    """Output text and per-category redaction counts from a scrubbing pass."""

    text: str
    counts: dict[str, int]
    total_redactions: int


def _is_subnet_mask(ip: ipaddress.IPv4Address) -> bool:
    val = int(ip)
    if val == 0:
        return True
    inverted = (~val) & 0xFFFFFFFF
    return (inverted & (inverted + 1)) == 0


def _is_allowed_email(email: str) -> bool:
    domain = email.rsplit("@", 1)[1].lower()
    return any(
        domain == allowed or domain.endswith("." + allowed)
        for allowed in ALLOWED_PLACEHOLDER_EMAIL_DOMAINS
    )


def _is_placeholder_guid(guid: str) -> bool:
    hex_chars = guid.replace("-", "").lower()
    return len(set(hex_chars)) == 1


def _is_already_redacted(token: str) -> bool:
    upper = token.upper()
    return any(marker in upper for marker in _ALREADY_REDACTED_MARKERS)


def _placeholders(use_doc: bool) -> dict[str, str]:
    if use_doc:
        return {
            "email": "user@contoso.com",
            "ip": "203.0.113.10",
            "guid": "00000000-0000-0000-0000-000000000000",
            "secret": "<REDACTED_SECRET>",
            "phone": "<REDACTED_PHONE>",
            "custom": "<REDACTED>",
        }
    return {
        "email": "[REDACTED_EMAIL]",
        "ip": "[REDACTED_IP]",
        "guid": "[REDACTED_GUID]",
        "secret": "[REDACTED_SECRET]",
        "phone": "[REDACTED_PHONE]",
        "custom": "[REDACTED]",
    }


def _bump(counts: dict[str, int], key: str, delta: int = 1) -> None:
    if delta > 0:
        counts[key] = counts.get(key, 0) + delta


def scrub_plain_text(
    text: str,
    options: PiiScrubOptions | None = None,
) -> PiiScrubResult:
    """Scrub PII from plain text idempotently without mutating safe placeholders."""
    if not text:
        return PiiScrubResult(text="", counts={}, total_redactions=0)

    opts = options if options is not None else PiiScrubOptions()
    tokens = _placeholders(opts.use_doc_placeholders)
    counts: dict[str, int] = {}
    out = text

    # 1. Secrets first so embedded tokens/keys aren't partially mangled by other passes.
    if opts.scrub_secrets:
        secret_token = tokens["secret"]

        def _repl_secret_whole(_m: re.Match[str]) -> str:
            _bump(counts, "secrets")
            return secret_token

        out = _PEM_PRIVATE_KEY_RE.sub(_repl_secret_whole, out)
        out = _JWT_RE.sub(_repl_secret_whole, out)
        out = _AWS_KEY_RE.sub(_repl_secret_whole, out)
        out = _GITHUB_TOKEN_RE.sub(_repl_secret_whole, out)
        out = _SLACK_TOKEN_RE.sub(_repl_secret_whole, out)

        def _repl_bearer(m: re.Match[str]) -> str:
            val = m.group(2)
            if _is_already_redacted(val):
                return m.group(0)
            _bump(counts, "secrets")
            return f"{m.group(1)}{secret_token}"

        out = _BEARER_RE.sub(_repl_bearer, out)

        def _repl_sas(m: re.Match[str]) -> str:
            val = m.group(2)
            if _is_already_redacted(val):
                return m.group(0)
            _bump(counts, "secrets")
            return f"{m.group(1)}{secret_token}"

        out = _AZURE_SAS_SIG_RE.sub(_repl_sas, out)

        def _repl_assign(m: re.Match[str]) -> str:
            prefix, val, suffix = m.group(1), m.group(2), m.group(3)
            if _is_already_redacted(val):
                return m.group(0)
            if val.startswith("<") and val.endswith(">"):
                return m.group(0)
            _bump(counts, "secrets")
            return f"{prefix}{secret_token}{suffix}"

        out = _SECRET_ASSIGN_RE.sub(_repl_assign, out)

    # 2. Emails / UPNs
    if opts.scrub_emails:
        email_token = tokens["email"]

        def _repl_email(m: re.Match[str]) -> str:
            email = m.group(1)
            if _is_allowed_email(email):
                return m.group(0)
            _bump(counts, "emails")
            return email_token

        out = _EMAIL_RE.sub(_repl_email, out)

    # 3. GUIDs (before phones so UUID digits are never treated as phone segments)
    if opts.scrub_guids:
        guid_token = tokens["guid"]

        def _repl_guid(m: re.Match[str]) -> str:
            guid = m.group(1)
            if _is_placeholder_guid(guid):
                return m.group(0)
            _bump(counts, "guids")
            return guid_token

        out = _GUID_RE.sub(_repl_guid, out)

    # 4. IPv4 addresses (distinguishing public vs private via ipaddress)
    if opts.scrub_public_ips or opts.scrub_private_ips:
        ip_token = tokens["ip"]

        def _repl_ip(m: re.Match[str]) -> str:
            ip_str = m.group(1)
            prefix_char = m.string[m.start(1) - 1] if m.start(1) > 0 else ""
            if prefix_char.lower() == "v":
                return m.group(0)
            if ip_str in ALLOWED_PUBLIC_DNS_IPS:
                return m.group(0)
            try:
                addr = ipaddress.IPv4Address(ip_str)
            except ValueError:
                return m.group(0)
            if _is_subnet_mask(addr):
                return m.group(0)
            if any(addr in net for net in _ALWAYS_SAFE_IPV4_NETWORKS):
                return m.group(0)
            is_private = any(addr in net for net in _PRIVATE_IPV4_NETWORKS)
            if is_private:
                if not opts.scrub_private_ips:
                    return m.group(0)
            else:
                if not opts.scrub_public_ips:
                    return m.group(0)
            _bump(counts, "ips")
            return ip_token

        out = _IPV4_RE.sub(_repl_ip, out)

    # 5. Windows user profile paths (C:\Users\<username>)
    if opts.scrub_user_paths:

        def _repl_user_path(m: re.Match[str]) -> str:
            prefix, username = m.group(1), m.group(3)
            if username.strip().lower() in _SAFE_USER_FOLDERS:
                return m.group(0)
            _bump(counts, "user_paths")
            return f"{prefix}<USER>"

        out = _USER_PATH_RE.sub(_repl_user_path, out)

    # 6. Phone numbers
    if opts.scrub_phones:
        phone_token = tokens["phone"]

        def _repl_phone(m: re.Match[str]) -> str:
            raw = m.group(1)
            digits_only = re.sub(r"\D", "", raw)
            if len(digits_only) < 10 or len(digits_only) > 15:
                return m.group(0)
            _bump(counts, "phones")
            return phone_token

        out = _PHONE_RE.sub(_repl_phone, out)

    # 7. Optional ad-hoc extra terms (client/tenant/domain names)
    if opts.extra_terms:
        custom_token = tokens["custom"]
        cleaned_terms = sorted(
            {t.strip() for t in opts.extra_terms if t and t.strip()},
            key=len,
            reverse=True,
        )
        for term in cleaned_terms:
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            out, replaced = pattern.subn(custom_token, out)
            _bump(counts, "custom", replaced)

    clean_counts = {k: v for k, v in counts.items() if v > 0}
    total = sum(clean_counts.values())
    return PiiScrubResult(text=out, counts=clean_counts, total_redactions=total)


class _HtmlTextNodeScrubber(HTMLParser):
    """HTMLParser that scrubs only visible text nodes, leaving tags/attrs/CSS untouched."""

    def __init__(self, options: PiiScrubOptions) -> None:
        super().__init__(convert_charrefs=True)
        self._options = options
        self._parts: list[str] = []
        self._text_buffer: list[str] = []
        self._skip_depth: int = 0
        self.counts: dict[str, int] = {}

    def _flush_text(self) -> None:
        if not self._text_buffer:
            return
        raw_text = "".join(self._text_buffer)
        self._text_buffer.clear()
        if self._skip_depth > 0:
            self._parts.append(raw_text)
            return
        res = scrub_plain_text(raw_text, self._options)
        for key, val in res.counts.items():
            _bump(self.counts, key, val)
        self._parts.append(html.escape(res.text, quote=False))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_text()
        raw_tag = self.get_starttag_text()
        self._parts.append(raw_tag if raw_tag is not None else f"<{tag}>")
        if tag.lower() in ("style", "script"):
            self._skip_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._flush_text()
        raw_tag = self.get_starttag_text()
        self._parts.append(raw_tag if raw_tag is not None else f"<{tag}/>")

    def handle_endtag(self, tag: str) -> None:
        self._flush_text()
        if tag.lower() in ("style", "script") and self._skip_depth > 0:
            self._skip_depth -= 1
        self._parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self._text_buffer.append(data)

    def handle_comment(self, data: str) -> None:
        self._flush_text()
        self._parts.append(f"<!--{data}-->")

    def handle_decl(self, decl: str) -> None:
        self._flush_text()
        self._parts.append(f"<!{decl}>")

    def handle_pi(self, data: str) -> None:
        self._flush_text()
        self._parts.append(f"<?{data}>")

    def unknown_decl(self, data: str) -> None:
        self._flush_text()
        self._parts.append(f"<![{data}]>")

    def get_result(self) -> PiiScrubResult:
        self._flush_text()
        clean_counts = {k: v for k, v in self.counts.items() if v > 0}
        return PiiScrubResult(
            text="".join(self._parts),
            counts=clean_counts,
            total_redactions=sum(clean_counts.values()),
        )


def scrub_html_report(
    html_text: str,
    options: PiiScrubOptions | None = None,
) -> PiiScrubResult:
    """Scrub PII inside HTML text nodes only, preserving tags, attributes, and CSS/JS."""
    if not html_text:
        return PiiScrubResult(text="", counts={}, total_redactions=0)
    opts = options if options is not None else PiiScrubOptions()
    parser = _HtmlTextNodeScrubber(opts)
    parser.feed(html_text)
    parser.close()
    return parser.get_result()


_SUMMARY_LABELS: tuple[tuple[str, str, str], ...] = (
    ("emails", "email", "emails"),
    ("ips", "IP", "IPs"),
    ("guids", "GUID", "GUIDs"),
    ("secrets", "secret", "secrets"),
    ("phones", "phone", "phones"),
    ("user_paths", "user path", "user paths"),
    ("custom", "term", "terms"),
)


def format_scrub_summary(counts: Mapping[str, int]) -> str:
    """Format redaction counts as a concise toast string."""
    parts: list[str] = []
    for key, singular, plural in _SUMMARY_LABELS:
        n = int(counts.get(key, 0))
        if n > 0:
            parts.append(f"{n} {singular if n == 1 else plural}")
    for key, val in counts.items():
        if any(key == known for known, _, _ in _SUMMARY_LABELS):
            continue
        n = int(val)
        if n > 0:
            parts.append(f"{n} {key}")
    if not parts:
        return "No PII detected"
    return ", ".join(parts)
