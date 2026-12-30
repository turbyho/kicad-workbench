"""Tests of the library tools: the drawing, the comparison and the refused cases."""

import math
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.tools import library as tools
from kicad_workbench.tools import library_drawing
from kicad_workbench.utils import library_edit, library_reader
from kicad_workbench.utils.documents import Project
from kicad_workbench.utils.file_text import parts, tokens
from kicad_workbench.utils.footprint_drawing import (
    NewFootprint,
    NewPad,
    PasteOpenings,
    check_footprint,
    footprint_text,
    gap,
    repeated,
    smallest_gap,
)
from kicad_workbench.utils.library_arrangement import check_names
from kicad_workbench.utils.library_edit import Target, check_name
from kicad_workbench.utils.library_reader import (
    LibraryFootprint,
    Pad,
    Pin,
    Symbol,
    differences,
    pad_numbers,
    split_id,
)
from kicad_workbench.utils.library_text import quoted
from kicad_workbench.utils.session import KicadError
from kicad_workbench.utils.symbol_drawing import NewPin, NewSymbol, check_symbol, symbol_text
from kicad_workbench.utils.symbol_editing import (
    PinChange,
    SymbolChange,
    changed_symbol,
    check_change,
    expected,
    symbols_of,
)


def pin(number, **more):
    values = {"name": "A", "type": "input", "unit": 0, "visible": True, "alternates": ()}
    return Pin(number=number, **{**values, **more})


def symbol(*numbers):
    return Symbol("L:S", "", "", {}, [], 1, "", [pin(number) for number in numbers])


def footprint(*numbers):
    pads = [Pad(number, "smd", "rect", 0, 0, 1, 1, 0, "", ("F.Cu",)) for number in numbers]
    return LibraryFootprint("L:F", "", "", pads, [])


def drawn(pads, body=(4, 4), **more):
    return NewFootprint("F", pads, body, "Text", **more)


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("7", ["7"]),
        ("[1,4-6]", ["1", "4", "5", "6"]),
        ("[A1, B2-B3]", ["A1", "B2", "B3"]),
        ("[1", ["[1"]),
        ("[A1-B2]", ["A1-B2"]),
    ],
)
def test_the_pads_of_a_pin(number, expected):
    assert pad_numbers(number) == expected


def test_the_pins_against_the_pads():
    assert differences(symbol("1", "[2,3]"), footprint("1", "2", "3", "")) == ([], [])
    assert differences(symbol("1", "4"), footprint("1", "2")) == (["4"], ["2"])
    text = tools.comparison(symbol("1", "4"), footprint("1", "2"))
    assert "with no pad in L:F: 4" in text and "with no pin: 2" in text


def test_a_library_id_needs_its_two_parts():
    assert split_id("Device:R") == ("Device", "R")
    for text in ("R", ":R", "Device:"):
        with pytest.raises(InputError):
            split_id(text)


@pytest.mark.parametrize("name", ["", " a", "a/b", "a:b", 'a"', "${X}", "a\n"])
def test_a_name_that_a_library_cannot_have(name):
    with pytest.raises(InputError):
        check_name(name, "name")


def test_the_quotes_of_a_text():
    assert quoted('a "b" \\ c\nd') == r'"a \"b\" \\ c\nd"'


def test_the_ends_of_all_pins_are_on_the_grid():
    pins = [
        NewPin("1", "LONG_NAME", "input", "left"),
        NewPin("2", "B", "input", "left", gap=True),
        NewPin("100", "C", "output", "right"),
        NewPin("4", "VDD", "power_in", "top"),
        NewPin("5", "GND", "power_in", "bottom", unit=2),
    ]
    text = symbol_text(NewSymbol("S", "U", pins, "Text"))
    ends = re.findall(r"\(at (\S+) (\S+) \d+\) \(length (\S+)\)", text)
    assert len(ends) == 5 and {length for _, _, length in ends} == {"3.81"}
    for x, y, _ in ends:
        for value in (float(x), float(y)):
            assert math.isclose(value / 2.54, round(value / 2.54), abs_tol=1e-6)
    left = [float(y) for x, y, _ in ends if float(x) < 0]
    assert left[0] - left[1] == pytest.approx(2 * 2.54)
    assert '(symbol "S_1_1"' in text and '(symbol "S_2_1"' in text


