"""The title block of a sheet or a board: title, revision, date, company and nine comments."""

from dataclasses import dataclass, field
from typing import Any

from ..errors import InputError
from .board_reader import title_values
from .session import KicadError
from .sheet_change import find_sheet, sheet_names

COMMENTS = range(1, 10)


@dataclass(frozen=True)
class TitleValues:
    """The new values. None: no change. An empty text removes a value."""

    title: str | None = None
    revision: str | None = None
    date: str | None = None
    company: str | None = None
    comments: dict[int, str] = field(default_factory=dict)

    def given(self) -> dict[str, str]:
        """The given values by their names, for example "revision" and "comment 1".

        Raises:
            InputError: There is no value, a comment has a wrong number, or a value has two lines.
        """
        names = ("title", "revision", "date", "company")
        values = {name: getattr(self, name) for name in names if getattr(self, name) is not None}
        if wrong := [number for number in self.comments if number not in COMMENTS]:
            raise InputError(f"There is no comment {wrong[0]}: the numbers are 1 to 9.")
        values |= {f"comment {number}": text for number, text in sorted(self.comments.items())}
        if not values:
            raise InputError("Give a title, a revision, a date, a company or a comment.")
        if long := [name for name, text in values.items() if "\n" in text]:
            raise InputError(
                f"The {long[0]} has more than one line. Use the comments for more lines."
            )
        return values


@dataclass(frozen=True)
class TitleChange:
    """The changed values of a title block: the name, the old and the new text."""

    sheets: list[str]
    values: list[tuple[str, str, str]]


def change_titles(schematic: Any, new: TitleValues, sheets: list[str] | None) -> list[TitleChange]:
    """Change the title blocks of sheets, or of all sheets. A sheet file has one title block.

    Raises:
        InputError: A sheet is not there, or all sheets would get one title or comment, but they
            have different ones now.
        KicadError: KiCad did not take a value.
    """
    values = new.given()
    names = sheet_names(schematic)
    asked = [find_sheet(schematic, name) for name in sheets] if sheets else names.values()
    # Two sheets with the same file have the same title block.
    editors = {sheet.filename: schematic.for_sheet(sheet) for sheet in asked}
    old = {file: title_values(editor.get_title_block()) for file, editor in editors.items()}
    if not sheets:
        for name in values:
            found = {file: block[name] for file, block in old.items() if block[name]}
            if (name == "title" or name.startswith("comment")) and len(set(found.values())) > 1:
                shown = ", ".join(f"{file}: {text!r}" for file, text in found.items())
                raise InputError(
                    f"The sheets have different texts for the {name} ({shown}). Name the sheets "
                    "that get the new text. Nothing changed."
                )
    result = []
    for file, editor in editors.items():
        changed = _write(editor.get_title_block, editor.set_title_block, values)
        if changed:
            used = [name for name, sheet in names.items() if sheet.filename == file]
            result.append(TitleChange(used, changed))
    return result


def change_board_title(board: Any, new: TitleValues) -> list[tuple[str, str, str]]:
    """Change the title block of a board. Return the name, the old and the new text of each value.

    Raises:
        InputError: There is no correct value.
        KicadError: KiCad did not take a value.
    """
    return _write(board.get_title_block_info, board.set_title_block_info, new.given())


def _write(read: Any, write: Any, values: dict[str, str]) -> list[tuple[str, str, str]]:
    block = read()
    old = title_values(block)
    changed = [(name, old[name], text) for name, text in values.items() if old[name] != text]
    if not changed:
        return []
    comments = {}
    for name, _, text in changed:
        if name.startswith("comment "):
            comments[int(name.split()[1])] = text
        else:
            setattr(block, name, text)
    block.comments = comments
    write(block)
    if title_values(read()) != old | values:
        raise KicadError("KiCad did not take all values of the title block.")
    return changed
