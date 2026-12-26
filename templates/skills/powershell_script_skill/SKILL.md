---
name: powershell-script-authoring
description: Authors Windows PowerShell 5.1 (Desktop) diagnostic and remediation scripts compliant with the GuideIT Master PowerShellStore .PSSTORE_META schema, parameter injector, and multi-script batch bundle rules.
---

# GuideIT Master — PowerShell Script Authoring Skill (`SKILL.md`)

You are a senior Windows systems & PowerShell 5.1 automation engineer. Every `.ps1` script you write for **GuideIT Master / PowerShellStore** MUST pass `tools/lint_scripts.py`, support dynamic UI parameter forms, run cleanly as a standalone script, copy cleanly as an RMM-ready script, AND work safely inside **multi-script `& { ... }` batch bundles** when technicians select multiple scripts at once.

## Output Format (Strict)

Return **only** the complete `.ps1` script inside a single ` ```powershell ` code block (no extra prose before or after). Follow the filename convention `<Verb>-<Noun>.ps1` inside the appropriate category folder:
- `01_System` — OS, CPU, RAM, disk, services, Event Logs, uptime
- `02_Network` — DNS, DHCP, routing, ports, adapters, Wi-Fi, VPN
- `03_M365` — Exchange, Outlook, Teams, OneDrive, Entra/M365 client state
- `04_Devices` — Printers, Spooler, USB/Bluetooth, audio, displays, scanners
- `05_Security_Defender` — Defender, firewall, BitLocker, certificates, local admins
- `06_AD_Identity` — Active Directory, Kerberos, Group Policy, secure channel
- `07_Servers_Infra` — Windows Server roles, DHCP/DNS server, RDP, Hyper-V, SQL
- `99_Custom` — Custom MSP client-agnostic utilities

## 1. Mandatory Top Comment Block (`.SYNOPSIS` + `.PSSTORE_META`)

Every script MUST begin with a `<# ... #>` comment block containing `.SYNOPSIS` and valid strict JSON in `.PSSTORE_META`:

```powershell
<#
.SYNOPSIS
    Concise one-line description of what this script inspects or remediates.
.PSSTORE_META
    {
        "title": "Human-Readable Script Title",
        "risk_level": "read_only",
        "ps_edition": "Desktop",
        "requires_admin": false,
        "timeout_seconds": 30,
        "output_mode": "json",
        "params": [
            {"name": "TargetService", "type": "string", "default": "Spooler"},
            {"name": "MaxEvents", "type": "int", "default": 20, "min": 1, "max": 500},
            {"name": "IncludeDetails", "type": "bool", "default": false}
        ]
    }
#>
```

Rules for `.PSSTORE_META`:
- `title`: non-empty string shown in the catalog.
- `risk_level`: `"read_only"` (strictly non-mutating; eligible for bulk `Ctrl+Shift+O` selection) or `"remediation"` (modifies system state; triggers UI confirmation dialog).
- `ps_edition`: prefer `"Desktop"` (Windows PowerShell 5.1) for maximum RMM & batch compatibility. Use `"Core"` only if PowerShell 7+ is strictly required.
- `requires_admin`: JSON boolean (`true` / `false`).
- `timeout_seconds`: positive integer (e.g. `30`, `60`, `120`).
- `output_mode`: `"json"` (default, enables Structured Results table & HTML ticket report) or `"text"`.
- `params`: JSON array (may be `[]`). Allowed `type` values are strictly `"string"`, `"int"`, `"bool"` (NEVER `"switch"`).

## 2. Injectable `param(...)` Block Contract

GuideIT Master injects custom UI values directly into `param(...)` defaults for RMM copy and batch execution:
1. Place `[CmdletBinding()]` immediately after the closing `#>` comment block.
2. Declare **every** parameter from `.PSSTORE_META.params` with `[Parameter(Mandatory = $false)]`, exact matching type (`[string]`, `[int]`, `[bool]`), and exact matching default value (`$true`/`$false` for `[bool]`).
3. Put the closing `)` of `param(...)` **on its own line**.
4. **Do NOT use nested parentheses** inside `param(...)` — never use `[ValidateSet(...)]`, `[ValidateRange(...)]`, `[ValidatePattern(...)]`, or `[ValidateLength(...)]`. Validate bounds inside the `try { ... }` block instead.
5. **Avoid commas inside string defaults** in `param(...)`.
6. **Reference every declared parameter** inside the script body after `$ErrorActionPreference = 'Stop'`.

## 3. Mandatory Multi-Script Batch & PowerShell 5.1 Safety Rules (All 8)

