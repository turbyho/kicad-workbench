"""The tools that draw a schematic, with a schematic in the memory in place of KiCad."""

from types import SimpleNamespace

import pytest
from kipy.common_types import PageSettings
from kipy.geometry import Vector2
from kipy.proto.common.types import base_types_pb2 as base
from kipy.proto.common.types import enums_pb2 as enums
from kipy.proto.schematic import schematic_types_pb2 as types
from kipy.schematic_types import Junction, LocalLabel, SchematicLine, SchematicSymbolInstance

from kicad_workbench.errors import InputError
from kicad_workbench.tools import schematic_drawing as tools
from kicad_workbench.utils import connection_drawing, item_removal, sheet_change, symbol_placement
from kicad_workbench.utils.connection_drawing import NewLabel, draw_connections
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.schematic_reader import Net, Netlist, Pin
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.sheet_change import joined_nets, lost_connections
from kicad_workbench.utils.symbol_placement import NewSymbol, add_symbols, is_from
from kicad_workbench.utils.symbol_update import Updated

G = 1.27  # The grid in mm.
IN, POWER = base.EPT_INPUT, base.EPT_POWER_INPUT
LEFT, RIGHT = types.SPO_RIGHT, types.SPO_LEFT  # A pin on the left side goes to the right.
TOP, BOTTOM = types.SPO_DOWN, types.SPO_UP


def nm(value):
    return round(value * 1_000_000)


def symbol(reference, x, y, pins, kind=types.SST_NORMAL, value="V", lib="Device:X", units=1):
    """A symbol with a body of 4 x 4 grids. A pin: its place in grids, its side, its type and its
    unit."""
    item = SchematicSymbolInstance()
    item.proto.id.value = reference
    item.proto.unit.unit = 1
    item.reference, item.value = reference, value
    item.position = Vector2.from_xy_mm(x * G, y * G)
    definition = item.proto.definition
    definition.type, definition.unit_count = kind, units
    definition.id.library_nickname, definition.id.entry_name = lib.split(":")
    for number, (px, py, side, *rest) in pins.items():
        pin = types.SchematicPin(number=number, orientation=side)
        pin.electrical_type = rest[0] if rest else IN
        pin.position.x_nm, pin.position.y_nm = nm(px * G), nm(py * G)
        child = definition.items.add()
        child.item.Pack(pin)
        child.unit.unit = rest[1] if len(rest) > 1 else 0
    body = types.SchematicGraphicShape()
    corners = body.shape.rectangle
    corners.top_left.x_nm = corners.top_left.y_nm = nm(-2 * G)
    corners.bottom_right.x_nm = corners.bottom_right.y_nm = nm(2 * G)
    definition.items.add().item.Pack(body)
    return item


# The library: a part with a pin at the top and at the bottom, a part with two pins on the left.
TWO = {"1": (0, -3, TOP), "2": (0, 3, BOTTOM)}
SIDE = {"1": (-3, 0, LEFT), "2": (-3, 2, LEFT)}
GND = {"1": (0, 0, TOP, POWER)}
LIBRARY = {
    "Device:R": (TWO, types.SST_NORMAL, "R?", 1),
    "Device:U": (SIDE, types.SST_NORMAL, "U?", 1),
    "Device:D": ({"1": (-3, 0, LEFT, IN, 1), "2": (3, 0, RIGHT, IN, 2)}, types.SST_NORMAL, "U?", 2),
    "power:GND": (GND, types.SST_GLOBAL_POWER, "#PWR?", 1),
}