@pytest.mark.parametrize(
    ("pins", "message"),
    [
        ([], "Give the pins"),
        ([NewPin("", "A", "input", "left")], "needs a number"),
        ([NewPin("[1-3]", "A", "input", "left"), NewPin("2", "B", "input", "left")], "number 2"),
        ([NewPin("1", "A", "input", "left", unit=2)], "units"),
    ],
)
def test_the_data_of_a_symbol_that_is_not_correct(pins, message):
    with pytest.raises(InputError, match=message):
        check_symbol(NewSymbol("S", "U", pins, "Text"))


def test_a_row_of_pads():
    row = repeated(NewPad("A9", 1, 0, 0.5, 0.5), 3, 0, -0.8)
    assert [(pad.number, pad.x, pad.y) for pad in row] == [
        ("A9", 1, 0),
        ("A10", 1, -0.8),
        ("A11", 1, -1.6),
    ]
    for pad, count, step in ((NewPad("A", 0, 0, 1, 1), 2, 1), (NewPad("1", 0, 0, 1, 1), 2, 0)):
        with pytest.raises(InputError):
            repeated(pad, count, step, 0)


def test_the_distance_of_two_pads():
    one = NewPad("1", 0, 0, 2, 1)
    assert gap(one, NewPad("2", 3, 0, 2, 1)) == pytest.approx(1)
    assert gap(one, NewPad("2", 5, 5, 2, 1)) == pytest.approx(5)  # 3 and 4 between the corners.
    assert gap(one, NewPad("2", 1.5, 0, 2, 1)) == 0
    assert gap(one, NewPad("2", 0, 2, 2, 1, rotation=90)) == pytest.approx(0.5)
    # The boxes of these two pads touch, the pads do not.
    turned = NewPad("1", 0, 0, 4, 0.2, rotation=45), NewPad("2", 1, 1, 4, 0.2, rotation=45)
    assert gap(*turned) == pytest.approx(math.sqrt(2) - 0.2)
    pads = [one, NewPad("1", 0, 0, 2, 1), NewPad("2", 3, 0, 2, 1)]
    assert smallest_gap(pads) == (pytest.approx(1), "1", "2")


@pytest.mark.parametrize(
    ("pads", "message"),
    [
        ([], "Give the pads"),
        ([NewPad("1", 0, 0, 0, 1)], "above 0"),
        ([NewPad("1", 0, 0, 1, 1, paste=1.5)], "from 0 to 1"),
        ([NewPad("1", 0, 0, 1, 2, "circle")], "two sizes must be equal"),
        ([NewPad("", 0, 0, 1, 1)], "needs a number"),
        ([NewPad("1", 0, 0, 1, 1, drill=(1,))], "leaves no copper"),
        ([NewPad("", 0, 0, 1, 1, plated=False)], "needs a drill"),
        ([NewPad("1", 0, 0, 1, 1), NewPad("2", 0.5, 0, 1, 1)], "1 and 2 touch"),
    ],
)
def test_the_data_of_a_footprint_that_is_not_correct(pads, message):
    with pytest.raises(InputError, match=message):
        check_footprint(drawn(pads))


def test_the_silkscreen_has_a_distance_to_the_pads():
    pads = [NewPad("1", -2, -1, 1, 0.6), NewPad("2", -2, 1, 1, 0.6), NewPad("3", 2, 0, 1, 0.6)]
    text = footprint_text(drawn(pads))
    lines = re.findall(r"\(fp_line \(start (\S+) (\S+)\) \(end (\S+) (\S+)\) .*F\.SilkS", text)
    assert lines
    for line in lines:
        x1, y1, x2, y2 = map(float, line)
        drawn_line = NewPad(
            "", (x1 + x2) / 2, (y1 + y2) / 2, abs(x2 - x1) + 0.12, abs(y2 - y1) + 0.12
        )
        assert all(gap(drawn_line, pad) >= 0.2 - 1e-6 for pad in pads)
    assert "(fp_poly" in text and "(attr smd)" in text


