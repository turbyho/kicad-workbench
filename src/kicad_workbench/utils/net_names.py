"""The names of nets as the user sees them.

The board keeps some characters of a net name as a word in braces ("/VPP{slash}MCLR"). The
editors and the netlist of the schematic show the character ("/VPP/MCLR").
"""

import re

CHARACTERS = {
    "slash": "/",
    "backslash": "\\",
    "quote": "'",
    "dblquote": '"',
    "lt": "<",
    "gt": ">",
    "bar": "|",
    "comma": ",",
    "colon": ":",
    "space": " ",
    "dollar": "$",
    "tab": "\t",
    "return": "\n",
    "brace": "{",
}
# "~{RESET}" is a text with a line above it, and "${NAME}" is a variable: no words for a character.
_WORD = re.compile(r"(?<![$~^_])\{(" + "|".join(CHARACTERS) + r")\}")


def shown_name(name: str) -> str:
    """The name of a net as the editors show it."""
    return _WORD.sub(lambda match: CHARACTERS[match[1]], name)


def pattern_of(name: str) -> str:
    """The pattern of the net class settings for the internal name of a net.

    KiCad reads the braces of a pattern as a group of a bus: with "/VPP{slash}MCLR", each net with a
    slash gets the class. Thus each brace is "?" (one character).
    """
    return _WORD.sub(r"?\1?", name)