class FakeSchematic:
    """One sheet. The netlists are the answers of KiCad, one after the other."""

    def __init__(self):
        path = SimpleNamespace(proto=SimpleNamespace(path=[SimpleNamespace(value="top")]))
        self.sheet = SimpleNamespace(path=path, name="demo", filename="demo.kicad_sch", children=[])
        self.items, self.steps, self.open_step, self.saves = [], [], None, 0

    def get_hierarchy(self):
        return SimpleNamespace(top_level_sheets=[self.sheet])

    def iter_sheets(self):
        return iter([self.sheet])

    def for_sheet(self, sheet):
        return self

    def _all(self, *names):
        return [item for item in self.items if type(item).__name__ in names]

    def get_symbols(self, sheet_path=None):
        return self._all("SchematicSymbolInstance")

    def get_lines(self, sheet_path=None):
        return self._all("SchematicLine")

    def get_junctions(self, sheet_path=None):
        return self._all("Junction")

    def get_labels(self, sheet_path=None):
        return self._all("GlobalLabel", "LocalLabel", "HierarchicalLabel")

    def get_no_connects(self, sheet_path=None):
        return self._all("NoConnectMarker")

    def get_sheet_symbols(self, sheet_path=None):
        return []

    get_bus_entries = get_text = get_shapes = get_images = get_sheet_symbols
    get_rule_areas = get_tables = get_sheet_symbols

    def get_page_settings(self):
        return PageSettings(base.PageSettings(page_size=base.PS_A3))

    def begin_commit(self):
        self.open_step = list(self.items)

    def push_commit(self, _, title):
        self.steps.append(title)

    def drop_commit(self, _):
        self.items = self.open_step

    def create_items(self, items):
        for item in items:
            item.proto.id.value = item.proto.id.value or f"new{len(self.items)}"
            self.items.append(item)

    def remove_items(self, items):
        gone = {item.id.value for item in items}
        self.items = [item for item in self.items if item.id.value not in gone]

    def update_items(self, items):
        self.remove_items(items)
        self.items += items

    def place_symbol_from_library(self, lib_id, position, orientation, unit, reference, **mirror):
        pins, kind, name, units = LIBRARY[lib_id]
        x, y = position.x / 1e6 / G, position.y / 1e6 / G
        item = symbol(reference or name, x, y, pins, kind, lib_id.split(":")[1], lib_id, units)
        item.proto.id.value = f"placed{len(self.items)}"
        item.proto.unit.unit = unit
        item.proto.transform.orientation = orientation
        item.proto.transform.mirror_x = mirror["mirror_x"]
        item.proto.transform.mirror_y = mirror["mirror_y"]
        self.items.append(item)
        return item

    def save(self):
        self.saves += 1


def netlist(**nets):
    """The nets by their name: "U1.1 U2.1"."""
    return Netlist(
        nets=[
            Net(name, "", [Pin(*pin.split("."), "", "") for pin in pins.split()])
            for name, pins in nets.items()
        ]
    )


@pytest.fixture
def schematic(monkeypatch):
    fake = FakeSchematic()
    fake.netlists = [Netlist()]

    def read(_):
        return fake.netlists.pop(0) if len(fake.netlists) > 1 else fake.netlists[0]

    monkeypatch.setattr(sheet_change, "read_netlist", read)
    monkeypatch.setattr(
        symbol_placement, "update_symbol", lambda editor, item: editor.update_items([item])
    )
    return fake


def at(x, y):
    return [x * G, y * G]


def ends(schematic):
    return [
        tuple(round(value / 1e6 / G, 3) for value in (i.start.x, i.start.y, i.end.x, i.end.y))
        for i in schematic.get_lines()
    ]


def dots(schematic):
    return [
        (round(i.position.x / 1e6 / G), round(i.position.y / 1e6 / G))
        for i in schematic.get_junctions()
    ]


def draw(schematic, wires=(), labels=(), flags=()):
    return draw_connections(schematic, schematic.sheet, list(wires), list(labels), list(flags))


@pytest.fixture
def parts(schematic):
    """R1 at (10, 10), R2 at (20, 10), GND at (10, 20): the pins are 3 grids above and below."""
    schematic.items = [
        symbol("R1", 10, 10, TWO),
        symbol("R2", 20, 10, TWO),
        symbol("#PWR01", 10, 20, GND, types.SST_GLOBAL_POWER, "GND"),
    ]
    return schematic


# The symbols


