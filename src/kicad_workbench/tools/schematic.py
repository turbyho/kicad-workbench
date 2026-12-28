"""The tools that read a schematic: its sheets, its components, its nets and its ERC."""

import asyncio
from collections import Counter
from collections.abc import Callable
from fnmatch import fnmatchcase

from ..errors import InputError
from ..server import mcp
from ..utils.counts import count_of
from ..utils.documents import find_project
from ..utils.erc import SEVERITIES, ErcResult, Violation, check_schematic
from ..utils.schematic_reader import Component, Net, Netlist, natural_key, read_netlist
from ..utils.session import Source, open_schematic
from ..utils.tool_errors import error_answer

ROW_LIMIT = 200


def _read(project: str) -> tuple[str, Source, Netlist]:
    found = find_project(project)
    with open_schematic(found) as opened:
        return found.name, opened.source, read_netlist(opened.api)


async def _answer(project: str, write: Callable[[Netlist], str]) -> str:
    """Read the project off the event loop, and give the text of write with the source."""
    try:
        name, source, netlist = await asyncio.to_thread(_read, project)
        lines = [f"# {name}", "", source.text()]
        if netlist.message:
            lines += ["", f"⚠️ KiCad tells about this schematic: {netlist.message}"]
        return "\n".join([*lines, "", write(netlist)])
    except Exception as error:
        return error_answer(error, "Error reading the schematic")


def _cell(text: str) -> str:
    """A text in one cell of a Markdown table."""
    return " ".join(text.replace("|", "\\|").split())


def _table(titles: list[str], rows: list[list[str]]) -> str:
    lines = [f"| {' | '.join(titles)} |", "|" + "---|" * len(titles)]
    lines += [f"| {' | '.join(_cell(cell) for cell in row)} |" for row in rows]
    return "\n".join(lines)


def _matches(pattern: str, *texts: str) -> bool:
    """True when the pattern (with the wildcards * and ?) is equal to one full text."""
    folded = pattern.casefold()
    return not pattern or any(fnmatchcase(text.casefold(), folded) for text in texts)


def _page(titles: list[str], rows: list[list[str]], total: int, noun: str, start: int) -> str:
    """The rows from the row start, up to ROW_LIMIT, with the numbers of the full list."""
    if start < 1:
        raise InputError("start must be 1 or more.")
    if not rows:
        return f"No match in {count_of(total, noun)}."
    if start > len(rows):
        raise InputError(f"start is {start}, but the list has only {count_of(len(rows), 'row')}.")
    shown = rows[start - 1 : start - 1 + ROW_LIMIT]
    last = start + len(shown) - 1
    head = count_of(total, noun)
    if len(rows) != total:
        head += f", {len(rows)} with a match"
    if len(shown) != len(rows):
        head += f". This answer has the rows {start} to {last}"
    text = f"{head}.\n\n{_table(titles, shown)}"
    if last < len(rows):
        text += f"\n\n⚠️ The list is not complete: call the tool again with start={last + 1}."
    return text


def _marks(component: Component) -> str:
    marks = []
    if component.dnp:
        marks.append("DNP")
    if not component.in_bom:
        marks.append("not in BOM")
    if not component.on_board:
        marks.append("not on board")
    return ", ".join(marks)


def _pins(net: Net) -> str:
    return ", ".join(f"{pin.reference}.{pin.number}" for pin in net.pins)


@mcp.tool()
async def get_schematic_info(project: str) -> str:
    """Give the sheets of a schematic and the number of its components and nets.

    The tool reads the schematic through KiCad 11 and changes nothing. When a window of KiCad
    has the schematic open and its API is on, the result has the changes that are not saved.
    Else the result is the state of the files. The line "Source" tells which one it is.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.

    Returns:
        The sheets with their path, file and title, and the numbers of the components and of
        the nets. A sheet file that the design uses two times has two sheets.
    """

    def write(netlist: Netlist) -> str:
        rows = [[sheet.path, sheet.file, sheet.title] for sheet in netlist.sheets]
        marked = [_marks(component) for component in netlist.components]
        text = f"{count_of(len(rows), 'sheet')}, {count_of(len(marked), 'component')}, "
        text += f"{count_of(len(netlist.nets), 'net')}."
        for mark in ("DNP", "not in BOM", "not on board"):
            number = sum(mark in marks for marks in marked)
            if number:
                text += f"\n- {mark}: {count_of(number, 'component')}"
        return f"{text}\n\n{_table(['Sheet', 'File', 'Title'], rows)}"

    return await _answer(project, write)


