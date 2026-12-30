"""Tests of the update of a board from its schematic (utils/board_update.py)."""

from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import board_update as tools
from kicad_workbench.utils import board_update, schematic_edit
from kicad_workbench.utils.board_reader import Footprint
from kicad_workbench.utils.board_update import (
    BoardState,
    Changes,
    Differences,
    Imported,
    NetlistFile,
    changes_between,
    check_references,
    differences,
    ids_of_new,
    pins_to_compare,
)
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.ratsnest import Ratsnest
from kicad_workbench.utils.schematic_reader import Component, Net, Netlist, Pin
from kicad_workbench.utils.session import OpenDocument, Source
from kicad_workbench.utils.violations import CheckResult


def footprint(reference, key="", name="R:0603", value="10k", **values):
    state = {
        "id": key or f"id-{reference}",
        "reference": reference,
        "value": value,
        "name": name,
        "side": "front",
        "x": 1.0,
        "y": 2.0,
        "rotation": 0.0,
        "mounting": "SMD",
        "locked": False,
        "dnp": False,
        "in_bom": True,
        "in_position_files": True,
        "in_schematic": True,
        "sheet": "/",
    }
    return Footprint(**{**state, **values})


def state(*footprints, pads=None, copper=None):
    pads = {key: frozenset(nets) for key, nets in (pads or {}).items()}
    return BoardState(list(footprints), pads, copper or {})


def component(reference, name="R:0603", on_board=True, pins=()):
    return Component(reference, "10k", name, "", "", "", "/", {}, False, True, on_board, list(pins))


def net(name, *pins):
    return Net(name, "", [Pin(*pin.split("."), "", "") for pin in pins])


def test_the_changes_of_footprints():
    before = state(
        footprint("R1", fields={"MPN": "A"}),
        footprint("R2", key="old"),
        footprint("R3"),
        footprint("R4"),
        footprint("R5"),
    )
    after = state(
        footprint("R1", value="22k", dnp=True, fields={"MPN": "B"}),
        footprint("R2", key="new", name="R:0805"),
        footprint("R9", key="id-R3"),
        footprint("C1"),
        footprint("R5", variants={"lite": ["DNP"]}),
    )
    assert dict(changes_between(before, after).footprints) == {
        "R1": ["Value: 10k → 22k", "DNP: no → yes", "MPN: A → B"],
        "R2": ["footprint: R:0603 → R:0805"],
        "R9": ["reference: R3 → R9"],
        "C1": ["new: R:0603 at (1, 2)"],
        "R4": ["removed: R:0603"],
        "R5": ["variant lite: (empty) → DNP"],
    }


def test_the_changes_of_nets():
    part = footprint("U1")
    before = state(
        part, pads={("id-U1", "1"): ["A"], ("id-U1", "2"): [""]}, copper={"t1": "A", "t2": "B"}
    )
    after = state(
        part, pads={("id-U1", "1"): ["B"], ("id-U1", "2"): ["A"]}, copper={"t1": "B", "t2": "B"}
    )
    changes = changes_between(before, after)
    assert changes.nets == {("A", "B"): ["U1.1"], ("no net", "A"): ["U1.2"]}
    assert changes.copper == 1 and not changes.footprints
    assert not changes_between(before, before)


def test_the_differences_of_the_board_and_the_schematic():
    netlist = Netlist(
        components=[
            component("U1", pins=["1", "2", "3", "M10", "M2"]),
            component("R1", name="R:0805"),
            component("R2"),
            component("H1", on_board=False),
        ],
        nets=[
            net("/A{slash}B", "U1.1", "R1.1"),
            net("GND", "U1.2", "R1.9", "R2.1", "H1.1"),
            net("unconnected-(U1-NC-Pad3)", "U1.3"),
        ],
    )
    board = state(
        footprint("U1"),
        footprint("R1"),
        footprint("X1"),
        footprint("X1", key="second"),
        footprint("R1", key="copy"),
        footprint("", name="Logo", in_schematic=True),
        footprint("H9", in_schematic=False),
        pads={
            ("id-U1", "1"): ["/A/B"],
            ("id-U1", "2"): ["VCC"],
            ("id-U1", "3"): ["unconnected-(U1-NC-Pad3)", "unconnected-(U1-NC-Pad3)_1"],
            ("copy", "1"): ["/A/B"],
        },
    )
    found = differences(netlist, board)
    assert found.pins == [("U1.2", "GND", "VCC"), ("R1.9", "GND", "no pad")]
    assert found.left_out == ["U1.M2", "U1.M10"]
    assert found.checked == 5
    assert found.missing == {"R2": "R:0603"}
    assert found.other_footprint == {"R1": ("R:0805", "R:0603")}
    assert found.extra == ["X1", "X1", "Logo at (1, 2)"]
    assert (found.double, found.replaced) == ([], ["R1"])
    marked = [replace(item, in_schematic=item.id != "copy") for item in board.footprints]
    found = differences(netlist, replace(board, footprints=marked))
    assert (found.double, found.replaced) == (["R1"], [])