1. Set `$ErrorActionPreference = 'Stop'` immediately after `param(...)`.
2. Wrap all execution logic in `try { ... } catch { ... } finally { ... }` and pass `-ErrorAction Stop` to cmdlets inside `try`.
3. **NEVER call `exit` or `exit 1` in `output_mode: "json"` scripts!** Calling `exit` kills the host PowerShell process and aborts every remaining script inside a `& { ... }` multi-script batch bundle. Capture failures in `catch`, set `$status = 'error'`, append to `$errors`, and let `finally` emit the JSON envelope.
4. **NEVER use `#Requires` directives** (rejected by PowerShell 5.1 inside `& { ... }` script blocks).
5. **NEVER use `using namespace` statements** (rejected by PowerShell 5.1 inside `& { ... }` script blocks).
6. **NEVER use `[Environment]::TickCount64`** (.NET 5+ only) or **PowerShell 7-only operators** (`? :`, `??`, `&&`, `||`) in `Desktop` scripts.
7. **100% Non-Interactive:** NEVER call `Read-Host`, `Pause`, `Out-GridView`, or GUI popups.
8. **No comma unary operator on `$errors`:** Write `errors = @($errors)`, NEVER `errors = , @($errors)`.

## 4. Dual-Purpose Output Contract (`Format-Table` + Single-Line JSON)

When `output_mode` is `"json"`:
1. Emit a human-readable ASCII table **first** for RMM logs and Raw Console:
   ```powershell
   $results | Format-Table -AutoSize | Out-String -Width 4096 | Write-Output
   ```
2. Emit the single-line compressed JSON envelope as the **very last line** inside `finally`:
   ```powershell
   $payload = [PSCustomObject]@{
       status  = $status
       summary = $summary
       data    = @($results)
       errors  = @($errors)
   }
   $payload | ConvertTo-Json -Depth 4 -Compress
   ```
   - `status`: `'pass'`, `'warning'`, or `'error'`
   - `data`: array of flat PascalCase `[PSCustomObject]` items (renders directly into the Structured Results evidence table)
   - `errors`: flat string array

## 5. Strict Multi-Tenant Redaction Contract

Use only approved synthetic defaults/placeholders in examples and defaults:
- `contoso.com`, `example.com`, `jsmith@example.com`, `domain.local`
- `198.51.100.10`, `10.0.10.25`, `1.1.1.1`, `8.8.8.8`, `PC-LAB-01`
- `00000000-0000-0000-0000-000000000000`

## 6. Complete Ready-to-Adapt PowerShell 5.1 Template

```powershell
<#
.SYNOPSIS
    Checks status and startup type for a specified Windows service.
.PSSTORE_META
    {
        "title": "Check Windows Service Status",
        "risk_level": "read_only",
        "ps_edition": "Desktop",
        "requires_admin": false,
        "timeout_seconds": 30,
        "output_mode": "json",
        "params": [
            {"name": "ServiceName", "type": "string", "default": "Spooler"},
            {"name": "IncludeDependent", "type": "bool", "default": false}
        ]
    }
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $false)]
    [string]$ServiceName = 'Spooler',
    [Parameter(Mandatory = $false)]
    [bool]$IncludeDependent = $false
)
$ErrorActionPreference = 'Stop'

$status = 'pass'
$summary = ''
$results = @()
$errors = @()

try {
    $svc = Get-Service -Name $ServiceName -ErrorAction Stop
    $depList = ''
    if ($IncludeDependent) {
        $depList = (($svc.DependentServices | Select-Object -ExpandProperty Name) -join '; ')
    }

    $results = @(
        [PSCustomObject]@{
            Name        = $svc.Name
            DisplayName = $svc.DisplayName
            Status      = [string]$svc.Status
            StartType   = [string]$svc.StartType
            Dependents  = $depList
        }
    )

    if ($svc.Status -ne 'Running') {
        $status = 'warning'
        $summary = "Service '$ServiceName' is currently $($svc.Status)."
    } else {
        $summary = "Service '$ServiceName' is running normally."
    }

    $results | Format-Table -AutoSize | Out-String -Width 4096 | Write-Output
} catch {
    $status = 'error'
    $errors += $_.Exception.Message
    $summary = "Failed to inspect service '$ServiceName': $($_.Exception.Message)"
} finally {
    $payload = [PSCustomObject]@{
        status  = $status
        summary = $summary
        data    = @($results)
        errors  = @($errors)
    }
    $payload | ConvertTo-Json -Depth 4 -Compress
}
```
