"""The text of the library file format of KiCad, for a new item.

The API of KiCad cannot set the fields, the units and the description of a new item. Thus the server
writes the item into a temporary library, in the format that KiCad documents, and KiCad copies it
into the library of the user.

TEMPORARY, until the API can create a full item: then the messages of the API replace this text.
"""

from .board_reader import number

GENERATOR = "kicad_workbench"
# The formats of the text. KiCad reads them, and it writes the library in its own format.
SYMBOL_FORMAT, FOOTPRINT_FORMAT = 20241209, 20241229


def quoted(text: str) -> str:
    """A text in quotes."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def at(x: float, y: float, angle: float = 0) -> str:
    """A position in mm, with an angle in degrees."""
    return f"(at {number(x)} {number(y)}{f' {number(angle)}' if angle else ''})"


def effects(size: float, thickness: float = 0, justify: str = "") -> str:
    """The size and the alignment of a text."""
    line = f" (thickness {number(thickness)})" if thickness else ""
    side = f" (justify {justify})" if justify else ""
    return f"(effects (font (size {number(size)} {number(size)}){line}){side})"