def test_a_pad_with_no_pin():
    netlist = Netlist(components=[component("J1", pins=["1"])], nets=[net("GND", "J1.1")])
    board = state(footprint("J1"), pads={("id-J1", "1"): ["GND"], ("id-J1", "SH"): [""]})
    found = differences(netlist, board)
    assert found.no_pin == ["J1.SH"] and not found.pins
    assert "no such pin: J1.SH." in tools._differences_text(found)


def test_an_other_footprint_shows_the_pins_of_the_symbol():
    pins = [Pin("U3", "3", "VO", ""), Pin("U3", "1", "VI", ""), Pin("U3", "2", "GND", "")]
    nets = [Net(f"N{pin.number}", "", [pin]) for pin in pins]
    nets += [net("X", "C1.1", "C1.2"), net("Y", "U4.1", "U4.2", "U4.3")]  # U4: an other library
    before = state(footprint("U3", name="TO-220"), footprint("C1", name="A"), footprint("U4"))
    after = state(
        footprint("U3", name="SOT-223"), footprint("C1", name="B"), footprint("U4", name="S:0603")
    )
    found = pins_to_compare(Netlist(nets=nets), before, after)
    assert found == {"U3": [("1", "VI", "N1"), ("2", "GND", "N2"), ("3", "VO", "N3")]}
    assert "- U3: 1 = VI (N1), 2 = GND (N2), 3 = VO (N3)" in tools._pins_text(found)
    assert tools._pins_text(pins_to_compare(Netlist(nets=nets), after, after)) == ""


def test_equal_changes_are_one_row():
    changes = Changes([("C1", ["new: A"]), ("C2", ["Value: 1 → 2"]), ("C3", ["new: A"])])
    text = tools._changes_text(changes)
    assert "3 changed footprints." in text and "| C1, C3 | new: A |" in text


def test_the_ids_of_the_new_footprints():
    def on_board(reference, *ids):
        first, *items = (SimpleNamespace(id=SimpleNamespace(value=x)) for x in ids)
        text = SimpleNamespace(text=SimpleNamespace(value=reference))
        definition = SimpleNamespace(items=[*items, SimpleNamespace(id=1)])  # A field.
        return SimpleNamespace(id=first.id, reference_field=text, definition=definition)

    parts = [on_board("R1", "new id of R1", "pad"), on_board("C9", "C9", "C9.1")]
    board = SimpleNamespace(get_footprints=lambda: parts)
    assert ids_of_new(board, state(footprint("R1"))) == {"C9", "C9.1"}


def test_the_text_of_the_differences():
    found = Differences(
        missing={"R2": ""},
        other_footprint={"C1": ("A:X", "B:Y"), "C2": ("A:X", "B:Y"), "C3": ("A:X", "B:X")},
        extra=[],
        double=["J1"],
        pins=[("U1.2", "GND", "no pad")],
        left_out=["J1.M1"],
        checked=4,
    )
    text = tools._differences_text(found)
    assert "| U1.2 | GND | no pad |" in text and "✅" not in text
    assert "not in the netlist of KiCad: J1.M1." in text
    assert "Not on the board: R2 (no footprint)" in text
    assert "| A:X | B:Y | C1, C2 |" in text
    assert (
        "1 footprint with the name of the schematic, but from an other library (B → A: C3)" in text
    )
    assert "| A:X | B:X | C3 |" in tools._differences_text(found, replaced=True)
    assert "has the reference J1" in text


@pytest.mark.parametrize(
    ("symbols", "message"),
    [
        ([("R?", 1), ("R1", 1)], r"References with no number: R\?"),
        ([("R9", 1), ("R9", 1)], "References of more than one component: R9"),
        ([("U1", 1), ("U1", 2), ("#PWR?", 1), ("#PWR?", 1)], ""),
    ],
)
def test_a_schematic_with_no_full_annotation_is_refused(monkeypatch, symbols, message):
    placed = [SimpleNamespace(symbol=SimpleNamespace(reference=r, unit=u)) for r, u in symbols]
    monkeypatch.setattr(board_update, "placed_symbols", lambda schematic: placed)
    if not message:
        check_references(None)
        return
    with pytest.raises(InputError, match=message):
        check_references(None)


