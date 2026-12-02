"""Netlist generation and analysis tools for KiCad Workbench."""

import asyncio
import collections
import functools
import hashlib
import tempfile
from pathlib import Path

from ..errors import InputError, WorkbenchError
from ..parsers.kicad_versions import KICAD10, kicad_release
from ..parsers.netlist_compare import Comparison, Netlist, compare, read_netlist
from ..parsers.netlist_parser import NetlistComponent, NetlistParser
from ..parsers.sheet_list import str_num_cmp
from ..server import mcp
from ..utils.counts import count_of
from ..utils.file_save import save_files
from ..utils.file_versions import check_schematic_versions, with_schematic_versions
from ..utils.kicad_cli import (
    KicadCliError,
    cli_root,
    cli_sheet_paths,
    export_with_kicad_cli,
    get_kicad_version,
    kicad_10_problem,
)
from ..utils.name_filter import compile_filter, select
from ..utils.sch_hierarchy import AmbiguousRootError, SheetPath, schematic_project_file
from ..utils.tool_errors import error_answer
from ..utils.user_files import write_atomic
from .library import cell

# The time of kicad-cli for the netlist (a large project needs some seconds).
NETLIST_TIMEOUT = 120.0


class NetlistError(WorkbenchError):
    """The server cannot make the netlist of a schematic. The message tells why."""


def netlist_cache_path(sch_path: Path) -> Path:
    """Deterministic per-schematic netlist path in the temp directory.

    Keying only on the file stem made two different projects that both have
    e.g. a ``main.kicad_sch`` overwrite each other's exported netlist, so a
    short digest of the resolved schematic path is mixed into the name.
    """
    digest = hashlib.sha256(str(sch_path.resolve()).encode("utf-8")).hexdigest()[:8]
    return Path(tempfile.gettempdir()) / f"{sch_path.stem}_{digest}.xml"


def export_netlist(sch_path: Path) -> tuple[bytes, Path | None]:
    """Return the XML netlist of a schematic as kicad-cli writes it.

    A sub-sheet does not have the hierarchy that gives the names of the nets with
    no label. Thus kicad-cli writes the netlist of the schematic that gives the
    netlist of the full project (netlist_root, as for the BOM): the schematic of
    the project name. A project with more than one top-level sheet (KiCad 10) is
    an error with kicad-cli 10.0.0 to 10.0.6: it loads only one top-level sheet,
    and the netlist would not have the others. kicad-cli writes into its own
    temporary folder (export_with_kicad_cli). The function blocks: run it off the
    event loop.

    Args:
        sch_path: The schematic file.

    Returns:
        The netlist, and the root schematic when it is not sch_path (None when
        sch_path is the root schematic).

    Raises:
        AmbiguousRootError: More than one project holds the sheet.
        NetlistError: kicad-cli is not there or cannot run, did not stop in
            time, or did not write the netlist; or it cannot write the netlist of
            the full project.
    """
    try:
        root = cli_root(sch_path, "netlist")
    except InputError as e:
        raise NetlistError(f"The server cannot make the netlist of {sch_path}: {e}") from e
    source = root or sch_path
    try:
        export = export_with_kicad_cli(
            ["sch", "export", "netlist", "--format", "kicadxml"],
            source,
            "netlist.xml",
            NETLIST_TIMEOUT,
        )
    except (FileNotFoundError, KicadCliError) as e:  # not there, cannot run, no file
        raise NetlistError(f"The server cannot make the netlist of {source}: {e}") from e
    return export.data, root


def _write_netlist_sync(sch_path: Path) -> tuple[Path, Path | None]:
    data, root = export_netlist(sch_path)
    netlist_path = netlist_cache_path(root or sch_path)
    # In one step: an other tool call can read the file at the same time.
    write_atomic(netlist_path, data)
    return netlist_path, root


