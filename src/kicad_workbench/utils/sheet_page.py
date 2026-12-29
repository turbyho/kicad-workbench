"""The page of a sheet: its size, and the areas that the drawing sheet of KiCad takes."""

from dataclasses import dataclass
from typing import Any

from .board_reader import number
from .session import KicadError

# The width and the height of the formats in mm, in landscape.
_SIZES = {
    "A5": (210, 148),
    "A4": (297, 210),
    "A3": (420, 297),
    "A2": (594, 420),
    "A1": (841, 594),
    "A0": (1189, 841),
    "ANSI_A": (279.4, 215.9),
    "ANSI_B": (431.8, 279.4),
    "ANSI_C": (558.8, 431.8),
    "ANSI_D": (863.6, 558.8),
    "ANSI_E": (1117.6, 863.6),
    "GERBER": (812.8, 812.8),
    "US_LETTER": (279.4, 215.9),
    "US_LEGAL": (355.6, 215.9),
    "US_LEDGER": (431.8, 279.4),
}


# The default drawing sheet of KiCad: its frame from each edge of the page, and the top left corner of
# its title block from the right and the bottom edge, in mm.
_MARGIN = 12
_TITLE_X, _TITLE_Y = 120, 44


@dataclass(frozen=True)
class Page:
    """The format of a page with its size in mm. The origin is the top left corner of the page.

    own_sheet: the project has its own drawing sheet, with unknown places of its frame and its title
    block.
    """

    name: str
    width: float
    height: float
    own_sheet: bool = False

    def text(self) -> str:
        """The places of the page for a drawing, as [left, top, right, bottom]."""
        size = f"Page: {self.name}, {number(self.width)} x {number(self.height)} mm"
        if self.own_sheet:
            return f"{size}. The project has its own drawing sheet: see its frame in the picture."
        right, bottom = self.width - _MARGIN, self.height - _MARGIN
        free = [_MARGIN, _MARGIN, right, bottom]
        title = [self.width - _TITLE_X, self.height - _TITLE_Y, right, bottom]
        return (
            f"{size}. Inside of its frame: [{', '.join(map(number, free))}]. Title block: "
            f"[{', '.join(map(number, title))}]"
        )


def page_of(schematic: Any, sheet: Any) -> Page:
    """The page of a sheet. Each sheet file has its own format.

    Raises:
        KicadError: KiCad gives a format that has no known size.
    """
    from kipy.proto.common.types.base_types_pb2 import PageOrientation, PageSize

    settings = schematic.for_sheet(sheet).get_page_settings()
    name = PageSize.Name(settings.page_size).removeprefix("PS_")
    if name == "USER":
        size = settings.user_page_size
        width, height = size.x / 1_000_000, size.y / 1_000_000
    elif name in _SIZES:
        width, height = _SIZES[name]
        if settings.orientation == PageOrientation.PO_PORTRAIT:
            width, height = height, width
    else:
        raise KicadError(f"KiCad gives an unknown format of the page: {name}.")
    return Page(name.replace("_", " "), width, height, bool(settings.drawing_sheet))
