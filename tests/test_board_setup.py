"""Tests of a new board, the copper zones and the keepout areas (tools/board_setup.py)."""

import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_setup as tools
from kicad_workbench.utils import board_edit, new_board, routing, zones
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.keepouts import (
    KeepoutChange,
    NewKeepout,
    apply_keepouts,
    footprint_keepouts,
    read_keepouts,
)
from kicad_workbench.utils.new_board import Outline, create_board
from kicad_workbench.utils.ratsnest import Connection, Ratsnest
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult, Violation
from kicad_workbench.utils.zones import NewZone, ZoneChange, apply_zones, read_zones

pytest.importorskip("kipy.schematic", reason="needs kicad-python for KiCad 11")

from kipy.board_types import Net, Zone  # noqa: E402
from kipy.geometry import Box2, PolygonWithHoles, PolyLine, PolyLineNode  # noqa: E402
from kipy.proto.board.board_types_pb2 import (  # noqa: E402
    BoardLayer,
    ZoneConnectionStyle,
    ZoneType,
)

FRONT, BACK, EDGE = BoardLayer.BL_F_Cu, BoardLayer.BL_B_Cu, BoardLayer.BL_Edge_Cuts
MM = 1_000_000


def polygon(*points):
    line = PolyLine()
    for x, y in points:
        line.append(PolyLineNode.from_xy(x * MM, y * MM))
    result = PolygonWithHoles()
    result.outline = line
    return result


def zone(key, net="GND", locked=False, kind=ZoneType.ZT_COPPER):
    item = Zone()
    item.proto.id.value, item.type, item.locked = key, kind, locked
    if kind == ZoneType.ZT_COPPER:
        item.net_name, item.clearance = net, MM // 2
    item.layers = [FRONT, BACK]
    item.outline = polygon((0, 0), (10, 0), (10, 5), (0, 5))
    fill = item.proto.filled_polygons.add()
    fill.layer = FRONT
    for shape in (polygon((0, 0), (4, 0), (4, 5), (0, 5)), polygon((6, 0), (8, 0), (8, 5))):
        fill.shapes.polygons.append(shape.proto)
    return item


class FakeBoard:
    def __init__(self, *zones, size=(50, 40)):
        self.zones, self.size = list(zones), size
        self.log, self.made, self.saves, self.copper = [], [], 0, 2

    def get_footprints(self):
        return []

    def get_zones(self):
        return self.zones

    def get_nets(self):
        return [Net(name="GND"), Net(name="A{slash}B")]

    def get_enabled_layers(self):
        return [FRONT, BACK, EDGE]

    def set_enabled_layers(self, count, others):
        self.copper, self.others = count, others

    def get_copper_layer_count(self):
        return self.copper

    def get_layer_name(self, layer):
        return {FRONT: "F.Cu", BACK: "B.Cu"}.get(layer, "Edge.Cuts")

    def get_board_bounding_box(self, mode):
        return Box2.from_xywh(100 * MM, 50 * MM, self.size[0] * MM, self.size[1] * MM)

    def begin_commit(self):
        return None

    def push_commit(self, _, title):
        self.log.append(title)

    def drop_commit(self, _):
        self.log.append("dropped")

    def create_items(self, items):
        self.made += items
        return items

    def remove_items(self, items):
        self.zones = [item for item in self.zones if item not in items]

    def refill_zones(self, **_):
        self.log.append("fill")

    def save(self):
        self.saves += 1


# The zones


def test_the_data_of_a_zone():
    area = zone("rule", kind=ZoneType.ZT_RULE_AREA)
    [found] = read_zones(FakeBoard(zone("12345678-9", "A{slash}B", locked=True), area))
    assert (found.key, found.net, found.clearance, found.locked) == ("12345678", "A/B", 0.5, True)
    assert found.box == (0, 0, 10, 5)
    assert [(f.layer, f.area, f.parts) for f in found.fills] == [("F.Cu", 25, 2), ("B.Cu", 0, 0)]