def _parsed_netlist(sch_path: Path) -> tuple[NetlistParser, Path | None]:
    """Return the parsed netlist of kicad-cli and the root schematic that kicad-cli
    got. The function blocks (the export and the parse of the XML).

    Raises:
        AmbiguousRootError, NetlistError: As netlist_of.
        InputError: The netlist is not valid XML.
    """
    data, root = export_netlist(sch_path)
    return NetlistParser.from_bytes(data, f"of kicad-cli for {root or sch_path}"), root


def netlist_of(sch_path: Path) -> NetlistParser:
    """Return the netlist of the schematic as kicad-cli writes it now.

    The tools that use the nets read the files of the schematic at each call: a
    netlist file of an earlier export (of the cache, of the schematic editor, or
    of an other project with the same sheet name) can be old. The netlist stays
    in memory: no file of an other tool call can change it. For a schematic that
    is not the root schematic of its project, it is the netlist of the root
    schematic (export_netlist, cli_root). The function blocks:
    run it off the event loop (current_netlist).

    Raises:
        AmbiguousRootError: More than one project holds the sheet.
        NetlistError: kicad-cli is not there or cannot run, did not stop in
            time, or did not write the netlist; or it cannot write the netlist of
            the full project (cli_root).
        InputError: The netlist is not valid XML.
    """
    return _parsed_netlist(sch_path)[0]


async def current_netlist(sch_path: Path) -> NetlistParser:
    """netlist_of off the event loop."""
    return await asyncio.to_thread(netlist_of, sch_path)


_REFERENCE_KEY = functools.cmp_to_key(str_num_cmp)


def reference_key(component: NetlistComponent):
    """The sort key of a component: its reference in the order of KiCad (StrNumCmp)."""
    return _REFERENCE_KEY(component.reference)


def components_of_file(
    sch_path: Path, below: bool
) -> tuple[NetlistParser, list[NetlistComponent], list[str]]:
    """Return the netlist of kicad-cli, the components of a schematic file in it, and
    the warnings.

    kicad-cli gives each component of each sheet path of the hierarchy, with the
    reference of that path (NETLIST_EXPORTER_XML::makeSymbols): no power symbols
    and no other references that start with "#", and no symbol with no library
    symbol (NETLIST_EXPORTER_BASE::findNextSymbol). The components of the file are
    the components of each sheet path of the file in the hierarchy that kicad-cli
    loads (cli_sheet_paths, for the KiCad of the netlist), with below also the
    components of the sheets below these paths. The sheet path of a component is
    its "tstamps" in the netlist (SheetPath.netlist_path), not its "names": KiCad
    expands the text variables of the sheet names. Only the top-level sheets of
    kicad-cli 10.0.7 and later have the same "tstamps" ("/"): for a component on
    one of them, "names" (with the name of the top-level sheet) tells which. The
    function blocks: run it off the event loop.

    Args:
        sch_path: The schematic file (the root schematic or a sub-sheet).
        below: Also the components of the sheets below the file.

    Returns:
        (the netlist, the components in the order of their references, warnings).

    Raises:
        AmbiguousRootError: More than one project holds the sheet.
        NetlistError: kicad-cli did not write the netlist, or it cannot write the
            netlist of the full project (cli_root).
        InputError: The netlist is not valid XML.
    """
    netlist, root = _parsed_netlist(sch_path)
    hierarchy = root or sch_path
    # The hierarchy of the kicad-cli that wrote the netlist (<tool>Eeschema 10.0.7).
    places, problems = cli_sheet_paths(
        hierarchy, netlist.kicad_version, schematic_project_file(sch_path)
    )
    warnings = [f"⚠️ {problem}" for problem in problems] + netlist_warnings(netlist)
    sheets = netlist.get_sheets()
    counts = collections.Counter(sheet.tstamps for sheet in sheets)
    ambiguous = {tstamps for tstamps, count in counts.items() if count > 1}

    def key(tstamps: str | None, names: str) -> tuple[str | None, str | None]:
        # One "tstamps" for more sheets: the top-level sheets of kicad-cli 10.0.7 and
        # later ("/"). Then also "names", which has the name of the top-level sheet.
        return (tstamps, names) if tstamps in ambiguous else (tstamps, None)

    known = {key(p.netlist_path, p.shown) for p in places if p.netlist_path is not None}
    unknown = [s.names for s in sheets if key(s.tstamps, s.names) not in known]
    if unknown:
        warnings.append(
            f"⚠️ The netlist has sheets that the tool does not find in the hierarchy of "
            f"{hierarchy}: {', '.join(unknown)}. The tool cannot tell if their components "
            "are in the file: they are not in the result."
        )
    target = sch_path.resolve()
    mine = [
        p
        for p in places
        if p.netlist_path is not None and p.file is not None and p.file.resolve() == target
    ]
    if not mine:
        warnings.append(
            f"⚠️ {sch_path} has no sheet path with UUIDs in the hierarchy of {hierarchy}."
        )

    def below_place(component: NetlistComponent, place: SheetPath) -> bool:
        if place.netlist_path in ambiguous and place.uuids:
            # A top-level sheet ("/"): the sheets below it are the paths of the server
            # that start with its UUID; their "tstamps" are unique.
            tree = {
                p.netlist_path
                for p in places
                if p.uuids and p.uuids[0] == place.uuids[0] and p.netlist_path not in ambiguous
            }
            return component.sheet_tstamps in tree
        return component.sheet_tstamps.startswith(place.netlist_path)

    def inside(component: NetlistComponent) -> bool:
        own = key(component.sheet_tstamps, component.sheet_names)
        if own not in known:
            return False  # also no sheet path: a symbol with no library symbol
        return any(
            own == key(place.netlist_path, place.shown) or (below and below_place(component, place))
            for place in mine
        )

    components = [c for c in netlist.get_components().values() if inside(c)]
    return netlist, sorted(components, key=reference_key), warnings


