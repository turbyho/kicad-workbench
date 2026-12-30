"""A new sheet and its pins, with a schematic in the memory in place of KiCad."""

from types import SimpleNamespace

import pytest
from kipy import schematic_types as kipy_types
from kipy.common_types import PageSettings
from kipy.proto.common.types import base_types_pb2 as base
from kipy.proto.schematic import schematic_types_pb2 as types

from kicad_workbench.errors import InputError
from kicad_workbench.utils import new_sheet, schematic_edit, sheet_change
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.new_sheet import NewPin, NewSheet, add_pins, add_sheet, sheet_places
from kicad_workbench.utils.schematic_reader import Netlist

NM = 1_000_000
EMPTY = (
    "get_symbols get_junctions get_labels get_no_connects get_bus_entries get_text get_shapes "
    "get_images get_rule_areas get_tables"
).split()


def path_with(*ids):
    return SimpleNamespace(proto=SimpleNamespace(path=[SimpleNamespace(value=i) for i in ids]))


class FakeSchematic:
    """A root sheet that takes new sheets. The page is A4."""

    def __init__(self):
        self.symbols, self.lines = [], []
        for name in EMPTY:
            setattr(self, name, lambda sheet_path=None: [])

    def get_hierarchy(self):
        children = [
            SimpleNamespace(
                name=item.proto.name_field.text.text,
                filename=item.proto.filename_field.text.text,
                path=path_with("root", item.proto.name_field.text.text),
                children=[],
            )
            for item in self.symbols
        ]
        root = SimpleNamespace(
            name="demo", filename="demo.kicad_sch", path=path_with("root"), children=children
        )
        return SimpleNamespace(top_level_sheets=[root])

    @property
    def root(self):
        return self.get_hierarchy().top_level_sheets[0]

    def iter_sheets(self):
        return iter([self.root])

    def for_sheet(self, sheet):
        return self

    def get_sheet_symbols(self, sheet_path=None):
        is_root = len(sheet_path.path.proto.path) == 1
        return [kipy_types.SheetSymbol(s.proto) for s in self.symbols] if is_root else []

    def get_lines(self, sheet_path=None):
        return self.lines if len(sheet_path.path.proto.path) == 1 else []

    def get_page_settings(self):
        return PageSettings(base.PageSettings(page_size=base.PS_A4))

    def begin_commit(self):
        return None

    def push_commit(self, _, title):
        pass

    def drop_commit(self, _):
        pass

    def create_items(self, items):
        self.symbols += items

    def update_items(self, items):
        names = [item.proto.name_field.text.text for item in self.symbols]
        for item in items:
            self.symbols[names.index(item.proto.name_field.text.text)] = item


@pytest.fixture
def design(tmp_path, monkeypatch):
    (tmp_path / "demo.kicad_sch").write_text("(kicad_sch)")
    monkeypatch.setattr(sheet_change, "read_netlist", lambda _: Netlist())
    monkeypatch.setattr(new_sheet, "placed_symbols", lambda _: [])
    monkeypatch.setattr("kicad_workbench.utils.block_move.read_notes", lambda *_: [])
    schematic = FakeSchematic()
    opened = SimpleNamespace(kicad=None, api=schematic)

    def add(name, x=25.4, y=25.4, **values):
        new = NewSheet(name, x, y, **values)
        return add_sheet(Project(tmp_path, "demo"), opened, schematic.root, new)

    return SimpleNamespace(add=add, schematic=schematic, folder=tmp_path)


def test_a_sheet_gets_its_file_and_its_pins(design):
    pins = [NewPin("VIN"), NewPin("EN", shape="input"), NewPin("VOUT", side="right")]
    place = design.add("Power supply", pins=pins)
    assert (place.path, place.file) == ("/Power supply/", "power_supply.kicad_sch")
    right = place.box[2] / NM
    assert [(name, side, x / NM, y / NM) for name, side, (x, y) in place.pins] == [
        ("VIN", "left", 25.4, 27.94),
        ("EN", "left", 25.4, 30.48),
        ("VOUT", "right", right, 27.94),
    ]
    first, _, last = design.schematic.symbols[0].proto.pins
    # The names are inside of the symbol.
    assert (first.spin_style, last.spin_style) == (types.SLSS_RIGHT, types.SLSS_LEFT)


