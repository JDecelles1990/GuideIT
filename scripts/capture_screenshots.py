"""Capture sanitized desktop screenshots of GuideIT Master for README showcase.

Runs strictly inside an isolated temporary GUIDEIT_DATA_DIR with synthetic
Run History rows (zero live PowerShell execution, zero real-machine PII).
"""

from __future__ import annotations

import gc
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
OUTPUT_DIR = REPO_ROOT / "docs" / "screenshots"
TARGET_WIDTH = 1280
TARGET_HEIGHT = 720
MIN_FILE_BYTES = 10 * 1024
WAIT_MS = 550
FAILSAFE_MS = 25000


def _ensure_sandbox_env(tmp_dir_path: str) -> None:
    """Force isolated writable data dir and live desktop Qt rendering before imports."""
    os.environ["GUIDEIT_DATA_DIR"] = tmp_dir_path
    if os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen":
        os.environ.pop("QT_QPA_PLATFORM", None)
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))


def _validate_png(path: Path) -> tuple[int, int, int, float, int]:
    """Validate screenshot exists, exceeds 10 KB, and is not blank/solid-colored."""
    from PySide6.QtGui import QImage

    if not path.is_file():
        raise RuntimeError(f"Screenshot missing: {path}")
    size_bytes = path.stat().st_size
    if size_bytes <= MIN_FILE_BYTES:
        raise RuntimeError(
            f"Screenshot too small ({size_bytes} bytes <= {MIN_FILE_BYTES}): {path}"
        )

    img = QImage(str(path))
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        raise RuntimeError(f"Failed to decode captured PNG: {path}")

    rgb_img = img.convertToFormat(QImage.Format.Format_RGB32)
    w, h = rgb_img.width(), rgb_img.height()
    stride = 8
    luminances: list[float] = []
    distinct_colors: set[int] = set()

    for y in range(0, h, stride):
        for x in range(0, w, stride):
            px = rgb_img.pixel(x, y) & 0x00FFFFFF
            distinct_colors.add(px)
            r = (px >> 16) & 0xFF
            g = (px >> 8) & 0xFF
            b = px & 0xFF
            luminances.append(0.2126 * r + 0.7152 * g + 0.0722 * b)

    if not luminances:
        raise RuntimeError(f"No pixels sampled from screenshot: {path}")

    mean_lum = sum(luminances) / len(luminances)
    variance = sum((val - mean_lum) ** 2 for val in luminances) / len(luminances)
    if variance <= 1.0 or len(distinct_colors) <= 16:
        raise RuntimeError(
            f"Screenshot appears blank/solid-colored (variance={variance:.2f}, "
            f"distinct_colors={len(distinct_colors)}): {path}"
        )

    return w, h, size_bytes, variance, len(distinct_colors)


def _wait_ui(app, ms: int = WAIT_MS) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    app.processEvents()
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    app.processEvents()


def _save_widget_capture(widget, dest: Path, *, use_screen_grab: bool = False) -> None:
    from PySide6.QtGui import QGuiApplication

    pixmap = None
    if use_screen_grab:
        screen = widget.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            pixmap = screen.grabWindow(int(widget.winId()))
    if pixmap is None or pixmap.isNull():
        pixmap = widget.grab()
    if pixmap.isNull() or not pixmap.save(str(dest), "PNG"):
        raise RuntimeError(f"Failed to save screenshot PNG to {dest}")