def netlist_warnings(netlist: NetlistParser) -> list[str]:
    """The warnings about the components of a netlist that a search cannot use: a
    reference of more than one component (the annotation is not complete), and the
    nodes of a symbol with no library symbol (KiCad writes no <comp> for it)."""
    warnings = []
    duplicates = netlist.get_duplicate_references()
    if duplicates:
        warnings.append(
            "⚠️ The annotation is not complete: the netlist has more than one component "
            f"with the reference {', '.join(duplicates)}. The result has one of them."
        )
    no_comp = [ref for ref, c in netlist.get_components().items() if not c.sheet_tstamps]
    if no_comp:
        warnings.append(
            "⚠️ The netlist has the pins of "
            f"{', '.join(sorted(no_comp, key=functools.cmp_to_key(str_num_cmp)))} but no "
            "component (a symbol with no library symbol): the result does not have them."
        )
    return warnings


async def write_netlist(sch_path: Path) -> tuple[Path, Path | None]:
    """Write the netlist of a schematic (export_netlist) into netlist_cache_path().

    The function replaces the file of the cache in one step.

    Args:
        sch_path: The schematic file.

    Returns:
        The netlist file, and the root schematic when it is not sch_path (None
        for the root schematic of the project).

    Raises:
        AmbiguousRootError: More than one project holds the sheet.
        NetlistError: kicad-cli is not there or cannot run, did not stop in
            time, or did not write the netlist; or it cannot write the netlist of
            the full project (cli_root).
        OSError: The file of the cache cannot be written.
    """
    return await asyncio.to_thread(_write_netlist_sync, sch_path)


