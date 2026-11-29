"""The items of a schematic sheet: the list with the UUIDs (list_schematic_items).

A sheet file has its items at the top level of (kicad_sch ...): (symbol ...), (wire ...),
(bus ...), (junction ...), (no_connect ...), the labels, (sheet ...) and the graphics.
Each item has a (uuid ...): KiCad reads it with parseKIID and keeps it at the save.
The references of a placed symbol are the references of the schematic editor for each
sheet path (sch_instances.placed_instances with the view "gui").
"""

import asyncio
from dataclasses import dataclass
from pathlib import Path

from ..errors import InputError
from ..parsers.kicad_versions import release_of_schematic
from ..parsers.sch_geometry import (
    mm_text,
    node_point,
    placed_symbols,
    placement,
    saved_orientation,
    symbol_unit,
)
from ..parsers.sch_instances import placed_instances
from ..parsers.sexpr import Node
from ..server import mcp
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem
from ..utils.sch_hierarchy import AmbiguousRootError, schematic_project_file
from ..utils.tool_errors import error_answer
from .library import cell

# The kinds of items of list_schematic_items, and the heads of the file for each.
KINDS: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol",),
    "wire": ("wire",),
    "bus": ("bus",),
    "junction": ("junction",),
    "no_connect": ("no_connect",),
    "label": ("label",),
    "global_label": ("global_label",),
    "hierarchical_label": ("hierarchical_label",),
    # KiCad reads "netclass_flag" as a directive label (SCH_DIRECTIVE_LABEL).
    "directive_label": ("directive_label", "netclass_flag"),
}


def item_uuid(node: Node) -> str:
    """The (uuid ...) of an item, or ""."""
    found = node.first("uuid")
    return found.value(0, "") if found is not None else ""


def point_text(node: Node | None) -> str:
    """The point of an (at ...) or (xy ...) in mm, as KiCad writes it."""
    if node is None:
        return "(no position)"
    x, y = node_point(node)
    return f"({mm_text(x)}, {mm_text(y)})"


def line_ends(node: Node) -> tuple[Node, Node] | None:
    """The two (xy ...) of a wire or a bus, or None when it does not have two."""
    pts = node.first("pts")
    points = pts.children("xy") if pts is not None else []
    return (points[0], points[1]) if len(points) == 2 else None


@dataclass(frozen=True)
class _Symbol:
    references: str  # "R1" or "/A/: R201, /B/: R301"
    unit: int


def _symbol_references(path: Path, kicad: str) -> tuple[dict[int, _Symbol], Node, list[str]]:
    """The references of each placed symbol of the file by its offset, the root of the
    file, and the problems of the sheet hierarchy.

    Raises:
        InputError: The file is not a sheet of the hierarchy of its project.
    """
    project = schematic_project_file(path)
    instances, screens, problems = placed_instances(project, kicad, "gui")
    target = path.resolve()
    roots = [s for s in screens.values() if s.file.resolve() == target]
    if not roots:
        raise InputError(
            f"{path.name} is not a sheet of the project {project.name}: the tool lists the "
            "sheets that KiCad loads from the root schematic."
        )
    root = roots[0].root
    by_symbol: dict[int, list] = {}
    for instance in instances:
        if instance.file.resolve() == target and instance.screen.key == roots[0].key:
            by_symbol.setdefault(instance.symbol.start, []).append(instance)
    result = {}
    for start, group in by_symbol.items():
        if len(group) == 1:
            text = group[0].reference
        else:
            text = ", ".join(f"{i.sheet.shown}: {i.reference}" for i in group)
        result[start] = _Symbol(text, group[0].unit)
    return result, root, problems


