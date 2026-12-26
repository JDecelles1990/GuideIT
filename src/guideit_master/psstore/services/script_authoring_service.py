"""PowerShell 5.1 script validation, template generation, and atomic overlay saver.

Lives in ``guideit_master.psstore.services`` with zero imports from ``PySide6``,
``sqlite3``, or ``guideit_master.guideit``. Never writes to ``get_bundle_dir()``
when running frozen.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from guideit_master.paths import get_ps_scripts_dir, get_user_custom_scripts_dir, is_frozen

DEFAULT_SCRIPT_CATEGORIES: tuple[str, ...] = (
    "01_System",
    "02_Network",
    "03_M365",
    "04_Devices",
    "05_Security_Defender",
    "06_AD_Identity",
    "07_Servers_Infra",
    "99_Custom",
)

ALLOWED_RISK_LEVELS = {"read_only", "remediation"}
ALLOWED_EDITIONS = {"Desktop", "Core"}
ALLOWED_OUTPUT_MODES = {"json", "text"}
ALLOWED_PARAM_TYPES = {"string", "int", "bool"}

_META_BLOCK_RE = re.compile(r"<#(?P<body>.*?)#>", re.DOTALL)
_SYNOPSIS_RE = re.compile(r"\.SYNOPSIS\s+(?P<syn>.+?)(?=\r?\n\s*\.[A-Z_]+|\Z)", re.DOTALL)
_META_JSON_RE = re.compile(r"\.PSSTORE_META\s+(?P<json>\{.*\})", re.DOTALL)
_PS_FENCE_RE = re.compile(
    r"^\s*```(?:powershell|ps1|pwsh)?\s*\r?\n(.*?)\r?\n```\s*$",
    re.DOTALL | re.IGNORECASE,
)
_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*]')
_VERB_NOUN_RE = re.compile(r"^[A-Z][A-Za-z0-9]+-[A-Z][A-Za-z0-9]+\.ps1$")


@dataclass
class ScriptValidationResult:
    """Result of validating a PowerShell script against the PowerShellStore contract."""

    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    synopsis: str = ""


def _strip_comments_for_scan(text: str) -> str:
    no_blocks = re.sub(r"<#.*?#>", "", text, flags=re.DOTALL)
    lines = []
    for line in no_blocks.splitlines():
        if line.lstrip().startswith("#"):
            lines.append("")
        else:
            lines.append(line)
    return "\n".join(lines)


def _extract_param_block(text: str) -> tuple[str | None, int | None]:
    match = re.search(r"\bparam\s*\(", text, flags=re.IGNORECASE)
    if not match:
        return None, None
    start = match.end()
    depth = 1
    in_single = False
    in_double = False
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "'" and not in_double:
            if in_single and i + 1 < len(text) and text[i + 1] == "'":
                i += 2
                continue
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "`" and in_double:
            i += 2
            continue
        elif not in_single and not in_double:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[start:i], i
        i += 1
    return None, None


def extract_script_from_ai_output(raw_text: str) -> str:
    """Strip optional outer ```powershell / ```ps1 code fences from pasted AI output."""
    text = (raw_text or "").strip()
    m = _PS_FENCE_RE.match(text)
    if m:
        return m.group(1).strip() + "\n"
    return (text + "\n") if text else ""


def validate_script_filename(filename: str) -> tuple[bool, str]:
    """Validate a `.ps1` script filename against safety and naming rules.

    Returns ``(is_valid, message)``. When ``is_valid`` is True, ``message`` may
    contain a soft naming warning (e.g. non-Verb-Noun casing).
    """
    name = (filename or "").strip()
    if not name:
        return False, "Filename cannot be empty."
    if "/" in name or "\\" in name or ".." in name:
        return False, "Filename must not contain path separators or '..'."
    if _INVALID_WIN_CHARS_RE.search(name):
        return False, "Filename contains invalid Windows characters."
    if not name.lower().endswith(".ps1"):
        return False, "Filename must end with '.ps1'."
    if name.lower() == ".ps1":
        return False, "Filename must include a name before '.ps1'."
    if not _VERB_NOUN_RE.match(name):
        return True, "Recommended naming convention is Verb-Noun.ps1 (e.g., Get-ServiceHealth.ps1)."
    return True, ""


def list_script_categories(
    *,
    root_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> list[str]:
    """Return sorted list of PowerShell script category folders."""
    cats = set(DEFAULT_SCRIPT_CATEGORIES)
    roots: list[Path] = [get_ps_scripts_dir(root_dir)]
    if user_scripts_dir is not None:
        roots.append(Path(user_scripts_dir).resolve())
    else:
        roots.append(get_user_custom_scripts_dir())
    for root in roots:
        if root.is_dir():
            for child in root.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    cats.add(child.name)
    return sorted(cats)


def _run_powershell_ast_input(raw_content: str) -> list[str]:
    """Parse PowerShell source text via Windows PowerShell 5.1 AST parser."""
    ps_cmd = (
        "$ErrorActionPreference = 'Stop'\n"
        "$src = [Console]::In.ReadToEnd()\n"
        "$tokens = $null\n"
        "$parseErrors = $null\n"
        "[void][System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$tokens, [ref]$parseErrors)\n"
        "$msgs = @()\n"
        "if ($parseErrors) {\n"
        "    foreach ($e in $parseErrors) {\n"
        "        $msgs += ('Line {0}: {1}' -f $e.Extent.StartLineNumber, $e.Message)\n"
        "    }\n"
        "}\n"
        "$msgs | ConvertTo-Json -Compress\n"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            input=raw_content,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    except Exception as exc:
        return [f"PS 5.1 AST check failed: {exc}"]

    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        parsed = json.loads(proc.stdout.strip())
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, str):
        return [parsed]
    if isinstance(parsed, list):
        return [str(m) for m in parsed if m]
    return []


def validate_script_content(
    raw_content: str,
    *,
    run_ast: bool = False,
) -> ScriptValidationResult:
    """Validate PowerShell source text against all PowerShellStore contract & batch rules."""
    errors: list[str] = []
    warnings: list[str] = []
    meta: dict[str, Any] = {}
    synopsis = ""

    raw = (raw_content or "").lstrip("\ufeff")
    if not raw.strip():
        return ScriptValidationResult(
            passed=False,
            errors=["Script content cannot be empty."],
        )

    block_match = _META_BLOCK_RE.search(raw)
    if not block_match:
        return ScriptValidationResult(
            passed=False,
            errors=["Missing <# ... #> header comment block with .SYNOPSIS and .PSSTORE_META."],
        )

    header_body = block_match.group("body")
    syn_match = _SYNOPSIS_RE.search(header_body)
    if not syn_match or not syn_match.group("syn").strip():
        errors.append("Missing or empty .SYNOPSIS inside header comment block.")
    else:
        synopsis = syn_match.group("syn").strip()

    meta_match = _META_JSON_RE.search(header_body)
    if not meta_match:
        errors.append("Missing .PSSTORE_META JSON block inside header comment block.")
        return ScriptValidationResult(passed=False, errors=errors, warnings=warnings, synopsis=synopsis)

    try:
        parsed_meta = json.loads(meta_match.group("json"))
    except json.JSONDecodeError as exc:
        errors.append(f"Invalid .PSSTORE_META JSON: {exc}")
        return ScriptValidationResult(passed=False, errors=errors, warnings=warnings, synopsis=synopsis)

    if not isinstance(parsed_meta, dict):
        errors.append(".PSSTORE_META must be a JSON object.")
        return ScriptValidationResult(passed=False, errors=errors, warnings=warnings, synopsis=synopsis)
    meta = parsed_meta

    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append(".PSSTORE_META.title must be a non-empty string.")

    risk = meta.get("risk_level")
    if risk not in ALLOWED_RISK_LEVELS:
        errors.append(
            f".PSSTORE_META.risk_level must be one of {sorted(ALLOWED_RISK_LEVELS)}, got {risk!r}."
        )

    ps_edition = meta.get("ps_edition")
    if ps_edition not in ALLOWED_EDITIONS:
        errors.append(
            f".PSSTORE_META.ps_edition must be one of {sorted(ALLOWED_EDITIONS)}, got {ps_edition!r}."
        )

    if not isinstance(meta.get("requires_admin"), bool):
        errors.append(".PSSTORE_META.requires_admin must be a JSON boolean.")

    timeout = meta.get("timeout_seconds")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        errors.append(".PSSTORE_META.timeout_seconds must be a positive integer.")

    output_mode = meta.get("output_mode")
    if output_mode not in ALLOWED_OUTPUT_MODES:
        errors.append(
            f".PSSTORE_META.output_mode must be one of {sorted(ALLOWED_OUTPUT_MODES)}, got {output_mode!r}."
        )

    params = meta.get("params")
    if not isinstance(params, list):
        errors.append(".PSSTORE_META.params must be a JSON array.")
        params = []

    body_after_header = raw[block_match.end() :]
    if "[CmdletBinding()]" not in body_after_header:
        errors.append("Missing [CmdletBinding()] attribute.")

    param_inner, close_idx = _extract_param_block(body_after_header)
    if param_inner is None or close_idx is None:
        errors.append("Missing valid param(...) block.")
        param_inner = ""
        after_param = body_after_header
    else:
        line_start = body_after_header.rfind("\n", 0, close_idx) + 1
        before_close = body_after_header[line_start:close_idx]
        if (param_inner.strip() or params) and before_close.strip():
            errors.append("Closing ')' of param(...) must appear on its own line.")
        if re.search(r"\[Validate(Set|Range|Pattern|Length)\s*\(", param_inner, re.IGNORECASE):
            errors.append("Disallowed [Validate*(...)] attribute with nested parentheses inside param(...).")
        after_param = body_after_header[close_idx + 1 :]

    for p in params:
        if not isinstance(p, dict):
            errors.append(f"Parameter metadata entry must be an object: {p!r}")
            continue
        pname = p.get("name")
        ptype = p.get("type")
        default = p.get("default")
        if not isinstance(pname, str) or not pname:
            errors.append(f"Invalid parameter name in metadata: {p!r}")
            continue
        if ptype not in ALLOWED_PARAM_TYPES:
            errors.append(
                f"Parameter '{pname}' has unsupported type {ptype!r}; must be string, int, or bool."
            )
            continue
        if ptype == "string" and isinstance(default, str) and "," in default:
            warnings.append(
                f"Parameter '{pname}' default contains a comma; avoid commas inside param() defaults."
            )

        decl_pat = re.compile(rf"\[{re.escape(str(ptype))}\]\s*\${re.escape(pname)}\b", re.IGNORECASE)
        if param_inner and not decl_pat.search(param_inner):
            errors.append(f"Parameter '[{ptype}] ${pname}' missing or mismatched in param(...) block.")

        ref_pat = re.compile(rf"\${re.escape(pname)}\b", re.IGNORECASE)
        if not ref_pat.search(after_param):
            errors.append(f"Declared parameter '${pname}' is never referenced in the script body.")

    stripped_body = _strip_comments_for_scan(body_after_header)

    if not re.search(r"\$ErrorActionPreference\s*=\s*['\"]Stop['\"]", stripped_body):
        errors.append("Missing `$ErrorActionPreference = 'Stop'` after param(...).")

    if not (
        re.search(r"\btry\s*\{", stripped_body, re.IGNORECASE)
        and re.search(r"\bcatch\b", stripped_body, re.IGNORECASE)
        and re.search(r"\bfinally\s*\{", stripped_body, re.IGNORECASE)
    ):
        errors.append("Script must wrap execution in a `try { ... } catch { ... } finally { ... }` block.")

    if re.search(r"^\s*#Requires\b", body_after_header, re.MULTILINE | re.IGNORECASE):
        errors.append("Forbidden `#Requires` directive breaks PowerShell 5.1 batch script bundles.")
    if re.search(r"^\s*using\s+namespace\b", stripped_body, re.MULTILINE | re.IGNORECASE):
        errors.append("Forbidden `using namespace` breaks PowerShell 5.1 batch script bundles.")
    if "[Environment]::TickCount64" in stripped_body:
        errors.append("Forbidden `[Environment]::TickCount64` (.NET 5+ only); use [Environment]::TickCount or Win32.")

    for interactive_cmd in ("Read-Host", "Pause", "Out-GridView"):
        if re.search(rf"\b{re.escape(interactive_cmd)}\b", stripped_body, re.IGNORECASE):
            errors.append(f"Script must be non-interactive (found '{interactive_cmd}').")

    if output_mode == "json":
        if re.search(r"(?m)^\s*exit\b", stripped_body, re.IGNORECASE):
            errors.append("Forbidden top-level `exit` inside output_mode='json' script breaks batch execution.")
        if "ConvertTo-Json" not in stripped_body:
            errors.append("Missing `ConvertTo-Json` JSON envelope output in output_mode='json' script.")
        if ", @($errors)" in stripped_body or ",@($errors)" in stripped_body:
            errors.append("Do not wrap errors array with comma unary operator `, @($errors)`.")

    if run_ast and not errors:
        for ast_err in _run_powershell_ast_input(raw):
            errors.append(f"PS 5.1 AST: {ast_err}")

    return ScriptValidationResult(
        passed=(len(errors) == 0),
        errors=errors,
        warnings=warnings,
        meta=meta,
        synopsis=synopsis,
    )


def build_starter_script_template(
    *,
    title: str = "New Diagnostic Script",
    synopsis: str = "Checks target status and outputs dual table/JSON evidence.",
    risk_level: str = "read_only",
    ps_edition: str = "Desktop",
    requires_admin: bool = False,
    timeout_seconds: int = 30,
    output_mode: str = "json",
) -> str:
    """Generate a clean, lint-passing, batch-safe PowerShell 5.1 script skeleton."""
    safe_title = (title or "New Diagnostic Script").strip().replace('"', "'")
    safe_synopsis = (synopsis or "Checks target status.").strip().replace("\r", " ").replace("\n", " ")
    safe_risk = risk_level if risk_level in ALLOWED_RISK_LEVELS else "read_only"
    safe_edition = ps_edition if ps_edition in ALLOWED_EDITIONS else "Desktop"
    safe_mode = output_mode if output_mode in ALLOWED_OUTPUT_MODES else "json"
    safe_timeout = max(5, int(timeout_seconds or 30))

    meta_obj = {
        "title": safe_title,
        "risk_level": safe_risk,
        "ps_edition": safe_edition,
        "requires_admin": bool(requires_admin),
        "timeout_seconds": safe_timeout,
        "output_mode": safe_mode,
        "params": [
            {"name": "TargetName", "type": "string", "default": "PC-LAB-01"},
        ],
    }
    meta_json = json.dumps(meta_obj, indent=4)
    indented_meta = "\n".join(f"    {line}" for line in meta_json.splitlines())

    if safe_mode == "text":
        return (
            f"<#\n"
            f".SYNOPSIS\n"
            f"    {safe_synopsis}\n"
            f".PSSTORE_META\n"
            f"{indented_meta}\n"
            f"#>\n"
            f"[CmdletBinding()]\n"
            f"param(\n"
            f"    [Parameter(Mandatory = $false)]\n"
            f"    [string]$TargetName = 'PC-LAB-01'\n"
            f")\n"
            f"$ErrorActionPreference = 'Stop'\n\n"
            f"try {{\n"
            f"    Write-Output \"Target: $TargetName\"\n"
            f"}} catch {{\n"
            f"    Write-Output \"Error: $($_.Exception.Message)\"\n"
            f"}} finally {{\n"
            f"    # Cleanup if needed\n"
            f"}}\n"
        )

    return (
        f"<#\n"
        f".SYNOPSIS\n"
        f"    {safe_synopsis}\n"
        f".PSSTORE_META\n"
        f"{indented_meta}\n"
        f"#>\n"
        f"[CmdletBinding()]\n"
        f"param(\n"
        f"    [Parameter(Mandatory = $false)]\n"
        f"    [string]$TargetName = 'PC-LAB-01'\n"
        f")\n"
        f"$ErrorActionPreference = 'Stop'\n\n"
        f"$status = 'pass'\n"
        f"$summary = ''\n"
        f"$results = @()\n"
        f"$errors = @()\n\n"
        f"try {{\n"
        f"    $results = @(\n"
        f"        [PSCustomObject]@{{\n"
        f"            Target = $TargetName\n"
        f"            Status = 'OK'\n"
        f"        }}\n"
        f"    )\n"
        f"    $summary = \"Inspected target '$TargetName' successfully.\"\n"
        f"    $results | Format-Table -AutoSize | Out-String -Width 4096 | Write-Output\n"
        f"}} catch {{\n"
        f"    $status = 'error'\n"
        f"    $errors += $_.Exception.Message\n"
        f"    $summary = \"Failed inspecting '$TargetName': $($_.Exception.Message)\"\n"
        f"}} finally {{\n"
        f"    $payload = [PSCustomObject]@{{\n"
        f"        status  = $status\n"
        f"        summary = $summary\n"
        f"        data    = @($results)\n"
        f"        errors  = @($errors)\n"
        f"    }}\n"
        f"    $payload | ConvertTo-Json -Depth 4 -Compress\n"
        f"}}\n"
    )


def save_script_file(
    category_folder: str,
    filename: str,
    content: str,
    *,
    target: Literal["user", "repo"] = "user",
    root_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> tuple[Path, str]:
    """Atomically save a `.ps1` file into user_scripts/ (or repo powershell_scripts/ in dev)."""
    cat = (category_folder or "").strip()
    if not cat or "/" in cat or "\\" in cat or ".." in cat:
        raise ValueError(f"Invalid category folder: {category_folder!r}")

    ok_name, msg = validate_script_filename(filename)
    if not ok_name:
        raise ValueError(msg)
    fname = filename.strip()

    effective_target: Literal["user", "repo"] = "user" if is_frozen() else target
    if effective_target == "repo":
        base_dir = get_ps_scripts_dir(root_dir)
    else:
        base_dir = (
            Path(user_scripts_dir).resolve()
            if user_scripts_dir is not None
            else get_user_custom_scripts_dir()
        )

    dest_dir = (base_dir / cat).resolve()
    if not dest_dir.is_relative_to(base_dir.resolve()):
        raise ValueError(f"Category folder escapes target directory: {category_folder!r}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = (dest_dir / fname).resolve()
    if not dest_path.is_relative_to(base_dir.resolve()):
        raise ValueError(f"Filename escapes target directory: {filename!r}")

    normalized = (content or "").replace("\r\n", "\n")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{fname}.", suffix=".tmp", dir=str(dest_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(normalized)
        os.replace(str(tmp_path), str(dest_path))
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return dest_path, f"{cat}/{fname}"


def revert_script_override(
    relative_path: str,
    *,
    root_dir: Path | None = None,
    user_scripts_dir: Path | None = None,
) -> bool:
    """Delete a user script override when a bundled copy exists at the same relative path."""
    rel = (relative_path or "").strip().replace("\\", "/").lstrip("/")
    if not rel or ".." in rel.split("/"):
        return False
    bundled_root = get_ps_scripts_dir(root_dir)
    user_root = (
        Path(user_scripts_dir).resolve()
        if user_scripts_dir is not None
        else get_user_custom_scripts_dir()
    )
    bundled_file = (bundled_root / rel).resolve()
    user_file = (user_root / rel).resolve()
    if not bundled_file.is_relative_to(bundled_root.resolve()) or not bundled_file.is_file():
        return False
    if not user_file.is_relative_to(user_root.resolve()) or not user_file.is_file():
        return False
    user_file.unlink()
    return True