@mcp.tool()
@with_schematic_versions("schematic_path")
async def generate_netlist(
    schematic_path: str,
    output_path: str = "",
) -> str:
    """Make the netlist of a schematic with kicad-cli, and give the path of its file.

    kicad-cli writes the netlist (KiCad XML) of the full project into a file in the
    temporary folder of the system. Give this file to trace_netlist_connection,
    get_netlist_nets and get_netlist_components. Make the netlist again after a change
    of the schematic. The file name comes from the root schematic: each call replaces
    the netlist file of an earlier call for the same project.

    With output_path, the tool also saves the netlist into that file (it replaces an
    existing file). Use it to keep the netlist before a change of the schematic: after
    the change, compare_netlists compares it with the schematic.

    Args:
        schematic_path: A .kicad_sch file of the project.
        output_path: Optional .xml file that gets a copy of the netlist.

    Returns:
        The path of the netlist file.
    """
    try:
        sch_path = Path(schematic_path)
        if not sch_path.exists():
            return f"❌ Schematic file not found: {schematic_path}"
        output = Path(output_path) if output_path else None
        if output is not None and (output.suffix != ".xml" or output.is_dir()):
            return f"❌ output_path must be an .xml file, not {output_path}."
        try:
            netlist_path, root_sch = await write_netlist(sch_path)
        except AmbiguousRootError as e:
            return f"❌ {e}. Generate the netlist of the root schematic that you want."
        saved_note = ""
        if output is not None:
            warnings = await asyncio.to_thread(save_files, [(output, netlist_path.read_bytes())])
            saved_note = f"\n**Copy:** {output}" + "".join(f"\n⚠️ {w}" for w in warnings)
        subsheet_note = ""
        if root_sch:
            subsheet_note = (
                f"\n\n⚠️ **Note:** `{sch_path.name}` is not the root schematic of its "
                f"project. The netlist is the netlist of `{root_sch.name}`, the schematic "
                "that kicad-cli loads with the full project (a sub-sheet alone does not "
                "give the names of the nets with no label)."
            )
        return f"""✅ Netlist generated successfully

**Output:** {netlist_path}{saved_note}

You can now use netlist-based tools:
- `trace_netlist_connection()` - Trace component connections via netlist
- `get_netlist_nets()` - List all nets
- `get_netlist_components()` - List all components with their nets
{subsheet_note}"""

    except Exception as e:
        return error_answer(e, "Error generating netlist")


@mcp.tool()
async def trace_netlist_connection(
    netlist_path: str,
    reference: str,
    pin_number: str = "",
) -> str:
    """Give the nets of the pins of a component, and the pins on each net.

    The netlist of kicad-cli is the most exact source for the connections. Make it
    with generate_netlist, and again after a change of the schematic.

    The pins on a net are the pins of the other components: a pin of the same
    component on the net is not in the list. Give no pin_number to see each pin of the
    component. The reference and the pin number are case-sensitive.

    Args:
        netlist_path: A netlist file of generate_netlist.
        reference: The reference of the component, for example "R16".
        pin_number: Optional pin number, for example "1". Empty: all pins.

    Returns:
        For each pin, its net and the other pins on that net.
    """
    try:
        parser = await asyncio.to_thread(NetlistParser, netlist_path)

        if pin_number:
            result = parser.trace_connection(reference, pin_number)

            if "error" in result:
                return f"❌ {result['error']}"

            lines = [f"## Netlist Connection Trace: {reference}", "", f"**Pin:** {result['pin']}"]
            # A pin number can be on more than one net: one section for each net.
            for net in result["nets"]:
                lines += ["", f"**Net:** {net['net']}", "", "### Connected Components:", ""]
                if net["connected_to"]:
                    lines.append("| Reference | Pin |")
                    lines.append("|-----------|-----|")
                    for ref, pin in net["connected_to"]:
                        lines.append(f"| {ref} | {pin} |")
                else:
                    lines.append("No other components on this net.")
            if note := parser.pins_on_more_nets_note([reference], pin_number):
                lines += ["", note]

            return "\n".join(lines)

        else:
            result = parser.trace_connection(reference)

            if "error" in result:
                return f"❌ {result['error']}"

            lines = [
                f"## Netlist Connection Trace: {reference}",
                "",
                f"**Total Nets:** {len(result['nets'])}",
                "",
            ]

            # trace_connection gives a list for each net: a component can have more
            # than one pin on a net. The other components of the net are the same
            # for each of these pins.
            for net_name, pins in result["nets"].items():
                lines.append(f"### Net: {net_name}")
                label = "Pins" if len(pins) > 1 else "Pin"
                lines.append(f"**{label}:** {', '.join(pin['pin'] for pin in pins)}")
                lines.append("")

                if pins[0]["connected_to"]:
                    lines.append("| Reference | Pin |")
                    lines.append("|-----------|-----|")
                    for ref, pin in pins[0]["connected_to"]:
                        lines.append(f"| {ref} | {pin} |")
                else:
                    lines.append("No other components on this net.")

                lines.append("")

            if note := parser.pins_on_more_nets_note([reference]):
                lines.append(note)
            return "\n".join(lines)

    except Exception as e:
        return error_answer(e, "Error tracing netlist")


