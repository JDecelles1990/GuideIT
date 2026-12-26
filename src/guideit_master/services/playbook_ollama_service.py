"""Headless local Ollama service for Playbook Editor with deterministic link/PII guardrails.

Uses Python stdlib HTTP (``urllib.request`` + ``json`` + ``socket``) so no extra
third-party runtime or PyInstaller dependencies are required.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from guideit_master.guideit.taxonomy import load_taxonomy
from guideit_master.guideit.validator import _lint_pii_lines
from guideit_master.models.playbook_editor_schemas import (
    BilingualClientUpdateResponse,
    DraftFromNotesResponse,
    EnhanceSectionResponse,
    PlaybookDraft,
    PlaybookFrontmatter,
    PlaybookLinkSuggestion,
    ScriptLinkSuggestion,
    SectionKey,
    SuggestMetadataAndLinksResponse,
)
from guideit_master.services.catalog_context_builder import (
    CatalogContextBuilder,
    format_manifests_compact,
)
from guideit_master.services.skill_document_service import (
    SKILL_PLAYBOOK_FORM,
    SkillDocumentService,
)

ENV_OLLAMA_URL = "GUIDEIT_OLLAMA_URL"
ENV_OLLAMA_MODEL = "GUIDEIT_OLLAMA_MODEL"

_READ_ONLY_SECTION = "Read-Only Diagnostics (L1-L2)"
_REMEDIATION_SECTION = "Remediation (Confirm Before Running)"

_ModelT = TypeVar("_ModelT", bound=BaseModel)

# Transport signature: (method, url, json_payload, timeout_s) -> (status_code, parsed_json)
HttpTransport = Callable[
    [str, str, dict[str, Any] | None, float],
    tuple[int, dict[str, Any]],
]


class PlaybookOllamaError(RuntimeError):
    """Base error for local Ollama Playbook Editor failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.cause = cause


class OllamaOfflineError(PlaybookOllamaError):
    """Raised when Ollama is unreachable or refuses connections."""


class OllamaTimeoutError(PlaybookOllamaError):
    """Raised when an Ollama request exceeds the configured timeout."""


class OllamaResponseError(PlaybookOllamaError):
    """Raised on non-200 HTTP responses, malformed JSON, or Pydantic schema failures."""


DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"


@dataclass(slots=True)
class OllamaConfig:
    """Configuration for local Ollama Playbook Editor calls."""

    base_url: str = DEFAULT_OLLAMA_BASE_URL
    model: str = DEFAULT_OLLAMA_MODEL
    num_ctx: int = 16384
    temperature: float = 0.2
    keep_alive: str = "10m"
    connect_timeout_s: float = 3.0
    read_timeout_s: float = 45.0
    health_timeout_s: float = 1.5

    @classmethod
    def from_env(cls) -> "OllamaConfig":
        """Build config applying optional ``GUIDEIT_OLLAMA_URL`` / ``GUIDEIT_OLLAMA_MODEL``."""
        base_url = (os.environ.get(ENV_OLLAMA_URL) or "").strip() or DEFAULT_OLLAMA_BASE_URL
        model = (os.environ.get(ENV_OLLAMA_MODEL) or "").strip() or DEFAULT_OLLAMA_MODEL
        return cls(base_url=base_url.rstrip("/"), model=model)


@dataclass(frozen=True, slots=True)
class OllamaHealthStatus:
    """Result of probing local Ollama ``GET /api/tags``."""

    available: bool
    model_installed: bool
    installed_models: list[str] = field(default_factory=list)
    error: str | None = None


