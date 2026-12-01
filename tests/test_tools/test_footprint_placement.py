"""Tests for set_footprint_placement (tools/footprint_placement.py).
spike/kicad-versions/footprint_placement_check.py compares the tool with the Footprint
Properties dialog of the PCB editor of KiCad 10.0.8 and 10.0.7."""

import asyncio
import json
import subprocess

import pytest

from kicad_workbench.parsers.sexpr import parse
from kicad_workbench.tools import footprint_placement as fpp
from kicad_workbench.utils.kicad_python import find_kicad_python

P = fpp.FootprintPlacement
FRONT = "00000000-0000-0000-0000-00000000000a"
OTHER = "00000000-0000-0000-0000-00000000000b"


def footprint(uuid: str, reference: str, layer: str = "F.Cu", at: str = "10 20") -> str:
    return (
        f'\t(footprint "Lib:R"\n\t\t(layer "{layer}")\n\t\t(uuid "{uuid}")\n'
        f"\t\t(at {at})\n"
        f'\t\t(property "Reference" "{reference}"\n\t\t\t(at 0 -2 0)\n'
        f'\t\t\t(layer "{"F" if layer == "F.Cu" else "B"}.SilkS")\n'
        '\t\t\t(uuid "00000000-0000-0000-0000-0000000000f1")\n'
        "\t\t\t(effects\n\t\t\t\t(font\n\t\t\t\t\t(size 1 1)\n\t\t\t\t\t(thickness 0.15)\n"
        "\t\t\t\t)\n\t\t\t)\n\t\t)\n\t)\n"
    )


def board_text(*footprints: str) -> str:
    return (
        '(kicad_pcb\n\t(version 20260206)\n\t(generator "pcbnew")\n\t(generator_version "10.0")\n'
        + "".join(footprints)
        + ")\n"
    )