@mcp.tool()
async def get_netlist_nets(
    netlist_path: str,
    filter_pattern: str = "",
) -> str:
    """Give the nets of a netlist file with their pins.

    Total Nets counts all nets of the netlist, also with filter_pattern. Each net shows
    its first 10 pins. The netlist of KiCad has a net "unconnected-(...)" for each
    unconnected pin: these nets are in the list.

    Args:
        netlist_path: A netlist file of generate_netlist.
        filter_pattern: Optional regular expression for the net names (the syntax of
            the Python module re, no difference of case), found in a part of the
            full name with the sheet path. Empty: all nets. A pattern that is not a
            regular expression gives an error before the tool reads the netlist, and
            a search that takes longer than 15 s gives an error.

    Returns:
        The nets with their pins.
    """
    try:
        flt = compile_filter(filter_pattern)
        parser = await asyncio.to_thread(NetlistParser, netlist_path)
        nets = parser.get_nets()
        shown = await select(flt, sorted(nets.items()), lambda item: [item[0]])

        lines = [
            f"## Nets from Netlist: {netlist_path}",
            "",
            f"**Total Nets:** {len(nets)}",
            "",
        ]

        for net_name, net in shown:
            lines.append(f"### {net_name}")
            lines.append(f"**Code:** {net.code}")
            lines.append(f"**Connections:** {count_of(len(net.pins), 'pin')}")

            if net.pins:
                lines.append("")
                lines.append("| Reference | Pin |")
                lines.append("|-----------|-----|")
                for ref, pin in net.pins[:10]:  # Show first 10
                    lines.append(f"| {ref} | {pin} |")
                if len(net.pins) > 10:
                    lines.append(f"| ... | ({len(net.pins) - 10} more) |")

            lines.append("")

        return "\n".join(lines)

    except Exception as e:
        return error_answer(e, "Error reading netlist")


@mcp.tool()
async def get_netlist_components(
    netlist_path: str,
    filter_ref: str = "",
) -> str:
    """Give the components of a netlist file with the nets of their pins.

    Total Components counts all components of the netlist, also with filter_ref. The
    netlist has no power symbols.

    Args:
        netlist_path: A netlist file of generate_netlist.
        filter_ref: Optional start of the references to give, for example "R",
            "U" or "C" (the case is important). Empty: all components.

    Returns:
        The components with the net of each pin.
    """
    try:
        parser = await asyncio.to_thread(NetlistParser, netlist_path)
        components = parser.get_components()

        lines = [
            f"## Components from Netlist: {netlist_path}",
            "",
            f"**Total Components:** {len(components)}",
            "",
        ]

        shown = []
        for ref, comp in sorted(components.items()):
            if filter_ref and not ref.startswith(filter_ref):
                continue
            shown.append(ref)

            lines.append(f"### {ref}")
            lines.append(f"**Value:** {comp.value}")
            lines.append(f"**Library:** {comp.library}")
            if comp.footprint:
                lines.append(f"**Footprint:** {comp.footprint}")

            if comp.nodes:
                lines.append("")
                lines.append("**Pin Connections:**")
                lines.append("")
                lines.append("| Pin | Net |")
                lines.append("|-----|-----|")
                # Each node: a pin number on more than one net has more rows.
                for node in comp.sorted_nodes():
                    lines.append(f"| {node.number} | {node.net} |")

            lines.append("")

        if note := parser.pins_on_more_nets_note(shown):
            lines.append(note)
        return "\n".join(lines)

    except Exception as e:
        return error_answer(e, "Error reading netlist")