def test_ids_that_start_equal_are_given_in_full():
    keys = ["00000000-1", "00000000-2", "12345678-1"]
    board = FakeBoard(*map(zone, keys))
    assert [item.key for item in read_zones(board)] == ["00000000-1", "00000000-2", "12345678"]
    with pytest.raises(InputError, match="no zone '00000000'"):
        apply_zones(board, ZoneChange(removals=("00000000",)))
    for part in ("0", "1234567", ""):  # A part of an ID must not remove a zone.
        with pytest.raises(InputError, match="no zone"):
            apply_zones(board, ZoneChange(removals=(part,)))
    apply_zones(board, ZoneChange(removals=("00000000-2",)))
    assert [item.id.value for item in board.zones] == ["00000000-1", "12345678-1"]


def test_a_zone_with_no_outline_covers_the_board():
    board = FakeBoard(zone("old"))
    done = apply_zones(board, ZoneChange((NewZone("GND", ("F.Cu", "B.Cu")),)))
    [new] = board.made
    assert (done.added, done.removed) == (1, 0)
    assert board.log == ["Change zones", "fill"]
    corners = [(n.point.x // MM, n.point.y // MM) for n in new.outline.outline.nodes]
    assert corners == [(100, 50), (150, 50), (150, 90), (100, 90)]
    assert list(new.layers) == [FRONT, BACK] and new.net.name == "GND"
    assert new.connection.zone_connection == ZoneConnectionStyle.ZCS_THERMAL
    spokes = new.connection.thermal_spokes
    assert (spokes.gap, spokes.width, new.clearance) == (MM // 2, MM // 2, MM // 2)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"net": "GDN"}, "no net 'GDN'"),
        ({"layers": ("In1.Cu",)}, "no copper layer In1.Cu"),
        ({"layers": ()}, "needs a layer"),
        ({"connection": "star"}, "thermal, solid or none"),
        ({"clearance": -1}, "is not possible"),
        ({"spoke_width": 0.1}, "narrower than its min_width"),
        ({"outline": ((0, 0), (1, 1))}, "three or more points"),
        ({"outline": ((0, 0), (1, 1), (float("nan"), 0))}, "three or more points"),
        ({"outline": ((0, 0), (5, 0), (2, 0))}, "has no area"),
        ({"outline": ((0, 0), (5, 5), (5, 0), (0, 9))}, "crosses or touches itself"),
        ({"outline": ((0, 0), (5000, 0), (5, 5))}, "too far or too large"),
    ],
)
def test_a_wrong_zone_is_refused(values, message):
    board = FakeBoard()
    with pytest.raises(InputError, match=message):
        apply_zones(board, ZoneChange((NewZone(**{"net": "GND", "layers": ("F.Cu",), **values}),)))
    assert not board.log


def test_an_outline_can_end_at_its_first_corner():
    board = FakeBoard()
    square = ((0, 0), (4, 0), (4, 3), (0, 3), (0, 0))
    apply_zones(board, ZoneChange((NewZone("GND", ("F.Cu",), square),)))
    assert len(list(board.made[-1].outline.outline.nodes)) == 4


def test_a_board_with_no_outline_needs_the_outline_of_the_zone():
    with pytest.raises(InputError, match="The board has no outline"):
        apply_zones(FakeBoard(size=(0, 0)), ZoneChange((NewZone("GND", ("F.Cu",)),)))


def test_a_locked_zone_stays():
    board = FakeBoard(zone("12345678", locked=True))
    with pytest.raises(InputError, match="is locked"):
        apply_zones(board, ZoneChange(removals=("12345678",)))
    assert board.zones and not board.log


# The new board


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "x.kicad_pro").write_text(json.dumps({}), encoding="utf-8")
    (tmp_path / "x.kicad_sch").write_text("(kicad_sch (version 20261130))", encoding="utf-8")
    board = FakeBoard()

    @contextmanager
    def open_server(file):
        yield SimpleNamespace(create_document=lambda *_: None, get_board=lambda: board)

    monkeypatch.setattr(new_board, "open_server", open_server)
    return SimpleNamespace(board=board, files=Project(tmp_path, "x"))


