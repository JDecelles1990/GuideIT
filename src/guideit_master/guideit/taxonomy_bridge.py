"""Decoupled Taxonomy Bridge exporter (guideit.taxonomy.v1) and deep-link resolvers."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from guideit_master.guideit.taxonomy import (
    DomainSpec,
    TaxonomyConfig,
    load_taxonomy,
    normalize_text,
)
from guideit_master.guideit.validator import load_playbook_file
from guideit_master.paths import (
    get_bundle_dir,
    get_taxonomy_bridge_path,
    get_taxonomy_dir,
    is_frozen,
    resolve_effective_playbooks,
)

logger = logging.getLogger(__name__)

TAXONOMY_BRIDGE_SCHEMA = "guideit.taxonomy.v1"
TAXONOMY_BRIDGE_APP = "GuideIT Master"
MAX_KEYWORDS_PER_SUBJECT = 40

MACOS_DOMAIN_ID = "07_macOS_Mobile_MDM"
MACOS_GENERAL_SUBJECT_ID = "07_macOS_Mobile_MDM::macos"
MACOS_CORE_KEYWORDS: tuple[str, ...] = (
    "macos",
    "macbook",
    "imac",
    "apple silicon",
    "finder",
    "keychain",
    "gatekeeper",
    "filevault",
    "dmg",
    "homebrew",
    "trousseau",
    "mac os",
)

_SHORT_DOMAIN_LABELS: dict[str, str] = {
    "01_Identity_AD_Entra": "Identity",
    "02_M365_Email_Collab": "M365",
    "03_Windows_Endpoints": "Windows",
    "04_Network_VPN_VoIP": "Network",
    "05_Printers_Devices": "Printers",
    "06_Security_Access": "Security",
    "07_macOS_Mobile_MDM": "MDM",
    "08_Servers_Cloud_Infra": "Infra",
    "09_Apps_LOB": "Apps",
}

_PILL_LABELS: dict[tuple[str, str], str] = {
    ("01_Identity_AD_Entra", "lockout_mfa_recovery"): "Identity › Lockout / MFA / Recovery",
    ("01_Identity_AD_Entra", "ad_gpo_hybrid_sync"): "Identity › AD / GPO / Hybrid Sync",
    ("01_Identity_AD_Entra", "entra_apps_conditional_access"): "Identity › Entra Apps / Geo / CA",
    ("02_M365_Email_Collab", "email_exchange_mailflow"): "M365 › Outlook / Exchange / Mail Flow",
    ("02_M365_Email_Collab", "docs_onedrive_teams"): "M365 › Docs / OneDrive / Teams",
    ("03_Windows_Endpoints", "updates_win11_licensing"): "Windows › Updates / Win11 / Licensing",
    ("03_Windows_Endpoints", "boot_bitlocker_bsod"): "Windows › BitLocker / BSOD / Perf",
    ("03_Windows_Endpoints", "profiles_audio_av"): "Windows › Profiles / Audio / Webcam",
    ("04_Network_VPN_VoIP", "dns_dhcp_wifi_voip"): "Network › DNS / DHCP / Wi-Fi / VoIP",
    ("04_Network_VPN_VoIP", "smb_vpn_tunnels"): "Network › SMB Drives / IPsec VPN",
    ("04_Network_VPN_VoIP", "ethernet_proxy_filtering"): "Network › Ethernet / VLAN / Proxy",
    ("05_Printers_Devices", "printers_spooler_scan"): "Printers › Spooler / Scan-to-Email",
    ("05_Printers_Devices", "bluetooth_docks_displays"): "Printers › Bluetooth / Docks / Displays",
    ("05_Printers_Devices", "printer_setup_scanners"): "Printers › Setup / Trays / Scanners",
    ("06_Security_Access", "bec_defender_threats"): "Security › BEC / Defender ASR",
    ("06_Security_Access", "tls_certs_purview_dlp"): "Security › TLS Certs / Purview DLP",
    ("06_Security_Access", "phishing_ir_containment"): "Security › Phishing / Risky Sign-In",
    ("07_macOS_Mobile_MDM", "intune_autopilot_mdm"): "MDM › Intune / Autopilot / Compliance",
    ("07_macOS_Mobile_MDM", "macos_basics_apps_shares"): "MDM › macOS Basics / Keychain / SMB",
    ("07_macOS_Mobile_MDM", "macos_disk_recovery"): "MDM › macOS Disk Full / Recovery",
    ("08_Servers_Cloud_Infra", "windows_server_sql"): "Infra › Windows Server / RDP / SQL",
    ("08_Servers_Cloud_Infra", "linux_os_networking"): "Infra › Linux Services / Net / SSH",
    ("08_Servers_Cloud_Infra", "datacenter_hardware_boot"): "Infra › Data Center / IPMI / RAID",
    ("08_Servers_Cloud_Infra", "cloud_azure_gcp_docker"): "Infra › Azure / GCP / Containers",
    ("09_Apps_LOB", "office_pdf_adobe"): "Apps › Office Add-ins / PDF / Adobe",
    ("09_Apps_LOB", "browsers_sso_dev_tools"): "Apps › Browsers / LOB SSO / Dev Tools",
    ("09_Apps_LOB", "accounting_lob_runtimes"): "Apps › Accounting / LOB / Runtimes",
}

_BRIDGE_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "and",
        "au",
        "aux",
        "avec",
        "by",
        "dans",
        "de",
        "des",
        "du",
        "en",
        "et",
        "for",
        "in",
        "la",
        "le",
        "les",
        "ne",
        "of",
        "on",
        "or",
        "ou",
        "par",
        "pas",
        "pour",
        "sur",
        "the",
        "to",
        "un",
        "une",
        "with",
    }
)

_VOLP_TYPO_RE = re.compile(r"\bvolp\b", re.IGNORECASE)
_WIFI_HYPHEN_RE = re.compile(r"\bwi-fi\b", re.IGNORECASE)
_SLUG_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_LABEL_SPLIT_RE = re.compile(r"[,/&()]+|\s+")
_EMAIL_RE = re.compile(r"\S+@\S+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_GUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class _PlaybookSummary:
    id: str
    domain: str
    subcategory: str
    title: str
    tags: tuple[str, ...]
    keywords_en: tuple[str, ...]
    keywords_fr: tuple[str, ...]
    os: tuple[str, ...]


def normalize_taxonomy_label(text: str) -> str:
    """Fix known casing/typo variants (VolP -> VoIP) and normalize whitespace."""
    cleaned = _VOLP_TYPO_RE.sub("VoIP", text or "")
    return " ".join(cleaned.split())


def slugify_subject_label(label: str) -> str:
    """Build deterministic lowercase ASCII hyphen slug for a subject label."""
    fixed = normalize_taxonomy_label(label)
    decomposed = unicodedata.normalize("NFKD", fixed)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    ascii_text = _WIFI_HYPHEN_RE.sub("wifi", ascii_text)
    slug = _SLUG_NON_ALNUM_RE.sub("-", ascii_text).strip("-")
    return slug


def format_pill_label(domain_id: str, subcat_id: str, subject_label: str) -> str:
    """Return a concise UI pill label ('<Short Domain> › <Short Subject>', <= 42 chars)."""
    curated = _PILL_LABELS.get((domain_id, subcat_id))
    if curated:
        return normalize_taxonomy_label(curated)

    short_domain = _SHORT_DOMAIN_LABELS.get(
        domain_id,
        domain_id.split("_", 1)[1].split("_", 1)[0] if "_" in domain_id else domain_id,
    )
    cleaned_subj = normalize_taxonomy_label(subject_label)
    cleaned_subj = cleaned_subj.replace(", ", " / ").replace(" & ", " / ")
    pill = f"{short_domain} › {cleaned_subj}"
    if len(pill) <= 42:
        return pill
    return pill[:41].rstrip(" /›-") + "…"


def _safe_json_str_tuple(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(str(item) for item in parsed if str(item).strip())


def _load_playbook_records(
    root_dir: Path,
    db_path: Path | None = None,
    *,
    user_playbooks_dir: Path | None = None,
) -> list[_PlaybookSummary]:
    """Load playbook summaries from SQLite when available, else directly from Markdown."""
    if db_path is not None and db_path.is_file():
        try:
            with closing(sqlite3.connect(str(db_path))) as conn:
                conn.row_factory = sqlite3.Row
                cols = {
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(playbooks)").fetchall()
                }
                if cols:
                    subcat_col = "subcategory" if "subcategory" in cols else "'' AS subcategory"
                    os_col = "os_json" if "os_json" in cols else "'[]' AS os_json"
                    rows = conn.execute(
                        f"""
                        SELECT id, domain, {subcat_col}, title,
                               tags_json, keywords_en_json, keywords_fr_json, {os_col}
                        FROM playbooks
                        ORDER BY id ASC
                        """
                    ).fetchall()
                    return [
                        _PlaybookSummary(
                            id=str(row["id"]),
                            domain=str(row["domain"]),
                            subcategory=str(row["subcategory"] or ""),
                            title=str(row["title"] or ""),
                            tags=_safe_json_str_tuple(row["tags_json"]),
                            keywords_en=_safe_json_str_tuple(row["keywords_en_json"]),
                            keywords_fr=_safe_json_str_tuple(row["keywords_fr_json"]),
                            os=_safe_json_str_tuple(row["os_json"]),
                        )
                        for row in rows
                    ]
        except sqlite3.DatabaseError as exc:
            logger.warning("Falling back to Markdown scan; could not read %s: %s", db_path, exc)

    entries = resolve_effective_playbooks(root_dir, user_playbooks_dir=user_playbooks_dir)
    records: list[_PlaybookSummary] = []
    for entry in entries:
        pb = load_playbook_file(
            root_dir,
            entry.full_path,
            rel_path_override=entry.rel_path,
            source=entry.source,
            is_override=entry.is_override,
        )
        records.append(
            _PlaybookSummary(
                id=pb.id,
                domain=pb.domain,
                subcategory=pb.subcategory,
                title=pb.title,
                tags=tuple(pb.tags),
                keywords_en=tuple(pb.keywords_en),
                keywords_fr=tuple(pb.keywords_fr),
                os=tuple(pb.os),
            )
        )
    records.sort(key=lambda item: item.id)
    return records


def _is_pii_like_keyword(term: str) -> bool:
    if _EMAIL_RE.search(term) or _IPV4_RE.search(term) or _GUID_RE.search(term):
        return True
    return False


def _clean_keyword(raw: str) -> str:
    cleaned = normalize_taxonomy_label(raw).lower()
    cleaned = cleaned.strip(" \t\r\n,.;:!?\"'`()[]{}<>•—–")
    cleaned = cleaned.replace("_", " ")
    cleaned = " ".join(cleaned.split())
    if not cleaned or len(cleaned) < 2:
        return ""
    if cleaned in _BRIDGE_STOPWORDS:
        return ""
    if _is_pii_like_keyword(cleaned):
        return ""
    return cleaned


def _derive_subject_keywords(
    domain_id: str,
    subject_label: str,
    playbooks: list[_PlaybookSummary],
    taxonomy: TaxonomyConfig,
    *,
    seed_terms: tuple[str, ...] = (),
    max_keywords: int = MAX_KEYWORDS_PER_SUBJECT,
) -> list[str]:
    """Derive normalized, deduplicated EN/FR keywords capped at max_keywords."""
    keywords: list[str] = []
    seen_exact: set[str] = set()

    def _add(raw_term: str) -> None:
        if len(keywords) >= max_keywords:
            return
        cleaned = _clean_keyword(raw_term)
        if not cleaned or cleaned in seen_exact:
            return
        seen_exact.add(cleaned)
        keywords.append(cleaned)

    # 1. Explicit seed terms (e.g., core macOS vocabulary)
    for term in seed_terms:
        _add(term)

    # 2. Meaningful tokens from the subject label
    for tok in _LABEL_SPLIT_RE.split(normalize_taxonomy_label(subject_label)):
        _add(tok)

    # 3. Playbook frontmatter tags & EN/FR keywords
    subject_tags: set[str] = set()
    for pb in playbooks:
        for tag in pb.tags:
            subject_tags.add(tag)
            _add(tag.replace("_", " "))
        for kw in pb.keywords_en:
            _add(kw)
        for kw in pb.keywords_fr:
            _add(kw)

    # 4. Matching EN/FR synonym expansions from taxonomy/keyword_map.json
    if subject_tags:
        for entry in taxonomy.keyword_entries:
            if entry.domains and domain_id not in entry.domains:
                continue
            if not (set(entry.tags) & subject_tags):
                continue
            for phrase in entry.phrases:
                _add(phrase)

    return keywords


def _is_macos_domain07_playbook(
    pb: _PlaybookSummary,
    subcat_labels: dict[str, str],
) -> bool:
    """Return True for Domain 07 playbooks belonging to the macOS general tag."""
    if pb.domain != MACOS_DOMAIN_ID:
        return False
    sub_id_lower = pb.subcategory.lower()
    sub_label_lower = subcat_labels.get(pb.subcategory, "").lower()
    if "macos" in sub_id_lower or "macos" in sub_label_lower:
        return True
    if not pb.subcategory:
        haystack = normalize_text(
            " ".join((pb.title, *pb.tags, *pb.keywords_en, *pb.keywords_fr, *pb.os))
        )
        return any(token in haystack for token in ("macos", "mac os", "macbook", "imac"))
    return False


def _domain_sort_key(spec: DomainSpec) -> tuple[int, str]:
    code = spec.folder.split("_", 1)[0]
    try:
        return (int(code), spec.folder)
    except ValueError:
        return (999, spec.folder)


def build_taxonomy_bridge_payload(
    root_dir: Path | None = None,
    db_path: Path | None = None,
    *,
    user_playbooks_dir: Path | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Assemble the complete guideit.taxonomy.v1 JSON payload."""
    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    taxonomy = load_taxonomy(resolved_root)
    playbooks = _load_playbook_records(
        resolved_root,
        db_path=db_path,
        user_playbooks_dir=user_playbooks_dir,
    )

    by_domain: dict[str, list[_PlaybookSummary]] = {}
    by_dom_sub: dict[tuple[str, str], list[_PlaybookSummary]] = {}
    for pb in playbooks:
        by_domain.setdefault(pb.domain, []).append(pb)
        if pb.subcategory:
            by_dom_sub.setdefault((pb.domain, pb.subcategory), []).append(pb)

    domains_payload: list[dict[str, Any]] = []
    for spec in sorted(taxonomy.domains_by_folder.values(), key=_domain_sort_key):
        domain_id = spec.folder
        domain_code = domain_id.split("_", 1)[0]
        domain_label = normalize_taxonomy_label(spec.subject)
        domain_pbs = by_domain.get(domain_id, [])

        subcat_labels: dict[str, str] = {
            sub.id: normalize_taxonomy_label(sub.label) for sub in spec.subcategories
        }

        subjects_payload: list[dict[str, Any]] = []

        if domain_id == MACOS_DOMAIN_ID:
            macos_pbs = [
                pb for pb in domain_pbs if _is_macos_domain07_playbook(pb, subcat_labels)
            ]
            subjects_payload.append(
                {
                    "id": MACOS_GENERAL_SUBJECT_ID,
                    "label": "macOS",
                    "pill_label": "macOS",
                    "playbook_count": len(macos_pbs),
                    "is_general_tag": True,
                    "keywords": _derive_subject_keywords(
                        domain_id,
                        "macOS",
                        macos_pbs,
                        taxonomy,
                        seed_terms=MACOS_CORE_KEYWORDS,
                    ),
                }
            )

        known_sub_ids: list[str] = [sub.id for sub in spec.subcategories]
        for pb in domain_pbs:
            if pb.subcategory and pb.subcategory not in known_sub_ids:
                known_sub_ids.append(pb.subcategory)
                subcat_labels[pb.subcategory] = normalize_taxonomy_label(
                    pb.subcategory.replace("_", " ").title()
                )

        for sub_id in known_sub_ids:
            label = subcat_labels[sub_id]
            sub_pbs = by_dom_sub.get((domain_id, sub_id), [])
            subjects_payload.append(
                {
                    "id": f"{domain_id}::{slugify_subject_label(label)}",
                    "label": label,
                    "pill_label": format_pill_label(domain_id, sub_id, label),
                    "playbook_count": len(sub_pbs),
                    "is_general_tag": False,
                    "keywords": _derive_subject_keywords(
                        domain_id,
                        label,
                        sub_pbs,
                        taxonomy,
                    ),
                }
            )

        domains_payload.append(
            {
                "id": domain_id,
                "code": domain_code,
                "label": domain_label,
                "playbook_count": len(domain_pbs),
                "subjects": subjects_payload,
            }
        )

    timestamp = generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "schema": TAXONOMY_BRIDGE_SCHEMA,
        "app": TAXONOMY_BRIDGE_APP,
        "generated_at": timestamp,
        "domains": domains_payload,
    }


