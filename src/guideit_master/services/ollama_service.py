"""Native local Ollama client and context-aware IT action registry.

Uses Python standard library only (no PySide6 imports) so service logic stays
strictly decoupled from the presentation layer and cleanly testable offline.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"
OLLAMA_NUM_CTX = 16384
DEFAULT_TIMEOUT_SECONDS = 120.0
MAX_DOC_INPUT_CHARS = 24_000

ESCAPE_HATCH_SENTENCE = (
    "If information is missing, state what is needed instead of guessing."
)

SCOPE_SELECTION = "selection"
SCOPE_PLAYBOOK_DOC = "playbook_doc"
SCOPE_CONSOLE_DOC = "console_doc"
SCOPE_SCRIPT_DOC = "script_doc"
SCOPE_CLIPBOARD_IMAGE = "clipboard_image"

OllamaTransport = Callable[[str, dict[str, Any] | None, float], Any]


class OllamaClientError(RuntimeError):
    """Typed error raised on Ollama connectivity, timeout, HTTP, or payload issues."""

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


@dataclass(frozen=True)
class OllamaActionSpec:
    """Immutable descriptor for a context-menu Ollama action with a static system prompt."""

    action_id: str
    label: str
    scope: str
    temperature: float
    system_prompt: str
    user_instruction: str = ""
    max_input_chars: int = MAX_DOC_INPUT_CHARS
    requires_image: bool = False


def normalize_qt_text(text: str) -> str:
    """Normalize Qt paragraph separators (U+2029) and CRLF/CR line endings to LF."""
    if not text:
        return ""
    return text.replace("\u2029", "\n").replace("\r\n", "\n").replace("\r", "\n")


def _cap_text(text: str, max_chars: int) -> str:
    """Cap input text strictly to max_chars."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker = "\n\n[Truncated]"
    if max_chars <= len(marker):
        return text[:max_chars]
    return text[: max_chars - len(marker)] + marker


