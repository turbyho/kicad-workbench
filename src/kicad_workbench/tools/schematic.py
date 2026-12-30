"""The tools that read a schematic: its sheets, its components, its nets and its ERC."""

import asyncio
from collections import defaultdict
from collections.abc import Callable
from dataclasses import replace

from ..errors import InputError
from ..server import mcp
from ..utils.component_attributes import variant_changes
from ..utils.component_edit import placed_symbols, wrong_references
from ..utils.counts import count_of, some_of
from ..utils.documents import find_project
from ..utils.erc import check_schematic
from ..utils.schematic_reader import Component, Net, Netlist, natural_key, read_netlist
from ..utils.session import Source, open_schematic
from ..utils.tables import cell, matches, page, table
from ..utils.tool_errors import error_answer
from ..utils.violations import CheckResult, report

PINS = 20  # The pins of one net in a list of nets.


def _read(project: str) -> tuple[str, Source, Netlist]:
    found = find_project(project)
    with open_schematic(found) as opened:
        netlist, placed = read_netlist(opened.api), placed_symbols(opened.api)
    units = defaultdict(list)
    for item in placed:
        units[item.symbol.reference].append(item)
    components = [
        replace(item, variants=variant_changes(units[item.reference], netlist.variants))
        for item in netlist.components
    ]
    wrong = wrong_references(placed)
    return (
        found.name,
        opened.source,
        replace(netlist, components=components, wrong_references=wrong),
    )


async def _answer(project: str, write: Callable[[Netlist], str]) -> str:
    """Read the project off the event loop, and give the text of write with the source."""
    try:
        name, source, netlist = await asyncio.to_thread(_read, project)
        lines = [f"# {name}", "", source.text()]
        if netlist.message:
            lines += ["", f"⚠️ KiCad tells about this schematic: {netlist.message}"]
        if netlist.wrong_references:
            lines += [
                "",
                f"⚠️ The annotation is not complete. {netlist.wrong_references} This answer shows "
                "the symbols with one reference as one component. Tell the user to annotate the "
                "schematic in KiCad (Tools, Annotate Schematic).",
            ]
        return "\n".join([*lines, "", write(netlist)])
    except Exception as error:
        return error_answer(error, "Error reading the schematic")


def _marks(component: Component) -> str:
    marks = []
    if component.dnp:
        marks.append("DNP")
    if not component.in_bom:
        marks.append("not in BOM")
    if not component.on_board:
        marks.append("not on board")
    return ", ".join(marks)


def _pins(net: Net, match: str) -> str:
    """The pins of a net, those that match first. Only a match of the net itself gives all of them."""
    first, others = [], []
    for pin in net.pins:
        name = f"{pin.reference}.{pin.number}"
        (first if match and matches(match, pin.reference, name) else others).append(name)
    limit = len(net.pins) if match and matches(match, net.name) else PINS
    return some_of([*first, *others], max(limit, len(first)))


@mcp.tool(output_schema=None)
async def get_schematic_info(project: str) -> str:
    """Give the sheets of a schematic with their paths, the numbers of its components and nets, the
    variants and the title block.

    Args:
        project: The project folder, or a file of the project.
    """

    def write(netlist: Netlist) -> str:
        rows = [
            [
                sheet.path,
                sheet.file,
                sheet.title,
                sheet.revision,
                sheet.date,
                sheet.company,
                ", ".join(f"{number}: {text}" for number, text in sheet.comments.items()),
            ]
            for sheet in netlist.sheets
        ]
        marked = [_marks(component) for component in netlist.components]
        titles = ["Sheet", "File", "Title", "Revision", "Date", "Company", "Comments"]
        text = f"{count_of(len(rows), 'sheet')}, {count_of(len(marked), 'component')}, "
        text += f"{count_of(len(netlist.nets), 'net')}."
        for mark in ("DNP", "not in BOM", "not on board"):
            number = sum(mark in marks for marks in marked)
            if number:
                text += f"\n- {mark}: {count_of(number, 'component')}"
        if netlist.variants:
            names = [f"{n} ({cell(d)})" if d else n for n, d in netlist.variants.items()]
            text += f"\n- The variants of the design: {', '.join(names)}"
        return f"{text}\n\n{table(titles, rows)}"

    return await _answer(project, write)


@mcp.tool(output_schema=None)
async def list_components(project: str, match: str = "", start: int = 1) -> str:
    """List the components of a schematic with their value, footprint and marks.

    Args:
        project: The project folder, or a file of the project.
        match: Only this reference, value, footprint or symbol; * and ? are wildcards ("R*",
            "*0603*").
        start: The first row; one answer has up to 200.
    """

    def write(netlist: Netlist) -> str:
        rows = [
            [c.reference, c.value, c.footprint, c.symbol, c.sheet, _marks(c)]
            for c in netlist.components
            if matches(match, c.reference, c.value, c.footprint, c.symbol)
        ]
        titles = ["Reference", "Value", "Footprint", "Symbol", "Sheet", "Marks"]
        return page(titles, rows, len(netlist.components), "component", start)

    return await _answer(project, write)


@mcp.tool(output_schema=None)
async def get_component(project: str, reference: str) -> str:
    """Give one component of a schematic: all its fields, what the variants change, and its pins
    with their nets.

    Args:
        project: The project folder, or a file of the project.
        reference: For example "U3".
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
            **{f"Variant {name}": "; ".join(v) for name, v in component.variants.items()},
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
        listed = "\n".join(f"- {name}: {cell(text)}" for name, text in fields.items() if text)
        head = f"## {component.reference}\n\n{listed}\n\n{count_of(len(rows), 'pin')}.\n\n"
        text = head + table(["Pin", "Name", "Type", "Net", "Other pins on the net"], rows)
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


@mcp.tool(output_schema=None)
async def list_nets(project: str, match: str = "", start: int = 1) -> str:
    """List the nets of a schematic with their pins. Of a large net, the answer has 20 pins when
    match does not name the net.

    Args:
        project: The project folder, or a file of the project.
        match: Only this net, pin ("U3.4") or component ("U3"); * and ? are wildcards
            ("*SDA*").
        start: The first row; one answer has up to 200.
    """

    def write(netlist: Netlist) -> str:
        rows = [
            [net.name, net.net_class, str(len(net.pins)), _pins(net, match)]
            for net in netlist.nets
            if matches(match, net.name)
            or any(
                matches(match, pin.reference, f"{pin.reference}.{pin.number}") for pin in net.pins
            )
        ]
        titles = ["Net", "Net class", "Pin count", "Pins"]
        return page(titles, rows, len(netlist.nets), "net", start)

    return await _answer(project, write)


def _check(project: str) -> tuple[str, Source, CheckResult]:
    found = find_project(project)
    with open_schematic(found) as opened:
        return found.name, opened.source, check_schematic(opened.api)


@mcp.tool(output_schema=None)
async def run_erc(project: str, match: str = "", start: int = 1) -> str:
    """Run the electrical rules check (ERC) of KiCad on a schematic.

    Args:
        project: The project folder, or a file of the project.
        match: Only this severity (error, warning, excluded), rule, sheet or item; * and ?
            are wildcards ("pin_*", "*Symbol U3 *").
        start: The first row; one answer has up to 200.
    """
    try:
        name, source, result = await asyncio.to_thread(_check, project)
        listed = report(result, "Schematic Setup", match, start)
        return f"# ERC of {name}\n\n{source.text()}\n\n{listed}"
    except Exception as error:
        return error_answer(error, "Error running the ERC")