def _default_urllib_transport(
    method: str,
    url: str,
    payload: dict[str, Any] | None,
    timeout_s: float,
) -> tuple[int, dict[str, Any]]:
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url=url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            status = int(resp.getcode() or 200)
            raw_body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise OllamaResponseError(
            f"Ollama returned HTTP {exc.code}: {body[:300] or exc.reason}",
            status_code=exc.code,
            cause=exc,
        ) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise OllamaTimeoutError(
            f"Ollama request timed out after {timeout_s:.1f}s.",
            cause=exc,
        ) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise OllamaTimeoutError(
                f"Ollama request timed out after {timeout_s:.1f}s.",
                cause=exc,
            ) from exc
        raise OllamaOfflineError(
            f"Could not connect to Ollama at {url}: {exc.reason}",
            cause=exc,
        ) from exc
    except OSError as exc:
        if isinstance(exc, TimeoutError):
            raise OllamaTimeoutError(
                f"Ollama request timed out after {timeout_s:.1f}s.",
                cause=exc,
            ) from exc
        raise OllamaOfflineError(f"Ollama connection error: {exc}", cause=exc) from exc

    try:
        parsed = json.loads(raw_body) if raw_body.strip() else {}
    except json.JSONDecodeError as exc:
        raise OllamaResponseError(
            f"Ollama returned invalid JSON: {exc}",
            status_code=status,
            cause=exc,
        ) from exc

    if not isinstance(parsed, dict):
        raise OllamaResponseError(
            f"Expected JSON object from Ollama, got {type(parsed).__name__}.",
            status_code=status,
        )
    return status, parsed


def _model_matches(target: str, installed: list[str]) -> bool:
    t = target.strip().lower()
    if not t:
        return False
    for name in installed:
        n = name.strip().lower()
        if n == t:
            return True
        if ":" not in t and n == f"{t}:latest":
            return True
        if t.endswith(":latest") and n == t.split(":", 1)[0]:
            return True
    return False


