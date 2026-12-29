"""The size of the page of a sheet."""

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


@dataclass(frozen=True)
class Page:
    """The format of a page with its size in mm. The origin is the top left corner of the page."""

    name: str
    width: float
    height: float

    def text(self) -> str:
        """The format and the size."""
        return f"Page: {self.name}, {number(self.width)} x {number(self.height)} mm"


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
    return Page(name.replace("_", " "), width, height)