def _netlist_of_path(path: Path, side: str) -> tuple[Netlist, str]:
    """The netlist of a side of compare_netlists: the netlist that kicad-cli makes now
    for a schematic, or an XML netlist file. Returns the netlist and its source text.
    The function blocks."""
    if path.suffix == ".kicad_sch":
        data, root = export_netlist(path)
        source = f"`{root or path}` (kicad-cli now)"
        return read_netlist(data, f"of kicad-cli for {root or path}"), source
    if path.suffix != ".xml":
        raise InputError(f"{side} must be a .kicad_sch or an .xml netlist file, not {path}.")
    netlist = read_netlist(path.read_bytes(), str(path))
    # A nightly build of series 11 (10.99) is not KiCad 10.0 (kicad_release).
    if netlist.kicad is None or kicad_release(netlist.kicad) is not KICAD10:
        raise InputError(
            f"The netlist {path} comes from KiCad {netlist.kicad or '(no version)'}: "
            "compare_netlists has the rules of KiCad 10.0 only. Make the netlist again with "
            "KiCad 10.0 (generate_netlist)."
        )
    return netlist, f"`{path}` (netlist file)"


def _pins_text(pins: list[str]) -> str:
    return ", ".join(pins)


def _comparison_text(result: Comparison, before: str, after: str) -> str:
    changes = (
        len(result.added)
        + len(result.removed)
        + len(result.renamed)
        + len(result.changed)
        + len(result.pins)
        + len(result.net_renames)
        + len(result.net_changes)
    )
    head = [f"**Before:** {before}", f"**After:** {after}", ""]
    if not changes:
        return "\n".join(
            [
                "✅ **No difference**: the components, the connections of their pins and "
                "the names of the nets are the same.",
                "",
                *head,
                f"{count_of(result.same_nets, 'net')} with the same pins.",
            ]
        )
    lines = [
        "# Netlist changes",
        "",
        *head,
        "| Change | Count |",
        "|---|---|",
        f"| Added components | {len(result.added)} |",
        f"| Removed components | {len(result.removed)} |",
        f"| New references | {len(result.renamed)} |",
        f"| Changed components | {len(result.changed)} |",
        f"| Changed pin names or types | {len(result.pins)} |",
        f"| Changed connections (groups of nets) | {len(result.net_changes)} |",
        f"| Renamed nets (the same pins) | {len(result.net_renames)} |",
        f"| Nets with no change of the pins of the components of the two netlists | "
        f"{result.same_nets} |",
    ]
    for title, components, pins in (
        ("Added components", result.added, result.added_pins),
        ("Removed components", result.removed, result.removed_pins),
    ):
        if components:
            lines += ["", f"## {title}", ""]
            for c in components:
                nets = ", ".join(f"{number}: `{net}`" for number, net in pins[c.reference])
                lines.append(
                    f"- {c.reference} ({c.value}, `{c.library}`, sheet `{c.sheet}`): "
                    + (nets or "no pins")
                )
    if result.renamed:
        lines += ["", "## New references", ""]
        lines += [f"- {old} → {new}" for old, new in result.renamed]
    if result.changed:
        lines += ["", "## Changed components", "", "| Reference | What | Before | After |"]
        lines.append("|---|---|---|---|")
        for reference, diffs in result.changed:
            for what, old, new in diffs:
                lines.append(f"| {reference} | {what} | {cell(old)} | {cell(new)} |")
    if result.pins:
        lines += ["", "## Changed pin names and types", "", "| Pin | What | Before | After |"]
        lines.append("|---|---|---|---|")
        for pin, what, old, new in result.pins:
            lines.append(f"| {pin} | {what} | {cell(old)} | {cell(new)} |")
    if result.net_changes:
        lines += [
            "",
            "## Changed connections",
            "",
            "Each group is the nets that share pins before and after the change. The pins "
            "have the references after the change.",
        ]
        for index, group in enumerate(result.net_changes, 1):
            lines += ["", f"**Group {index}**"]
            for side, nets in (("Before", group.before), ("After", group.after)):
                text = "; ".join(f"`{name}`: {_pins_text(p)}" for name, p in nets.items())
                lines.append(f"- {side}: {text or '(no net)'}")
    if result.net_renames:
        lines += ["", "## Renamed nets", ""]
        lines += [f"- `{old}` → `{new}`" for old, new in result.net_renames]
    return "\n".join(lines)