@mcp.tool()
async def list_components(project: str, match: str = "", start: int = 1) -> str:
    """List the components of a schematic, each reference one time.

    The tool reads the schematic through KiCad 11 and changes nothing (the source of the data:
    see get_schematic_info). The units of one component are one row. Power symbols are not
    components. An empty cell is an empty field.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        match: Only the components with this reference, value, footprint or symbol. It must
            match the full text; * is any text and ? is one character ("R*", "*0603*").
            Upper case and lower case are equal. Empty: all components.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the reference, the value, the footprint, the symbol of the library, the
        first sheet and the marks (DNP, not in BOM, not on board).
    """

    def write(netlist: Netlist) -> str:
        rows = [
            [c.reference, c.value, c.footprint, c.symbol, c.sheet, _marks(c)]
            for c in netlist.components
            if _matches(match, c.reference, c.value, c.footprint, c.symbol)
        ]
        titles = ["Reference", "Value", "Footprint", "Symbol", "Sheet", "Marks"]
        return _page(titles, rows, len(netlist.components), "component", start)

    return await _answer(project, write)


@mcp.tool()
async def get_component(project: str, reference: str) -> str:
    """Give one component of a schematic: all its fields, and its pins with their nets.

    The tool reads the schematic through KiCad 11 and changes nothing (the source of the data:
    see get_schematic_info). The pins come from the netlist of KiCad, and their numbers are the
    numbers of the pads. KiCad 11 leaves a pin out of the netlist when the footprint has no pad
    for it, also when a wire goes to that pin. The answer then has a warning with these pins.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        reference: The reference, for example "U3".

    Returns:
        The fields of the component, and a table with the number, the name, the electrical type
        and the net of each pin, and the other pins on that net.
    """

    def write(netlist: Netlist) -> str:
        wanted = reference.strip().casefold()
        found = [c for c in netlist.components if c.reference.casefold() == wanted]
        if not found:
            raise InputError(
                f"The schematic has no component {reference!r}. Call list_components for the "
                "references."
            )
        (component,) = found
        fields = {
            "Value": component.value,
            "Footprint": component.footprint,
            "Symbol": component.symbol,
            "Datasheet": component.datasheet,
            "Description": component.description,
            "Sheet": component.sheet,
            "Marks": _marks(component),
            **component.fields,
        }
        rows = []
        for net in netlist.nets:
            for pin in net.pins:
                if pin.reference == component.reference:
                    others = [
                        f"{other.reference}.{other.number}" for other in net.pins if other != pin
                    ]
                    text = ", ".join(others[:10])
                    if len(others) > 10:
                        text += f" and {len(others) - 10} more"
                    rows.append([pin.number, pin.name, pin.type, net.name, text])
        rows.sort(key=lambda row: natural_key(row[0]))
        listed = "\n".join(f"- {name}: {_cell(text)}" for name, text in fields.items() if text)
        head = f"## {component.reference}\n\n{listed}\n\n{count_of(len(rows), 'pin')}.\n\n"
        text = head + _table(["Pin", "Name", "Type", "Net", "Other pins on the net"], rows)
        in_netlist = {row[0] for row in rows}
        missing = sorted(set(component.symbol_pins) - in_netlist, key=natural_key)
        if missing:
            text += (
                "\n\n⚠️ These pins of the symbol are not in the netlist of KiCad: "
                f"{', '.join(missing)}. The footprint has no pad with this number, a pin map "
                "gives the pin a different pad, or the unit is not in the schematic."
            )
        return text

    return await _answer(project, write)


