"""Tests of the texts of symbols (utils/symbol_texts.py)."""

from types import SimpleNamespace

import pytest
from kipy.proto.common.types import enums_pb2 as enums
from kipy.proto.schematic import schematic_types_pb2 as types
from kipy.schematic_types import SchematicSymbolInstance, SchematicSymbolTransform

from kicad_workbench.errors import InputError
from kicad_workbench.utils import symbol_texts as module
from kicad_workbench.utils.symbol_texts import (
    LOOKS,
    FieldStyle,
    FieldText,
    change_fields,
    covered,
    shown_look,
    stored_look,
    unit_letter,
)

MM = 1_000_000


def transform(orientation=1, x=False, y=False):
    return SchematicSymbolTransform(
        types.SchematicSymbolTransform(orientation=orientation, mirror_x=x, mirror_y=y)
    )


ALL = [transform(turn, x, y) for turn in (1, 2, 3, 4) for x in (False, True) for y in (False, True)]


def test_each_look_has_its_own_box():
    assert len(LOOKS) == 18


@pytest.mark.parametrize("turn", ALL)
def test_a_stored_look_gives_the_wanted_look_in_each_orientation(turn):
    for look in LOOKS.values():
        assert shown_look(turn, stored_look(turn, look)) == look


def test_a_symbol_with_no_turn_shows_the_stored_look():
    for look in LOOKS.values():
        assert shown_look(transform(), look) == look


def test_a_mirrored_symbol_changes_the_alignment():
    turn = transform(y=True)
    assert shown_look(turn, (False, "left", "center")) == (False, "right", "center")


def test_unit_letters():
    assert [unit_letter(n) for n in (1, 2, 26, 27)] == ["A", "B", "Z", "AA"]


def symbol(reference="R1", locked=False):
    item = SchematicSymbolInstance()
    item.proto.id.value = reference
    item.proto.transform.orientation = 1
    item.proto.definition.unit_count = 1
    item.locked = locked
    for field, name, text in (
        (item.proto.reference_field, "Reference", reference),
        (item.proto.value_field, "Value", "10k"),
        (item.proto.footprint_field, "Footprint", ""),
    ):
        field.name, field.text.text, field.visible = name, text, True
        field.text.attributes.horizontal_alignment = enums.HA_CENTER
        field.text.attributes.vertical_alignment = enums.VA_CENTER
    item.proto.fields_autoplaced = True
    return item


@pytest.fixture
def sheet(monkeypatch):
    """A sheet with one symbol. "sent" has the symbols of the last change."""
    state = SimpleNamespace(symbols=[symbol()], sent=[], steps=[])
    monkeypatch.setattr(module, "check_one_use", lambda *_: None)
    monkeypatch.setattr(module, "placed_symbols", lambda _: state.symbols)
    monkeypatch.setattr(module, "on_sheet", lambda placed, _: placed)
    monkeypatch.setattr(module, "page_of", lambda *_: SimpleNamespace(width=297, height=210))
    monkeypatch.setattr(module, "update_symbols", lambda _, symbols: state.sent.extend(symbols))
    state.api = SimpleNamespace(
        begin_commit=lambda: "token",
        push_commit=lambda _, title: state.steps.append(title),
        drop_commit=lambda _: state.steps.append("dropped"),
        for_sheet=lambda _: None,
    )
    return state


def test_a_field_changes_only_what_the_caller_gives(sheet):
    keys = change_fields(sheet.api, None, {"R1": FieldStyle(x=50.8, align="left")}, ())
    (sent,) = sheet.sent
    text = sent.proto.reference_field.text
    assert keys == ["R1.Reference"] and sheet.steps == ["Change the texts of symbols"]
    assert (text.position.x_nm, text.position.y_nm) == (50.8 * MM, 0)
    assert text.attributes.horizontal_alignment == enums.HA_LEFT
    assert text.attributes.vertical_alignment == enums.VA_CENTER
    assert not sent.proto.fields_autoplaced


def test_two_fields_of_one_symbol_go_in_one_update(sheet):
    changes = {"R1.Value": FieldStyle(visible=False), "R1.Reference": FieldStyle(size=1)}
    change_fields(sheet.api, None, changes, ())
    (sent,) = sheet.sent
    assert not sent.proto.value_field.visible
    assert sent.proto.reference_field.text.attributes.size.y_nm == MM


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"R9": FieldStyle(x=1)}, "no component 'R9'"),
        ({"R1.MPN": FieldStyle(x=1)}, "no field 'MPN'"),
        ({"R1": FieldStyle(x=400)}, "outside of the page"),
        ({"R1": FieldStyle(size=0)}, "0.2 to 25 mm"),
        ({"R1.Footprint": FieldStyle(visible=True)}, "is empty"),
    ],
)
def test_wrong_changes_are_refused(sheet, changes, text):
    with pytest.raises(InputError, match=text):
        change_fields(sheet.api, None, changes, ())
    assert not sheet.sent


def test_a_reference_of_two_components_is_refused(sheet):
    """The tool would change one of them without a word."""
    sheet.symbols.append(symbol())
    for changes, arrange in (({"R1.Value": FieldStyle(x=1)}, ()), ({}, ("R1",))):
        with pytest.raises(InputError, match="More than one component has the reference R1"):
            change_fields(sheet.api, None, changes, arrange)
    assert not sheet.sent


def test_a_locked_symbol_and_a_symbol_with_no_free_side_are_refused(sheet, monkeypatch):
    sheet.symbols[:] = [symbol(locked=True)]
    with pytest.raises(InputError, match="locked R1"):
        change_fields(sheet.api, None, {"R1": FieldStyle(x=1)}, ())
    monkeypatch.setattr(module, "arrange_texts", lambda _: False)
    with pytest.raises(InputError, match="pins on all sides"):
        change_fields(sheet.api, None, {}, ("R1",))


def test_what_a_text_covers(monkeypatch):
    one = symbol()
    monkeypatch.setattr(module, "placed_symbols", lambda _: [one])
    monkeypatch.setattr(module, "on_sheet", lambda placed, _: placed)
    monkeypatch.setattr(module, "read_notes", lambda *_: [])
    monkeypatch.setattr(module, "body_of", lambda _: (0, 0, 10 * MM, 10 * MM))
    monkeypatch.setattr(module, "shapes_of", lambda _: [(0, 0, 10 * MM, 10 * MM)])
    monkeypatch.setattr(module, "part_of", lambda _: SimpleNamespace(pins=[]))
    wire = ("", (0, 20 * MM), (30 * MM, 20 * MM))
    items = SimpleNamespace(labels=[], wires=[wire], buses=[])
    monkeypatch.setattr(module, "SheetItems", lambda *_: items)

    def field(key, *box):
        return FieldText(key, "text", 0, 0, 1.27, (False, "left", "center"), True, box)

    fields = [
        field("R1.Reference", 2, 2, 8, 4),  # In the body: good.
        field("R1.Value", 8, 8, 14, 9),  # Over the edge of the body.
        field("R1.MPN", 20, 19, 25, 21),  # On the wire.
        field("R1.Note", 24, 18, 28, 19.5),  # On the text before it.
    ]
    assert covered(None, None, None, fields) == {
        "R1.Value": ["its body"],
        "R1.MPN": ["R1.Note", "a wire"],
        "R1.Note": ["R1.MPN"],
    }