@mcp.tool()
async def compare_netlists(before_path: str, after_path: str) -> str:
    """Compare two netlists of a project: for example the netlist before a change of the
    schematic and the schematic after it.

    Each path is a schematic (.kicad_sch: kicad-cli makes the netlist of its project
    now, as generate_netlist) or an XML netlist file of KiCad 10 (.xml, for example
    the copy of generate_netlist with output_path). To check a change of a schematic:
    before the change, call generate_netlist with output_path; after the change, call
    this tool with that file and the schematic.

    The tool compares:
    - The components. A component is the same component when it has the same symbol
      (the UUID of a unit on the same sheet path, as the netlist gives it): a new
      reference (a new annotation) is a new reference of the same component, not an
      added and a removed component. KiCad writes one component for the units of a
      package, with the UUIDs of the units of one sheet only: thus, with no common
      UUID, the same reference in the two netlists is the same component (when no
      other component took that reference). For each component of the two netlists,
      the value, the footprint, the library symbol, the sheet path, the fields and the
      properties (for example dnp).
    - The connections of the pins of the components of the two netlists. kicad-cli
      puts each pin on a net (a pin with no connection gets its own net
      "unconnected-(...)"), and a pin number can be on more than one net. A group is
      the nets that share pins before and after: one net that becomes two, two nets
      that become one, a pin that goes to an other net. A net with the same pins and a
      new name is a renamed net (a net with no label takes its name from a pin: its
      name can change with the reference).
    - The name and the electrical type of each pin.
    The added and the removed components show with the nets of their pins. KiCad has
    no function that compares two netlists: the tool compares the data of the two
    netlists of kicad-cli. KiCad merges the pins of the symbols with one reference on
    one sheet into one component: thus a netlist with a reference that ends with "?",
    or with more symbols of a reference on one sheet than its library symbol has units,
    gives an error (annotate the schematic first). Two copies of one unit on one sheet
    do not show in the netlist: run the ERC for the annotation.

    Args:
        before_path: The netlist before the change: an .xml netlist file or a
            .kicad_sch file.
        after_path: The netlist after the change: a .kicad_sch file or an .xml netlist
            file.

    Returns:
        Markdown: "No difference", or the counts and the lists of the changes.
    """
    try:
        paths = [Path(before_path), Path(after_path)]
        for path in paths:
            if not path.exists():
                return f"❌ File not found: {path}"
        warnings = []
        if any(path.suffix == ".kicad_sch" for path in paths):
            kicad = await get_kicad_version()
            if problem := kicad_10_problem(kicad, "compare_netlists has"):
                return f"❌ {problem}"
            for path in paths:
                if path.suffix == ".kicad_sch":
                    checked = await asyncio.to_thread(check_schematic_versions, path, False)
                    if checked.warning and checked.warning not in warnings:
                        warnings.append(checked.warning)
        try:
            (before, before_text), (after, after_text) = await asyncio.gather(
                asyncio.to_thread(_netlist_of_path, paths[0], "before_path"),
                asyncio.to_thread(_netlist_of_path, paths[1], "after_path"),
            )
        except AmbiguousRootError as e:
            return f"❌ {e}. Give the root schematic of the project."
        text = _comparison_text(compare(before, after), before_text, after_text)
        return "\n\n".join([*warnings, text])
    except Exception as e:
        return error_answer(e, "Error comparing the netlists")