async def test_a_new_board_has_its_outline_and_layers(project):
    text = await tools.create_board(
        str(project.files.schematic), 50, 40, corner_radius=2, copper_layers=4
    )
    assert "✅ New board, saved" in text and "from (100, 50) to (150, 90)" in text
    [frame] = project.board.made
    assert (frame.top_left.x, frame.bottom_right.y) == (100 * MM, 90 * MM)
    assert frame.layer == EDGE and frame.attributes.stroke.width == 50_000
    assert frame.proto.shape.rectangle.corner_radius.value_nm == 2 * MM
    assert (project.board.copper, project.board.others, project.board.saves) == (4, [EDGE], 1)


@pytest.mark.parametrize(
    ("outline", "layers", "message"),
    [
        (Outline(0, 0, 50, 0), 2, "needs a size"),
        (Outline(-1, 0, 50, 50), 2, "a place on the page"),
        (Outline(0, 0, 50, 10, 6), 2, "corner radius"),
        (Outline(0, 0, 50, 50), 3, "is even"),
    ],
)
def test_a_wrong_board_is_refused(project, outline, layers, message):
    with pytest.raises(InputError, match=message):
        create_board(project.files, outline, layers)
    assert not project.board.made


async def test_a_board_that_is_there_stays(project):
    project.files.board.write_text("mine", encoding="utf-8")
    text = await tools.create_board(str(project.files.schematic), 50, 50)
    assert text.startswith("❌ The project has a board already")
    assert project.files.board.read_text(encoding="utf-8") == "mine"


# The tool for the zones


@pytest.fixture
def opened(monkeypatch, tmp_path):
    file = tmp_path / "x.kicad_pcb"
    file.write_text("(kicad_pcb (version 20261217))", encoding="utf-8")
    state = SimpleNamespace(
        board=FakeBoard(zone("12345678")),
        copy=FakeBoard(zone("12345678")),
        in_window=False,
        file=str(file),
        results=iter([CheckResult(), CheckResult()]),
        ratsnests=iter([Ratsnest([]), Ratsnest([])]),
    )

    @contextmanager
    def open_board(project):
        yield OpenDocument(state.board, Source(state.in_window, document="board"))

    @contextmanager
    def copy_of(project, board):
        yield state.copy

    monkeypatch.setattr(board_edit, "open_board", open_board)
    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(routing, "copy_of", copy_of)
    monkeypatch.setattr(routing, "check_board", lambda board: next(state.results))
    monkeypatch.setattr(routing, "read_ratsnest", lambda board, result: next(state.ratsnests))
    monkeypatch.setattr(routing, "draw_board", lambda *_, **__: b"PNG")
    monkeypatch.setattr(routing, "read_labels", lambda *_: None)
    return state


GROUND = {"net": "GND", "layers": ["F.Cu"], "outline": [[0, 0], [9, 0], [9, 9]]}


async def test_a_good_zone_is_saved(opened):
    text = await tools.change_zones(opened.file, add=[GROUND])
    assert "✅ 1 new zone, 0 removed. Saved:" in text
    assert "F.Cu: 25 mm², 2 parts; B.Cu: no fill" in text
    assert opened.board.saves == 1 and not opened.copy.saves


async def test_a_zone_with_an_error_does_not_go_to_the_board(opened):
    error = Violation("error", "zones_intersect", "", "", (1, 2), ["Zone", "Zone"], ("a", "b"))
    opened.results = iter([CheckResult(), CheckResult([error])])
    image, text = await tools.change_zones(opened.file, add=[GROUND])
    assert image.data == b"PNG"
    assert "❌ Nothing changed: the change makes 1 new error" in text
    assert opened.copy.log and not opened.board.log


async def test_a_removal_tells_the_lost_connections(opened):
    opened.in_window = True
    lost = Connection("GND", (0, 0), (3, 4))
    opened.ratsnests = iter([Ratsnest([]), Ratsnest([lost])])
    text = await tools.change_zones(opened.file, remove=["12345678"])
    assert "0 new zones, 1 removed, in the open window" in text
    assert "| After | 1 | 5.0 | 0 |" in text and "GND (1 more)" in text
    assert "The board has no copper zones." in text and not opened.board.saves


