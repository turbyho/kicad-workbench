"""Tests for set_symbol_field_placement (tools/field_placement.py): the fields of a placed
symbol as KiCad 10.0.8 shows them. spike/kicad-versions/field_placement_check.py compares
the tool with the SVG drawing of kicad-cli."""

import asyncio

import pytest

from kicad_workbench.parsers.sexpr import property_field
from kicad_workbench.tools import field_placement
from kicad_workbench.tools.field_placement import FieldPlacement

from .installed_kicad import write_schematic
from .test_placed_symbol import add, lib, placed  # noqa: F401 (lib: a fixture)


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(field_placement, "get_kicad_version", version)


def place(sch, fields, reference="R1", unit=0) -> str:
    return asyncio.run(
        field_placement.set_symbol_field_placement(str(sch), reference, fields, unit)
    )


def prop(sch, name):
    """The (property ...) of a field of the first placed symbol."""
    for node in placed(sch)[0].children("property"):
        if property_field(node)[0] == name:
            return node
    raise AssertionError(name)


def at(node) -> list[str]:
    return [node.first("at").value(i) for i in range(3)]


def justify(node) -> list[str]:
    found = node.first("effects").first("justify")
    return [a.text for a in found.atoms()] if found is not None else []


class TestShown:
    def test_position_orientation_and_justification(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        answer = place(
            sch,
            {
                "Reference": FieldPlacement(
                    x=104.14,
                    y=46.99,
                    orientation="horizontal",
                    justify_h="left",
                    justify_v="bottom",
                )
            },
        )
        assert answer.startswith("✅ Fields of R1A placed")
        assert "| Reference | (102.032, 48.5), vertical, center center, visible |" in answer
        assert "(104.14, 46.99), horizontal, left bottom, visible |" in answer
        node = prop(sch, "Reference")
        assert at(node) == ["104.14", "46.99", "0"]
        assert justify(node) == ["left", "bottom"]

    def test_a_symbol_at_90_degrees(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=90)
        place(sch, {"Value": FieldPlacement(orientation="horizontal", justify_h="left")})
        node = prop(sch, "Value")
        # KiCad draws the text turned by 90 degrees: the file has 90 for a horizontal
        # text, and the left of the drawing is the right of the file.
        assert at(node)[2] == "90"
        assert justify(node) == ["right"]

    def test_a_mirrored_symbol(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, mirror="y")
        place(
            sch,
            {"Value": FieldPlacement(orientation="horizontal", justify_h="left", justify_v="top")},
        )
        node = prop(sch, "Value")
        assert at(node)[2] == "0"
        # The mirror y changes the side of left and right, not of top and bottom.
        assert justify(node) == ["right", "top"]

    def test_a_new_orientation_keeps_the_shown_justification(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch, angle=90)
        place(sch, {"Value": FieldPlacement(orientation="horizontal", justify_h="left")})
        answer = place(sch, {"Value": FieldPlacement(orientation="vertical")})
        assert "vertical, left center" in answer.split("| Value |")[1]
        node = prop(sch, "Value")
        assert at(node)[2] == "0" and justify(node) == ["left"]

    def test_visible_and_show_name(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        place(
            sch,
            {"Footprint": FieldPlacement(visible=True), "Value": FieldPlacement(visible=False)},
        )
        assert prop(sch, "Footprint").first("hide") is None
        assert prop(sch, "Value").first("hide").value(0) == "yes"
        place(sch, {"Value": FieldPlacement(visible=True, show_name=True)})
        node = prop(sch, "Value")
        assert node.first("hide") is None and node.first("show_name").value(0) == "yes"

    def test_the_property_as_kicad_saves_it(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        place(sch, {"Value": FieldPlacement(x=100, y=55, justify_h="center", visible=False)})
        text = sch.read_text(encoding="utf-8")
        node = prop(sch, "Value")
        # saveField: (at), (hide yes), (show_name), (do_not_autoplace), the effects with
        # no (justify) for center center.
        assert text[node.start : node.end] == (
            '(property "Value" "1k"\n\t\t\t(at 100 55 90)\n\t\t\t(hide yes)\n'
            "\t\t\t(show_name no)\n\t\t\t(do_not_autoplace no)\n\t\t\t(effects\n"
            "\t\t\t\t(font\n\t\t\t\t\t(size 1.27 1.27)\n\t\t\t\t)\n\t\t\t)\n\t\t)"
        )

    def test_no_change(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        before = sch.read_bytes()
        answer = place(sch, {"Reference": FieldPlacement(x=102.032, y=48.5)})
        assert answer.startswith("✅ No change") and sch.read_bytes() == before


class TestAutoplace:
    def autoplaced(self, sch):
        text = sch.read_text(encoding="utf-8")
        node = placed(sch)[0]
        uuid = node.first("uuid")
        sch.write_text(
            text[: uuid.start] + "(fields_autoplaced yes) " + text[uuid.start :], encoding="utf-8"
        )

    def test_a_move_removes_the_autoplace(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        self.autoplaced(sch)
        answer = place(sch, {"Value": FieldPlacement(x=101.6, y=55.88)})
        assert "the tool removed (fields_autoplaced)" in answer
        assert placed(sch)[0].first("fields_autoplaced") is None

    def test_the_visibility_keeps_the_autoplace(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        self.autoplaced(sch)
        answer = place(sch, {"Value": FieldPlacement(visible=False)})
        assert "fields_autoplaced" not in answer
        assert placed(sch)[0].first("fields_autoplaced") is not None


class TestRefusals:
    @pytest.mark.parametrize(
        "fields, message",
        [
            ({"Nope": FieldPlacement(visible=True)}, "R1A has no field 'Nope'."),
            ({"Value": FieldPlacement(x=1)}, "The field Value: give x and y together."),
        ],
    )
    def test_bad_fields(self, tmp_path, lib, fields, message):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        before = sch.read_bytes()
        answer = place(sch, fields)
        assert answer.startswith("❌") and message in answer
        assert sch.read_bytes() == before

    def test_empty_fields(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert place(sch, {}).startswith("❌ fields is empty")

    def test_a_unit_is_necessary(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        assert "✅" in add(sch, unit=2, x=150)
        answer = place(sch, {"Value": FieldPlacement(visible=False)})
        assert answer.startswith("❌") and "give the unit" in answer
        assert place(sch, {"Value": FieldPlacement(visible=False)}, unit=2).startswith("✅")

    def test_an_empty_text_in_a_font_face(self, tmp_path, lib):  # noqa: F811
        sch = write_schematic(tmp_path, 20260306)
        assert "✅" in add(sch)
        text = sch.read_text(encoding="utf-8")
        node = prop(sch, "Datasheet")
        font = node.first("effects").first("font")
        size = font.first("size")
        new = text[: size.start] + '(face "Arial") ' + text[size.start :]
        atoms = node.atoms()
        start, end = atoms[1].start, atoms[1].end
        new = new[:start] + '""' + new[end:]
        sch.write_text(new, encoding="utf-8")
        answer = place(sch, {"Datasheet": FieldPlacement(justify_h="left")})
        assert answer.startswith("❌") and "empty text in a font face" in answer
        # The position needs no width.
        assert place(sch, {"Datasheet": FieldPlacement(x=90, y=40)}).startswith("✅")


def test_the_flip_rules():
    # Left on a symbol at 0 degrees: the box goes to +x, no flip.
    assert not field_placement._h_flipped("left", 0, (1, 0, 0, 1))
    # The mirror y: to -x, flipped.
    assert field_placement._h_flipped("left", 0, (-1, 0, 0, 1))
    # A vertical text (90) reads from the bottom up: left goes to -y, no flip.
    assert not field_placement._h_flipped("left", 90, (1, 0, 0, 1))
    # Top on a symbol with the mirror x: the box goes up, flipped.
    assert field_placement._v_flipped("top", 0, (1, 0, 0, -1))
    assert not field_placement._v_flipped("center", 0, (1, 0, 0, -1))
