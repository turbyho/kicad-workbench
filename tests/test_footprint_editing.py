"""Tests of the change of pads of a library footprint: the values before KiCad gets them."""

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils.footprint_editing import PadChange, changed_footprint, pad_warnings
from kicad_workbench.utils.library_reader import LibraryFootprint, Pad


def pad(number, x, shape="roundrect", drill="", kind="smd", size=(1.0, 0.6)):
    return Pad(number, kind, shape, x, 0, *size, 0, drill, ("F.Cu",))


FOOTPRINT = LibraryFootprint(
    lib_id="own:PART",
    description="",
    keywords="",
    pads=[
        pad("", 5, "circle", "1", "np_through_hole", (1, 1)),
        pad("1", 0),
        pad("2", 2),
        pad("3", 4, "circle", "0.8", "through_hole", (1.5, 1.5)),
        pad("4", 6),
        pad("4", 7.4),
    ],
    models=[],
    courtyard=(-1, -1, 8, 1),
)


def change(removed=(), **pads):
    return changed_footprint(FOOTPRINT, {n[1:]: PadChange(**v) for n, v in pads.items()}, removed)


def test_only_the_given_values_change():
    pads = {
        (p.number, p.x, p.y, p.width, p.height) for p in change(p1={"x": 0.1, "width": 1.2}).pads
    }
    old = {(p.number, p.x, p.y, p.width, p.height) for p in FOOTPRINT.pads}
    assert pads - old == {("1", 0.1, 0, 1.2, 0.6)}
    assert old - pads == {("1", 0, 0, 1, 0.6)}


def test_two_pads_change_their_numbers():
    pads = {p.x: p.number for p in change(p1={"number": "2"}, p2={"number": "1"}).pads}
    assert (pads[0], pads[2]) == ("2", "1")


def test_a_removal_takes_all_pads_with_the_number():
    assert [p.number for p in change(("4",)).pads] == ["", "1", "2", "3"]


@pytest.mark.parametrize(
    ("values", "removed", "text"),
    [
        ({}, (), "Give a pad"),
        ({"p9": {"x": 1}}, (), "no pad '9'"),
        ({}, ("",), "no pad ''"),
        ({"p4": {"x": 1}}, (), "More than one pad"),
        ({"p1": {"x": 1}}, ("1",), "cannot change and go"),
        ({"p1": {"number": " "}}, (), "needs a number"),
        ({"p1": {"width": 0}}, (), "above 0"),
        ({"p3": {"width": 2}}, (), "is a circle"),
        ({"p3": {"width": 0.8, "height": 0.8}}, (), "no copper"),
    ],
)
def test_the_values_that_are_not_possible(values, removed, text):
    with pytest.raises(InputError, match=text):
        change(removed, **values)


def test_the_warnings():
    assert not pad_warnings(FOOTPRINT)
    found = " ".join(pad_warnings(change(p2={"x": 0.5}, p1={"height": 3})))
    assert "1 and 2 touch" in found
    assert "not fully in the courtyard: 1." in found