async def test_a_test_and_an_empty_call_change_nothing(opened):
    text = await tools.change_zones(opened.file, add=[GROUND], test_only=True)
    assert "✅ The test is complete" in text and not opened.board.log
    assert (await tools.change_zones(opened.file)).startswith("❌ Give a zone")


async def test_the_list_of_the_zones(opened):
    text = await tools.list_zones(opened.file)
    assert "| 12345678 |  | GND | 0 | 0.5 | 0, 0, 10, 5 | F.Cu: 25 mm², 2 parts;" in text


# The keepout areas


def area(key, *fields, **values):
    item = zone(key, kind=ZoneType.ZT_RULE_AREA, **values)
    for field in fields:
        setattr(item.proto.rule_area_settings, field, True)
    return item


SQUARE = ((0, 0), (4, 0), (4, 3), (0, 3))


def test_the_data_of_a_keepout_area():
    board = FakeBoard(
        zone("copper"), area("12345678-9", "keepout_copper", "keepout_tracks", locked=True)
    )
    [found] = read_keepouts(board)
    assert (found.key, found.forbid, found.locked) == ("12345678", ("tracks", "zones"), True)
    assert (found.layers, found.box, found.places) == (("F.Cu", "B.Cu"), (0, 0, 10, 5), False)


def test_the_area_of_a_footprint_has_its_place_on_the_board():
    """The footprint is at (100, 50), turned by 90 degrees counterclockwise."""
    from kipy.board_types import Zone

    inside = Zone()
    inside.type = ZoneType.ZT_RULE_AREA
    inside.outline = polygon(*((0, 0), (4, 0), (4, -2), (0, -2)))
    inside.proto.rule_area_settings.keepout_vias = True
    module = SimpleNamespace(
        position=SimpleNamespace(x=100 * MM, y=50 * MM),
        orientation=SimpleNamespace(degrees=90),
        reference_field=SimpleNamespace(text=SimpleNamespace(value="U1")),
        definition=SimpleNamespace(items=[object(), inside]),
    )
    [(area, outline)] = footprint_keepouts(SimpleNamespace(get_footprints=lambda: [module]))
    assert area.key == "part of U1" and area.forbid == ("vias",)
    assert area.box == pytest.approx((98, 46, 100, 50))
    assert outline[1] == pytest.approx((100, 46))


def test_a_new_keepout_area_has_the_defaults_of_the_editor():
    board = FakeBoard(zone("copper"))
    done = apply_keepouts(board, KeepoutChange((NewKeepout(SQUARE, name="antenna"),)))
    [new] = board.made
    assert (done.added, done.removed) == (1, 0)
    assert board.log == ["Change keepout areas", "fill"]
    assert new.is_rule_area() and new.name == "antenna"
    assert list(new.layers) == [FRONT, BACK]
    settings = new.proto.rule_area_settings
    assert settings.keepout_tracks and settings.keepout_vias and settings.keepout_copper
    assert not settings.keepout_pads and not settings.keepout_footprints


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"layers": ("In1.Cu",)}, "no copper layer In1.Cu"),
        ({"layers": ("Edge.Cuts",)}, "no copper layer Edge.Cuts"),
        ({"forbid": ()}, "one or more of"),
        ({"forbid": ("copper",)}, "one or more of"),
        ({"outline": ((0, 0), (1, 1))}, "three or more points"),
        ({"outline": ((0, 1), (5, 1), (9, 1))}, "has no area"),
    ],
)
def test_a_wrong_keepout_area_is_refused(values, message):
    board = FakeBoard()
    with pytest.raises(InputError, match=message):
        apply_keepouts(board, KeepoutChange((NewKeepout(**{"outline": SQUARE, **values}),)))
    assert not board.log