def _seed_demo_history(window):
    """Insert 3 completely fictional Run History records into temp powershell_store.db."""
    from guideit_master.psstore.repositories.catalog_repo import RunHistoryRecord
    from guideit_master.psstore.services.runner import RunResult

    repo = window.scripts_workspace.repo
    net_script = repo.get_script_by_path("02_Network/Test-NetworkQuality.ps1")
    disk_script = repo.get_script_by_path("01_System/Get-DiskSpaceReport.ps1")
    if net_script is None or net_script.id is None:
        raise RuntimeError("Missing bundled script: 02_Network/Test-NetworkQuality.ps1")

    net_warn_data = [
        {
            "Host": "WKS-DEMO-01",
            "Tenant": "Contoso Demo",
            "Target": "edge-01.contoso.example",
            "ResolvedIP": "192.0.2.10",
            "AvgLatencyMs": "42.8 ms",
            "JitterMs": "34.2 ms",
            "PacketLoss": "2.0%",
            "QualityRating": "Fair / Degraded",
        },
        {
            "Host": "WKS-DEMO-01",
            "Tenant": "Contoso Demo",
            "Target": "voip-gw.contoso.example",
            "ResolvedIP": "198.51.100.10",
            "AvgLatencyMs": "48.1 ms",
            "JitterMs": "31.5 ms",
            "PacketLoss": "1.0%",
            "QualityRating": "Fair / Degraded",
        },
    ]
    net_warn_summary = (
        "Warning: Elevated jitter (34.2 ms) from WKS-DEMO-01 to 192.0.2.10 (Contoso Demo)."
    )
    net_warn_json = json.dumps(
        {
            "status": "warning",
            "summary": net_warn_summary,
            "data": net_warn_data,
            "errors": [],
        },
        ensure_ascii=False,
    )
    net_warn_raw = (
        "Metric                    Value\n"
        "------                    -----\n"
        "Source Workstation        WKS-DEMO-01 (Contoso Demo)\n"
        "Target Host               192.0.2.10\n"
        "Average Latency           42.8 ms\n"
        "Jitter                    34.2 ms\n"
        "Packet Loss               2.0%\n\n"
        f"{net_warn_json}\n"
    )
    repo.log_run(
        RunHistoryRecord(
            script_id=net_script.id,
            duration_ms=1680,
            exit_code=0,
            status="warning",
            summary=net_warn_summary,
            parameters_json=json.dumps(
                {
                    "TargetHost": "192.0.2.10",
                    "PingCount": 10,
                    "MaxAcceptableLatencyMs": 100,
                }
            ),
            raw_output=net_warn_raw,
            json_payload=net_warn_json,
        )
    )

    net_pass_data = [
        {
            "Workstation": "WKS-DEMO-01",
            "TargetHost": "edge-01.contoso.example",
            "ResolvedIP": "192.0.2.10",
            "PacketsSent": 10,
            "PacketsReceived": 10,
            "Loss": "0%",
            "AvgLatencyMs": "14.6 ms",
            "JitterMs": "2.1 ms",
            "QualityRating": "Good / Stable",
        },
        {
            "Workstation": "WKS-DEMO-01",
            "TargetHost": "dns-01.contoso.example",
            "ResolvedIP": "192.0.2.53",
            "PacketsSent": 10,
            "PacketsReceived": 10,
            "Loss": "0%",
            "AvgLatencyMs": "9.4 ms",
            "JitterMs": "1.3 ms",
            "QualityRating": "Good / Stable",
        },
        {
            "Workstation": "WKS-DEMO-01",
            "TargetHost": "voip-gw.contoso.example",
            "ResolvedIP": "198.51.100.10",
            "PacketsSent": 10,
            "PacketsReceived": 10,
            "Loss": "0%",
            "AvgLatencyMs": "18.2 ms",
            "JitterMs": "2.8 ms",
            "QualityRating": "Good / Stable",
        },
    ]
    net_pass_summary = (
        "Network connection from WKS-DEMO-01 (Contoso Demo) to 192.0.2.10 is healthy. "
        "Avg: 14.6 ms | Jitter: 2.1 ms | Loss: 0%."
    )
    net_pass_json = json.dumps(
        {
            "status": "pass",
            "summary": net_pass_summary,
            "data": net_pass_data,
            "errors": [],
        },
        ensure_ascii=False,
    )
    net_pass_raw = (
        "Metric                    Value\n"
        "------                    -----\n"
        "Source Workstation        WKS-DEMO-01 (Contoso Demo)\n"
        "Probe Method              ICMP Ping\n"
        "Target Host               edge-01.contoso.example (192.0.2.10)\n"
        "Packets (Sent / Recv)     10 / 10\n"
        "Packet Loss               0%\n"
        "Latency (Min/Avg/Max)     11 ms / 14.6 ms / 19 ms\n"
        "Jitter                    2.1 ms\n"
        "Overall Quality           Good / Stable\n\n"
        f"{net_pass_json}\n"
    )
    repo.log_run(
        RunHistoryRecord(
            script_id=net_script.id,
            duration_ms=1240,
            exit_code=0,
            status="pass",
            summary=net_pass_summary,
            parameters_json=json.dumps(
                {
                    "TargetHost": "192.0.2.10",
                    "PingCount": 10,
                    "MaxAcceptableLatencyMs": 100,
                }
            ),
            raw_output=net_pass_raw,
            json_payload=net_pass_json,
        )
    )

    if disk_script is not None and disk_script.id is not None:
        disk_data = [
            {
                "Workstation": "WKS-DEMO-01",
                "DeviceID": "C:",
                "VolumeName": "Contoso-OS",
                "TotalGB": 512.0,
                "FreeGB": 184.5,
                "PercentFree": 36.0,
                "LowDiskSpace": False,
            },
            {
                "Workstation": "WKS-DEMO-01",
                "DeviceID": "D:",
                "VolumeName": "Contoso-Data",
                "TotalGB": 1024.0,
                "FreeGB": 612.8,
                "PercentFree": 59.8,
                "LowDiskSpace": False,
            },
        ]
        disk_summary = (
            "All fixed volumes on WKS-DEMO-01 (Contoso Demo) are above the 15% free space threshold."
        )
        disk_json = json.dumps(
            {"status": "pass", "summary": disk_summary, "data": disk_data, "errors": []},
            ensure_ascii=False,
        )
        repo.log_run(
            RunHistoryRecord(
                script_id=disk_script.id,
                duration_ms=640,
                exit_code=0,
                status="pass",
                summary=disk_summary,
                parameters_json=json.dumps({"LowSpaceThresholdPercent": 15}),
                raw_output=f"DeviceID VolumeName TotalGB FreeGB\nC: Contoso-OS 512.0 184.5\n\n{disk_json}\n",
                json_payload=disk_json,
            )
        )

    return RunResult(
        script_id=net_script.id,
        duration_ms=1240,
        exit_code=0,
        status="pass",
        summary=net_pass_summary,
        data=net_pass_data,
        errors=[],
        raw_output=net_pass_raw,
        raw_json=net_pass_json,
        script_title=net_script.title,
        script_category=net_script.category,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="guideit_screenshots_", ignore_cleanup_errors=True
    ) as tmp_dir_name:
        _ensure_sandbox_env(tmp_dir_name)

        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QFont, QGuiApplication
        from PySide6.QtWidgets import QApplication

        from guideit_master.ui.effects import install_button_fx
        from guideit_master.ui.shell_window import (
            MODE_PLAYBOOKS,
            MODE_SCRIPTS,
            MODE_SPLIT,
            UnifiedShellWindow,
        )
        from guideit_master.ui.tooltip_fx import install_tooltip_fx
        from guideit_master.ui.unified_theme import DARK_THEME_QSS
        from guideit_master.guideit.ui.widgets.resources_dialog import ResourcesDialog

        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

        app = QApplication.instance() or QApplication(sys.argv)
        app.setApplicationName("GuideIT Master")
        app.setQuitOnLastWindowClosed(False)
        app.setFont(QFont("Segoe UI", 10))
        if app.styleSheet() != DARK_THEME_QSS:
            app.setStyleSheet(DARK_THEME_QSS)
        install_button_fx(app)
        install_tooltip_fx(app)

        window = UnifiedShellWindow()

        failsafe_triggered = False
        failsafe_timer = QTimer()
        failsafe_timer.setSingleShot(True)

        def _on_failsafe() -> None:
            nonlocal failsafe_triggered
            failsafe_triggered = True
            print("ERROR: Screenshot capture failsafe timeout (25s) triggered.", file=sys.stderr)
            try:
                window.quit_application()
            finally:
                app.exit(1)

        failsafe_timer.timeout.connect(_on_failsafe)
        failsafe_timer.start(FAILSAFE_MS)

        captured_paths: list[Path] = []
        try:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                w = min(TARGET_WIDTH, avail.width())
                h = min(TARGET_HEIGHT, avail.height())
                x = avail.left() + max(0, (avail.width() - w) // 2)
                y = avail.top() + max(0, (avail.height() - h) // 2)
                window.setGeometry(x, y, w, h)
            else:
                window.resize(TARGET_WIDTH, TARGET_HEIGHT)

            window.opacity_slider.setValue(100)
            window.setWindowOpacity(1.0)
            window.show()
            window.raise_()
            window.activateWindow()
            _wait_ui(app, 600)

            demo_run_result = _seed_demo_history(window)
            net_params = {
                "TargetHost": "192.0.2.10",
                "PingCount": 10,
                "MaxAcceptableLatencyMs": 100,
            }

            # Preload synthetic script results & history (no live execution)
            sc = window.scripts_workspace
            pb = window.playbooks_workspace

            # 1. hero.png — Split View (Playbook + Linked Script Runner)
            pb.navigate_to_playbook("net-003")
            sc.select_and_preload_script("02_Network/Test-NetworkQuality.ps1", net_params)
            sc.console_view.display_run_result(demo_run_result)
            sc.console_view.clear_raw_output()
            sc.console_view.append_raw_output(demo_run_result.raw_output)
            if sc._current_script and sc._current_script.id:
                sc.console_view.display_history(
                    sc.repo.get_history_for_script(sc._current_script.id)
                )
            window.set_mode(MODE_SPLIT)
            window.mode_splitter.setSizes([640, 640])
            _wait_ui(app, 550)
            hero_path = OUTPUT_DIR / "hero.png"
            _save_widget_capture(window, hero_path)
            captured_paths.append(hero_path)

            # 2. playbooks.png — Full Playbooks Workspace with active filter & Quick Access
            window.set_mode(MODE_PLAYBOOKS)
            if not pb._sidebar_expanded:
                pb.toggle_sidebar()
            window.user_state_service.toggle_favorite_playbook("id-001")
            window.user_state_service.toggle_favorite_playbook("net-003")
            pb.refresh_favorites_and_recents_strip()
            pb.filter_sidebar.select_domain_filter("01_Identity_AD_Entra", emit_signal=True)
            pb.navigate_to_playbook("id-001")
            pb.splitter.setSizes([245, 290, 725])
            _wait_ui(app, 550)
            playbooks_path = OUTPUT_DIR / "playbooks.png"
            _save_widget_capture(window, playbooks_path)
            captured_paths.append(playbooks_path)

            # 3. scripts_workstation.png — Full 3-pane PowerShellStore Workstation
            window.set_mode(MODE_SCRIPTS)
            if not sc._sidebar_expanded:
                sc.toggle_sidebar()
            sc.sidebar.reset_filters(emit_signal=True)
            sc.select_and_preload_script("02_Network/Test-NetworkQuality.ps1", net_params)
            sc.console_view.display_run_result(demo_run_result)
            sc.console_view.setCurrentIndex(0)
            sc.splitter.setSizes([190, 310, 760])
            _wait_ui(app, 550)
            scripts_path = OUTPUT_DIR / "scripts_workstation.png"
            _save_widget_capture(window, scripts_path)
            captured_paths.append(scripts_path)

            # 4. unified_search.png — Bilingual Unified Omnibox (Ctrl+Shift+K)
            window.set_mode(MODE_PLAYBOOKS)
            pb.reset_all()
            pb.navigate_to_playbook("id-001")
            pb.splitter.setSizes([245, 290, 725])
            _wait_ui(app, 450)
            window.run_unified_search("compte verrouille")
            _wait_ui(app, 550)
            popup_geom = window.omnibox_popup.geometry()
            outside_bounds = not window.rect().contains(popup_geom)
            unified_path = OUTPUT_DIR / "unified_search.png"
            _save_widget_capture(window, unified_path, use_screen_grab=outside_bounds)
            captured_paths.append(unified_path)
            window.omnibox_popup.hide()

            # 5. resources_dialog.png — External Tools Directory (ResourcesDialog / Ctrl+T)
            dlg = ResourcesDialog(root_dir=pb.root_dir, parent=window)
            dlg.resize(920, 620)
            win_geo = window.geometry()
            dlg.move(
                win_geo.left() + max(0, (win_geo.width() - dlg.width()) // 2),
                win_geo.top() + max(0, (win_geo.height() - dlg.height()) // 2),
            )
            dlg.show()
            dlg.raise_()
            _wait_ui(app, 550)
            resources_path = OUTPUT_DIR / "resources_dialog.png"
            _save_widget_capture(dlg, resources_path)
            captured_paths.append(resources_path)
            dlg.close()
            dlg.deleteLater()
            app.processEvents()
        finally:
            failsafe_timer.stop()
            window.quit_application()
            app.processEvents()
            gc.collect()

        if failsafe_triggered:
            return 1

        print("Captured and validated GuideIT Master screenshots:")
        for png_path in captured_paths:
            w, h, size_bytes, variance, distinct = _validate_png(png_path)
            print(
                f"  [OK] {png_path.relative_to(REPO_ROOT).as_posix()}  "
                f"{w}x{h}  {size_bytes / 1024:.1f} KB  "
                f"variance={variance:.1f}  colors={distinct}"
            )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
