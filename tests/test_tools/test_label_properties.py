"""Tests for set_label_properties (tools/label_properties.py, parsers/sch_labels.py).
spike/kicad-versions/label_properties_check.py compares the tool with the Label
Properties dialog of the schematic editor of KiCad 10.0.8 and 10.0.7."""

import asyncio

import pytest

from kicad_workbench.parsers.sch_geometry import (
    SYM_MIRROR_X,
    SYM_MIRROR_Y,
    SYM_ORIENT_0,
    SYM_ORIENT_90,
    SYM_ORIENT_180,
    SYM_ORIENT_270,
)
from kicad_workbench.parsers.sch_labels import (
    DOWN,
    LEFT,
    RIGHT,
    UP,
    PointItem,
    UnknownLabelError,
    autoplace_fields,
    body_length,
    line_box_holds,
    line_spin,
    orientation_for_point,
    pin_spin,
    spin_of,
    text_pen_width,
)
from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import label_properties, schematic_editor, schematic_items

from .installed_kicad import write_schematic
from .test_placed_symbol import add, lib  # noqa: F401 (lib: a fixture)

S = schematic_items.ItemSelector

# The outline of the global label "GPIO12" (input, 1.27 mm) at (100.33, 49.53), angle 0,
# from the SVG of kicad-cli 10.0.8 (label_outline.global_label_outline).
GPIO12_OUTLINE = [
    (1003300, 495300),
    (1014413, 508004),
    (1096697, 508004),
    (1096697, 495300),
    (1096697, 482596),
    (1014413, 482596),
]


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(label_properties, "get_kicad_version", version)
    monkeypatch.setattr(schematic_items, "get_kicad_version", version)


@pytest.fixture
def outline(monkeypatch):
    """The outline of the GPIO12 label at the point of the label, for each text (the
    tests do not run kicad-cli)."""

    def measured(label, _project, _version):
        at = parse(label).first("at")
        x, y = round(at.number(0) * 10000), round(at.number(1) * 10000)
        return [(px - 1003300 + x, py - 495300 + y) for px, py in GPIO12_OUTLINE]

    monkeypatch.setattr(label_properties, "global_label_outline", measured)


class TestModel:
    @pytest.mark.parametrize(
        "angle, justify, spin",
        [(0, "left", RIGHT), (180, "right", LEFT), (90, "left", UP), (270, "right", DOWN)],
    )
    def test_the_spin_of_the_file(self, angle, justify, spin):
        assert spin_of(angle, justify) == spin

    @pytest.mark.parametrize(
        "pin, orientation, spin",
        [
            (90, SYM_ORIENT_0, DOWN),  # A pin that goes up: the label goes down.
            (270, SYM_ORIENT_0, UP),
            (0, SYM_ORIENT_0, LEFT),
            (180, SYM_ORIENT_0, RIGHT),
            (270, SYM_ORIENT_90, LEFT),  # The upper pin goes to the left.
            (270, SYM_ORIENT_270, RIGHT),
            (270, SYM_ORIENT_180, DOWN),
            (270, SYM_ORIENT_0 | SYM_MIRROR_X, DOWN),
            (0, SYM_ORIENT_0 | SYM_MIRROR_Y, RIGHT),
            (270, SYM_ORIENT_90 | SYM_MIRROR_Y, RIGHT),
        ],
    )
    def test_the_spin_of_a_pin(self, pin, orientation, spin):
        assert pin_spin(pin, orientation) == spin

    def test_the_spin_of_a_line(self):
        assert line_spin((0, 0), (100, 0), (100, 0)) == RIGHT
        assert line_spin((0, 0), (100, 0), (0, 0)) == LEFT
        assert line_spin((100, 0), (0, 0), (0, 0)) == LEFT
        assert line_spin((0, 0), (0, 100), (0, 100)) == DOWN
        assert line_spin((0, 0), (0, 100), (0, 50)) == UP
        # 45 degrees is horizontal, -45 is vertical (-45 < angle <= 45).
        assert line_spin((0, 0), (100, 100), (100, 100)) == RIGHT
        assert line_spin((0, 0), (100, -100), (100, -100)) == UP

    def test_the_box_of_a_line(self):
        assert line_box_holds((0, 0), (100, 0), 0, (101, 0))
        assert not line_box_holds((0, 0), (100, 0), 0, (102, 0))
        assert line_box_holds((0, 0), (100, 0), 1524, (0, -762))
        assert not line_box_holds((0, 0), (100, 0), 1524, (0, -763))

    def test_the_order_of_the_r_tree(self):
        pin = PointItem("a pin", frozenset({LEFT}), True)
        wire = PointItem("a wire", frozenset({RIGHT}), True)
        assert orientation_for_point(UP, []) == UP
        assert orientation_for_point(UP, [pin, pin]) == LEFT
        with pytest.raises(UnknownLabelError, match="R-tree"):
            orientation_for_point(UP, [pin, wire])
        with pytest.raises(UnknownLabelError, match="not in the file"):
            orientation_for_point(UP, [PointItem("an entry", frozenset(), None)])

    def test_the_pen_and_the_length(self):
        assert text_pen_width(12700, 12700, 0, False) == 1588
        assert text_pen_width(12700, 12700, 0, True) == 2540
        assert text_pen_width(12700, 12700, 5000, False) == 3175  # 1/4 of the size
        assert body_length(GPIO12_OUTLINE, 1588) == 94985

    def test_the_fields_of_a_global_label(self):
        # Measured in the dialog of KiCad 10.0.8: the label GPIO12 at (100, 53.81) down.
        places = autoplace_fields(
            DOWN, True, (1000000, 538100), 12700, 3810, 1588, 94985, [(True, 12700)]
        )
        assert [(p.position, p.angle, p.justify) for p in places] == [
            ((1000000, 636895), 90, "right")
        ]

    def test_the_other_fields(self):
        # The fields that are not the intersheet references go across the label, all at
        # the same distance (accumulated grows only after the references field).
        places = autoplace_fields(
            RIGHT,
            True,
            (0, 0),
            12700,
            3810,
            1588,
            94985,
            [(True, 12700), (False, 12700), (False, 12700)],
        )
        # accumulated: 6350 + 3810 + 1588 + 3810, then 12700 + 3810 after the references.
        assert [p.position for p in places] == [(98795, 0), (0, 38418), (0, 38418)]