def test_the_pins_at_the_top_start_after_the_names_at_the_left(design):
    pins = [NewPin("A_LONG_NAME"), NewPin("T1", side="top"), NewPin("T2", side="top")]
    place = design.add("A", pins=pins)
    (_, _, (x1, _)), (_, _, (x2, _)) = place.pins[1:]
    assert x1 - place.box[0] > len("A_LONG_NAME") * NM and x2 - x1 == 2.54 * NM
    assert x2 < place.box[2]


def test_a_file_that_is_there_is_refused(design):
    (design.folder / "power.kicad_sch").write_text("data")
    with pytest.raises(InputError, match="power.kicad_sch is there already"):
        design.add("Power")
    design.add("Power", file="supply.kicad_sch")
    # A window makes the file of a new sheet only at the save.
    assert not (design.folder / "supply.kicad_sch").exists()
    with pytest.raises(InputError, match="is there already"):
        design.add("Other", x=101.6, file="Supply.kicad_sch")


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"name": "a/b"}, "no name for a sheet"),
        ({"name": " "}, "no name for a sheet"),
        ({"name": "first"}, "has a sheet 'first' already"),
        ({"name": "A", "file": "../a.kicad_sch"}, "no file name"),
        ({"name": "A", "file": "a.sch"}, "no file name"),
        ({"name": "A", "x": 25}, "grid"),
        ({"name": "A", "width": -2.54}, "grid"),
        ({"name": "A", "x": 288.29}, "not fully on the page"),
        ({"name": "A", "x": 30.48}, "not free: sheet First"),
        ({"name": "A", "x": 101.6, "pins": [NewPin("X"), NewPin("X")]}, "two pins X"),
        ({"name": "A", "x": 101.6, "height": 2.54, "pins": [NewPin("X")]}, "no place"),
    ],
)
def test_a_wrong_sheet_changes_nothing(design, values, problem):
    design.add("First")
    with pytest.raises(InputError, match=problem):
        design.add(**values)
    assert len(design.schematic.symbols) == 1


def test_a_pin_that_touches_a_wire_is_refused(design):
    wire = kipy_types.SchematicLine()
    wire.proto.type = types.SLT_WIRE
    for end, x in ((wire.proto.start, 12.7), (wire.proto.end, 25.4)):
        end.x_nm, end.y_nm = round(x * NM), round(27.94 * NM)
    design.schematic.lines.append(wire)
    with pytest.raises(InputError, match="The pin IN would touch a wire"):
        design.add("A", pins=[NewPin("IN")])
    design.add("A", pins=[NewPin("OUT", side="right")])


def test_new_pins_take_the_free_places(design):
    design.add("A", pins=[NewPin("X")], height=10.16)
    place = add_pins(design.schematic, "A", [NewPin("Y"), NewPin("Z")])
    assert [y / NM for _, _, (_, y) in place.pins] == [27.94, 30.48, 33.02]
    for pins, problem in (([NewPin("X")], "two pins X"), ([NewPin("W")], "room for 3")):
        with pytest.raises(InputError, match=problem):
            add_pins(design.schematic, "/A/", pins)
    with pytest.raises(InputError, match="is a root sheet"):
        add_pins(design.schematic, "/", [NewPin("X")])
    assert len(sheet_places(design.schematic, design.schematic.root)[0].pins) == 3


def test_a_new_sheet_of_a_window_has_no_file(design):
    design.add("A")
    project = Project(design.folder, "demo")
    assert schematic_edit.schematic_files(project, design.schematic, new_sheets=True) == {
        project.schematic
    }
    with pytest.raises(InputError, match="is not there"):
        schematic_edit.schematic_files(project, design.schematic)