def test_a_later_unit_has_the_values_of_its_component(schematic):
    first = symbol("U1", 10, 10, LIBRARY["Device:D"][0], value="LM358", lib="Device:D", units=2)
    first.proto.attributes.do_not_populate = True
    first.proto.variants.variants.add(name="Lite")
    field = first.proto.user_fields.add(name="MPN")
    field.text.text, field.text.position.x_nm = "LM358ADR", nm(12 * G)
    schematic.items = [first]
    new = [
        NewSymbol("Device:D", *at(30, 10), unit=2, reference="U1"),
        NewSymbol("Device:D", *at(10, 30), unit=1, reference="U2", value="OPA2340"),
        NewSymbol("Device:D", *at(30, 30), unit=2, reference="U2"),
    ]
    parts, _ = add_symbols(schematic, schematic.sheet, new)
    assert [part.value for part in parts] == ["LM358", "OPA2340", "OPA2340"]
    later = schematic.get_symbols()[1].proto
    assert (later.unit.unit, later.attributes.do_not_populate) == (2, True)
    assert [variant.name for variant in later.variants.variants] == ["Lite"]
    (field,) = later.user_fields
    assert (field.name, field.text.text, field.text.position.x_nm) == (
        "MPN",
        "LM358ADR",
        nm(32 * G),
    )


def test_a_new_symbol_gets_the_next_reference_and_its_values(schematic):
    schematic.items = [symbol("R1", 10, 10, TWO)]
    new = [
        NewSymbol("Device:R", 20 * G, 10 * G, value="4k7", footprint="a:b"),
        NewSymbol("power:GND", 20 * G, 20 * G),
        NewSymbol("power:GND", 30 * G, 20 * G),
    ]
    parts, warnings = add_symbols(schematic, schematic.sheet, new)
    assert [(part.reference, part.value) for part in parts] == [
        ("R2", "4k7"),
        ("#PWR01", "GND"),
        ("#PWR02", "GND"),
    ]
    assert not warnings
    assert schematic.steps == ["Place symbols", "Values and texts"]
    [item] = [i for i in schematic.get_symbols() if i.reference == "R2"]
    assert item.footprint_field.text.value == "a:b"
    assert [pin.side for pin in parts[0].pins] == ["top", "bottom"]


@pytest.mark.parametrize(
    ("new", "message"),
    [
        (NewSymbol("R", 0, 0), "not a symbol of a library"),
        (NewSymbol("Device:R", 1, 0), "not on the grid"),
        (NewSymbol("Device:R", 340 * G, 10 * G), r"outside of the page \(A3, 420 x 297 mm\)"),
        (NewSymbol("Device:R", 10 * G, 16 * G), "R2.1 would touch R1.2"),
        (NewSymbol("Device:R", 20 * G, 10 * G, reference="X"), "not a reference"),
        (NewSymbol("Device:U", 20 * G, 10 * G, reference="R1"), "is in use"),
        (NewSymbol("Device:R", 20 * G, 10 * G, unit=2), "has 1 unit, not a unit 2"),
    ],
)
def test_a_symbol_that_the_tool_cannot_place_is_refused(schematic, new, message):
    schematic.items = [symbol("R1", 10, 10, TWO, lib="Device:R")]
    with pytest.raises(InputError, match=message):
        add_symbols(schematic, schematic.sheet, [new])
    assert len(schematic.items) == 1
    assert not schematic.steps


def test_a_new_symbol_gets_a_number_from_the_range_of_its_sheet(schematic):
    here = [symbol(name, 10 * n, 10, TWO) for n, name in enumerate(("R201", "R203", "#PWR0205"), 1)]
    schematic.items = here
    new = [NewSymbol("Device:R", (50 + 10 * n) * G, 10 * G) for n in range(2)]
    new += [NewSymbol("power:GND", 80 * G, 10 * G), NewSymbol("Device:D", 90 * G, 10 * G)]
    parts, _ = add_symbols(schematic, schematic.sheet, new)
    assert [part.reference for part in parts] == ["R202", "R204", "#PWR0206", "U1"]


def test_the_units_of_a_component_have_one_reference(schematic):
    units = [NewSymbol("Device:D", 10 * G * n, 10 * G, reference="U5", unit=n) for n in (1, 2)]
    parts, _ = add_symbols(schematic, schematic.sheet, units)
    assert [[pin.number for pin in part.pins] for part in parts] == [["1"], ["2"]]
    with pytest.raises(InputError, match="U5 has its unit 2"):
        add_symbols(schematic, schematic.sheet, [units[1]])


