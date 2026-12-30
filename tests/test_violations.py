"""Tests of the tables of the violations."""

from kicad_workbench.utils.violations import Violation, short_table


def violations(count, rule, severity="warning"):
    return [Violation(severity, rule, "Text", "", (n, 0.0), ["Pad"]) for n in range(count)]


def test_many_violations_are_counted():
    text = short_table([*violations(40, "silk_overlap"), *violations(2, "clearance", "error")])
    assert "| warning | silk_overlap | 40 |" in text and "The first 30:" in text
    first = text.partition("The first 30:")[2]
    assert first.count("| error | clearance |") == 2 and first.count("silk_overlap") == 28


def test_a_few_violations_have_no_counts():
    assert "Count" not in short_table(violations(30, "silk_overlap"))
