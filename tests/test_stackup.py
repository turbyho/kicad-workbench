"""Tests of the change of the stackup (utils/stackup.py, tools/stackup.py)."""

import asyncio
import re

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools.stackup import change_stackup
from kicad_workbench.utils.stackup import (
    Dielectric,
    Stackup,
    _other_text,
    _replace,
    change_text,
    check_stackup,
)

NEW = Stackup((0.035, 0.07), (Dielectric("core", 0.8, 4.2, 0.01, 'R "5775"'),), "ENIG")
HEAD = (
    '(kicad_pcb\n\t(general\n\t\t(thickness 1.6)\n\t)\n\t(title_block\n\t\t(title "a ) (b")\n\t)\n'
)
TAIL = '\t(gr_text "(stackup (thickness 9))"\n\t\t(thickness 5)\n\t)\n)\n'
WITH = (
    HEAD + "\t(setup\n\t\t(stackup\n"
    '\t\t\t(layer "F.Mask"\n\t\t\t\t(color "Black")\n\t\t\t\t(thickness 0.02)\n\t\t\t)\n'
    '\t\t\t(layer "F.Cu"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness 0.018)\n\t\t\t)\n'
    '\t\t\t(layer "dielectric 1"\n\t\t\t\t(thickness 1.5)\n\t\t\t)\n'
    '\t\t\t(layer "B.Cu"\n\t\t\t\t(type "copper")\n\t\t\t\t(thickness 0.018)\n\t\t\t)\n'
    '\t\t\t(copper_finish "None")\n\t\t\t(edge_plating yes)\n\t\t)\n'
    "\t\t(pad_to_mask_clearance 0)\n\t)\n" + TAIL
)
WITHOUT = HEAD + "\t(setup\n\t\t(pad_to_mask_clearance 0)\n\t)\n" + TAIL


def test_a_stackup_keeps_its_other_values():
    text = change_text(WITH, NEW)

    assert '(color "Black")' in text
    assert "(edge_plating yes)" in text
    assert re.findall(r'copper_finish "(\w+)"', text) == ["ENIG"]
    assert "(thickness 1.5)" not in text and "0.018" not in text
    layers = re.findall(r'\(layer "([^"]+)"', text)
    assert layers == ["F.Mask", "F.Cu", "dielectric 1", "B.Cu"]
    assert '(material "R \\"5775\\"") (epsilon_r 4.2) (loss_tangent 0.01)' in text


@pytest.mark.parametrize("old, total", [(WITH, "0.925"), (WITHOUT, "0.925")])
def test_the_thickness_is_the_sum_with_the_mask(old, total):
    text = change_text(old, NEW)

    # F.Mask 0.02 of the old stackup, or 0.01 for each side of a new one.
    assert re.search(r"\(general\s+\(thickness ([\d.]+)\)", text)[1] == total


@pytest.mark.parametrize("old", [WITH, WITHOUT])
def test_the_other_text_of_the_board_stays(old):
    text = change_text(old, NEW)

    assert _other_text(text) == _other_text(old)
    assert _other_text(old).endswith(TAIL)
    assert "pad_to_mask_clearance" in _other_text(text)


def test_the_control_of_the_impedance_is_written_one_time():
    old = WITH.replace("(edge_plating yes)", "(dielectric_constraints no)")

    text = change_text(old, Stackup(NEW.copper, NEW.dielectrics, "", True))

    assert re.findall(r"dielectric_constraints (\w+)", text) == ["yes"]
    assert "dielectric_constraints no" in change_text(old, NEW)


def test_an_empty_finish_does_not_change_the_old_one():
    text = change_text(WITH, Stackup(NEW.copper, NEW.dielectrics))

    assert '(copper_finish "None")' in text


def test_a_stackup_with_other_copper_layers_is_refused():
    layer = NEW.dielectrics[0]

    with pytest.raises(InputError, match="Nothing changed"):
        change_text(WITH, Stackup((0.035,) * 4, (layer,) * 3))


@pytest.mark.parametrize("text", ["(kicad_pcb (general (thickness 1.6))", "(kicad_pcb)"])
def test_a_text_that_is_not_complete_is_refused(text):
    with pytest.raises(InputError, match="Nothing changed"):
        change_text(text, NEW)


@pytest.mark.parametrize(
    "wrong",
    [
        Stackup((0.035,), ()),
        Stackup((0.035, 0.035), ()),
        Stackup((0.035, 0), NEW.dielectrics),
        Stackup((0.035, float("nan")), NEW.dielectrics),
        Stackup(NEW.copper, (Dielectric("glue", 0.8, 4.2),)),
        Stackup(NEW.copper, (Dielectric("core", 0.8, 0.5),)),
        Stackup(NEW.copper, (Dielectric("core", 0.8, 4.2, 1),)),
    ],
)
def test_a_wrong_value_is_refused(wrong):
    with pytest.raises(InputError, match="Nothing changed"):
        check_stackup(wrong)


def test_the_file_changes_in_one_step(tmp_path):
    file, link = tmp_path / "a.kicad_pcb", tmp_path / "link.kicad_pcb"
    file.write_text("old")
    file.chmod(0o640)
    mode = file.stat().st_mode  # Windows keeps only the write permission.
    link.symlink_to(file)

    _replace(link, "new\n")

    assert file.read_bytes() == b"new\n"
    assert file.stat().st_mode == mode
    assert link.is_symlink()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.kicad_pcb", "link.kicad_pcb"]


def test_a_missing_board_is_an_error(tmp_path):
    text = asyncio.run(
        change_stackup(
            str(tmp_path), [0.035, 0.035], [{"type": "core", "thickness": 1.5, "epsilon_r": 4.5}]
        )
    )

    assert text.startswith("❌")