@mcp.tool()
async def list_nets(project: str, match: str = "", start: int = 1) -> str:
    """List the nets of a schematic with their pins.

    The tool reads the schematic through KiCad 11 and changes nothing (the source of the data:
    see get_schematic_info). KiCad gives a net with no label a name from one of its pins
    ("Net-(R1-Pad2)"), and a pin with no connection a net "unconnected-(...)". A net on a
    sheet has the path of the sheet in its name ("/power/EN").

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        match: Only the nets with this name, or with this pin ("U3.4") or component ("U3").
            It must match the full text; * is any text and ? is one character ("*SDA*").
            Upper case and lower case are equal. Empty: all nets.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        A table with the name, the net class, the number of the pins and the pins of each net.
    """

    def write(netlist: Netlist) -> str:
        rows = [
            [net.name, net.net_class, str(len(net.pins)), _pins(net)]
            for net in netlist.nets
            if _matches(match, net.name)
            or any(
                _matches(match, pin.reference, f"{pin.reference}.{pin.number}") for pin in net.pins
            )
        ]
        titles = ["Net", "Net class", "Pin count", "Pins"]
        return _page(titles, rows, len(netlist.nets), "net", start)

    return await _answer(project, write)


def _check(project: str) -> tuple[str, Source, ErcResult]:
    found = find_project(project)
    with open_schematic(found) as opened:
        return found.name, opened.source, check_schematic(opened.api)


def _violation_key(violation: Violation) -> tuple:
    """The errors first, then the warnings; the same order in each run."""
    rank = SEVERITIES.index(violation.severity) if violation.severity in SEVERITIES else 0
    place = (natural_key(violation.sheet), violation.position, violation.items)
    return (rank, violation.rule, *place)


def _erc_numbers(result: ErcResult) -> str:
    """The numbers of the violations and of the checks that did not count."""
    numbers = Counter(violation.severity for violation in result.violations)
    text = f"{count_of(numbers['error'], 'error')}, {count_of(numbers['warning'], 'warning')}, "
    text += f"{count_of(numbers['excluded'], 'excluded violation')}."
    other = len(result.violations) - sum(numbers[name] for name in SEVERITIES)
    if other:
        text += f" ⚠️ {count_of(other, 'violation')} with an unknown severity."
    if not numbers["error"] and not numbers["warning"] and not other:
        text = f"✅ {text}"
    if result.ignored_count:
        text += (
            f"\n\nThe project ignores {count_of(result.ignored_count, 'check')} "
            "(severity Ignore in Schematic Setup)."
        )
    return text


@mcp.tool()
async def run_erc(project: str, match: str = "", start: int = 1) -> str:
    """Run the electrical rules check (ERC) of KiCad 11 on a full schematic.

    The tool changes no file (the source of the data: see get_schematic_info). When a window of
    KiCad has the schematic open and its API is on, that window runs the ERC, also on the
    changes that are not saved, and it shows the new markers. The severities, the pin conflicts
    and the exclusions come from the project.

    KiCad checks the schematic against the libraries of this computer: "lib_symbol_issues" and
    "footprint_link_issues" tell also about a library that is not in the library tables here.

    Args:
        project: The path of the project file (.kicad_pro), the schematic, the board or the
            project folder.
        match: Only the violations with this severity (error, warning, excluded), rule, sheet
            or item. It must match the full text; * is any text and ? is one character
            ("error", "pin_*", "*Symbol U3 *"). Upper case and lower case are equal. Empty:
            all violations.
        start: The first row of the answer. One answer has up to 200 rows.

    Returns:
        The numbers of the errors, the warnings and the excluded violations (the user accepted
        these in KiCad) and of the checks that the project ignores, the number of the violations of
        each rule, and a table of the violations, the errors first. The position is the marker
        on the sheet, in mm.
    """
    try:
        name, source, result = await asyncio.to_thread(_check, project)
        text = f"# ERC of {name}\n\n{source.text()}\n\n{_erc_numbers(result)}"
        found = sorted(result.violations, key=_violation_key)
        if not found:
            return text
        rules = Counter((violation.severity, violation.rule) for violation in found)
        numbers = [[severity, rule, str(count)] for (severity, rule), count in rules.items()]
        rows = [
            [v.severity, v.rule, v.description, v.sheet]
            + ["{:g}, {:g}".format(*v.position), "; ".join(v.items)]
            for v in found
            if _matches(match, v.severity, v.rule, v.sheet, *v.items)
        ]
        titles = ["Severity", "Rule", "Description", "Sheet", "Position", "Items"]
        page = _page(titles, rows, len(found), "violation", start)
        return f"{text}\n\n{_table(['Severity', 'Rule', 'Count'], numbers)}\n\n{page}"
    except Exception as error:
        return error_answer(error, "Error running the ERC")
