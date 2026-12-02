"""Tests of the warning for the custom rules (<board>.kicad_dru) of run_drc,
get_drc_violations and export_drc_report.

kicad-cli loads the rules with no message for an error in the file (LoadBoard of KiCad
8.0.9, 9.0.9 and 10.0.8: "catch( ... )"): with a syntax error, the DRC runs with no custom
rules. Measured with kicad-cli 10.0.8 (spike/kicad-versions/README.md, 2026-12-02). A
fake kicad-cli writes the report: the tests need no KiCad.
"""

import asyncio

import pytest

from kicad_workbench.tools import validation

CLEARANCE = {
    "type": "clearance",
    "description": "Clearance violation",
    "severity": "error",
    "items": [],
}
WARNING = "kicad-cli does not report an error in this file"


@pytest.fixture
def rules(fake_drc):
    """A board with custom rules, and no violation."""
    fake_drc.violations = lambda args: []
    path = fake_drc.pcb.with_suffix(".kicad_dru")
    path.write_text('(version 1)\n(rule "big"\n  (constraint clearance (min 5mm)))\n')
    return fake_drc


def test_a_pass_is_not_confirmed(rules):
    out = asyncio.run(validation.run_drc(str(rules.pcb)))
    assert out.startswith("⚠️ **DRC Check Passed, Custom Rules Not Confirmed**"), out
    assert WARNING in out and f"`{rules.pcb.stem}.kicad_dru`" in out
    assert '"Check rule syntax"' in out


def test_violations_get_the_warning(rules):
    rules.violations = lambda args: [CLEARANCE]
    out = asyncio.run(validation.run_drc(str(rules.pcb)))
    assert out.startswith("❌ **DRC Violations Detected**") and WARNING in out, out


def test_get_drc_violations(rules):
    out = asyncio.run(validation.get_drc_violations(str(rules.pcb)))
    assert out.startswith("⚠️ **No DRC Violations, Custom Rules Not Confirmed**"), out
    rules.violations = lambda args: [CLEARANCE]
    rules.pcb.write_text(rules.pcb.read_text() + " ")  # a new report
    out = asyncio.run(validation.get_drc_violations(str(rules.pcb), "track_width"))
    assert out.startswith("⚠️ **No Matching Violations**") and WARNING in out, out
    out = asyncio.run(validation.get_drc_violations(str(rules.pcb), "clearance"))
    assert out.startswith("# DRC Violations") and WARNING in out, out


def test_export_drc_report(rules, tmp_path):
    out = asyncio.run(validation.export_drc_report(str(rules.pcb), str(tmp_path / "r.json")))
    assert out.startswith("✅ **DRC Report Exported**") and WARNING in out, out


def test_an_other_rules_file_is_not_the_rules_of_the_board(fake_drc):
    # LoadBoard reads only <board>.kicad_dru.
    fake_drc.violations = lambda args: []
    (fake_drc.pcb.parent / "other.kicad_dru").write_text("(version 1)\n")
    out = asyncio.run(validation.run_drc(str(fake_drc.pcb)))
    assert out.startswith("✅ **DRC Check Passed**") and WARNING not in out, out
