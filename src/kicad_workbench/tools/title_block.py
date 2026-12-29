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


@mcp.tool(output_schema=None)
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
    """Fill in the title block of the schematic or of the board.

    The two have their own title blocks. Take the revision and the company from the user or the
    project. A value that you do not give stays, and an empty text removes it. The change has no
    Ctrl+Z.

    Args:
        project: The project folder, or a file of the project.
        title: The title of the design or of the sheet.
        revision: For example "1.2".
        date: For example "2027-01-31".
        company: The company.
        comments: By number from 1 to 9, for example {"1": "Drawn by M. Nov"}. The default
            sheet shows 1 to 4.
        sheets: The paths of the sheets, for example ["/", "/Power/"]. Default: all.
        document: "schematic" or "board".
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


@mcp.tool(output_schema=None)
async def set_page_format(
    project: str,
    page_format: str,
    orientation: Literal["landscape", "portrait"] = "landscape",
    width: float = 0,
    height: float = 0,
    sheet: str = "/",
) -> str:
    """Give a sheet of the schematic an other page format, for example A3 in place of A4.

    All items keep their places from the top left corner. The change has no Ctrl+Z.

    Args:
        project: The project folder, or a file of the project.
        page_format: "A5" to "A0", "ANSI A" to "ANSI E", "US LETTER", "US LEGAL", "US
            LEDGER", or "USER".
        orientation: "landscape" or "portrait".
        width: In mm, only for USER.
        height: In mm, only for USER.
        sheet: The path of the sheet, for example "/Power/".
    """

    def change(opened: OpenDocument, target: Any) -> str:
        name = page_format.strip().upper().replace("_", " ")
        portrait = orientation == "portrait" and name != "USER"
        done = change_page(find_project(project), opened, target, name, portrait, (width, height))
        lines = [f"Before: {done.old.text()}", f"Now: {done.new.text()}. {done.places}"]
        return "\n\n".join([*lines, *filter(None, [covered_text(done)])])

    return await answer_change(project, sheet, change, "")