def export_taxonomy_bridge_json(
    output_path: Path | None = None,
    *,
    root_dir: Path | None = None,
    db_path: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> Path:
    """Atomically write guideit.taxonomy.v1 JSON to output_path (default user_data/bridge/)."""
    target = output_path.resolve() if output_path is not None else get_taxonomy_bridge_path()
    if is_frozen():
        bundle_root = get_bundle_dir()
        if target.is_relative_to(bundle_root):
            raise ValueError(
                f"Refusing to write taxonomy bridge inside read-only bundle dir: {target}"
            )

    payload = build_taxonomy_bridge_payload(
        root_dir=root_dir,
        db_path=db_path,
        user_playbooks_dir=user_playbooks_dir,
    )

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    if tmp_path.exists():
        tmp_path.unlink()

    try:
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
        tmp_path.write_text(serialized, encoding="utf-8")
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise

    return target


def is_taxonomy_bridge_stale(
    output_path: Path,
    *,
    db_path: Path | None = None,
    root_dir: Path | None = None,
) -> bool:
    """Return True when taxonomy_export.json is missing, invalid, or older than inputs."""
    if not output_path.is_file():
        return True

    try:
        data = json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True

    if not isinstance(data, dict) or data.get("schema") != TAXONOMY_BRIDGE_SCHEMA:
        return True
    domains = data.get("domains")
    if not isinstance(domains, list) or not domains:
        return True

    try:
        export_mtime = output_path.stat().st_mtime
    except OSError:
        return True

    resolved_root = (root_dir if root_dir is not None else get_bundle_dir()).resolve()
    tax_dir = get_taxonomy_dir(resolved_root)
    for tax_file in (tax_dir / "domains.json", tax_dir / "keyword_map.json"):
        if tax_file.is_file():
            try:
                if tax_file.stat().st_mtime > export_mtime:
                    return True
            except OSError:
                return True

    if db_path is not None and db_path.is_file():
        try:
            if db_path.stat().st_mtime > export_mtime:
                return True
            with closing(sqlite3.connect(str(db_path))) as conn:
                row = conn.execute("SELECT COUNT(*) FROM playbooks").fetchone()
            db_count = int(row[0]) if row else 0
            exported_count = sum(
                int(dom.get("playbook_count", 0))
                for dom in domains
                if isinstance(dom, dict)
            )
            if exported_count != db_count:
                return True
        except (OSError, sqlite3.DatabaseError, TypeError, ValueError):
            return True

    return False


def ensure_taxonomy_bridge_current(
    output_path: Path | None = None,
    *,
    root_dir: Path | None = None,
    db_path: Path | None = None,
    user_playbooks_dir: Path | None = None,
) -> Path | None:
    """Refresh taxonomy_export.json if missing or stale; never raise to block startup."""
    try:
        target = (
            output_path.resolve() if output_path is not None else get_taxonomy_bridge_path()
        )
        if not is_taxonomy_bridge_stale(target, db_path=db_path, root_dir=root_dir):
            return target
        return export_taxonomy_bridge_json(
            output_path=target,
            root_dir=root_dir,
            db_path=db_path,
            user_playbooks_dir=user_playbooks_dir,
        )
    except Exception as exc:
        logger.warning("Could not refresh taxonomy bridge export: %s", exc)
        return None


def sanitize_search_query(raw_query: str | None) -> str:
    """Trim UTF-8 search query and strip control characters while keeping accents."""
    if not raw_query:
        return ""
    chars: list[str] = []
    for ch in raw_query:
        if ch in ("\t", "\r", "\n"):
            chars.append(" ")
        elif unicodedata.category(ch) == "Cc":
            continue
        else:
            chars.append(ch)
    return " ".join("".join(chars).split())


def resolve_domain_deeplink(
    raw_value: str | None,
    taxonomy: TaxonomyConfig,
) -> tuple[str | None, str | None, str | None]:
    """Resolve CLI --domain into (domain_folder, subcategory_id, fallback_search).

    Accepts:
    - Full domain ID (e.g. ``07_macOS_Mobile_MDM``)
    - 2-digit domain code (e.g. ``07``)
    - Bridge subject ID (e.g. ``07_macOS_Mobile_MDM::macos`` or
      ``07_macOS_Mobile_MDM::intune-enrollment-autopilot-compliance``)
    """
    cleaned = sanitize_search_query(raw_value)
    if not cleaned:
        return None, None, None

    if "::" in cleaned:
        dom_part, subj_part = cleaned.split("::", 1)
        dom_part = dom_part.strip()
        subj_part = subj_part.strip()
    else:
        dom_part, subj_part = cleaned, ""

    matched_domain: str | None = None
    dom_lower = dom_part.lower()
    for folder in taxonomy.domains_by_folder:
        code = folder.split("_", 1)[0]
        if folder.lower() == dom_lower or code.lower() == dom_lower:
            matched_domain = folder
            break

    if matched_domain is None:
        return None, None, None

    if not subj_part:
        return matched_domain, None, None

    subj_norm = subj_part.lower()
    if matched_domain == MACOS_DOMAIN_ID and subj_norm == "macos":
        return MACOS_DOMAIN_ID, None, "macos"

    spec = taxonomy.domains_by_folder[matched_domain]
    subj_slug = slugify_subject_label(subj_part)
    for sub in spec.subcategories:
        if sub.id.lower() == subj_norm or slugify_subject_label(sub.label) == subj_slug:
            return matched_domain, sub.id, None

    return matched_domain, None, None