def test_a_symbol_with_an_other_version_in_the_schematic(schematic, monkeypatch):
    """KiCad gives the new symbol an own copy with an other name and no library."""
    read = schematic.get_symbols

    def get_symbols(sheet_path=None):
        for item in read():
            if item.reference == "U5":
                item.proto.definition.id.library_nickname = ""
                item.proto.definition.id.entry_name = "D_1"
        return read()

    monkeypatch.setattr(schematic, "get_symbols", get_symbols)
    units = [NewSymbol("Device:D", 10 * G * n, 10 * G, reference="U5", unit=n) for n in (1, 2)]
    for unit in units:  # The second unit goes to the copy of the first one.
        _, [warning] = add_symbols(schematic, schematic.sheet, [unit])
        assert "other version of Device:D" in warning and "U5" in warning


@pytest.mark.parametrize(
    ("name", "result"),
    [("Device:R", True), ("R_1", True), ("R_12", True), ("R_US", False), ("My:R", False)],
)
def test_the_name_of_a_copy(name, result):
    assert is_from(name, "Device:R") is result


def test_a_new_symbol_that_changes_an_old_connection_goes_back(schematic):
    schematic.items = [symbol("R1", 10, 10, TWO)]
    schematic.netlists = [netlist(A="R1.1", B="R1.2"), netlist(A="R1.1 R1.2 R2.1")]
    with pytest.raises(InputError, match="change the connections of other components"):
        add_symbols(schematic, schematic.sheet, [NewSymbol("Device:R", 20 * G, 10 * G)])
    assert [item.reference for item in schematic.get_symbols()] == ["R1"]


def test_a_symbol_above_an_other_one_gives_a_warning(schematic):
    schematic.items = [symbol("R1", 10, 10, TWO)]
    _, warnings = add_symbols(schematic, schematic.sheet, [NewSymbol("Device:R", 11 * G, 10 * G)])
    assert warnings == ["The body of R2 is above the body of R1."]


@pytest.mark.parametrize(
    ("new", "places"),
    [
        # Pins at the top and at the bottom: the two texts are to the right of the body.
        (NewSymbol("Device:R", 0, 0), [(3, -1), (3, 1)]),
        (NewSymbol("Device:R", 0, 0, rotation=180), [(3, -1), (3, 1)]),
        # Pins at the left and at the right: above and below the body.
        (NewSymbol("Device:R", 0, 0, rotation=90), [(0, -3), (0, 3)]),
        (NewSymbol("Device:R", 0, 0, rotation=270, mirror="y"), [(0, -3), (0, 3)]),
    ],
)
def test_the_texts_are_on_a_side_with_no_pin(schematic, new, places):
    add_symbols(schematic, schematic.sheet, [new])
    [item] = schematic.get_symbols()
    texts = [item.reference_field.text, item.value_field.text]
    got = [(round(t.position.x / 1e6 / G), round(t.position.y / 1e6 / G)) for t in texts]
    assert got == places


def test_the_text_of_a_turned_symbol_is_horizontal_and_goes_to_the_right(schematic):
    """KiCad turns the direction and the alignment of a text with the symbol."""
    new = [
        NewSymbol("Device:R", 20 * G * n, 0, rotation=turn) for n, turn in enumerate((0, 90, 180))
    ]
    add_symbols(schematic, schematic.sheet, new)
    got = [item.value_field.text.attributes for item in schematic.get_symbols()]
    assert [(text.angle, text.horizontal_alignment) for text in got] == [
        (0, enums.HA_LEFT),
        (90, enums.HA_CENTER),
        (0, enums.HA_RIGHT),
    ]


def test_a_power_symbol_keeps_the_places_of_its_texts(schematic):
    add_symbols(schematic, schematic.sheet, [NewSymbol("power:GND", 0, 0)])
    [item] = schematic.get_symbols()
    assert (item.value_field.text.position.x, item.value_field.text.position.y) == (0, 0)


# The connections


def test_a_wire_with_a_branch_gets_a_dot(parts):
    draw(
        parts,
        wires=[["R1.2", "#PWR01.1"], ["R2.2", at(20, 16), at(10, 16)]],
    )
    assert ends(parts) == [(10, 13, 10, 20), (20, 13, 20, 16), (20, 16, 10, 16)]
    assert dots(parts) == [(10, 16)]
    assert parts.steps == ["Connect pins"]


