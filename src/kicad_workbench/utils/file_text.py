"""The lists "(name value …)" in the text of a KiCad file: their places, and their parts."""

import re
from collections import Counter
from collections.abc import Iterator

from ..errors import InputError

_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+', re.S)


def end_of(text: str, start: int) -> int:
    """The index after the parenthesis that closes the one at "start"."""
    depth = 0
    for match in re.compile(r'"(?:[^"\\]|\\.)*"|[()]', re.S).finditer(text, start):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if depth == 0:
            return match.end()
    raise InputError("The text of the KiCad file is not complete. Nothing changed.")


def children(text: str, start: int) -> Iterator[tuple[int, int]]:
    """The places of the lists that are directly in the list at "start"."""
    end = end_of(text, start) - 1
    place = re.compile(r'"(?:[^"\\]|\\.)*"|\(', re.S)
    match = place.search(text, start + 1, end)
    while match:
        if match[0] == "(":
            close = end_of(text, match.start())
            yield match.start(), close
        else:
            close = match.end()
        match = place.search(text, close, end)


def child(text: str, start: int, name: str) -> tuple[int, int] | None:
    """The place of the first list with a name that is directly in the list at "start"."""
    for place, close in children(text, start):
        if re.match(rf"\({name}[\s)]", text[place:close]):
            return place, close
    return None


def tokens(text: str) -> list[str]:
    """The words, the texts and the parentheses, to compare two texts with a different layout."""
    return _TOKEN.findall(text)


def parts(text: str) -> Counter[str]:
    """The tokens with their numbers, to compare two texts with a different sequence."""
    return Counter(tokens(text))