def _list_sync(path: Path, kinds: list[str], kicad: str) -> str:
    references, root, problems = _symbol_references(path, kicad)
    version = int(root.first("version").value(0, "0")) if root.first("version") else 0
    if release_of_schematic(version).series < 10:
        return (
            f"❌ {path.name} is a schematic of KiCad 8 or 9: list_schematic_items reads only "
            "a file of KiCad 10 or later."
        )
    lines = [f"# Items of {path.name}", ""]
    for kind in kinds or list(KINDS):
        heads = KINDS[kind]
        nodes = [n for head in heads for n in root.children(head)]
        if kind == "symbol":
            nodes = list(placed_symbols(root))
        if not nodes:
            continue
        lines += [f"## {kind} ({len(nodes)})", ""]
        if kind == "symbol":
            lines += [
                "| UUID | Reference | Unit | Lib ID | Position | Angle, mirror |",
                "|---|---|---|---|---|---|",
            ]
            for node in nodes:
                found = references.get(node.start)
                angle, mirror = saved_orientation(placement(node))
                lines.append(
                    f"| {item_uuid(node)} | {cell(found.references) if found else '(no instance)'} "
                    f"| {found.unit if found else symbol_unit(node)} "
                    f"| {cell(node.first('lib_id').value(0, ''))} | {point_text(node.first('at'))} "
                    f"| {angle}{', ' + mirror if mirror else ''} |"
                )
        elif kind in ("wire", "bus"):
            lines += ["| UUID | Start | End |", "|---|---|---|"]
            for node in nodes:
                ends = line_ends(node)
                start, end = (point_text(ends[0]), point_text(ends[1])) if ends else ("?", "?")
                lines.append(f"| {item_uuid(node)} | {start} | {end} |")
        elif kind in ("junction", "no_connect"):
            lines += ["| UUID | Position |", "|---|---|"]
            for node in nodes:
                lines.append(f"| {item_uuid(node)} | {point_text(node.first('at'))} |")
        else:
            lines += ["| UUID | Text | Position | Angle | Shape |", "|---|---|---|---|---|"]
            for node in nodes:
                at = node.first("at")
                shape = node.first("shape")
                lines.append(
                    f"| {item_uuid(node)} | {cell(node.value(0, ''))} | {point_text(at)} "
                    f"| {at.value(2, '0') if at is not None else ''} "
                    f"| {shape.value(0, '') if shape is not None else ''} |"
                )
        lines.append("")
    if len(lines) == 2:
        lines.append("The sheet has no items of these kinds.")
    lines += [f"⚠️ {problem}" for problem in problems]
    return "\n".join(lines).rstrip() + "\n"


@mcp.tool()
@with_schematic_versions("file_path")
async def list_schematic_items(file_path: str, kinds: list[str] | None = None) -> str:
    """List the items of one schematic sheet file with their UUIDs: the placed symbols,
    the wires, the buses, the junctions, the no-connect flags and the labels.

    The UUID is the (uuid ...) of the item in the file; KiCad keeps it when it saves the
    file. Other tools can find an item by this UUID. A placed symbol has the references
    of the schematic editor: a sheet that the hierarchy uses more than one time gives
    each sheet path its own reference (the list gives each one, for example
    "/A/: R201, /B/: R301"), and one symbol is one item for all of them. The angle and
    the mirror are the form that KiCad saves (for example "270, x"). The text of a label
    is the text of the file: KiCad writes some characters of a label as escapes (for
    example "/" in a net name as "{slash}").

    The positions are in mm. The tool lists only the items of this file, not of its
    sub-sheets. The file must be a sheet of the hierarchy of its project (the root
    schematic or a sheet that KiCad loads from it). The installed KiCad must be KiCad
    10.0, and the file a file of KiCad 10 or later.

    Args:
        file_path: The .kicad_sch file of the sheet.
        kinds: The kinds to list: "symbol", "wire", "bus", "junction", "no_connect",
            "label", "global_label", "hierarchical_label", "directive_label". Empty:
            all.

    Returns:
        A table for each kind with items: the UUID and the position (the two ends of a
        wire or a bus), the reference, the unit and the library ID of a symbol, the
        text, the angle and the shape of a label.
    """
    unknown = sorted(set(kinds or []) - set(KINDS))
    if unknown:
        return f"❌ The kinds {', '.join(unknown)} are not kinds of items: use {', '.join(KINDS)}."
    path = Path(file_path)
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {file_path} does not exist or is not a .kicad_sch file."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "list_schematic_items has"):
        return f"❌ {kicad_problem}"
    try:
        return await asyncio.to_thread(_list_sync, path, list(kinds or []), kicad)
    except AmbiguousRootError as e:
        return f"❌ {e}. Give the root schematic of the project."
    except Exception as e:
        return error_answer(e, "Error")