def test_the_courtyard_and_the_type():
    def courtyard(text):
        line = r"\(start (\S+) (\S+)\) \(end \S+ \S+\) .*F\.CrtYd"
        return max(float(x) for x, _ in re.findall(line, text))

    pad = NewPad("1", 0, 0, 1, 1)
    assert courtyard(footprint_text(drawn([pad]))) == 2.25
    assert courtyard(footprint_text(drawn([pad], (1, 1)))) == 0.65
    assert courtyard(footprint_text(drawn([pad], courtyard=0.5))) == 2.5
    through = footprint_text(drawn([NewPad("1", 0, 0, 2, 2, "circle", drill=(1,))]))
    assert "(attr through_hole)" in through and '(layers "*.Cu" "*.Mask")' in through


def test_the_paste_and_the_corners_of_a_pad():
    text = footprint_text(drawn([NewPad("1", 0, 0, 2, 2, paste=0.64)]))
    assert "(solder_paste_margin_ratio -0.1)" in text and "(roundrect_rratio 0.125)" in text
    text = footprint_text(drawn([NewPad("1", 0, 0, 2, 2, "rect", paste=0)]))
    assert "F.Paste" not in text and "ratio" not in text


def test_the_length_of_the_pins():
    def length(*numbers):
        pins = [NewPin(number, "A", "passive", "left") for number in numbers]
        text = symbol_text(NewSymbol("S", "U", pins, "Text"))
        return set(re.findall(r"\(length (\S+)\)", text))

    assert length("1", "2") == length("10") == {"2.54"}
    assert length("1", "[2,4-6,10,11,15,16,20]") == length("A10") == {"3.81"}
    assert length("LONG_NUMBER") == {"7.62"}


def test_the_openings_of_the_paste_turn_with_the_pad():
    def openings(rotation):
        grid = PasteOpenings(2, 1, 0.5, 1, dx=1)
        pad = NewPad("1", 10, 0, 2, 1.5, "rect", rotation, openings=grid)
        assert pad.paste_part() == pytest.approx(1 / 3)
        text = footprint_text(drawn([pad]))
        assert '(pad "1" smd rect' in text and text.count('"F.Paste"') == 2
        assert '(layers "F.Cu" "F.Mask")' in text
        return re.findall(r'\(pad "" smd rect \(at (\S+) (\S+?)(?: (\S+))?\) ', text)

    assert openings(0) == [("9.5", "0", ""), ("10.5", "0", "")]
    assert openings(90) == [("10", "0.5", "90"), ("10", "-0.5", "90")]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"openings": PasteOpenings(2, 1, 1, 1, dx=0.5)}, "touch"),
        ({"openings": PasteOpenings(2, 1, 1, 1, dx=1.5)}, "larger than the pad"),
        ({"openings": PasteOpenings(0, 1, 1, 1)}, "a count and a size"),
        ({"openings": PasteOpenings(1, 1, 1, 1), "paste": 0.5}, "openings or the part"),
        ({"openings": PasteOpenings(1, 1, 1, 1), "drill": (1,)}, "with a drill"),
    ],
)
def test_the_openings_that_are_not_possible(values, message):
    with pytest.raises(InputError, match=message):
        check_footprint(drawn([NewPad("1", 0, 0, 2, 2, **values)]))


def test_the_mask_and_the_paste_in_the_answer():
    openings = {"columns": 2, "rows": 2, "width": 0.58, "height": 0.72, "dx": 0.86, "dy": 1.0}
    pad = {"number": "1", "x": 0, "y": 0, "width": 1.5, "height": 1.8, "paste_openings": openings}
    new = drawn(library_drawing._pads([pad]), mask_margin=0.05)
    check_footprint(new)
    assert "(solder_mask_margin 0.05)" in footprint_text(new)
    text = library_drawing._dimensions(new)
    assert "62 % of the area: 1" in text and "0.05 larger on each side" in text


def test_the_pads_of_the_tool():
    pads = library_drawing._pads(
        [
            {"number": "1", "x": 0, "y": 0, "width": 2, "height": 2, "drill": 1},
            {"number": "2", "x": 5, "y": 0, "width": 3, "height": 2, "drill": [2, 1]},
            {"number": "3", "x": 9, "y": 0, "width": 1, "height": 1, "count": 2, "dy": 2},
        ]
    )
    assert [(pad.number, pad.shape, pad.drill) for pad in pads] == [
        ("1", "circle", (1,)),
        ("2", "oval", (2, 1)),
        ("3", "roundrect", ()),
        ("4", "roundrect", ()),
    ]


