"""The change of the pins and the fields of a symbol in a library of a project.

TEMPORARY, until the API of KiCad can do it. The API of KiCad 11 refuses a change of the fields, the
description and the keywords of a library symbol ("whole-symbol create/update is not supported"). It
accepts a changed pin, but the pin has no unit there, and KiCad moves it to all units. Thus the server
changes the text of the symbol in a temporary library, in the format that KiCad documents. KiCad
copies the symbol into the library of the user, and the module compares the two texts. When
UpdateItems accepts a full symbol, or a pin with its unit, use it in place of changed_symbol().
"""

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from ..errors import InputError
from .documents import Project
from .file_text import child, children, parts, tokens
from .library_edit import (
    DRAFT,
    Written,
    items_by_name,
    one_at_a_time,
    same,
    save_copy,
    target_of,
    write_library,
)
from .library_reader import Symbol, open_libraries, pad_numbers, project_file, read_items, split_id
from .library_text import GENERATOR, effects, quoted

TEXT = r'"(?:[^"\\]|\\.)*"'
KEYWORDS, FILTERS = "ki_keywords", "ki_fp_filters"


@dataclass(frozen=True)
class PinChange:
    """The new values of a pin. None: no change."""

    number: str | None = None
    name: str | None = None
    type: str | None = None
    shape: str | None = None
    hidden: bool | None = None


@dataclass(frozen=True)
class SymbolChange:
    """The change of a symbol. The pins are by their numbers, the fields by their names."""

    pins: Mapping[str, PinChange] = field(default_factory=dict)
    removed: tuple[str, ...] = ()
    fields: Mapping[str, str] = field(default_factory=dict)
    keywords: str | None = None
    filters: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Edited:
    """The symbol before and after the change, and the symbols that are derived from it."""

    before: Symbol
    written: Written
    derived: list[str]


@one_at_a_time
def edit_symbol(project: Project, lib_id: str, change: SymbolChange) -> Edited:
    """Change a symbol in a library of the project.

    Raises:
        InputError: The library cannot change, or a value is not possible.
        KicadError: KiCad did not write exactly the change. The library is as before.
    """
    library, name = split_id(lib_id)
    with open_libraries(project_file(project), "symbol") as kicad:
        target, rows = target_of(project, kicad, "symbol", library, is_there=True)
        known = items_by_name("symbol", dict(read_items(kicad, "symbol", [library])))
    if name not in known:
        raise InputError(f"The library {library} has no symbol {name!r}. Nothing changed.")
    before = known[name]
    check_change(before, change)
    text = target.path.read_text(encoding="utf-8")
    old = symbols_of(text)
    wanted = changed_symbol(old[name], change)
    # With the sequence: a swap of two pins has the same parts.
    if tokens(wanted) == tokens(old[name]):
        raise InputError(f"{lib_id} has these values already. Nothing changed.")
    needed, parent = [wanted], before.parent
    while parent:
        needed.insert(0, old[parent])
        parent = known[parent].parent
    version = text[slice(*child(text, text.index("("), "version"))]
    draft = f'(kicad_symbol_lib {version} (generator "{GENERATOR}")\n{chr(10).join(needed)}\n)\n'

    def copy(kicad: Any) -> None:
        save_copy(kicad, "symbol", f"{DRAFT}:{name}", f"{library}:{name}", overwrite=True)

    def is_correct(item: Any) -> bool:
        new = symbols_of(target.path.read_text(encoding="utf-8"))
        texts = {**old, name: wanted}
        return same(_sorted(item), _sorted(expected(before, change))) and (
            {other: parts(value) for other, value in new.items()}
            == {other: parts(value) for other, value in texts.items()}
        )

    written = write_library(project, target, rows, copy, is_correct, name, draft)
    derived = [other for other, item in known.items() if _comes_from(known, item, name)]
    return Edited(before, replace(written, replaced=False), derived)


def expected(symbol: Symbol, change: SymbolChange) -> Symbol:
    """The symbol as the API must give it after the change."""
    pins = []
    for pin in symbol.pins:
        if pin.number in change.removed:
            continue
        if new := change.pins.get(pin.number):
            values = {
                key: value
                for key in ("number", "name", "type")
                if (value := getattr(new, key)) is not None
            }
            if new.hidden is not None:
                values["visible"] = not new.hidden
            pin = replace(pin, **values)
        pins.append(pin)
    fields = {**symbol.fields, **change.fields}
    description = fields.pop("Description", symbol.description)
    return replace(
        symbol,
        pins=pins,
        fields=fields,
        description=description,
        keywords=symbol.keywords if change.keywords is None else change.keywords,
        filters=symbol.filters if change.filters is None else list(change.filters),
    )


def _sorted(symbol: Symbol) -> Symbol:
    """KiCad writes the pins in the sequence of their numbers, thus a new number moves a pin."""
    return replace(symbol, pins=sorted(symbol.pins, key=repr))


def _comes_from(known: Mapping[str, Any], item: Any, name: str) -> bool:
    return bool(item.parent) and (
        item.parent == name or _comes_from(known, known[item.parent], name)
    )


