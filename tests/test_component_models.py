"""Tests of the 3D model of a component (utils/component_models.py, tools/component_models.py)."""

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import component_models as tools
from kicad_workbench.utils import component_models as models
from kicad_workbench.utils.component_models import Body, Fit, Found, Land, Lands, Placing
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.tool_errors import error_answer

FRONT = SimpleNamespace(layer=3)


@pytest.fixture(autouse=True)
def side(monkeypatch):
    monkeypatch.setattr(models, "_on_back", lambda footprint: footprint is not FRONT)


def box(x, y, width=0.4, height=0.4):
    return x - width / 2, y - height / 2, x + width / 2, y + height / 2


def land(x, y, width=0.6, height=1.0):
    return Land((x, y), box(x, y, width, height))


def body(contacts=(), legs=()):
    return Body(list(contacts), list(legs), (0, 0, 1, 1), 0, 1)


def turn_of(found_body, lands, footprint=FRONT):
    return models._find_turn(found_body, lands, footprint, 0, 0)


def cube(z):
    """Two triangles of a wall from (0, 0) to (2, 0), from the height z to z + 1."""
    return [
        [(0, 0, z), (2, 0, z), (2, 0, z + 1)],
        [(0, 0, z), (2, 0, z + 1), (0, 0, z + 1)],
    ]


def test_a_section_gives_the_separate_parts():
    other = [[(x + 5, y, z) for x, y, z in triangle] for triangle in cube(0)]
    assert models.section(cube(0) + other, 0.5) == [(0, 0, 2, 0), (5, 0, 7, 0)]
    assert models.section(cube(0), 1.5) == []


def test_a_mesh_is_text_or_binary():
    text = b"solid\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1.5 0\n"
    points = 0, 0, 0, 1, 0, 0, 0, 1.5, 0
    binary = bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, *points, 0)
    assert models.read_mesh(text) == models.read_mesh(binary) == [points]
    assert models.read_mesh(b"") == []


def test_the_legs_go_into_the_holes():
    lands = Lands([], [land(-2, 1), land(2, 1), land(-2, 4)], 0)
    fit, found = turn_of(body(legs=[box(-1, 0), box(3, 0), box(-1, 3)]), lands)
    assert fit.good and fit.legs_in_holes == 3 and fit.miss < 0.001
    assert found == Found(Placing((-1, -1, 0), (0, 0, 0)), True, 0)


def test_a_turned_model_gets_the_angle_of_kicad():
    # The legs of the model are at the places of the holes after a turn by 90 degrees.
    holes = [land(0, 0), land(4, 0), land(0, 2)]
    legs = [box(0, 0), box(0, 4), box(-2, 0)]
    lands = Lands([], holes, 0)
    assert turn_of(body(legs=legs), lands)[1].placing.rotation == (0, 0, 270)
    assert turn_of(body(legs=legs), lands, "back")[1].placing.rotation == (0, 0, 90)


def test_the_back_mirrors_the_offset():
    lands = Lands([], [land(1, 2), land(4, 2), land(1, 7)], 0)
    legs = body(legs=[box(0, 0), box(3, 0), box(0, 5)])
    assert turn_of(legs, lands)[1].placing.offset == (1, -2, 0)
    assert turn_of(legs, lands, "back")[1].placing.offset == (1, 2, 0)


def test_a_symmetrical_part_has_other_turns():
    lands = Lands([land(-1, 0), land(1, 0)], [], 0)
    fit, found = turn_of(body([box(-1, 0), box(1, 0)]), lands)
    assert fit.good and found.placing == Placing() and found.others == 1


def test_a_contact_can_have_more_than_one_part():
    lands = Lands([land(-1, 0), land(1, 0)], [], 0)
    parts = [box(-1.1, 0, 0.1), box(-0.9, 0, 0.1), box(1, 0)]
    assert turn_of(body(parts), lands)[1].placing.offset == (0, 0, 0)