@pytest.mark.parametrize("is_new", [True, False])
def test_an_error_brings_the_library_back(tmp_path, monkeypatch, is_new):
    library = tmp_path / "parts.pretty"
    if not is_new:
        library.mkdir()
        (library / "old.kicad_mod").write_bytes(b"old")
    project = Project(tmp_path, "p")

    class Server:
        def __enter__(self):
            library.mkdir(exist_ok=True)
            (library / "new.kicad_mod").write_bytes(b"new")
            if not is_new:
                (library / "old.kicad_mod").write_bytes(b"other")
            raise KicadError("KiCad stopped")

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(library_edit, "open_server", lambda _: Server())
    monkeypatch.setattr(library_edit, "publish", lambda *_: pytest.fail("a row in the table"))
    target = Target("footprint", "parts", library, is_new)
    with pytest.raises(KicadError, match="KiCad stopped"):
        library_edit.write_library(project, target, [], lambda _: None, lambda _: True, "new")
    files = {file.name: file.read_bytes() for file in library.glob("*")} if library.exists() else {}
    assert files == ({} if is_new else {"old.kicad_mod": b"old"})
    assert library.exists() != is_new


def test_two_changes_do_not_run_at_the_same_time():
    running, most = [], []

    @library_edit.one_at_a_time
    def change():
        running.append(1)
        most.append(len(running))
        time.sleep(0.01)
        running.pop()

    with ThreadPoolExecutor(4) as pool:
        for future in [pool.submit(change) for _ in range(4)]:
            future.result()
    assert most == [1, 1, 1, 1]


def test_the_order_of_a_search():
    names = ["L:XAB1", "L:AB12", "L:AB1", "L:Z"]
    assert sorted(names, key=lambda name: tools._score(name, ["ab1"])) == [
        "L:AB1",
        "L:AB12",
        "L:XAB1",
        "L:Z",
    ]


def test_the_text_of_a_footprint():
    text = tools.footprint_answer(footprint("1", ""))
    assert "2 pads" in text and "| (none) |" in text and "No courtyard" in text
    assert "Courtyard from" not in text
    with_box = replace(footprint("1"), courtyard=(-1, -2, 1.5, 2), layers={"F.CrtYd"})
    text = tools.footprint_answer(with_box)
    assert "(left, top, right, bottom): -1, -2, 1.5, 2 mm" in text and "No courtyard" not in text


def test_the_box_of_a_courtyard():
    from kipy.board_types import BoardBezier, BoardCircle, BoardSegment
    from kipy.geometry import Vector2

    line, circle = BoardSegment(), BoardCircle()
    line.start, line.end = Vector2.from_xy(-3_000_000, 0), Vector2.from_xy(1_000_000, 500_000)
    circle.center, circle.radius_point = Vector2.from_xy(0, 0), Vector2.from_xy(2_000_000, 0)
    assert library_reader._box([line, circle]) == (-3, -2, 2, 2)
    assert library_reader._box([]) is library_reader._box([line, BoardBezier()]) is None


def test_a_target_file_with_no_row_is_not_a_library_of_the_project(tmp_path):
    assert library_edit.files_of(Target("symbol", "x", Path(tmp_path / "x.kicad_sym"), True)) == []


def test_an_answer_with_no_picture_is_a_text():
    assert tools.with_pictures([], "text") == "text"
    assert tools.with_pictures(["picture"], "text") == ["picture", "text"]


NAMES = {
    name: SimpleNamespace(parent=parent) for name, parent in (("A", ""), ("B", "A"), ("C", ""))
}


@pytest.mark.parametrize(
    ("removed", "renamed", "message"),
    [
        ([], {}, "Give a name"),
        (["X"], {}, "no symbol 'X'"),
        (["C"], {"C": "D"}, "cannot go and get"),
        ([], {"C": "a/b"}, "not a possible name"),
        ([], {"C": "b"}, "two items b"),
        ([], {"B": "D", "C": "D"}, "two items D"),
        (["A"], {}, "derived symbols B"),
        ([], {"A": "D"}, "derived symbols B"),
    ],
)
def test_a_change_of_the_items_that_is_not_possible(removed, renamed, message):
    with pytest.raises(InputError, match=message):
        check_names("symbol", NAMES, removed, renamed)