def check_change(symbol: Symbol, change: SymbolChange) -> None:
    """Refuse a change that is not possible, before the first write."""
    if (change.pins or change.removed) and symbol.parent:
        raise InputError(
            f"The pins come from the parent {symbol.parent}: change that symbol. Nothing changed."
        )
    numbers = {pin.number for pin in symbol.pins}
    if missing := [number for number in (*change.pins, *change.removed) if number not in numbers]:
        raise InputError(
            f"The symbol has no pin {', '.join(missing)}. Give a number as get_library_symbol "
            "shows it. Nothing changed."
        )
    if both := [number for number in change.pins if number in change.removed]:
        raise InputError(f"The pins {', '.join(both)} cannot change and go. Nothing changed.")
    if any(new.number == "" for new in change.pins.values()):
        raise InputError("A pin needs a number. Nothing changed.")
    texts = [text for new in change.pins.values() for text in (new.number, new.name) if text]
    if spaces := [text for text in texts if re.search(r"\s", text)]:
        raise InputError(
            f"KiCad has no pin name and no number with a space: write {spaces[0]!r} with an "
            '"_". Nothing changed.'
        )
    if any(name.startswith("ki_") or not name.strip() for name in change.fields):
        raise InputError("A field has no name, or a name that KiCad uses itself. Nothing changed.")
    if any(not text.strip() or re.search(r"\s", text) for text in change.filters or ()):
        raise InputError("A footprint filter is one word, for example SOT?23*. Nothing changed.")
    if not change.fields.get("Reference", "U").strip():
        raise InputError("The Reference needs a letter. Nothing changed.")

    def count(pins: list[str]) -> Counter[str]:
        return Counter(number for pin in pins for number in pad_numbers(pin))

    old = count([pin.number for pin in symbol.pins])
    new = count(
        [
            (change.pins[pin.number].number if pin.number in change.pins else None) or pin.number
            for pin in symbol.pins
            if pin.number not in change.removed
        ]
    )
    if double := [number for number, times in new.items() if times > max(old[number], 1)]:
        raise InputError(
            f"More than one pin would have the number {', '.join(double)}. Nothing changed."
        )


def symbols_of(text: str) -> dict[str, str]:
    """The text of each symbol of a library, by name."""
    start = text.index("(")
    found = {}
    for place, close in children(text, start):
        if match := re.match(rf"\(symbol\s+({TEXT})", text[place:close]):
            found[_plain(match[1])] = text[place:close]
    return found


def _plain(text: str) -> str:
    """The content of a text in quotes."""
    return re.sub(r"\\(.)", lambda m: "\n" if m[1] == "n" else m[1], text[1:-1], flags=re.S)


def changed_symbol(text: str, change: SymbolChange) -> str:
    """The text of a symbol with the change."""
    edits: list[tuple[int, int, str]] = []
    properties = dict(change.fields)
    if change.keywords is not None:
        properties[KEYWORDS] = change.keywords
    if change.filters is not None:
        properties[FILTERS] = " ".join(change.filters)
    last = 0
    for place, close in children(text, 0):
        item = text[place:close]
        if match := re.match(rf"\(property\s+(?:private\s+)?({TEXT})\s+({TEXT})", item):
            last = close
            name = _plain(match[1])
            if name in properties:
                value = properties.pop(name)
                if not value and name in (KEYWORDS, FILTERS):  # KiCad writes no empty one.
                    edits.append((place, close, ""))
                else:
                    edits.append((place + match.start(2), place + match.end(2), quoted(value)))
        elif re.match(r"\(symbol\s", item):
            for start, end in children(text, place):
                if re.match(r"\(pin\s", text[start:end]):
                    edits += _pin_edits(text, start, end, change)
    new = [
        f"(property {quoted(name)} {quoted(value)} (at 0 0 0) (show_name no) "
        f"(do_not_autoplace no) (hide yes) {effects(1.27)})"
        for name, value in properties.items()
        if value or name not in (KEYWORDS, FILTERS)
    ]
    edits.append((last, last, "".join(f"\n{item}" for item in new)))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _pin_edits(text: str, start: int, end: int, change: SymbolChange) -> list[tuple[int, int, str]]:
    places = {}
    for name in ("name", "number"):
        place, close = child(text, start, name)
        match = re.match(rf"\({name}\s+({TEXT})", text[place:close])
        places[name] = place + match.start(1), place + match.end(1)
    number = _plain(text[slice(*places["number"])])
    if number in change.removed:
        return [(start, end, "")]
    if number not in change.pins:
        return []
    new, edits = change.pins[number], []
    for name in ("name", "number"):
        if (value := getattr(new, name)) is not None:
            edits.append((*places[name], quoted(value)))
    head = re.compile(r"\(pin\s+(\w+)\s+(\w+)").match(text, start)
    for group, value in ((1, new.type), (2, new.shape)):
        if value is not None:
            edits.append((head.start(group), head.end(group), value))
    if new.hidden is not None:
        if hide := child(text, start, "hide"):
            edits.append((*hide, ""))
        if new.hidden:
            edits.append((head.end(), head.end(), " (hide yes)"))
    return edits
