"""The tools for the title block and the format of the page."""

import asyncio
from typing import Any, Literal

from ..errors import InputError
from ..server import mcp
from ..utils.board_edit import edit_board, save_board
from ..utils.documents import find_board, find_project
from ..utils.page_format import change_page, covered_text
from ..utils.session import OpenDocument
from ..utils.tables import table
from ..utils.title_block import TitleValues, change_board_title, change_titles
from ..utils.tool_errors import error_answer
from .schematic_drawing import answer_change

NOTHING = "The title block has these values already. Nothing changed."


@mcp.tool()
async def set_title_block(
    project: str,
    title: str | None = None,
    revision: str | None = None,
    date: str | None = None,
    company: str | None = None,
    comments: dict[int, str] | None = None,
    sheets: list[str] | None = None,
    document: Literal["schematic", "board"] = "schematic",
) -> str:
    """Fill in the title block of the schematic or of the board: title, revision, date, company and
    comments.

    The title block is in the bottom right corner of each printed page. Take the revision and the
    company from the user or from the documents of the project: do not guess them. The schematic and
    the board have their own title blocks. Thus call the tool two times when the two need the same
    values. get_schematic_info and get_board_info show the values.

    - A value that you do not give stays. An empty text removes a value.
    - Each sheet file of the schematic has its own title block. Without sheets, all sheets get the
      values: this is usual for the revision, the date and the company. The tool refuses one title or
      one comment for all sheets when they have different ones now: then name the sheets.
    - A sheet file that the design uses two times has one title block for the two sheets.
    - KiCad has no Ctrl+Z for the title block. The answer has the old values.
    - The default drawing sheet of KiCad shows the comments 1 to 4. An own drawing sheet can show
      more, or fewer values.

    The user can keep the window open. When its API is on, the values go into that window, and the
    user saves them. With no window, the tool saves the file. A file in the format of KiCad 10 or older
    is refused: ask the user if the project moves to KiCad 11 (convert_project).

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        title: The title of the design or of the sheet.
        revision: The revision, for example "1.2".
        date: The date as a text, for example "2027-01-31".
        company: The company.
        comments: The comments by their number, for example {"1": "Drawn by M. Nov"}. The numbers
            are 1 to 9.
        sheets: The paths of the sheets, for example ["/", "/Power/"]. Only for the schematic.
        document: "schematic" or "board".

    Returns:
        The state of the change, and the old and the new text of each changed value.
    """
    values = TitleValues(title, revision, date, company, comments or {})
    if document == "board":
        try:
            return await asyncio.to_thread(_board, project, values, sheets)
        except Exception as error:
            return error_answer(error, "Error changing the board")

    def change(opened: OpenDocument, target: Any) -> str:
        done = change_titles(opened.api, values, sheets)
        if not done:
            raise InputError(NOTHING)
        rows = [[", ".join(item.sheets), *value] for item in done for value in item.values]
        return table(["Sheet", "Value", "Before", "After"], rows)

    return await answer_change(project, "/", change, "")


def _board(project: str, values: TitleValues, sheets: list[str] | None) -> str:
    if sheets:
        raise InputError("A board has no sheets: give no sheets for it. Nothing changed.")
    found = find_board(project)
    with edit_board(found) as opened:
        done = change_board_title(opened.api, values)
        if not done:
            raise InputError(NOTHING)
        if save_board(found, opened):
            state = f"Changed and saved: `{found.board}`"
        else:
            state = (
                "Changed in the open window of KiCad. KiCad has no Ctrl+Z for this change. It is not "
                "saved: tell the user to save the board."
            )
    rows = table(["Value", "Before", "After"], [list(value) for value in done])
    return f"# {found.board.name}\n\n✅ {state}\n\n{rows}"


@mcp.tool()
async def set_page_format(
    project: str,
    page_format: str,
    orientation: Literal["landscape", "portrait"] = "landscape",
    width: float = 0,
    height: float = 0,
    sheet: str = "/",
) -> str:
    """Give a sheet of the schematic an other page format, for example A3 in place of A4.

    Use it when the drawing needs more room, or when the user wants a format for the printer: ask the
    user which formats the printer can print. All items keep their places from the top left corner of
    the page. The frame and the title block go to the edges of the new page. The own drawing sheet of the
    project stays.

    The tool refuses a page that is too small for the drawing, and names the items that would be
    outside: move them first with move_schematic_blocks. It warns when an item is over the title block
    of the new page.

    KiCad has no Ctrl+Z for the page format: call the tool with the old format to go back. The path of
    the change (an open window, the save, an older format) is as in set_title_block. The page of a
    board has no tool.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        page_format: "A5", "A4", "A3", "A2", "A1", "A0", "ANSI A" to "ANSI E", "US LETTER", "US LEGAL",
            "US LEDGER", or "USER" with a width and a height.
        orientation: "landscape" (the default) or "portrait". Not for USER.
        width: The width in mm, only for USER.
        height: The height in mm, only for USER.
        sheet: The path of the sheet, for example "/Power/". Each sheet file has its own format.

    Returns:
        The state of the change, the old and the new page, the places of the frame and the title block
        as [left, top, right, bottom], and the items over the title block.
    """

    def change(opened: OpenDocument, target: Any) -> str:
        name = page_format.strip().upper().replace("_", " ")
        portrait = orientation == "portrait" and name != "USER"
        done = change_page(find_project(project), opened, target, name, portrait, (width, height))
        lines = [f"Before: {done.old.text()}", f"Now: {done.new.text()}. {done.places}"]
        return "\n\n".join([*lines, *filter(None, [covered_text(done)])])

    return await answer_change(project, sheet, change, "")