def board(tmp_path, *footprints: str):
    path = tmp_path / "b.kicad_pcb"
    path.write_text(board_text(*footprints), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def kicad_10(monkeypatch):
    async def version():
        return "10.0.8"

    monkeypatch.setattr(fpp, "get_kicad_version", version)
    monkeypatch.setattr(fpp, "_auto_refill", lambda _kicad: False)


@pytest.fixture
def fake_pcbnew(monkeypatch):
    """Replace the pcbnew run: the save gets the text of "saved" (the board text with
    the changes of the test), and "problems" goes into the result line."""
    state = {"saved": None, "problems": [], "requests": []}

    def run(args, timeout=120.0, input=None):
        request = json.loads(input)
        state["requests"].append(request)
        if not state["problems"]:
            with open(request["output"], "w", encoding="utf-8") as out:
                out.write(state["saved"])
        result = {"problems": state["problems"]}
        stdout = f"KICAD_VERSION=10.0.8\nPLACEMENT={json.dumps(result)}\n".encode()
        return subprocess.CompletedProcess(args, 0, stdout, b"")

    monkeypatch.setattr(fpp, "run_kicad_python_sync", run)
    return state


def place(path, *placements, flip=None) -> str:
    return asyncio.run(fpp.set_footprint_placement(str(path), list(placements), flip))


def test_a_footprint_goes_to_its_place_in_the_order(tmp_path, fake_pcbnew):
    # BOARD_ITEM::ptr_cmp: the front footprints first, then by UUID. R1 goes to the back:
    # the save of pcbnew has it after R2, and the file gets that order.
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R2"))
    fake_pcbnew["saved"] = board_text(
        footprint(OTHER, "R2"), footprint(FRONT, "R1", "B.Cu", "10 20 180")
    )
    answer = place(path, P(reference="R1", side="bottom"), flip="left_right")
    assert answer.startswith("✅"), answer
    assert fake_pcbnew["requests"][0]["changes"] == [
        {"uuid": FRONT, "x": None, "y": None, "angle": None, "side": "bottom"}
    ]
    nodes = parse(path.read_text(encoding="utf-8")).children("footprint")
    assert [n.first("uuid").value(0) for n in nodes] == [OTHER, FRONT]
    assert [a.text for a in nodes[1].first("at").atoms()] == ["10", "20", "180"]
    assert "| R1 | (10, 20) mm, 0°, top | (10, 20) mm, 180°, bottom |" in answer


def test_groups_go_into_the_order_of_the_save(tmp_path, fake_pcbnew):
    # The layer set of a group is the layers of its members: a flip changes its place.
    groups = [
        f'\t(group ""\n\t\t(uuid "{u}")\n\t\t(members "{m}")\n\t)\n'
        for u, m in (("g1" * 4, FRONT), ("g2" * 4, OTHER))
    ]
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R2"), *groups)
    fake_pcbnew["saved"] = board_text(
        footprint(OTHER, "R2"), footprint(FRONT, "R1", "B.Cu"), groups[1], groups[0]
    )
    assert place(path, P(reference="R1", side="bottom"), flip="left_right").startswith("✅")
    nodes = parse(path.read_text(encoding="utf-8")).children("group")
    assert [n.first("uuid").value(0) for n in nodes] == ["g2" * 4, "g1" * 4]


def test_a_new_net_of_a_track(tmp_path, fake_pcbnew):
    # PropagateNets of the commit: the track gets the net of the pad that it touches.
    def segment(net: str) -> str:
        return (
            "\t(segment\n\t\t(start 10 20)\n\t\t(end 30 20)\n\t\t(width 0.25)\n"
            f'\t\t(layer "F.Cu")\n\t\t(net "{net}")\n'
            '\t\t(uuid "00000000-0000-0000-0000-0000000000c1")\n\t)\n'
        )

    path = board(tmp_path, footprint(FRONT, "R1", at="0 0"), segment("B"))
    fake_pcbnew["saved"] = board_text(footprint(FRONT, "R1"), segment("A"))
    answer = place(path, P(reference="R1", x_mm=10, y_mm=20))
    assert answer.startswith("❌ Cannot place the footprints") and "PropagateNets" in answer


def test_the_position_in_nanometers(tmp_path, fake_pcbnew):
    path = board(tmp_path, footprint(FRONT, "R1"))
    fake_pcbnew["saved"] = path.read_text(encoding="utf-8")
    answer = place(path, P(uuid=FRONT, x_mm=120.0000004, y_mm=-3.5, rotation_deg=90))
    assert answer.startswith("✅ No change"), answer
    assert fake_pcbnew["requests"][0]["changes"][0] == {
        "uuid": FRONT,
        "x": 120000000,
        "y": -3500000,
        "angle": 90,
        "side": None,
    }


def test_the_refusals(tmp_path, fake_pcbnew, monkeypatch):
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R2"))
    assert "finite" in place(path, P(reference="R1", rotation_deg=float("nan")))
    assert "finite" in place(path, P(reference="R1", x_mm=float("inf"), y_mm=0))
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R1"))
    assert "2 footprints with the reference R1" in place(path, P(reference="R1", x_mm=1, y_mm=2))
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R2"))
    assert "flip_direction" in place(path, P(reference="R1", side="bottom"))
    assert "x_mm and y_mm together" in place(path, P(reference="R1", x_mm=1))
    assert "one of the two" in place(path, P(reference="R1", uuid=FRONT))
    assert "two times" in place(path, P(reference="R1"), P(uuid=FRONT))
    fake_pcbnew["problems"] = ["the board has teardrops"]
    answer = place(path, P(reference="R1", rotation_deg=90))
    assert answer.startswith("❌ Cannot place the footprints: the board has teardrops")
    monkeypatch.setattr(fpp, "_auto_refill", lambda _kicad: True)
    assert "Auto-refill zones" in place(path, P(reference="R1", rotation_deg=90))


@pytest.mark.skipif(find_kicad_python() is None, reason="no Python with pcbnew")
def test_with_pcbnew(tmp_path, monkeypatch):
    # pcbnew of the installed KiCad turns the footprint around its position.
    path = board(tmp_path, footprint(FRONT, "R1"), footprint(OTHER, "R2"))

    async def installed():
        from kicad_workbench.utils.kicad_cli import get_kicad_version

        return await get_kicad_version()

    version = asyncio.run(installed())
    if not version or not version.startswith("10.0"):
        pytest.skip("the installed KiCad is not KiCad 10.0")
    monkeypatch.setattr(fpp, "get_kicad_version", installed)
    answer = place(path, P(reference="R1", x_mm=30, y_mm=40, rotation_deg=90))
    assert answer.startswith("✅"), answer
    node = parse(path.read_text(encoding="utf-8")).children("footprint")[0]
    assert [a.text for a in node.first("at").atoms()] == ["30", "40", "90"]