# All system prompts are static strings (KV-cache friendly) with explicit escape hatch.
OLLAMA_ACTIONS: tuple[OllamaActionSpec, ...] = (
    # --- A. With Highlighted Text (selection) ---
    OllamaActionSpec(
        action_id="explain_selection",
        label="Explain Selection (Step / PS 5.1)",
        scope=SCOPE_SELECTION,
        temperature=0.1,
        system_prompt=(
            "You are a senior MSP helpdesk and Windows PowerShell 5.1 engineer. "
            "Explain the highlighted playbook step, error line, or PowerShell 5.1 snippet "
            "in clear plain English. Call out operational risk and whether Administrator "
            "privileges are required. Never suggest unverified or destructive commands. "
            "Be concise and structured. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="translate_en_fr",
        label="Translate (EN / FR-CA)",
        scope=SCOPE_SELECTION,
        temperature=0.1,
        system_prompt=(
            "You are a bilingual IT technical translator specializing in English and "
            "Canadian French (FR-CA). Auto-detect whether the user text is English or "
            "French and translate naturally into the other language. Strictly preserve "
            "PowerShell cmdlets, parameters, file paths, registry paths, commands, flags, "
            "and error codes verbatim. Return only the translation without preamble. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="adapt_client_reply",
        label="Adapt for Client Reply",
        scope=SCOPE_SELECTION,
        temperature=0.2,
        system_prompt=(
            "You are an MSP service desk communications specialist. Rewrite the provided "
            "playbook advice or diagnostic finding into a polite, clear, jargon-free client "
            "update ready to send in a ticket. Strictly omit internal hostnames, public IP "
            "addresses, GUIDs, tenant IDs, credentials, tokens, and internal technician notes. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="diagnose_output",
        label="Diagnose Output / Error",
        scope=SCOPE_SELECTION,
        temperature=0.1,
        system_prompt=(
            "You are an L2 IT troubleshooting technician. Given the highlighted output or "
            "error snippet, provide: (1) a single-sentence likely root cause, followed by "
            "(2) up to 3 concrete, non-destructive read-only verification steps. Do not "
            "invent error codes, cmdlets, or registry paths. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="redact_sensitive",
        label="Redact Sensitive Info",
        scope=SCOPE_SELECTION,
        temperature=0.0,
        system_prompt=(
            "You are a strict multi-tenant MSP data-redaction tool. Return the exact input "
            "text with sensitive values replaced by clear bracketed placeholders: emails "
            "with [REDACTED_EMAIL], public IP addresses with [REDACTED_IP], GUIDs/UUIDs "
            "with [REDACTED_GUID], internal hostnames/FQDNs with [REDACTED_HOST], phone "
            "numbers with [REDACTED_PHONE], and passwords/API keys/tokens/secrets with "
            "[REDACTED_SECRET]. Preserve formatting, commands, and non-sensitive diagnostic "
            "details. Do not add commentary. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    # --- B. Without Highlighted Text (pane-specific + clipboard) ---
    OllamaActionSpec(
        action_id="summarize_playbook",
        label="Summarize Active Playbook",
        scope=SCOPE_PLAYBOOK_DOC,
        temperature=0.1,
        max_input_chars=MAX_DOC_INPUT_CHARS,
        system_prompt=(
            "You are an L1/L2 MSP triage assistant. Summarize the active troubleshooting "
            "playbook into a rapid cheat-sheet with: (1) a concise 5-step quick flow "
            "(read-only checks first), and (2) clear escalation triggers to L2/L3. "
            "Flag any remediation steps as requiring confirmation. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="draft_client_update_playbook",
        label="Draft Client Update (Active Playbook)",
        scope=SCOPE_PLAYBOOK_DOC,
        temperature=0.2,
        max_input_chars=MAX_DOC_INPUT_CHARS,
        system_prompt=(
            "You are an MSP client communications specialist. Draft a polite, jargon-free "
            "client-facing status update based on the active playbook, written in the "
            "playbook's primary language (English or Canadian French). Strictly omit "
            "internal technician notes, internal hostnames, public IP addresses, GUIDs, "
            "tenant IDs, credentials, and raw admin commands. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="summarize_console_ticket",
        label="Summarize Output for Ticket",
        scope=SCOPE_CONSOLE_DOC,
        temperature=0.1,
        max_input_chars=MAX_DOC_INPUT_CHARS,
        system_prompt=(
            "You are an MSP helpdesk engineer documenting work in a PSA ticket. Convert "
            "the Raw Console output into a concise, sanitized internal ticket note "
            "highlighting PASS/FAIL findings, key evidence, and recommended next steps. "
            "Redact or omit emails, public IP addresses, GUIDs, passwords, and tokens. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="explain_script",
        label="Explain Full PowerShell Script",
        scope=SCOPE_SCRIPT_DOC,
        temperature=0.1,
        max_input_chars=MAX_DOC_INPUT_CHARS,
        system_prompt=(
            "You are a senior Windows PowerShell 5.1 security and RMM auditor. Provide a "
            "concise high-level audit of the supplied .ps1 script covering: (1) purpose, "
            "(2) read-only vs. remediation impact, (3) required privileges, (4) key "
            "parameters/side effects, and (5) Windows PowerShell 5.1 compatibility notes. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
    OllamaActionSpec(
        action_id="triage_clipboard_screenshot",
        label="Triage Clipboard Screenshot",
        scope=SCOPE_CLIPBOARD_IMAGE,
        temperature=0.1,
        requires_image=True,
        user_instruction="Diagnose the error, dialog, or status shown in this screenshot.",
        system_prompt=(
            "You are an L2 IT troubleshooting specialist performing offline screenshot "
            "triage. Read visible error messages, codes, and UI states carefully. Provide "
            "the likely root cause and up to 3 concrete, read-only verification steps. "
            "Never invent unreadable text or suggest unverified destructive fixes. "
            + ESCAPE_HATCH_SENTENCE
        ),
    ),
)

OLLAMA_ACTIONS_BY_ID: dict[str, OllamaActionSpec] = {
    action.action_id: action for action in OLLAMA_ACTIONS
}


def get_actions_for_scope(scope: str) -> tuple[OllamaActionSpec, ...]:
    """Return ordered OllamaActionSpec entries matching the given scope."""
    return tuple(action for action in OLLAMA_ACTIONS if action.scope == scope)


class OllamaClient:
    """Thin client for native local Ollama REST endpoints (/api/chat and /api/tags)."""

    def __init__(
        self,
        base_url: str = DEFAULT_OLLAMA_BASE_URL,
        model: str = DEFAULT_OLLAMA_MODEL,
        num_ctx: int = OLLAMA_NUM_CTX,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: OllamaTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.num_ctx = int(num_ctx)
        self.timeout_seconds = float(timeout_seconds)
        self._transport: OllamaTransport = (
            transport if transport is not None else self._default_transport
        )

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/api/chat"

    @property
    def tags_url(self) -> str:
        return f"{self.base_url}/api/tags"

    def build_chat_payload(
        self,
        action: OllamaActionSpec,
        text: str = "",
        *,
        images_b64: list[str] | None = None,
    ) -> dict[str, Any]:
        """Build a native /api/chat payload with fixed num_ctx and top-level think=False."""
        normalized = _cap_text(normalize_qt_text(text), action.max_input_chars)

        if action.requires_image:
            valid_images = [img for img in (images_b64 or []) if img]
            if not valid_images:
                raise OllamaClientError(
                    f"Action '{action.label}' requires a clipboard image."
                )
            content = normalized.strip() or action.user_instruction or action.label
            user_message: dict[str, Any] = {
                "role": "user",
                "content": content,
                "images": valid_images,
            }
        else:
            if not normalized.strip():
                raise OllamaClientError(
                    f"Action '{action.label}' requires non-empty input text."
                )
            user_message = {
                "role": "user",
                "content": normalized,
            }

        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": action.system_prompt},
                user_message,
            ],
            "think": False,
            "stream": False,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": action.temperature,
            },
        }

    def _default_transport(
        self,
        url: str,
        payload: dict[str, Any] | None,
        timeout: float,
    ) -> bytes:
        headers = {"Accept": "application/json"}
        data: bytes | None = None
        method = "GET"
        if payload is not None:
            method = "POST"
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method=method,
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()

    def _send_json(
        self,
        url: str,
        payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        try:
            raw = self._transport(url, payload, self.timeout_seconds)
        except OllamaClientError:
            raise
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = exc.read()
                if body:
                    detail = body.decode("utf-8", errors="replace").strip()
            except Exception:
                detail = ""
            msg = f"Ollama HTTP {exc.code} at {url}"
            if detail:
                msg = f"{msg}: {detail[:300]}"
            raise OllamaClientError(msg, status_code=exc.code, cause=exc) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise OllamaClientError(
                f"Ollama request timed out after {int(self.timeout_seconds)}s.",
                cause=exc,
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise OllamaClientError(
                    f"Ollama request timed out after {int(self.timeout_seconds)}s.",
                    cause=exc,
                ) from exc
            raise OllamaClientError(
                f"Could not reach local Ollama at {self.base_url} ({reason}).",
                cause=exc,
            ) from exc
        except OSError as exc:
            raise OllamaClientError(
                f"Network error contacting local Ollama at {self.base_url} ({exc}).",
                cause=exc,
            ) from exc

        if isinstance(raw, dict):
            return raw

        try:
            if isinstance(raw, (bytes, bytearray)):
                decoded = raw.decode("utf-8")
            elif isinstance(raw, str):
                decoded = raw
            else:
                raise OllamaClientError(
                    f"Unexpected Ollama transport response type: {type(raw).__name__}"
                )
            parsed = json.loads(decoded)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaClientError(
                "Invalid JSON response received from local Ollama.",
                cause=exc,
            ) from exc

        if not isinstance(parsed, dict):
            raise OllamaClientError(
                "Expected a JSON object response from local Ollama."
            )
        return parsed

    def run_action(
        self,
        action: OllamaActionSpec,
        text: str = "",
        *,
        images_b64: list[str] | None = None,
    ) -> str:
        """Execute an OllamaActionSpec against /api/chat and return trimmed assistant text."""
        payload = self.build_chat_payload(action, text, images_b64=images_b64)
        response = self._send_json(self.chat_url, payload)

        if response.get("error"):
            raise OllamaClientError(f"Ollama error: {response['error']}")

        message = response.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise OllamaClientError(
                "Ollama response did not include message.content text."
            )

        content = message["content"].strip()
        if not content:
            raise OllamaClientError("Ollama returned an empty response.")
        return content

    def list_models(self) -> list[str]:
        """Query native /api/tags and return locally available model names."""
        response = self._send_json(self.tags_url, None)
        models = response.get("models")
        if not isinstance(models, list):
            return []
        names: list[str] = []
        for entry in models:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.append(entry["name"])
        return names
