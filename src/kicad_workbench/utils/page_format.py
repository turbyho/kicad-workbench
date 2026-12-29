"""The change of the page of a sheet: its format, with a check that the drawing has room."""

import copy
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .block_move import parts_of
from .documents import Project
from .drawing_sheet import drawing_sheet_of
from .schematic_edit import own_drawing_sheet
from .session import KicadError
from .sheet_page import FORMATS, USER, Page, page_of
from .symbol_placement import NM

SHOWN = 10  # The items that a message names.
MIL = 0.0254  # KiCad rounds an own size to this step, in mm.


@dataclass(frozen=True)
class PageChange:
    """The old and the new page, the places of the new drawing sheet, and the items that are over
    the title block or an other part of it."""

    old: Page
    new: Page
    places: str
    covered: list[str]


def change_page(
    project: Project, opened: Any, sheet: Any, name: str, portrait: bool, size: tuple[float, float]
) -> PageChange:
    """Give a sheet an other page. The items keep their places from the top left corner.

    Args:
        project: The project.
        opened: The open schematic (OpenDocument).
        sheet: The sheet.
        name: The format, one of FORMATS, or USER.
        portrait: The short side is at the top. Not for USER.
        size: The width and the height in mm for USER.

    Raises:
        InputError: The format is not known, or an item would be outside of the new page.
        KicadError: KiCad did not take the format.
    """
    from kipy.geometry import Vector2
    from kipy.proto.common.types.base_types_pb2 import PageOrientation, PageSize

    if name == USER:
        if min(size) <= 0:
            raise InputError(f"The format {USER} needs a width and a height in mm.")
        new = Page(USER, *size)
    elif name in FORMATS:
        width, height = FORMATS[name]
        new = Page(name, *((height, width) if portrait else (width, height)))
    else:
        raise InputError(f"There is no format {name!r}: {', '.join([*FORMATS, USER])}.")
    old = page_of(opened.api, sheet)
    if new == old:
        raise InputError(f"The sheet has this page already ({old.text()}). Nothing changed.")
    parts = parts_of(opened.kicad, opened.api, sheet)
    if outside := [p.name for p in parts if _is_out(p.boxes, new) and not _is_out(p.boxes, old)]:
        raise InputError(
            f"These items would be outside of the page {new.name} ({new.width:g} x "
            f"{new.height:g} mm): {_some(outside)}. Move them first (move_schematic_blocks), or "
            "select a larger format. Nothing changed."
        )
    editor = opened.api.for_sheet(sheet)
    settings = editor.get_page_settings()
    # With no window, KiCad gives no path here, and an empty path removes the own drawing sheet.
    settings.drawing_sheet = settings.drawing_sheet or own_drawing_sheet(project)
    before = copy.deepcopy(settings.proto)
    settings.page_size = PageSize.Value(f"PS_{name.replace(' ', '_')}")
    settings.orientation = PageOrientation.PO_PORTRAIT if portrait else PageOrientation.PO_LANDSCAPE
    if name == USER:
        settings.user_page_size = Vector2.from_xy(round(size[0] * NM), round(size[1] * NM))
    editor.set_page_settings(settings)
    now = page_of(opened.api, sheet)
    if now.name != name or max(abs(now.width - new.width), abs(now.height - new.height)) > MIL:
        settings.proto.CopyFrom(before)
        editor.set_page_settings(settings)
        raise KicadError(
            f"KiCad did not take the size {new.width:g} x {new.height:g} mm: it made a page of "
            f"{now.width:g} x {now.height:g} mm. The sheet has its old page again."
        )
    places = drawing_sheet_of(opened.api, sheet)
    covered = [
        part.name
        for part in parts
        if any(_over(box, area) for box in part.boxes for area in places.taken)
    ]
    return PageChange(old, now, places.text(), covered)


def _is_out(boxes: tuple[Any, ...], page: Page) -> bool:
    right, bottom = page.width * NM, page.height * NM
    return any(box[0] < 0 or box[1] < 0 or box[2] > right or box[3] > bottom for box in boxes)


def _over(box: Any, area: tuple[float, ...]) -> bool:
    left, top, right, bottom = (value * NM for value in area)
    return box[0] < right and left < box[2] and box[1] < bottom and top < box[3]


def _some(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(names[:SHOWN]) + more


def covered_text(change: PageChange) -> str:
    """The warning about items over the title block, or an empty text."""
    if not change.covered:
        return ""
    return (
        f"⚠️ Over the title block or an other part of the drawing sheet: {_some(change.covered)}. "
        "Move them with move_schematic_blocks."
    )