class PlaybookOllamaService:
    """Structured local Ollama client with deterministic catalog & PII guardrails."""

    def __init__(
        self,
        *,
        config: OllamaConfig | None = None,
        context_builder: CatalogContextBuilder | None = None,
        skill_service: SkillDocumentService | None = None,
        transport: HttpTransport | None = None,
        root_dir: Path | None = None,
    ) -> None:
        self.config = config if config is not None else OllamaConfig.from_env()
        self.context_builder = (
            context_builder
            if context_builder is not None
            else CatalogContextBuilder(root_dir=root_dir)
        )
        self.skill_service = (
            skill_service
            if skill_service is not None
            else SkillDocumentService(root_dir=self.context_builder.root_dir)
        )
        self._transport: HttpTransport = (
            transport if transport is not None else _default_urllib_transport
        )
        self.last_usage: dict[str, Any] = {}

    def _active_playbook_skill_block(self, max_chars: int = 12000) -> str:
        """Load the active Playbook SKILL.md instructions for local Ollama prompts."""
        try:
            text = self.skill_service.get_active_content(SKILL_PLAYBOOK_FORM).strip()
        except (OSError, KeyError):
            return ""
        if not text:
            return ""
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "\n...(truncated)"
        return f"\n\nACTIVE PLAYBOOK AUTHORING SKILL (SKILL.md):\n{text}"

    # ------------------------------------------------------------------
    # Low-Level HTTP & Structured Chat Helper
    # ------------------------------------------------------------------

    def _call_transport(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        timeout_s: float,
    ) -> dict[str, Any]:
        url = f"{self.config.base_url.rstrip('/')}{path}"
        try:
            status, body = self._transport(method, url, payload, timeout_s)
        except PlaybookOllamaError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            raise OllamaTimeoutError(
                f"Ollama request timed out after {timeout_s:.1f}s.",
                cause=exc,
            ) from exc
        except (ConnectionError, urllib.error.URLError, OSError) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                raise OllamaResponseError(
                    f"Ollama returned HTTP {exc.code}: {exc.reason}",
                    status_code=exc.code,
                    cause=exc,
                ) from exc
            if isinstance(getattr(exc, "reason", None), (socket.timeout, TimeoutError)):
                raise OllamaTimeoutError(
                    f"Ollama request timed out after {timeout_s:.1f}s.",
                    cause=exc,
                ) from exc
            raise OllamaOfflineError(f"Ollama unreachable at {url}: {exc}", cause=exc) from exc
        except json.JSONDecodeError as exc:
            raise OllamaResponseError(f"Malformed JSON from Ollama: {exc}", cause=exc) from exc

        if status < 200 or status >= 300:
            raise OllamaResponseError(
                f"Ollama returned HTTP {status}: {str(body)[:300]}",
                status_code=status,
            )
        if not isinstance(body, dict):
            raise OllamaResponseError(
                f"Expected JSON object from Ollama, got {type(body).__name__}.",
                status_code=status,
            )
        return body

    def _chat_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[_ModelT],
    ) -> _ModelT:
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "think": False,
            "keep_alive": self.config.keep_alive,
            "options": {
                "num_ctx": self.config.num_ctx,
                "temperature": self.config.temperature,
            },
            "format": response_model.model_json_schema(),
        }
        raw_resp = self._call_transport(
            "POST",
            "/api/chat",
            payload,
            self.config.read_timeout_s,
        )
        self.last_usage = {
            "model": raw_resp.get("model", self.config.model),
            "prompt_eval_count": raw_resp.get("prompt_eval_count"),
            "eval_count": raw_resp.get("eval_count"),
            "total_duration_ns": raw_resp.get("total_duration"),
        }
        message = raw_resp.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise OllamaResponseError(
                "Ollama /api/chat response missing 'message.content' string."
            )
        content = message["content"].strip()
        try:
            return response_model.model_validate_json(content)
        except ValidationError as exc:
            raise OllamaResponseError(
                f"Ollama output failed {response_model.__name__} schema validation: {exc}",
                cause=exc,
            ) from exc

    # ------------------------------------------------------------------
    # Deterministic Post-Validation & Zero-Hallucination Guardrails
    # ------------------------------------------------------------------

    def _filter_playbook_links(
        self,
        links: list[PlaybookLinkSuggestion],
        *,
        exclude_id: str = "",
    ) -> list[PlaybookLinkSuggestion]:
        valid_ids = self.context_builder.get_all_playbook_ids()
        seen: set[str] = set()
        kept: list[PlaybookLinkSuggestion] = []
        for link in links:
            pid = link.playbook_id.strip()
            if not pid or pid == exclude_id or pid not in valid_ids or pid in seen:
                continue
            seen.add(pid)
            kept.append(link.model_copy(update={"playbook_id": pid}))
        return kept

    def _filter_and_coerce_script_links(
        self,
        links: list[ScriptLinkSuggestion],
    ) -> list[ScriptLinkSuggestion]:
        script_meta = self.context_builder.get_script_metadata_map()
        seen: set[str] = set()
        kept: list[ScriptLinkSuggestion] = []
        for link in links:
            rel_path = link.script_path.strip().replace("\\", "/")
            meta = script_meta.get(rel_path)
            if meta is None or rel_path in seen:
                continue
            seen.add(rel_path)

            allowed_params: set[str] = meta["param_names"]
            filtered_params = {
                k: v for k, v in (link.suggested_params or {}).items() if k in allowed_params
            }

            risk = meta["risk"]
            target_section = link.target_section
            if risk == "remediation" and target_section != _REMEDIATION_SECTION:
                target_section = _REMEDIATION_SECTION  # type: ignore[assignment]
            elif risk == "read_only" and target_section == _REMEDIATION_SECTION:
                target_section = _READ_ONLY_SECTION  # type: ignore[assignment]

            kept.append(
                link.model_copy(
                    update={
                        "script_path": rel_path,
                        "target_section": target_section,
                        "suggested_params": filtered_params,
                    }
                )
            )
        return kept

    def _scan_pii_warnings(self, texts: list[tuple[str, str]]) -> list[str]:
        """Run shared Pass 1 / validate_playbooks.py PII detector across generated texts."""
        try:
            taxonomy = load_taxonomy(self.context_builder.root_dir)
        except Exception:
            return []

        warnings: list[str] = []
        seen: set[str] = set()
        for label, text in texts:
            if not text:
                continue
            for issue in _lint_pii_lines(text, f"ai_output/{label}", taxonomy):
                formatted = f"[{issue.code}] ({label}): {issue.message}"
                if formatted not in seen:
                    seen.add(formatted)
                    warnings.append(formatted)
        return warnings

    # ------------------------------------------------------------------
    # Public Operations
    # ------------------------------------------------------------------

    def check_health(self) -> OllamaHealthStatus:
        """Probe ``GET /api/tags`` using ``health_timeout_s``. Never raises on offline state."""
        try:
            body = self._call_transport("GET", "/api/tags", None, self.config.health_timeout_s)
        except PlaybookOllamaError as exc:
            return OllamaHealthStatus(
                available=False,
                model_installed=False,
                installed_models=[],
                error=str(exc),
            )
        except Exception as exc:
            return OllamaHealthStatus(
                available=False,
                model_installed=False,
                installed_models=[],
                error=str(exc),
            )

        models_raw = body.get("models", [])
        installed: list[str] = []
        if isinstance(models_raw, list):
            for entry in models_raw:
                if isinstance(entry, dict) and entry.get("name"):
                    installed.append(str(entry["name"]))
        return OllamaHealthStatus(
            available=True,
            model_installed=_model_matches(self.config.model, installed),
            installed_models=installed,
            error=None,
        )

    def enhance_section(
        self,
        draft: PlaybookDraft,
        focused_section: SectionKey,
        user_instruction: str = "",
    ) -> EnhanceSectionResponse:
        """Improve only ``focused_section`` using full draft context and linked script params."""
        param_details = self.context_builder.get_linked_script_param_details(
            draft.frontmatter.linked_scripts
        )
        system_prompt = (
            "You are a senior bilingual MSP helpdesk and Windows PowerShell 5.1 editor. "
            "Improve ONLY the specified focused_section in concise, actionable MSP "
            "troubleshooting Markdown. Never invent PowerShell cmdlets, parameters, or "
            "error codes. Prefix state-changing remediation commands with "
            "'[REMEDIATION — CONFIRM BEFORE RUNNING]'. Never include real customer PII; "
            "use placeholders like jsmith@example.com, 198.51.100.10, and "
            "00000000-0000-0000-0000-000000000000. Return strict JSON matching the schema."
            + self._active_playbook_skill_block()
        )
        user_prompt = json.dumps(
            {
                "focused_section": focused_section,
                "user_instruction": user_instruction.strip(),
                "linked_script_params": param_details,
                "draft": draft.model_dump(mode="json"),
            },
            ensure_ascii=False,
        )
        resp = self._chat_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=EnhanceSectionResponse,
        )
        detected = self._scan_pii_warnings([(focused_section, resp.rewritten_markdown)])
        merged_warnings = list(dict.fromkeys([*resp.pii_warnings, *detected]))
        return resp.model_copy(update={"pii_warnings": merged_warnings})

    def suggest_metadata_and_links(
        self,
        draft: PlaybookDraft,
        focused_section: SectionKey | None = None,
    ) -> SuggestMetadataAndLinksResponse:
        """Suggest tags, EN/FR keywords, related playbooks, and linked scripts grounded in SQLite."""
        pb_manifest = self.context_builder.build_playbook_manifest(
            draft, focused_section=focused_section
        )
        sc_manifest = self.context_builder.build_script_manifest(
            draft, focused_section=focused_section
        )
        pb_text, sc_text = format_manifests_compact(pb_manifest, sc_manifest)
        taxonomy_snapshot = self.context_builder.get_existing_taxonomy_snapshot()

        system_prompt = (
            "You are a GuideIT Master taxonomy and cross-linking specialist. "
            "Prefer reusing existing snake_case tags from existing_taxonomy. "
            "Select playbook_links ONLY from exact IDs in PLAYBOOK_MANIFEST (never self-link). "
            "Select script_links ONLY from exact NN_Category/Verb-Noun.ps1 paths in "
            "SCRIPT_MANIFEST and ONLY declared parameter names. Place remediation scripts in "
            "'Remediation (Confirm Before Running)' and read_only scripts in "
            "'Read-Only Diagnostics (L1-L2)', 'Deep-Dive Investigation (L3)', or "
            "'Verification & Post-Fix Checks'. Return strict JSON matching the schema."
        )
        user_prompt = (
            f"FOCUSED_SECTION: {focused_section or ''}\n\n"
            f"EXISTING_TAGS: {', '.join(taxonomy_snapshot.get('tags', []))}\n\n"
            f"PLAYBOOK_MANIFEST (id | domain | title | tags | scope):\n{pb_text}\n\n"
            f"SCRIPT_MANIFEST (path | risk | admin | params | summary):\n{sc_text}\n\n"
            f"DRAFT_JSON:\n{draft.model_dump_json()}"
        )
        resp = self._chat_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=SuggestMetadataAndLinksResponse,
        )
        clean_pb_links = self._filter_playbook_links(
            resp.playbook_links,
            exclude_id=(draft.frontmatter.id or "").strip(),
        )
        clean_sc_links = self._filter_and_coerce_script_links(resp.script_links)
        return resp.model_copy(
            update={
                "playbook_links": clean_pb_links,
                "script_links": clean_sc_links,
            }
        )

    def generate_bilingual_updates(
        self,
        draft: PlaybookDraft,
    ) -> BilingualClientUpdateResponse:
        """Generate jargon-free EN and natural Quebec French (fr-CA) client update snippets."""
        system_prompt = (
            "You are a bilingual MSP service desk communications specialist. "
            "Generate concise, matched, jargon-free client status updates in English "
            "(client_update_en) and natural Quebec French / fr-CA (client_update_fr) "
            "derived strictly from the draft's technical sections. Avoid internal cmdlets, "
            "PowerShell jargon, or real customer PII. Return strict JSON matching the schema."
        )
        user_prompt = json.dumps(
            {
                "title": draft.frontmatter.title,
                "domain": draft.frontmatter.domain,
                "sections": draft.sections,
            },
            ensure_ascii=False,
        )
        resp = self._chat_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=BilingualClientUpdateResponse,
        )
        detected = self._scan_pii_warnings(
            [
                ("client_update_en", resp.client_update_en),
                ("client_update_fr", resp.client_update_fr),
            ]
        )
        merged_warnings = list(dict.fromkeys([*resp.pii_warnings, *detected]))
        return resp.model_copy(update={"pii_warnings": merged_warnings})

    def draft_from_notes(self, raw_notes: str) -> DraftFromNotesResponse:
        """Structure raw ticket notes into a validated playbook draft grounded in manifests."""
        seed_draft = PlaybookDraft(
            frontmatter=PlaybookFrontmatter(
                id="id-999",
                domain="01_Identity_AD_Entra",
                title=(raw_notes or "Ticket Notes Draft").splitlines()[0][:120] or "Draft",
            ),
            sections={"Fast Triage (Under 2 Minutes)": (raw_notes or "")[:600]},
            source="new",
        )
        pb_manifest = self.context_builder.build_playbook_manifest(seed_draft)
        sc_manifest = self.context_builder.build_script_manifest(seed_draft)
        pb_text, sc_text = format_manifests_compact(pb_manifest, sc_manifest)

        system_prompt = (
            "You are a senior MSP knowledge-base author. Convert raw ticket notes into a "
            "structured GuideIT playbook draft with canonical section headings. "
            "Replace ANY real client email, public IP, or tenant/object GUID with approved "
            "synthetic placeholders: user@contoso.com, 198.51.100.10, "
            "00000000-0000-0000-0000-000000000000. Select playbook_links and script_links "
            "ONLY from exact entries in the provided manifests. Return strict JSON matching "
            "the schema."
            + self._active_playbook_skill_block()
        )
        user_prompt = (
            f"PLAYBOOK_MANIFEST:\n{pb_text}\n\n"
            f"SCRIPT_MANIFEST:\n{sc_text}\n\n"
            f"RAW_TICKET_NOTES:\n{raw_notes}"
        )
        resp = self._chat_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=DraftFromNotesResponse,
        )
        clean_pb_links = self._filter_playbook_links(resp.playbook_links)
        clean_sc_links = self._filter_and_coerce_script_links(resp.script_links)
        pii_inputs: list[tuple[str, str]] = [("title", resp.title)]
        for sec_name, sec_text in resp.sections.items():
            pii_inputs.append((sec_name, sec_text))
        detected = self._scan_pii_warnings(pii_inputs)
        merged_warnings = list(dict.fromkeys([*resp.pii_warnings, *detected]))
        return resp.model_copy(
            update={
                "playbook_links": clean_pb_links,
                "script_links": clean_sc_links,
                "pii_warnings": merged_warnings,
            }
        )
