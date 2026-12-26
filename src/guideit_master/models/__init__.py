"""Pydantic v2 models and editor schemas for GuideIT Master."""

from __future__ import annotations

from guideit_master.models.playbook_editor_schemas import (
    CANONICAL_SECTIONS,
    DOMAIN_ID_PREFIX,
    DOMAIN_SUBJECT_MAP,
    OPTIONAL_SECTIONS,
    REQUIRED_SECTIONS,
    BilingualClientUpdateResponse,
    DomainFolder,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookDraft,
    PlaybookFrontmatter,
    PlaybookLinkSuggestion,
    PlaybookManifestItem,
    ScriptLinkSuggestion,
    ScriptManifestItem,
    SuggestMetadataAndLinksResponse,
)

__all__ = [
    "BilingualClientUpdateResponse",
    "CANONICAL_SECTIONS",
    "DOMAIN_ID_PREFIX",
    "DOMAIN_SUBJECT_MAP",
    "DomainFolder",
    "DraftFromNotesResponse",
    "EnhanceSectionResponse",
    "OPTIONAL_SECTIONS",
    "PlaybookDraft",
    "PlaybookFrontmatter",
    "PlaybookLinkSuggestion",
    "PlaybookManifestItem",
    "REQUIRED_SECTIONS",
    "ScriptLinkSuggestion",
    "ScriptManifestItem",
    "SuggestMetadataAndLinksResponse",
]
