"""Lightweight Qt Signal event bus decoupling GuideIT and PowerShellStore modules."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class AppEventBus(QObject):
    """Central event bus coordinated by UnifiedShellWindow.

    Ensures GuideIT UI widgets and PowerShellStore UI widgets never cross-import
    each other directly.
    """

    open_script_requested = Signal(str, dict, bool)  # (relative_path, param_overrides, split_view)
    copy_script_requested = Signal(str, dict, bool)  # (relative_path, param_overrides, rmm_ready)
    copy_scripts_bundle_requested = Signal(list, bool)  # (relative_paths, rmm_ready)
    select_scripts_batch_requested = Signal(list)       # (relative_paths,)
    run_script_requested = Signal(str, dict)         # (relative_path, param_overrides)
    open_playbook_requested = Signal(str, bool)      # (playbook_id, split_view)
    search_guideit_requested = Signal(str)           # (query_text,)
    draft_promoted = Signal(str, str)                # (playbook_id, promoted_file_path)
    catalog_synced = Signal()
    playbooks_reindexed = Signal()
    user_state_changed = Signal()
    status_toast_requested = Signal(str, int)        # (message, timeout_ms)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
