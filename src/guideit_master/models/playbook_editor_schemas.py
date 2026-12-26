"""Pydantic v2 schemas for the GuideIT Playbook Editor and future Ollama integration."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DomainFolder = Literal[
    "01_Identity_AD_Entra",
    "02_M365_Email_Collab",
    "03_Windows_Endpoints",
    "04_Network_VPN_VoIP",
    "05_Printers_Devices",
    "06_Security_Access",
    "07_macOS_Mobile_MDM",
    "08_Servers_Cloud_Infra",
    "09_Apps_LOB",
]

DOMAIN_ID_PREFIX: dict[str, str] = {
    "01_Identity_AD_Entra": "id",
    "02_M365_Email_Collab": "m365",
    "03_Windows_Endpoints": "win",
    "04_Network_VPN_VoIP": "net",
    "05_Printers_Devices": "prt",
    "06_Security_Access": "sec",
    "07_macOS_Mobile_MDM": "mdm",
    "08_Servers_Cloud_Infra": "srv",
    "09_Apps_LOB": "app",
}

DOMAIN_SUBJECT_MAP: dict[str, str] = {
    "01_Identity_AD_Entra": "Identity / AD & Entra ID",
    "02_M365_Email_Collab": "Microsoft 365 / Email & Collaboration",
    "03_Windows_Endpoints": "Windows Endpoints",
    "04_Network_VPN_VoIP": "Network, VPN & VoIP",
    "05_Printers_Devices": "Printers & Peripherals",
    "06_Security_Access": "Security & Access",
    "07_macOS_Mobile_MDM": "macOS, Mobile & MDM",
    "08_Servers_Cloud_Infra": "Servers, Cloud & Infrastructure",
    "09_Apps_LOB": "Applications & LOB",
}

REQUIRED_SECTIONS: tuple[str, ...] = (
    "Fast Triage (Under 2 Minutes)",
    "Read-Only Diagnostics (L1-L2)",
    "Deep-Dive Investigation (L3)",
    "Remediation (Confirm Before Running)",
    "Verification & Post-Fix Checks",
)

OPTIONAL_SECTIONS: tuple[str, ...] = (
    "Cross-Subject Escalation & Pivot Links",
    "Useful Links & External Tools",
    "Client Update Snippets (EN / FR)",
)

CANONICAL_SECTIONS: tuple[str, ...] = REQUIRED_SECTIONS + OPTIONAL_SECTIONS
SectionKey = str

KNOWN_FRONTMATTER_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "domain",
        "subject",
        "subcategory",
        "title",
        "tier",
        "keywords_en",
        "keywords_fr",
        "error_codes",
        "tags",
        "os",
        "environment",
        "tools",
        "risk_level",
        "requires_admin",
        "last_verified",
        "related_ids",
        "linked_scripts",
    }
)


# --- 1. Form & Markdown Round-Trip State ---


class PlaybookFrontmatter(BaseModel):
    """Canonical YAML frontmatter model matching tools/validate_playbooks.py."""

    id: str = Field(..., pattern=r"^(id|m365|win|net|prt|sec|mdm|srv|app)-\d{3,}$")
    domain: DomainFolder
    subject: str = ""
    subcategory: str = ""
    title: str = Field(..., min_length=1, max_length=200)
    tier: Literal["L1", "L2", "L3"] = "L1"
    keywords_en: list[str] = Field(default_factory=list)
    keywords_fr: list[str] = Field(default_factory=list)
    error_codes: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    os: list[str] = Field(default_factory=lambda: ["windows"])
    environment: list[str] = Field(default_factory=lambda: ["local_endpoint"])
    tools: list[str] = Field(default_factory=lambda: ["PowerShell"])
    risk_level: Literal["low", "medium", "high"] = "low"
    requires_admin: bool = False
    last_verified: str = Field(default_factory=lambda: date.today().isoformat())
    related_ids: list[str] = Field(default_factory=list)
    linked_scripts: list[str] = Field(default_factory=list)
    extra_frontmatter: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _populate_subject(self) -> "PlaybookFrontmatter":
        if not self.subject.strip():
            self.subject = DOMAIN_SUBJECT_MAP[self.domain]
        return self


class PlaybookDraft(BaseModel):
    """Editable in-memory representation of a GuideIT Markdown playbook."""

    frontmatter: PlaybookFrontmatter
    sections: dict[str, str] = Field(default_factory=dict)
    extra_markdown: str = ""
    source_rel_path: str | None = None
    is_override: bool = False
    source: Literal["bundled", "user", "new"] = "new"


# --- 2. Compact Catalog Manifests Sent to Ollama (Pass 3) ---


class PlaybookManifestItem(BaseModel):
    id: str
    domain: str
    title: str
    tags: list[str] = Field(default_factory=list)
    scope: str = ""


class ScriptManifestItem(BaseModel):
    path: str
    risk: Literal["read_only", "remediation"]
    admin: bool
    params: list[str] = Field(default_factory=list)
    summary: str = ""


# --- 3. Strict Ollama JSON Output Schemas (Pass 3) ---


class PlaybookLinkSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    playbook_id: str = Field(..., description="Exact ID from the Playbook Manifest")
    target_section: str
    reason: str = Field(..., max_length=180)


class ScriptLinkSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    script_path: str = Field(
        ..., description="Exact NN_Category/Verb-Noun.ps1 from Script Manifest"
    )
    target_section: Literal[
        "Read-Only Diagnostics (L1-L2)",
        "Deep-Dive Investigation (L3)",
        "Remediation (Confirm Before Running)",
        "Verification & Post-Fix Checks",
    ]
    suggested_params: dict[str, str | int | bool] = Field(default_factory=dict)
    reason: str = Field(..., max_length=180)


class EnhanceSectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rewritten_markdown: str = Field(
        ..., description="Improved Markdown for the focused section only"
    )
    checklist_additions: list[str] = Field(default_factory=list)
    pii_warnings: list[str] = Field(default_factory=list)


class SuggestMetadataAndLinksResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggested_tags: list[str] = Field(default_factory=list, max_length=10)
    bilingual_keywords: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Optional EN -> FR-CA symptom synonym pairs for keyword_map.json",
    )
    playbook_links: list[PlaybookLinkSuggestion] = Field(default_factory=list, max_length=5)
    script_links: list[ScriptLinkSuggestion] = Field(default_factory=list, max_length=5)


class BilingualClientUpdateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_update_en: str = Field(..., min_length=20)
    client_update_fr: str = Field(..., min_length=20)
    pii_warnings: list[str] = Field(default_factory=list)


class DraftFromNotesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    domain: DomainFolder
    tier: Literal["L1", "L2", "L3"]
    risk_level: Literal["low", "medium", "high"]
    tags: list[str] = Field(default_factory=list)
    sections: dict[str, str] = Field(default_factory=dict)
    playbook_links: list[PlaybookLinkSuggestion] = Field(default_factory=list)
    script_links: list[ScriptLinkSuggestion] = Field(default_factory=list)
    pii_warnings: list[str] = Field(default_factory=list)
