# GuideIT Master — Keyboard Shortcuts Reference

Standard text-editing shortcuts (`Ctrl+C`, `Ctrl+V`, `Ctrl+X`, `Ctrl+A`, `Ctrl+Z`) are preserved inside all search inputs, parameter fields, **PlaybookEditorForm** text boxes, **Raw Console**, and **Script Source** previews.

## Global Windows Shortcut
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Win+F8` | Global (OS-wide) | Show / Minimize GuideIT Master |

## Shell Workspace Modes
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Alt+1` | In-App | Playbooks Mode |
| `Alt+2` | In-App | Scripts Mode |
| `Alt+3` | In-App | Split View Mode (Playbooks + Script Runner side-by-side) |

## Navigation & Catalog
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Ctrl+B` | In-App | Toggle active sidebar |
| `Ctrl+O` | In-App | Open scripts folder (`powershell_scripts/` in dev, `user_scripts/` when frozen) |
| `Ctrl+F` | In-App | Search inside active Playbook (`Alt+1` / Split Playbooks pane) or focus Script Search Box (`Alt+2` / Split Scripts pane) |
| `Ctrl+Shift+F` | In-App | Open In-Pane Regex Find & Extract bar (`PlaybookViewer`, Raw Console, Script Source, Script Editor, Drafts Inbox) |
| `F5` | In-App | Sync scripts & validate/re-index playbooks |
| `Esc` | In-App | Dismiss Explain bubble / close open in-pane Find bar first / stop running script / close Omnibox / cancel Playbook Editor (dirty guard) / clear active search |
| `Ctrl+Shift+A` | In-App | Check all visible scripts |
| `Ctrl+Shift+O` | In-App | Check all visible `read_only` scripts |
| `Ctrl+Shift+D` | In-App | Clear checked scripts |
| `Ctrl+Alt+Shift+D` | In-App | Open Split-View Diff vs Bundled override (`SplitDiffDialog`) |

## GuideIT Playbooks & Playbook Editor
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Ctrl+K` | In-App | Focus playbook search |
| `Ctrl+Shift+K` | In-App | Focus Unified Omnibox search |
| `Ctrl+T` | In-App | Open Useful Websites & External Tools (`ResourcesDialog`) |
| `Ctrl+R` | In-App | Reset playbook search & filters |
| `Alt+Left` | In-App | Back to previous playbook |
| `Ctrl+Shift+B` | In-App | Copy linked read-only RMM script bundle |
| `Ctrl+D` | In-App | Pin / Unpin favorite playbook or script |
| `Ctrl+N` | In-App | New Playbook (`PlaybookEditorForm`, stack index `1`) |
| `Ctrl+E` | In-App | Edit Selected Playbook (`PlaybookEditorForm`, stack index `1`) |
| `Ctrl+Shift+I` | In-App | Open Import Playbook Drafts inbox (`bridge/drafts/`) |
| `Ctrl+Shift+S` | Editor (`PlaybookEditorForm`) | Save Playbook (validates schema/PII, saves atomically, applies queued reciprocal links, upserts FTS5) — never overrides global `Ctrl+S` |
| `Shift+F7` | Editor (`PlaybookEditorForm` / Drafts) | Open bilingual EN/FR Synonyms popup at cursor (single-step `Ctrl+Z` undo) |
| `Ctrl+Z` | Editor (`PlaybookEditorForm`) | Single-step undo inside any text box (reverses manual edits and applied AI suggestions in one step) |

### Optional Local Ollama Environment Overrides
- `GUIDEIT_OLLAMA_URL` — Override local Ollama endpoint (default `http://127.0.0.1:11434`).
- `GUIDEIT_OLLAMA_MODEL` — Override local Ollama model name (default `qwen3.5:4b`).

## Script Actions & Parameters
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Ctrl+Shift+C` | In-App | Copy raw script |
| `Ctrl+Shift+R` | In-App | Copy RMM-ready script |
| `Ctrl+Enter` / `Ctrl+Return` | In-App | Test locally on my PC |
| `Shift+F5` | In-App | Stop running script |
| `Ctrl+Alt+R` | In-App | Reset parameter defaults |

## Workstation Tabs & Ticket Reporting
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Ctrl+1` | In-App | Structured Results tab |
| `Ctrl+2` | In-App | Raw Console tab |
| `Ctrl+3` | In-App | Script Source tab |
| `Ctrl+4` | In-App | Run History tab |
| `Ctrl+Shift+T` | In-App | Copy ticket report (honors `🛡️ Scrub PII` toggle) |
| `Ctrl+S` | In-App | Save HTML execution report (honors `🛡️ Scrub PII` toggle) |
| `Ctrl+Alt+P` | In-App | Copy PII-scrubbed selection or active Raw Console / Playbook output |
| `Ctrl+Alt+Q` | In-App | Open Smart Entity Extractor modal (`EntityExtractorDialog`) |
| `Ctrl+L` | In-App | Clear Raw Console |

## Window & Application
| Shortcut | Scope | Action |
| :--- | :--- | :--- |
| `Ctrl+=` / `Ctrl++` | In-App | Increase window opacity (+5%) |
| `Ctrl+-` | In-App | Decrease window opacity (-5%) |
| `Ctrl+0` | In-App | Reset window opacity (100%) |
| `Alt+T` | In-App | Toggle Always-on-Top Pin (`📌` header button; persisted in `user_state.json`) |
| `Ctrl+Q` | In-App | Quit GuideIT Master |