def test_a_flat_underside_gives_no_place():
    lands = Lands([land(-1, 0), land(1, 0)], [], 0)
    fit, found = turn_of(body([box(0.3, 0, 4, 2)]), lands)
    assert fit.good and fit.compared == 0
    assert found == Found(Placing(), False, 0)


def test_the_path_of_a_model(tmp_path):
    project = Project(tmp_path / "demo", "demo")
    folder = project.folder / "3dmodels"
    folder.mkdir(parents=True)
    (folder / "usb.STEP").touch()
    (tmp_path / "other.step").touch()
    assert models.model_path(project, "3dmodels/usb.STEP") == "${KIPRJMOD}/3dmodels/usb.STEP"
    assert models.model_path(project, str(folder / "usb.STEP")) == "${KIPRJMOD}/3dmodels/usb.STEP"
    assert models.model_path(project, "${MY_DIR}/a.step") == "${MY_DIR}/a.step"
    for name, text in (
        ("usb.wrl", "must be a STEP file"),
        ("3dmodels/none.step", "does not exist"),
        ("../other.step", "Copy it into the project"),
    ):
        with pytest.raises(InputError, match=text):
            models.model_path(project, name)


def answer(fit, found=None, saved=True):
    project = Project(Path("/demo"), "demo")
    return tools._answer(
        project, ["J1", "J2"], "a.step", Placing((0, -1.05, 0)), fit, body(), found, saved
    )


def test_the_answer_tells_what_agrees():
    text = answer(Fit(12, 12, 6, 6, 6, 0.004))
    assert "The 3D model of J1, J2 is set and saved" in text
    assert "- Offset: 0, -1.05, 0 mm" in text
    assert "- Legs in a hole: 6 of 6" in text
    assert "centers of the holes: 0.00 mm" in text
    assert "⚠️" not in text
    assert "is not saved" in answer(Fit(12, 12, 6, 6, 6, 0), saved=False)


def test_the_answer_warns():
    assert "does not agree with all pads" in answer(Fit(12, 3, 6, 5, 5, 0.2))
    assert "Nothing to compare" in answer(Fit(0, 0, 0, 0, 0, 0))
    assert not Fit(0, 0, 0, 0, 0, 0).good
    assert "The underside of the model is flat" in answer(Fit(55, 55, 0, 0, 0, 0))
    assert "also agrees with the pads after 3 other turns" in answer(
        Fit(4, 4, 0, 0, 4, 0), Found(Placing(), True, 3)
    )


def test_the_components_must_have_one_footprint(monkeypatch):
    found = {r: SimpleNamespace(name=f"lib:{r}", id=r) for r in ("J1", "R1")}
    monkeypatch.setattr(tools, "find_footprints", lambda board, references: found)
    with pytest.raises(InputError, match="different footprints: lib:J1, lib:R1"):
        tools._items(None, ["J1", "R1"])
    with pytest.raises(InputError, match="Give one reference"):
        tools._items(None, [])


async def test_a_refusal_has_no_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "find_board", lambda path: Project(tmp_path, "demo"))
    text = await tools.set_component_model("demo", ["J1"], "none.step")
    assert text == f"❌ The 3D model does not exist: {tmp_path / 'none.step'}"


def test_a_board_with_a_simple_body_gets_a_clear_message():
    name = "type.googleapis.com/kiapi.board.types.Body3D"
    error = NotImplementedError(f"Missing type mapping for {name}, can't unpack it")
    text = error_answer(error, "Error reading the board")
    assert "simple 3D body" in text and "Traceback" not in text
    other = error_answer(NotImplementedError("other"), "Error reading the board")
    assert other.startswith("❌ Error reading the board: other")


def test_a_vector_has_three_numbers():
    assert tools._vector(None, "offset") == (0, 0, 0)
    with pytest.raises(InputError, match="offset must have three numbers"):
        tools._vector([1, 2], "offset")