def test_wires_that_cross_get_no_dot(parts):
    draw(parts, wires=[["R1.2", "#PWR01.1"], [at(5, 16), at(15, 16)]])
    assert not dots(parts)


@pytest.mark.parametrize(
    ("wire", "message"),
    [
        (["R1.1"], "two or more places"),
        (["R1.9", "R2.1"], "no pin 'R1.9'. The pins of R1: R1.1, R1.2"),
        (["R1.1", "R2.2"], "not horizontal or vertical"),
        (["R1.1", [1, 1]], "not on the grid"),
        (["R1.1", at(400, 5)], "outside of the page"),
        ([at(10, 5), at(10, 9)], "would touch R1.1"),
        (["R1.1", at(10, 7)], "not horizontal or vertical"),
        (["R1.1", at(30, 7)], "would touch R2.1"),
    ],
)
def test_a_wire_that_connects_an_other_thing_is_refused(parts, wire, message):
    with pytest.raises(InputError, match=message):
        draw(parts, wires=[wire])
    assert not parts.steps


def test_a_wire_does_not_touch_an_old_wire_on_its_way(parts):
    draw(parts, wires=[[at(30, 0), at(30, 10)], [at(25, 20), at(35, 20)]])
    for wire, message in [
        ([at(30, 5), at(30, 15)], "an other wire along a part"),
        ([at(25, 10), at(35, 10)], "the end of an other wire"),
        ([at(25, 5), at(30, 5), at(30, 3)], "corner|along"),
    ]:
        with pytest.raises(InputError, match=message):
            draw(parts, wires=[wire])
    # The end of a wire can be there.
    draw(parts, wires=[[at(25, 10), at(30, 10)]])


def test_a_power_net_does_not_get_a_second_name(parts):
    draw(parts, wires=[["R1.2", "#PWR01.1"]])
    with pytest.raises(InputError, match="would connect GND and VCC"):
        draw(parts, labels=[NewLabel("VCC", at(10, 15))])


def test_a_flag_for_the_erc_gives_no_name(parts):
    flag = {"1": (0, 0, BOTTOM, base.EPT_POWER_OUTPUT)}
    parts.items.append(symbol("#FLG01", 15, 16, flag, types.SST_GLOBAL_POWER, "PWR_FLAG"))
    draw(parts, wires=[["R1.2", "#PWR01.1"], ["#FLG01.1", at(10, 16)]])
    assert dots(parts) == [(10, 16)]


def test_a_label_goes_away_from_its_pin_or_wire(parts):
    draw(
        parts,
        wires=[["R1.1", at(10, 5), at(5, 5)]],
        labels=[
            NewLabel("A", at(5, 5), shape="output"),
            NewLabel("B", "R2.1"),
            NewLabel("C", "R2.2", kind="local", side="left"),
            NewLabel("H", "R1.2", kind="hierarchical", shape="input"),
        ],
    )
    a, b, c, h = parts.get_labels()
    assert (a.spin_style, a.shape) == (types.SLSS_LEFT, types.SLSH_OUTPUT)
    assert a.intersheet_refs_field.text.value == "${INTERSHEET_REFS}"
    assert (b.spin_style, c.spin_style) == (types.SLSS_UP, types.SLSS_LEFT)
    assert type(c).__name__ == "LocalLabel"
    assert (type(h).__name__, h.shape) == ("HierarchicalLabel", types.SLSH_INPUT)
    for label, message in [
        (NewLabel("D", at(1, 1)), "no wire and no pin"),
        (NewLabel("D", at(20, 7)), "Give the name of the pin"),
        (NewLabel("D", "R2.1"), "is a label or a no-connect flag already"),
        (NewLabel(" ", at(5, 5)), "needs a text"),
    ]:
        with pytest.raises(InputError, match=message):
            draw(parts, labels=[label])


def test_a_flag_is_only_for_a_free_pin(parts):
    draw(parts, wires=[["R1.2", "#PWR01.1"]], flags=["R1.1"])
    assert len(parts.get_no_connects()) == 1
    for name in ("R1.1", "R1.2"):
        with pytest.raises(InputError, match="has a wire, a label or a no-connect flag"):
            draw(parts, flags=[name])
    with pytest.raises(InputError, match="would touch a no-connect flag|would touch R1.1"):
        draw(parts, wires=[[at(5, 7), at(15, 7)]])