def pin_label(tmp_path):
    """R1 at (100, 50) with the global label GPIO12 at its lower pin (100, 53.81), with
    the angle 0 and autoplaced fields."""
    sch = write_schematic(tmp_path, 20260306)
    assert "✅" in add(sch)
    run = asyncio.run
    answer = run(schematic_editor.add_global_label(str(sch), "", "", "GPIO12", "input", 100, 53.81))
    assert answer.startswith("✅"), answer
    text = sch.read_text(encoding="utf-8")
    sch.write_text(
        text.replace("(at 100 53.81 0)", "(at 100 53.81 0)\n\t\t(fields_autoplaced yes)", 1),
        encoding="utf-8",
    )
    return sch


def set_label(sch, selector=None, **kwargs) -> str:
    selector = selector or S(kind="global_label", at=[100, 53.81])
    return asyncio.run(label_properties.set_label_properties(str(sch), selector, **kwargs))


def label_node(sch, head="global_label"):
    return parse(sch.read_text(encoding="utf-8")).first(head)


class TestTool:
    def test_auto_at_a_pin(self, tmp_path, lib, outline):  # noqa: F811
        sch = pin_label(tmp_path)
        answer = set_label(sch, orientation="auto")
        assert answer.startswith("✅"), answer
        assert "Orientation: right -> down" in answer
        node = label_node(sch)
        assert [a.text for a in node.first("at").atoms()] == ["100", "53.81", "270"]
        assert [a.text for a in node.first("effects").first("justify").atoms()] == ["right"]
        refs = node.first("property")
        assert [a.text for a in refs.first("at").atoms()] == ["100", "63.6895", "90"]

    def test_the_text_and_the_shape(self, tmp_path, lib, outline):  # noqa: F811
        sch = pin_label(tmp_path)
        answer = set_label(sch, text="SPI/MOSI", shape="output")
        assert answer.startswith("✅"), answer
        node = label_node(sch)
        assert node.value(0) == "SPI{slash}MOSI"
        assert node.first("shape").value(0) == "output"

    def test_no_change(self, tmp_path, lib, outline):  # noqa: F811
        sch = pin_label(tmp_path)
        assert set_label(sch, orientation="auto").startswith("✅")
        before = sch.read_bytes()
        assert set_label(sch).startswith("✅ No change")
        assert sch.read_bytes() == before

    def test_the_text_of_the_label_again(self, tmp_path, lib):  # noqa: F811
        # OK saves EscapeString( UnescapeString( text ) ): "{colon}" becomes ":".
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert run(
            schematic_editor.add_label(str(sch), "A", 100, 50, snap_to_grid=False)
        ).startswith("✅")
        text = sch.read_text(encoding="utf-8").replace('(label "A"', '(label "A{colon}B"', 1)
        sch.write_text(text, encoding="utf-8")
        answer = set_label(sch, S(kind="label", at=[100, 50]))
        assert answer.startswith("✅"), answer
        assert label_node(sch, "label").value(0) == "A:B"

    def test_the_refusals(self, tmp_path, lib, outline):  # noqa: F811
        sch = pin_label(tmp_path)
        assert "line break" in set_label(sch, text="A\nB")
        assert "empty" in set_label(sch, text="")
        run = asyncio.run
        assert run(
            schematic_editor.add_label(str(sch), "LOC", 120, 50, snap_to_grid=False)
        ).startswith("✅")
        local = S(kind="label", at=[120, 50])
        assert "has no shape" in set_label(sch, local, shape="output")
        assert "no Auto-rotate" in set_label(sch, local, orientation="auto")
        hier = run(
            schematic_editor.add_hierarchical_label(
                str(sch), "", "", "H", "input", 140, 50, snap_to_grid=False
            )
        )
        assert hier.startswith("✅")
        answer = set_label(sch, S(kind="hierarchical_label", at=[140, 50]), shape="output")
        assert "sheet pins" in answer
        answer = set_label(sch, S(kind="symbol", reference="R1"), text="X")
        assert answer.startswith("❌") and "is not a label" in answer

    def test_two_items_that_give_other_orientations(self, tmp_path, lib, outline):  # noqa: F811
        # A wire that ends at the pin from the right gives LEFT, the pin gives DOWN: KiCad
        # takes the last one in the order of its R-tree.
        sch = pin_label(tmp_path)
        run = asyncio.run
        assert run(
            schematic_editor.add_wire(str(sch), [[110, 53.81], [100, 53.81]], False)
        ).startswith("✅")
        answer = set_label(sch, orientation="auto")
        assert answer.startswith("❌ Cannot set the properties of the label") and "R-tree" in answer

    def test_an_other_label_with_the_same_text(self, tmp_path, lib, outline):  # noqa: F811
        # AutoRotateItem: the other global label of the sheet with the text gets
        # AutoplaceFields( AUTO ), also with no (fields_autoplaced).
        sch = pin_label(tmp_path)
        run = asyncio.run
        other = run(
            schematic_editor.add_global_label(
                str(sch), "", "", "GPIO12", "input", 120, 30, snap_to_grid=False
            )
        )
        assert other.startswith("✅")
        answer = set_label(sch, orientation="auto")
        assert "an other global label with the same text" in answer, answer
        labels = parse(sch.read_text(encoding="utf-8")).children("global_label")
        moved = [n for n in labels if n.first("at").value(0) == "120"][0]
        assert moved.first("fields_autoplaced") is not None
        refs = moved.first("property")
        # RIGHT: the references field goes after the body (94985 + 2 * 1905 IU).
        assert [a.text for a in refs.first("at").atoms()] == ["129.8795", "30", "0"]


