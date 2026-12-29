"""The places of the drawing sheet from the two plots of a sheet."""

import pytest

from kicad_workbench.utils.drawing_sheet import DrawingSheet, read_drawing_sheet
from kicad_workbench.utils.session import KicadError

FRAME = (12, 12, 285, 198)


def line(*points):
    return f'<path d="M{" L".join(f"{x:.4f} {y:.4f}" for x, y in points)}" />'


def rectangle(left, top, right, bottom):
    return line((left, top), (right, top), (right, bottom), (left, bottom), (left, top))


def svg(*items):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 297 210">'
        f'<rect x="0" y="0" width="297" height="210" /><g>{"".join(items)}</g></svg>'
    )


def places(*items, circuit=()):
    return read_drawing_sheet(svg(*items, *circuit), svg(*circuit))


def test_the_inner_frame_and_the_title_block():
    sheet = places(
        rectangle(10, 10, 287, 200),
        rectangle(*FRAME),
        rectangle(177, 166, 285, 198),
        line((60, 10), (60, 12)),
        line((177, 180), (285, 180)),
        circuit=[rectangle(20, 20, 280, 190), line((30, 30), (50, 30))],
    )
    assert sheet == DrawingSheet(FRAME, ((177, 166, 285, 198),))
    assert sheet.text() == (
        "Inside of the frame: [12, 12, 285, 198]. Title block and other parts of the drawing sheet: "
        "[177, 166, 285, 198]"
    )


def test_a_title_block_of_single_lines_and_a_second_area():
    sheet = places(
        rectangle(*FRAME),
        line((100, 143), (285, 143)),
        line((100, 143), (100, 198)),
        line((12, 26), (82, 26)),
        line((82, 26), (82, 12)),
    )
    assert sheet.taken == ((100, 143, 285, 198), (12, 12, 82, 26))


def test_a_mark_on_the_frame_takes_no_area():
    assert places(rectangle(*FRAME), line((148, 7), (148, 17))) == DrawingSheet(FRAME)


def test_an_item_of_the_circuit_with_the_place_of_the_frame():
    assert places(rectangle(*FRAME), circuit=[rectangle(*FRAME)]).frame == FRAME


def test_a_picture_takes_an_area():
    image = '<image x="20" y="30" width="10" height="5" />'
    assert places(rectangle(*FRAME), image).taken == ((20, 30, 30, 35),)


def test_no_frame():
    assert places() == DrawingSheet(None)
    assert "look at the picture" in places(line((12, 12), (285, 12))).text()


def test_a_plot_that_is_not_readable():
    with pytest.raises(KicadError, match="not readable"):
        read_drawing_sheet("<svg", "<svg")