def test_a_pin_for_more_than_one_pad_has_all_its_names(schematic):
    schematic.items = [symbol("U1", 10, 10, {"[1,3-4]": (-3, 0, LEFT)})]
    pins = connection_drawing.sheet_pins(schematic.items)
    assert set(pins) == {"U1.1", "U1.3", "U1.4", "U1.[1,3-4]"}


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (netlist(A="R1.1 R2.2"), netlist(A="R1.1", B="R2.2 R2.1"), "breaks connections"),
        (netlist(VA="R1.1", VB="R2.1"), netlist(VA="R1.1 R2.1"), "different names: VA and VB"),
        (netlist(X="R1.1", Y="R2.1"), netlist(X="R1.1", Y="R2.1"), "does not connect all pins"),
    ],
)
def test_a_wrong_result_goes_back(parts, before, after, message):
    parts.netlists = [before, after, before]
    with pytest.raises(InputError, match=message) as error:
        draw(parts, wires=[["R1.1", "R2.1"]])
    assert "brought back the old state" in str(error.value)
    assert not parts.get_lines()
    assert parts.steps == ["Connect pins", "Bring back the old state"]


def test_a_sheet_file_that_the_design_uses_two_times_is_refused(parts):
    other = SimpleNamespace(**{**vars(parts.sheet), "name": "copy"})
    parts.sheet.children = [other]
    with pytest.raises(InputError, match="more than one time"):
        draw(parts, flags=["R1.1"])


def test_the_paths_of_the_sheets(parts):
    child = SimpleNamespace(**{**vars(parts.sheet), "name": "Power", "children": []})
    parts.sheet.children = [child]
    assert sheet_change.find_sheet(parts, "Power") is child
    assert sheet_change.find_sheet(parts, "/") is parts.sheet
    with pytest.raises(InputError, match="Its sheets: /, /Power/"):
        sheet_change.find_sheet(parts, "/No/")


def test_the_comparison_of_two_netlists():
    old = netlist(**{"Net-(R1-Pad1)": "R1.1 R2.1", "GND": "R1.2"})
    assert lost_connections(old, netlist(GND="R1.1 R1.2", B="R2.1")) == ["R1.1", "R2.1"]
    assert not lost_connections(old, netlist(GND="R1.1 R2.1 R1.2"))
    assert not joined_nets(old, netlist(GND="R1.1 R2.1 R1.2"))


# The removal


def line(*values):
    item = SchematicLine()
    item.type = types.SLT_WIRE
    x1, y1, x2, y2 = (value * G for value in values)
    item.start, item.end = Vector2.from_xy_mm(x1, y1), Vector2.from_xy_mm(x2, y2)
    item.proto.id.value = str(values)
    return item


def test_a_dot_goes_with_the_wire_that_needs_it(parts):
    dot = Junction()
    dot.position = Vector2.from_xy_mm(*at(10, 16))
    dot.proto.id.value = "dot"
    parts.items += [line(10, 13, 10, 20), line(20, 16, 10, 16), dot]
    done = item_removal.remove_items(parts, parts.sheet, ["R2"], [at(15, 16)])
    assert done.items == ["R2 (V)", "wire (25.4, 20.32) to (12.7, 20.32)"]
    assert ends(parts) == [(10, 13, 10, 20)]
    assert not dots(parts)


def test_a_label_that_loses_its_wire_is_in_the_answer(parts):
    parts.items += [line(10, 20, 20, 20)]
    label = LocalLabel()
    label.position, label.text.value = Vector2.from_xy_mm(*at(15, 20)), "NET"
    label.proto.id.value = "label"
    parts.items.append(label)
    done = item_removal.remove_items(parts, parts.sheet, [], [at(12, 20)])
    assert done.labels == ["NET at (19.05, 25.4)"]


def test_a_dot_that_loses_nothing_stays(parts):
    """For example a dot of a bus: its lines are not wires."""
    dot = Junction()
    dot.position = Vector2.from_xy_mm(*at(40, 40))
    dot.proto.id.value = "dot"
    parts.items += [line(10, 13, 10, 20), dot]
    item_removal.remove_items(parts, parts.sheet, ["R2"], [at(10, 15)])
    assert dots(parts) == [(40, 40)]


