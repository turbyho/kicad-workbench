"""The size of the page of a sheet."""

from types import SimpleNamespace

import pytest
from kipy.common_types import PageSettings
from kipy.proto.common.types.base_types_pb2 import PageSettings as Message

from kicad_workbench.utils.session import KicadError
from kicad_workbench.utils.sheet_page import page_of


def page(**values):
    editor = SimpleNamespace(get_page_settings=lambda: PageSettings(Message(**values)))
    return page_of(SimpleNamespace(for_sheet=lambda sheet: editor), None)


def test_the_places_of_a_page():
    a3 = page(page_size="PS_A3", orientation="PO_LANDSCAPE")
    assert a3.text() == (
        "Page: A3, 420 x 297 mm. Inside of its frame: [12, 12, 408, 285]. Title block: "
        "[300, 253, 408, 285]"
    )


def test_a_portrait_page_and_a_page_of_the_user():
    a4 = page(page_size="PS_A4", orientation="PO_PORTRAIT")
    assert (a4.width, a4.height) == (210, 297)
    size = {"x_nm": 500_000_000, "y_nm": 300_000_000}
    own = page(page_size="PS_USER", orientation="PO_PORTRAIT", user_page_size=size)
    assert (own.width, own.height) == (500, 300)


def test_an_own_drawing_sheet_has_no_known_title_block():
    text = page(page_size="PS_A4", drawing_sheet="own.kicad_wks").text()
    assert "own drawing sheet" in text and "Title block:" not in text


def test_an_unknown_format_is_an_error():
    with pytest.raises(KicadError, match="unknown format"):
        page()
