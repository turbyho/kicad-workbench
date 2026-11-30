"""The references to the fields of other symbols in a text, as the dialogs of the
schematic editor of KiCad 10 save them (SCHEMATIC::ConvertRefsToKIIDs).

A text variable with a colon ("${R1:VALUE}") is a cross reference: the part before the
first colon names a symbol. When the user confirms the text in a dialog (a text, a
label, a field), KiCad replaces that name with the KIID path of the symbol
("${/<sheet uuid>/<symbol uuid>:VALUE}"), thus the reference stays correct when the
symbols get new references. The rules of KiCad 10.0.8:

- "\\${" and "\\@{" start an escaped expression: KiCad copies it up to the brace
  that closes it (each "{" and "}" counts) with no change.
- "${" starts a variable. Its name ends at a "}" that closes it: a "{" after "_", "^"
  or "~" (the markup of a subscript, a superscript and an overbar) opens one more
  level, and each "}" closes one. With no such "}", the name ends at the end of the
  text, and KiCad adds the "}".
- A name with a colon is a cross reference. KiCad compares the part before the first
  colon with SCH_SYMBOL::GetRef with the unit ("U1A" for unit A of a symbol of more
  than one unit) of each symbol of the hierarchy that has a library symbol, in each
  sheet path, and uses the first symbol that has it. A name that no symbol has stays.
"""

from collections.abc import Callable, Iterator, Sequence

from ..errors import InputError
from .annotation import PlacedSymbol
from .sheet_list import kiid_text

# The markup characters before a "{" that opens one more level of a variable name.
_MARKUP = "_^~"


def _pieces(text: str) -> Iterator[tuple[bool, str]]:
    """Yield the pieces of the text: (False, text that stays) or (True, the name of a
    variable)."""
    size = len(text)
    i = 0
    while i < size:
        char = text[i]
        if char == "\\" and i + 2 < size and text[i + 1] in "$@" and text[i + 2] == "{":
            depth = 1
            end = i + 3
            while end < size and depth > 0:
                if text[end] == "{":
                    depth += 1
                elif text[end] == "}":
                    depth -= 1
                end += 1
            yield False, text[i:end]
            i = end
        elif char == "$" and i + 1 < size and text[i + 1] == "{":
            level = 0
            end = i + 2
            while end < size:
                if text[end] == "{" and text[end - 1] in _MARKUP:
                    level += 1
                elif text[end] == "}":
                    level -= 1
                    if level < 0:
                        break
                end += 1
            yield True, text[i + 2 : end]
            i = end + 1
        else:
            yield False, char
            i += 1


def cross_references(text: str) -> list[str]:
    """Return the symbol names of the cross references of the text, in their order."""
    return [name.split(":", 1)[0] for is_name, name in _pieces(text) if is_name and ":" in name]


def refs_to_kiids(text: str, symbol_path: Callable[[str], str | None]) -> str:
    """Return the text as KiCad saves it (SCHEMATIC::ConvertRefsToKIIDs).

    Args:
        symbol_path: The KIID path text of the symbol of a reference, or None when no
            symbol has the reference.
    """
    parts = []
    for is_name, piece in _pieces(text):
        if not is_name:
            parts.append(piece)
            continue
        if ":" in piece:
            ref, rest = piece.split(":", 1)
            path = symbol_path(ref)
            if path is not None:
                piece = f"{path}:{rest}"
        parts.append("${" + piece + "}")
    return "".join(parts)


def symbol_paths(placed: Sequence[PlacedSymbol]) -> Callable[[str], str | None]:
    """Return the function for refs_to_kiids: the KIID path text of the symbol that a
    reference names, in the placed symbols of a project (placed_symbols_after_load,
    view "gui": the dialogs are in the schematic editor).

    The function raises InputError when more than one symbol (or one symbol in more
    than one sheet path) has the reference: KiCad then uses the first symbol of its
    list, whose order the files do not give (the R-tree of each sheet). It also raises
    InputError when the KIID of the symbol or of a sheet is not known (no UUID in the
    file): KiCad makes it at random when it loads the file.
    """
    found: dict[str, list[PlacedSymbol]] = {}
    for symbol in placed:
        if symbol.has_library_symbol:  # SCH_SHEET_PATH::AppendSymbol
            found.setdefault(symbol.reference_with_unit, []).append(symbol)

    def path_of(reference: str) -> str | None:
        symbols = found.get(reference, [])
        if not symbols:
            return None
        if len(symbols) > 1:
            raise InputError(
                f"The text refers to {reference}, and {len(symbols)} symbols have this "
                "reference (an annotation error): KiCad uses the first one of its list, "
                "and the files do not give that order. Annotate the schematic in KiCad first."
            )
        symbol = symbols[0]
        texts = [kiid_text(k) for k in (*symbol.sheet.kiids, symbol.kiid)]
        if any(t is None for t in texts):
            raise InputError(
                f"The text refers to {reference}, but {symbol.file.name} has no UUID for that "
                "symbol or for a sheet of its path: KiCad makes one at random when it loads "
                "the file. Open and save the schematic in KiCad first."
            )
        return "".join(f"/{t}" for t in texts)

    return path_of