def test_each_kind_of_zone_has_its_own_removal():
    board = FakeBoard(zone("11111111"), area("22222222"), area("33333333", locked=True))
    with pytest.raises(InputError, match="no keepout area '11111111'"):
        apply_keepouts(board, KeepoutChange(removals=("11111111",)))
    with pytest.raises(InputError, match="no zone '22222222'"):
        apply_zones(board, ZoneChange(removals=("22222222",)))
    with pytest.raises(InputError, match="keepout area 33333333 is locked"):
        apply_keepouts(board, KeepoutChange(removals=("33333333",)))
    apply_keepouts(board, KeepoutChange(removals=("22222222",)))
    assert [item.id.value for item in board.zones] == ["11111111", "33333333"]


async def test_a_good_keepout_area_is_saved(opened):
    opened.board.zones.append(area("abcdef01", "keepout_vias"))
    values = {"outline": [list(point) for point in SQUARE], "layers": ["F.Cu"], "forbid": ["vias"]}
    text = await tools.change_keepouts(opened.file, add=[values])
    assert "✅ 1 new keepout area, 0 removed. Saved:" in text
    assert "| abcdef01 |  | vias | F.Cu, B.Cu | 0, 0, 10, 5 |" in text
    [new] = opened.board.made
    assert list(new.layers) == [FRONT] and not new.proto.rule_area_settings.keepout_tracks
    assert opened.board.saves == 1 and not opened.copy.saves


async def test_a_keepout_area_with_an_error_does_not_go_to_the_board(opened):
    error = Violation("error", "items_not_allowed", "", "", (1, 2), ["Track", "Area"], ("a", "b"))
    opened.results = iter([CheckResult(), CheckResult([error])])
    outline = [list(point) for point in SQUARE]
    _image, text = await tools.change_keepouts(opened.file, add=[{"outline": outline}])
    assert "❌ Nothing changed: the change makes 1 new error" in text
    assert opened.copy.log and not opened.board.log
    assert (await tools.change_keepouts(opened.file)).startswith("❌ Give a keepout area")


@pytest.mark.parametrize(
    ("moved", "in_window", "saves", "state"),
    [
        (0.01, False, 1, "✅ New copper in 1 of 2 zones. Saved: "),
        (0.0005, False, 0, "The copper did not change"),
        (True, False, 1, "✅ New copper in 1 of 2 zones. Saved: "),
        (True, True, 0, "tell the user to save the board"),
        (False, False, 0, "The copper did not change"),
    ],
)
async def test_only_a_new_fill_is_saved(monkeypatch, moved, in_window, saves, state):
    first, second = zone("11111111"), zone("22222222")
    board = FakeBoard(first, second, zone("33333333", kind=ZoneType.ZT_RULE_AREA))
    saved = []

    def fill(board):
        # KiCad can give the parts in an other sequence: this is no change.
        shapes = second.proto.filled_polygons[0].shapes.polygons
        parts = [type(shape).FromString(shape.SerializeToString()) for shape in shapes]
        del shapes[:]
        shapes.extend(parts[::-1])
        shapes = first.proto.filled_polygons[0].shapes.polygons
        if moved is True:
            shapes.pop()
        elif moved:
            # One more corner next to the middle of the side from (0, 5) to (0, 0).
            node = shapes[0].outline.nodes.add()
            node.point.x_nm, node.point.y_nm = round(moved * MM), 5 * MM // 2

    @contextmanager
    def edit_board(project):
        yield OpenDocument(board, Source(in_window, document="board"))

    def save_board(project, opened):
        saved.extend([] if in_window else [project])
        return not in_window

    monkeypatch.setattr(zones, "fill_zones", fill)
    monkeypatch.setattr(
        tools, "find_board", lambda p: SimpleNamespace(board=SimpleNamespace(name=p))
    )
    monkeypatch.setattr(tools, "edit_board", edit_board)
    monkeypatch.setattr(tools, "save_board", save_board)
    text = await tools.fill_zones("x")
    assert state in text and "| 11111111 |" in text and "❌" not in text
    assert len(saved) == saves