def test_a_change_of_the_items_that_is_possible():
    check_names("symbol", NAMES, ["A", "B"], {})
    check_names("symbol", NAMES, [], {"B": "C", "C": "B"})


SYMBOL = """(symbol "X"
\t(property "Reference" "U" (at 0 0 0) (effects (font (size 1 1))))
\t(property "Description" "Old (text" (at 0 0 0) (hide yes))
\t(property "ki_keywords" "old" (at 0 0 0))
\t(symbol "X_0_1" (rectangle (start 0 0) (end 1 1)))
\t(symbol "X_2_1"
\t\t(pin input line (at 0 0 0) (length 1) (name "A" (effects)) (number "1" (effects)))
\t\t(pin output line (at 0 0 0) (length 1) (hide yes) (name "B" (effects)) (number "2" (effects)))
\t)
)"""


def test_a_change_of_a_symbol_changes_only_its_values():
    change = SymbolChange(
        pins={"1": PinChange(number="7", name='"A"', type="passive", shape="clock", hidden=True)},
        fields={"Description": "a\\b"},
        keywords="",
    )
    wanted = (
        SYMBOL.replace("(pin input line", "(pin passive clock (hide yes)")
        .replace('(name "A"', '(name "\\"A\\""')
        .replace('(number "1"', '(number "7"')
        .replace("Old (text", "a\\\\b")
        .replace('(property "ki_keywords" "old" (at 0 0 0))', "")
    )
    assert parts(changed_symbol(SYMBOL, change)) == parts(wanted)


def test_a_pin_goes_and_a_field_comes():
    new = changed_symbol(
        SYMBOL,
        SymbolChange(pins={"2": PinChange(hidden=False)}, removed=("1",), fields={"MPN": "Y"}),
    )
    assert '(number "1"' not in new
    assert '(pin output line (at 0 0 0) (length 1)  (name "B"' in new
    assert new.index('"ki_keywords"') < new.index('(property "MPN" "Y"') < new.index('"X_0_1"')


def test_the_symbols_of_a_library_text():
    text = f'(kicad_symbol_lib (version 1) {SYMBOL} (symbol "a \\"b\\"" (extends "X")))'
    assert symbols_of(text) == {"X": SYMBOL, 'a "b"': '(symbol "a \\"b\\"" (extends "X"))'}


PINS = [Pin("1", "A", "input"), Pin("2", "B", "input"), Pin("[3-4]", "C", "input")]


@pytest.mark.parametrize(
    ("parent", "change", "message"),
    [
        ("P", SymbolChange(removed=("1",)), "parent P"),
        ("", SymbolChange(removed=("9",)), "no pin 9"),
        ("", SymbolChange(pins={"1": PinChange()}, removed=("1",)), "cannot change and go"),
        ("", SymbolChange(pins={"1": PinChange(number="")}), "needs a number"),
        ("", SymbolChange(pins={"1": PinChange(number="4")}), "the number 4"),
        ("", SymbolChange(pins={"1": PinChange(name="EN SYNC")}), "'EN SYNC' with an \"_\""),
        ("", SymbolChange(fields={"ki_keywords": "x"}), "KiCad uses itself"),
        ("", SymbolChange(fields={"Reference": " "}), "needs a letter"),
        ("", SymbolChange(filters=("a b",)), "one word"),
    ],
)
def test_a_change_of_a_symbol_that_is_not_possible(parent, change, message):
    symbol = Symbol("l:X", "", "", {}, [], 1, parent, PINS)
    with pytest.raises(InputError, match=message):
        check_change(symbol, change)


def test_two_pins_can_change_their_numbers():
    change = SymbolChange(pins={"1": PinChange(number="2"), "2": PinChange(number="1")})
    symbol = Symbol("l:X", "", "", {}, [], 1, "", PINS)
    check_change(symbol, change)
    assert [pin.number for pin in expected(symbol, change).pins] == ["2", "1", "[3-4]"]


def test_a_swap_of_two_pins_is_a_change():
    change = SymbolChange(pins={"1": PinChange(number="2"), "2": PinChange(number="1")})
    new = changed_symbol(SYMBOL, change)
    assert parts(new) == parts(SYMBOL)
    assert tokens(new) != tokens(SYMBOL)
