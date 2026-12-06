"""Regression tests for ParameterFormWidget overlap/SpinBox width and ConsoleView table density."""

from __future__ import annotations

import json

from PySide6.QtWidgets import QCheckBox, QLabel, QLineEdit, QSpinBox

from guideit_master.psstore.repositories.catalog_repo import ScriptRecord
from guideit_master.psstore.services.runner import RunResult
from guideit_master.psstore.ui.console_view import ConsoleView
from guideit_master.psstore.ui.parameter_form import ParameterFormWidget


def _make_script(name: str, params: list[dict]) -> ScriptRecord:
    return ScriptRecord(
        relative_path=f"01_System/{name}.ps1",
        category="System",
        filename=f"{name}.ps1",
        title=name,
        params=params,
    )


def test_parameter_form_clears_old_widgets_and_compacts_spinbox(qapp) -> None:
    form = ParameterFormWidget()
    form.resize(700, 220)
    form.show()

    script_a = _make_script(
        "Get-ADReplicationAndTime",
        [
            {"name": "IncludeRepadmin", "type": "bool", "default": False},
            {"name": "MaxSkewSeconds", "type": "int", "default": 60, "min": 1, "max": 300},
        ],
    )
    script_b = _make_script(
        "Get-RecentEventErrors",
        [
            {"name": "HoursBack", "type": "int", "default": 24, "min": 1, "max": 720},
            {"name": "MaxEvents", "type": "int", "default": 30, "min": 1, "max": 500},
            {"name": "LogFilter", "type": "string", "default": "System"},
        ],
    )
    script_empty = _make_script("Get-Simple", [])

    form.load_script(script_a)
    qapp.processEvents()
    assert len(form.form_container.findChildren(QCheckBox)) == 1
    assert len(form.form_container.findChildren(QSpinBox)) == 1
    spin_a = form.form_container.findChildren(QSpinBox)[0]
    assert spin_a.width() <= 140

    # Switch to script B: old checkbox and labels must be gone (zero overlapping widgets)
    form.load_script(script_b)
    qapp.processEvents()
    assert form.form_container.findChildren(QCheckBox) == []
    labels_b = [lbl.text() for lbl in form.form_container.findChildren(QLabel)]
    assert labels_b == ["$HoursBack:", "$MaxEvents:", "$LogFilter:"]
    spins_b = form.form_container.findChildren(QSpinBox)
    assert len(spins_b) == 2
    assert all(sp.width() <= 140 for sp in spins_b)
    assert len(form.form_container.findChildren(QLineEdit)) == 3  # 2 QSpinBox internals + 1 string input
    assert set(form.get_parameter_values().keys()) == {"HoursBack", "MaxEvents", "LogFilter"}

    # Switch to no-param script: all prior inputs must be cleared cleanly
    form.load_script(script_empty)
    qapp.processEvents()
    assert form.form_container.findChildren(QSpinBox) == []
    assert [lbl.text() for lbl in form.form_container.findChildren(QLabel)] == [
        "No configurable parameters. Script runs with default configuration."
    ]
    form.close()


def test_console_view_compact_header_and_visible_evidence_rows_with_errors(qapp) -> None:
    console = ConsoleView()
    console.resize(740, 440)
    console.show()

    res = RunResult(
        script_id=1,
        duration_ms=1250,
        exit_code=0,
        status="error",
        summary="Batch finished: 7/10 passed, 2 warning(s), 1 failed.",
        data=[
            {"Step": f"{i}/10", "Script": f"Diagnostic {i}", "Category": "System"}
            for i in range(1, 11)
        ],
        errors=["[Get BitLocker] access denied"],
        raw_output="batch output",
        raw_json=json.dumps({"status": "error", "summary": "Batch finished", "data": [], "errors": []}),
        script_title="Batch Run",
        script_category="System",
    )
    console.display_run_result(res)
    qapp.processEvents()

    assert console.data_table.objectName() == "EvidenceTable"
    assert console.data_table.horizontalHeader().height() <= 30
    assert console.data_table.height() >= 140
    assert console.errors_box.isVisible() is True
    assert console.errors_box.height() <= 72
    console.close()