def test_a_net_that_loses_its_class_with_its_name():
    part = footprint("U1")
    pads = [("id-U1", str(number)) for number in (1, 2, 3)]
    before = state(part, pads=dict(zip(pads, (["/ANT"], ["/A"], ["B"]), strict=True)))
    after = state(part, pads=dict(zip(pads, (["ANT"], ["B"], ["/A"]), strict=True)))
    before.classes.update({"/ANT": "RF", "/A": "USB", "B": "Default"})
    after.classes.update({"ANT": "Default", "/A": "USB", "B": "Default"})
    changes = changes_between(before, after)
    assert changes.classes == [("/ANT", "ANT", "RF", "Default")]
    assert "| /ANT | ANT | RF | Default |" in tools._changes_text(changes)


@pytest.fixture
def project(monkeypatch, tmp_path):
    """A project whose update gives R1 a new value. The list has the work of the tool."""
    work = SimpleNamespace(calls=[], in_window=False, modified=False, folder=str(tmp_path))
    for suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb"):
        (tmp_path / f"p{suffix}").touch()
    states = [state(footprint("R1")), state(footprint("R1", value="22k"))]

    @contextmanager
    def open_board(found: Project, window=True):
        work.calls.append("window" if window and work.in_window else "file")
        source = Source(window and work.in_window, modified=work.modified, document="board")
        yield OpenDocument(SimpleNamespace(get_footprints=list), source)

    @contextmanager
    def open_schematic(found: Project):
        yield OpenDocument(SimpleNamespace(), Source(False))

    @contextmanager
    def netlist_file(schematic):
        yield NetlistFile(Path("board.net"), Netlist(components=[component("R1")]))

    def import_netlist(board, file, update_footprints, delete_extra):
        work.calls.append(("import", update_footprints, delete_extra))
        return Imported(0, 1)

    def save_board(found, opened):
        work.calls.append("save")
        return not opened.source.in_window

    monkeypatch.setattr(tools, "open_board", open_board)
    monkeypatch.setattr(tools, "edit_board", open_board)
    monkeypatch.setattr(tools, "open_schematic", open_schematic)
    monkeypatch.setattr(tools, "netlist_file", netlist_file)
    monkeypatch.setattr(tools, "import_netlist", import_netlist)
    monkeypatch.setattr(tools, "save_board", save_board)
    monkeypatch.setattr(tools, "read_state", lambda board: states.pop(0))
    monkeypatch.setattr(tools, "check_copy", lambda project, opened: CheckResult())
    monkeypatch.setattr(tools, "read_ratsnest", lambda board, result: Ratsnest([]))
    monkeypatch.setattr(tools, "load_footprint_libraries", lambda kicad: None)
    return work


async def test_the_update_saves_the_board(project):
    text = await tools.update_board_from_schematic(project.folder)
    assert "updated and saved" in text and "| R1 | Value: 10k → 22k |" in text
    assert "0 errors and 1 warning" in text
    assert project.calls == ["file", ("import", False, False), "save"]


async def test_a_test_does_not_save(project):
    project.in_window = True
    text = await tools.update_board_from_schematic(project.folder, test_only=True)
    assert "The test is complete" in text and "→ 22k" in text
    assert project.calls == ["window", "file", ("import", False, False)]


async def test_a_new_load_changes_no_other_footprint(project, monkeypatch):
    netlist = Netlist(components=[component("R1", "R:0805")])
    monkeypatch.setattr(tools, "netlist_file", lambda s: nullcontext(NetlistFile(None, netlist)))
    text = await tools.update_board_from_schematic(project.folder, reload_footprints=["R:0402"])
    assert text.startswith("❌") and "an other name in the schematic: R1." in text
    assert project.calls == ["file"]


async def test_a_test_needs_a_saved_board(project):
    project.in_window = project.modified = True
    text = await tools.update_board_from_schematic(project.folder, test_only=True)
    assert text.startswith("❌") and "not saved" in text
    assert project.calls == ["window"]


async def test_the_update_goes_into_the_window(project):
    project.in_window = True
    text = await tools.update_board_from_schematic(project.folder)
    assert "in the open window of KiCad, as 1 step of Ctrl+Z" in text


async def test_a_test_needs_the_api_of_the_window(project, monkeypatch):
    monkeypatch.setattr(schematic_edit, "is_locked", lambda file: True)
    text = await tools.update_board_from_schematic(project.folder, test_only=True)
    assert text.startswith("❌") and project.calls == ["file"]
