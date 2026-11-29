"""Tests of sexpr.kicad_layout: the layout of the items that KiCad 10.0.8 saves (measured
with "kicad-cli sch upgrade --force"; spike/kicad-versions/save_order_check.py)."""

from kicad_workbench.parsers.sexpr import kicad_layout


def test_a_label():
    item = (
        '(label "NETA" (at 228.6 50.8 0) (effects (font (size 1.27 1.27)) '
        '(justify left bottom)) (uuid "ce5eb93b-2c82-4bbb-aec0-74625beba663"))'
    )
    assert kicad_layout(item) == (
        '\t(label "NETA"\n'
        "\t\t(at 228.6 50.8 0)\n"
        "\t\t(effects\n"
        "\t\t\t(font\n"
        "\t\t\t\t(size 1.27 1.27)\n"
        "\t\t\t)\n"
        "\t\t\t(justify left bottom)\n"
        "\t\t)\n"
        '\t\t(uuid "ce5eb93b-2c82-4bbb-aec0-74625beba663")\n'
        "\t)\n"
    )


def test_the_points_of_a_wire_on_one_line():
    item = (
        "(wire (pts (xy 220.98 63.5) (xy 228.6 63.5)) (stroke (width 0) (type default)) "
        '(uuid "b5001c1b-d861-4afb-a3e2-0eee8759ba88"))'
    )
    assert kicad_layout(item) == (
        "\t(wire\n"
        "\t\t(pts\n"
        "\t\t\t(xy 220.98 63.5) (xy 228.6 63.5)\n"
        "\t\t)\n"
        "\t\t(stroke\n"
        "\t\t\t(width 0)\n"
        "\t\t\t(type default)\n"
        "\t\t)\n"
        '\t\t(uuid "b5001c1b-d861-4afb-a3e2-0eee8759ba88")\n'
        "\t)\n"
    )


def test_a_list_with_no_list_stays_on_one_line():
    assert kicad_layout('(junction (at 1 2) (diameter 0) (uuid "a"))', 2) == (
        '\t\t(junction\n\t\t\t(at 1 2)\n\t\t\t(diameter 0)\n\t\t\t(uuid "a")\n\t\t)\n'
    )
    assert kicad_layout("(at 1 2 0)", 1) == "\t(at 1 2 0)\n"


def test_many_points_go_to_the_next_line_at_the_column_limit():
    points = " ".join(f"(xy {n}.123456 {n}.654321)" for n in range(8))
    lines = kicad_layout(f"(pts {points})", 1).split("\n")
    assert lines[0] == "\t(pts"
    # A list (xy ...) follows the one before it while the line is shorter than 99.
    assert all(len(line) < 99 + len(" (xy 7.123456 7.654321)") for line in lines)
    assert len([line for line in lines if line.startswith("\t\t(xy")]) >= 2


def test_tokens_after_the_wrap_column():
    members = " ".join(f'"{n:08d}-0000-0000-0000-000000000000"' for n in range(3))
    text = kicad_layout(f"(members {members})", 1)
    # A space after column 72 is a line break; the ")" then is on a line of its own.
    assert text.startswith('\t(members "00000000-0000-0000-0000-000000000000"')
    assert '\n\t\t"' in text and text.endswith("\n\t)\n")


def test_a_quoted_text_keeps_its_escapes():
    assert kicad_layout('(label "A \\"B\\" \\\\C" (uuid "x"))') == (
        '\t(label "A \\"B\\" \\\\C"\n\t\t(uuid "x")\n\t)\n'
    )