def test_a_removal_with_no_item_or_a_locked_item_is_refused(parts):
    parts.get_symbols()[0].locked = True
    for references, places, message in [
        ([], [at(1, 1)], "no wire, label or no-connect flag"),
        (["R7"], [], "no component 'R7'"),
        (["R1"], [], "locked R1"),
        ([], [], "Give references or places"),
    ]:
        with pytest.raises(InputError, match=message):
            item_removal.remove_items(parts, parts.sheet, references, places)


def test_a_reference_of_two_components_is_refused(parts):
    """The tool would remove the two components, or connect one of them without a word."""
    for item in parts.get_symbols()[:2]:
        item.reference = "R?"
    with pytest.raises(InputError, match="More than one component has the reference R?"):
        item_removal.remove_items(parts, parts.sheet, ["R?"], [])
    for change in ({"labels": [NewLabel("A", "R?.1")]}, {"flags": ["R?.1"]}):
        with pytest.raises(InputError, match="More than one component has the reference R?"):
            draw(parts, **change)
    assert not parts.steps


def test_the_removal_gives_the_pins_that_lost_a_connection(parts):
    parts.netlists = [netlist(A="R1.1 R2.1 R3.1"), netlist(A="R1.1", B="R3.1")]
    done = item_removal.remove_items(parts, parts.sheet, ["R2"], [])
    assert done.pins == ["R1.1", "R3.1"]


def test_a_new_symbol_has_its_first_body_style(schematic):
    add_symbols(schematic, schematic.sheet, [NewSymbol("Device:R", 10 * G, 10 * G)])
    assert [item.proto.body_style.style for item in schematic.items] == [1]


# The tools


@pytest.mark.parametrize(
    ("in_window", "state"), [(False, "Changed and saved: "), (True, "two steps of Ctrl+Z")]
)
async def test_the_answers_of_the_tools(schematic, monkeypatch, tmp_path, in_window, state):
    from contextlib import contextmanager

    @contextmanager
    def edit(_):
        yield OpenDocument(schematic, Source(in_window=in_window))

    monkeypatch.setattr(tools, "find_project", lambda path: Project(tmp_path, "demo"))
    monkeypatch.setattr(tools, "edit_schematic", edit)
    monkeypatch.setattr(tools, "load_libraries", lambda *_: None)
    symbols = [{"symbol": "Device:R", "x": 10 * G, "y": 10 * G}]
    text = await tools.place_symbols("demo", symbols)
    assert state in text
    assert "| R1.2 |  | input | 12.7, 16.51 | bottom |" in text
    schematic.netlists = [netlist(B="R1.2"), netlist(TX="R1.1", B="R1.2")]
    text = await tools.connect_pins("demo", labels=[{"text": "TX", "at": "R1.1"}])
    assert "New: 0 wires, 0 dots, 1 label, 0 no-connect flags." in text
    assert "⚠️ Only one pin is on TX." in text
    text = await tools.remove_schematic_items("demo", references=["R1"])
    assert "- R1 (R)" in text
    assert schematic.saves == (0 if in_window else 3)
    assert (await tools.connect_pins("demo")).startswith("❌")
    assert (await tools.place_symbols("demo", [])).startswith("❌")


async def test_an_update_with_no_difference_does_not_save(schematic, monkeypatch, tmp_path):
    from contextlib import contextmanager

    @contextmanager
    def edit(_):
        yield OpenDocument(schematic, Source(in_window=False))

    monkeypatch.setattr(tools, "find_project", lambda path: Project(tmp_path, "demo"))
    monkeypatch.setattr(tools, "edit_schematic", edit)
    monkeypatch.setattr(tools, "load_libraries", lambda *_: None)
    monkeypatch.setattr(tools, "library_items", lambda *_: {})
    monkeypatch.setattr(tools, "update_from_library", lambda *_: Updated(same=["own:A"]))
    text = await tools.update_symbols_from_library("demo", ["own:A"])
    assert text == "❌ Nothing changed. No difference to the library: own:A."
    assert not schematic.saves
