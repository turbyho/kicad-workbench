"""Tests of the free places for a via (utils/via_places.py) and of their tool."""

import math
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import via_grid as tools
from kicad_workbench.utils import via_grid, via_places
from kicad_workbench.utils.board_reader import Copper
from kicad_workbench.utils.board_shape import BoardShape, Contour
from kicad_workbench.utils.session import Source
from kicad_workbench.utils.via_places import ViaSearch, direction_of, read_places, search_places

from .test_via_grid import BACK, FRONT, FakeBoard, rectangle, track, zone

LIMITS = {
    "clearance": 0.0,
    "copper to hole": 0.25,
    "copper to edge": 0.5,
    "hole to hole": 0.25,
    "via diameter": 0.4,
    "through hole": 0.2,
}


def pad(name, net, x, y, size=0.4):
    half = size / 2
    return Copper(name, net, ["F.Cu"], [(x, y)], "", (x - half, y - half, x + half, y + half))


@pytest.fixture
def copper(monkeypatch):
    """A board of 20 x 10 mm with one pad of GND in the middle. A test can add items."""
    items = [pad("U1.1", "GND", 10, 5)]
    shape = BoardShape(Contour(rectangle(0, 0, 20, 10), None), [])
    monkeypatch.setattr(via_places, "read_copper", lambda board: items)
    monkeypatch.setattr(via_places, "read_shape", lambda board: shape)
    for module in (via_grid, via_places):
        monkeypatch.setattr(module, "read_info", lambda board: SimpleNamespace(minimums=LIMITS))
    return items


def places(search, *zones, refused=()):
    return read_places(FakeBoard(*zones), search, list(refused))


def test_each_direction_has_its_nearest_place(copper):
    found = places(ViaSearch("U1.1", 3), zone("GND", BACK, rectangle(0, 0, 10, 10)))
    assert found.net == "GND" and found.center == (10, 5) and found.sizes.diameter == 0.6
    assert {p.direction for p in found.places} >= {"right", "down", "left", "up"}
    # Half of the pad, the distance from a pad of the same net, and the radius of the via.
    assert min(p.distance for p in found.places) == pytest.approx(0.2 + 0.1 + 0.3, abs=0.1)
    assert all(p.zones == (("B.Cu",) if p.place[0] < 10 else ()) for p in found.places)


def test_other_copper_and_the_edge_keep_their_distance(copper):
    copper.append(track("RF", (0, 6), (20, 6)))
    found = places(ViaSearch((10, 1), 3, "GND"))
    assert found.places and all(p.place[1] >= 0.3 + 0.5 for p in found.places)
    found = places(ViaSearch("U1.1", 3))
    assert all(abs(p.place[1] - 6) >= 0.1 + 0.5 + 0.3 - 0.01 for p in found.places)


def test_a_via_that_is_there_and_a_refused_place(copper):
    copper.append(track("GND", (11, 5), width=0.6, name="Via"))
    found = places(ViaSearch("U1.1", 3), zone("GND", FRONT, rectangle(0, 0, 20, 10)))
    assert [(p.place, p.zones) for p in found.old] == [((11, 5), ("F.Cu",))]
    assert all(math.dist(p.place, (11, 5)) >= 0.8 for p in found.places)
    first = found.places[0].place
    again = places(ViaSearch("U1.1", 3), refused=[first])
    assert all(math.dist(p.place, first) >= 0.2 for p in again.places)


def test_the_directions_of_the_screen():
    assert [direction_of((0, 0), p) for p in ((1, 0), (0, 1), (-1, 0), (0, -1), (1, -1))] == [
        "right",
        "down",
        "left",
        "up",
        "up right",
    ]


@pytest.mark.parametrize(
    ("near", "net", "message"),
    [
        ("U9.1", "", "no pad U9.1"),
        ("U1.2", "", "2 pads have the name U1.2: give one of these places, \\[2, 2\\], \\[3, 3\\]"),
        ("U1.3", "", "has no net"),
        ((5, 5), "", "Give the net"),
        ((5, 50), "GND", "is not on the board"),
        ((5, 5), "NO", "has no net 'NO'"),
    ],
)
def test_a_wrong_start_is_refused(copper, near, net, message):
    copper += [pad("U1.2", "RF", 2, 2), pad("U1.2", "RF", 3, 3), pad("U1.3", "", 4, 4)]
    with pytest.raises(InputError, match=message):
        places(ViaSearch(near, 2, net))


def test_kicad_has_the_last_word(copper, monkeypatch):
    """The DRC refuses each via on the right side: they are not in the answer."""

    def apply_change(board, change):
        vias = [
            SimpleNamespace(
                id=SimpleNamespace(value=str(index)),
                position=SimpleNamespace(x=r.points[0][0] * 1e6, y=r.points[0][1] * 1e6),
            )
            for index, r in enumerate(change.routes)
        ]
        return SimpleNamespace(items=vias)

    def try_change(project, opened, apply):
        applied = apply(FakeBoard())
        wrong = [v.id.value for v in applied.items if v.position.x > 10.2e6]
        errors = [SimpleNamespace(ids=(key,)) for key in wrong]
        return SimpleNamespace(applied=applied, errors=errors)

    monkeypatch.setattr(via_places, "apply_change", apply_change)
    monkeypatch.setattr(via_places, "try_change", try_change)
    monkeypatch.setattr(
        via_places,
        "vias_of",
        lambda board, grid, plan: SimpleNamespace(
            routes=[SimpleNamespace(points=(place,)) for place in plan.places]
        ),
    )
    found = search_places(None, None, ViaSearch("U1.1", 2))
    assert found.places and all(p.place[0] <= 10.2 for p in found.places)


async def test_the_answer_of_the_tool(copper, monkeypatch, tmp_path):
    @contextmanager
    def open_board(project):
        yield SimpleNamespace(api=None, source=Source(False))

    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(
        tools, "find_board", lambda path: SimpleNamespace(board=tmp_path / "a.kicad_pcb")
    )
    monkeypatch.setattr(
        tools,
        "search_places",
        lambda p, o, search: places(search, zone("GND", BACK, rectangle(0, 0, 20, 10))),
    )
    text = await tools.find_via_places("p", "U1.1")
    assert "A via of GND (0.6 mm, drill 0.3 mm) near 10, 5:" in text and "| B.Cu |" in text
    copper.append(pad("J1.1", "RF", 10, 5, 9))
    text = await tools.find_via_places("p", "U1.1", max_distance=1)
    assert "No free place in 1 mm" in text and "a via of 0.4 mm with a drill of 0.2 mm" in text
    assert "❌" in await tools.find_via_places("p", "U1.1", max_distance=50)