class TestReview:
    def test_hierarchical_labels_with_other_shapes(self, tmp_path, lib):  # noqa: F811
        # SetShape at each OK: SetLabelShape gives the shape to the other hierarchical
        # labels with the text. The tool does not change them: it refuses.
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        for shape, x in (("input", 100), ("output", 120)):
            answer = run(
                schematic_editor.add_hierarchical_label(
                    str(sch), "", "", "A", shape, x, 50, snap_to_grid=False
                )
            )
            assert answer.startswith("✅"), answer
        answer = set_label(sch, S(kind="hierarchical_label", at=[100, 50]), orientation="left")
        assert answer.startswith("❌") and "SetLabelShape" in answer, answer

    def test_the_clean_up_of_the_commit(self, tmp_path, lib):  # noqa: F811
        # A new text changes the connections: the commit runs the CleanUp. Two collinear
        # wires that end at the point of the label merge (the file had no CleanUp there).
        sch = write_schematic(tmp_path, 20260306)
        run = asyncio.run
        assert run(
            schematic_editor.add_label(str(sch), "A", 100, 50, snap_to_grid=False)
        ).startswith("✅")
        text = sch.read_text(encoding="utf-8")
        wires = "".join(
            f'\t(wire (pts (xy {a} 50) (xy {b} 50)) (stroke (width 0) (type default)) (uuid "{u}"))\n'
            for a, b, u in (
                (90, 100, "11111111-2222-4333-8444-555555555551"),
                (100, 110, "11111111-2222-4333-8444-555555555552"),
            )
        )
        sch.write_text(text[: text.rindex(")")] + wires + ")\n", encoding="utf-8")
        local = S(kind="label", at=[100, 50])
        assert set_label(sch, local, orientation="left").startswith("✅")
        assert len(parse(sch.read_text(encoding="utf-8")).children("wire")) == 2
        answer = set_label(sch, local, text="B")
        assert answer.startswith("✅"), answer
        (wire,) = parse(sch.read_text(encoding="utf-8")).children("wire")
        assert [xy.value(0) for xy in wire.first("pts").children("xy")] == ["90", "110"]

    def test_a_field_with_no_effects(self, tmp_path, lib, outline):  # noqa: F811
        # saveField writes no effects for a field of 50 mils with the default formatting:
        # AutoplaceFields gives a justify, thus the save writes the effects.
        sch = pin_label(tmp_path)
        text = sch.read_text(encoding="utf-8")
        node = label_node(sch)
        prop = node.first("property")
        effects = prop.first("effects")
        sch.write_text(text[: effects.start] + text[effects.end :], encoding="utf-8")
        answer = set_label(sch, orientation="auto")
        assert answer.startswith("✅"), answer
        prop = label_node(sch).first("property")
        assert [a.text for a in prop.first("effects").first("justify").atoms()] == ["right"]
        assert prop.first("effects").first("font").first("size").value(0) == "1.27"

    def test_the_names_of_the_fields(self, tmp_path, lib, outline):  # noqa: F811
        # The parser reads "Netzklasse" as "Netclass"; OK removes the empty Netclass field
        # when the label has an other one, and the save writes "Netclass".
        sch = pin_label(tmp_path)
        text = sch.read_text(encoding="utf-8")
        refs = label_node(sch).first("property")
        fields = (
            '(property "Netzklasse" "FAST" (at 100 53.81 0) (hide yes) (show_name no) '
            '(do_not_autoplace no)) (property "Netclass" "" (at 100 53.81 0) (hide yes) '
            "(show_name no) (do_not_autoplace no))"
        )
        sch.write_text(text[: refs.end] + fields + text[refs.end :], encoding="utf-8")
        answer = set_label(sch, orientation="left")
        assert answer.startswith("✅"), answer
        props = label_node(sch).children("property")
        assert [(p.value(0), p.value(1)) for p in props] == [
            ("Intersheetrefs", "${INTERSHEET_REFS}"),
            ("Netclass", "FAST"),
        ]
        text = sch.read_text(encoding="utf-8").replace('"Netclass" "FAST"', '"" "FAST"')
        sch.write_text(text, encoding="utf-8")
        assert "Empty property name" in set_label(sch, orientation="right")

    def test_fields_autoplaced_no(self, tmp_path, lib, outline):  # noqa: F811
        sch = pin_label(tmp_path)
        run = asyncio.run
        other = run(
            schematic_editor.add_global_label(
                str(sch), "", "", "GPIO12", "input", 120, 30, snap_to_grid=False
            )
        )
        assert other.startswith("✅")
        text = sch.read_text(encoding="utf-8")
        text = text.replace("(at 120 30 0)", "(at 120 30 0)\n\t\t(fields_autoplaced no)", 1)
        sch.write_text(text, encoding="utf-8")
        assert set_label(sch, orientation="auto").startswith("✅")
        labels = parse(sch.read_text(encoding="utf-8")).children("global_label")
        moved = [n for n in labels if n.first("at").value(0) == "120"][0]
        assert [n.value(0) for n in moved.children("fields_autoplaced")] == ["yes"]
