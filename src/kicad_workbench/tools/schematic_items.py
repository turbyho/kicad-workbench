"""The items of a schematic sheet: the list with the UUIDs (list_schematic_items).

A sheet file has its items at the top level of (kicad_sch ...): (symbol ...), (wire ...),
(bus ...), (junction ...), (no_connect ...), the labels, (sheet ...) and the graphics.
Each item has a (uuid ...): KiCad reads it with parseKIID and keeps it at the save.
The references of a placed symbol are the references of the schematic editor for each
sheet path (sch_instances.placed_instances with the view "gui").
"""

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..errors import InputError
from ..parsers.bus_names import is_bus_label
from ..parsers.kicad_versions import release_of_schematic
from ..parsers.sch_geometry import (
    Point,
    definition_key,
    definitions,
    iu,
    mm_text,
    node_point,
    placed_symbols,
    placed_units,
    placement,
    saved_orientation,
    symbol_unit,
)
from ..parsers.sch_instances import PlacedInstance, SchematicFile, placed_instances
from ..parsers.sch_junctions import (
    Sheet,
    UnknownJunctionError,
    delete_items,
    finish_move,
    hidden_junctions,
    junction_symbol,
    read_sheet,
    remove_line,
)
from ..parsers.sexpr import Node, edited, parse
from ..server import mcp
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem, kicad_cli_version_sync
from ..utils.kicad_lock import write_schematic, write_with_warning
from ..utils.sch_hierarchy import AmbiguousRootError, schematic_project_file
from ..utils.schematic_settings import schematic_settings
from ..utils.tool_errors import error_answer
from .library import cell
from .schematic_editor import _apply_sheet, _junction_report, _junction_rules, _relayout
from .symbol_fields import screens_of_files
from .symbol_orientation import symbol_index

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


# ---------------------------------------------------------------------------
# The delete (delete_schematic_items)
# ---------------------------------------------------------------------------

Kind = Literal[
    "symbol",
    "wire",
    "bus",
    "junction",
    "no_connect",
    "label",
    "global_label",
    "hierarchical_label",
    "directive_label",
]
_LABELS = ("label", "global_label", "hierarchical_label", "directive_label")


class ItemSelector(BaseModel):
    """One item of a sheet: its UUID, or its kind and its position."""

    model_config = ConfigDict(extra="forbid")

    uuid: str | None = Field(default=None, description="The UUID (list_schematic_items).")
    kind: Kind | None = Field(default=None, description="The kind of the item (with no UUID).")
    reference: str | None = Field(default=None, description="A symbol: its reference.")
    unit: int = Field(default=0, description="A symbol: its unit (1 for A); 0: the only unit.")
    start: list[float] | None = Field(
        default=None, description="A wire or a bus: one end [x, y] in mm."
    )
    end: list[float] | None = Field(default=None, description="A wire or a bus: the other end.")
    at: list[float] | None = Field(
        default=None,
        description="A junction, a no-connect flag or a label: its point [x, y] in mm.",
    )
    text: str | None = Field(default=None, description="A label: its text (optional).")


def _point(values: list[float] | None, what: str) -> Point:
    if values is None or len(values) != 2:
        raise InputError(f"{what}: give [x, y] in mm.")
    return iu(values[0]), iu(values[1])


def _describe(node: Node) -> str:
    """The item for the output: its kind, its position and its UUID."""
    head = "directive_label" if node.head == "netclass_flag" else node.head
    if head in ("wire", "bus"):
        ends = line_ends(node)
        where = f"{point_text(ends[0])} to {point_text(ends[1])}" if ends else ""
    else:
        where = point_text(node.first("at"))
    text = f" {node.value(0, '')!r}" if head in _LABELS else ""
    return f"{head}{text} at {where} ({item_uuid(node)})"


def _select(root: Node, selector: ItemSelector, symbols: dict[int, list[PlacedInstance]]) -> Node:
    """The top-level item of the selector.

    Raises:
        InputError: No item or more than one item fits (the message lists them).
    """
    candidates: list[Node]
    if selector.uuid is not None:
        if selector.kind is not None or selector.reference or selector.at or selector.start:
            raise InputError(f"Give the UUID {selector.uuid} alone, or the kind and position.")
        candidates = [
            n
            for heads in KINDS.values()
            for head in heads
            for n in root.children(head)
            if item_uuid(n) == selector.uuid and (head != "symbol" or n.first("lib_id"))
        ]
        if not candidates:
            raise InputError(f"The sheet has no item with the UUID {selector.uuid}.")
        return candidates[0]
    kind = selector.kind
    if kind is None:
        raise InputError("Give the UUID of the item, or its kind and position.")
    if kind == "symbol":
        if not selector.reference:
            raise InputError("A symbol: give its reference (and its unit).")
        group = [
            i
            for found in symbols.values()
            for i in found
            if i.reference.upper() == selector.reference.upper()
        ]
        if not group:
            raise InputError(f"The sheet has no symbol {selector.reference}.")
        nodes = {i.symbol.start: i.symbol for i in group}
        units = sorted({i.unit for i in group})
        if selector.unit:
            nodes = {i.symbol.start: i.symbol for i in group if i.unit == selector.unit}
            if not nodes:
                raise InputError(
                    f"{selector.reference} has no unit {selector.unit} in this sheet: its "
                    f"units are {', '.join(map(str, units))}."
                )
        if len(nodes) > 1:
            raise InputError(
                f"{selector.reference} is more than one symbol in this sheet (the units "
                f"{', '.join(map(str, units))}): give the unit, or the UUID."
            )
        return next(iter(nodes.values()))
    if kind in ("wire", "bus"):
        ends = {_point(selector.start, "start"), _point(selector.end, "end")}
        candidates = [
            n
            for n in root.children(kind)
            if (pair := line_ends(n)) is not None
            and {node_point(pair[0]), node_point(pair[1])} == ends
        ]
    else:
        point = _point(selector.at, "at")
        candidates = [
            n
            for head in KINDS[kind]
            for n in root.children(head)
            if (at := n.first("at")) is not None
            and node_point(at) == point
            and (selector.text is None or n.value(0, "") == selector.text)
        ]
    if len(candidates) != 1:
        found = "; ".join(_describe(n) for n in candidates[:10]) or "none"
        raise InputError(
            f"{len(candidates)} items of the kind {kind} fit {selector.model_dump(exclude_none=True)}"
            f" (exact position in mm): {found}. Give the UUID (list_schematic_items)."
        )
    return candidates[0]


def _sheet_for_edit(
    path: Path, kicad: str
) -> tuple[Path, SchematicFile, dict[int, list[PlacedInstance]]] | str:
    """The project, the screen of a sheet file to change, and the placed symbols of the
    screen by their offset (the references of the schematic editor), or the error."""
    project = schematic_project_file(path)
    instances, screens, problems = placed_instances(project, kicad, "gui")
    if problems:
        return (
            "❌ The tool cannot read the full sheet hierarchy, thus it cannot find each "
            "reference of a symbol: " + " ".join(problems) + " Correct it in KiCad first."
        )
    files, shared = screens_of_files(list(screens.values()))
    target = path.resolve()
    matches = [s for s in screens.values() if s.file.resolve() == target]
    if not matches:
        return f"❌ {path.name} is not a sheet of the project {project.name}."
    if matches[0].key in shared:
        return (
            f"❌ KiCad loads the file {path} under more than one name: KiCad keeps a copy of "
            "its items for each name, and the save of one copy removes the changes of the "
            "other. Give the file one name in all sheets."
        )
    screen = files[matches[0].file]
    if release_of_schematic(screen.version).series < 10:
        return (
            f"❌ {path.name} is a schematic of KiCad 8 or 9: the tool changes only a file of "
            "KiCad 10 or later."
        )
    symbols: dict[int, list[PlacedInstance]] = {}
    for instance in instances:
        if instance.screen.key == screen.key:
            symbols.setdefault(instance.symbol.start, []).append(instance)
    return project, screen, symbols


def _check_near_junctions(sheet: Sheet, points: list[Point]) -> None:
    """Refuse a junction near a point of the change (not at it).

    GetItem( point, 0, SCH_JUNCTION_T ) finds a junction whose circle holds the point
    (HitTest, SCH_JUNCTION::getEffectiveShape): the diameter of the file, else the
    junction size of the project (the wire width of the default net class times 0, 1.7,
    4, 6, 9 or 12: junction_size_mult_list), and at least 1.7 times the wire width of its
    net class. A junction near a point inside the largest of these circles: the tool
    cannot decide.

    Raises:
        UnknownJunctionError: Such a junction.
    """
    widest = sheet.wire_widths[1]
    for point in dict.fromkeys(points):
        for other, junction_nodes in sheet.junction_nodes.items():
            if other == point:
                continue
            diameters = [iu(d.number(0, 0.0)) for n in junction_nodes if (d := n.first("diameter"))]
            radius = max([d // 2 + 1 for d in diameters] + [6 * widest, (17 * widest) // 20 + 1])
            dx, dy = other[0] - point[0], other[1] - point[1]
            if dx * dx + dy * dy <= radius * radius:
                raise UnknownJunctionError(
                    f"a junction at {point_text_iu(other)} is near the point "
                    f"{point_text_iu(point)} of the change: KiCad finds it there when its "
                    "circle holds the point, and the size of the circle comes from the "
                    "project settings and the net class."
                )


def _delete_sync(
    cancelled: threading.Event, path: Path, selectors: list[ItemSelector], kicad: str
) -> str:
    """The work of delete_schematic_items (blocks: run it off the event loop)."""
    found = _sheet_for_edit(path, kicad)
    if isinstance(found, str):
        return found
    project, screen, symbols = found
    version = screen.version
    root = screen.root
    content = root.source
    nodes: list[Node] = []
    for selector in selectors:
        node = _select(root, selector, symbols)
        if any(n is node for n in nodes):
            raise InputError(f"The item {_describe(node)} is in the list two times.")
        nodes.append(node)

    settings = schematic_settings(project)
    sheet = read_sheet(root, settings.wire_widths)
    points: list[Point] = []
    deleted_junctions: list[Point] = []
    removed: list[Node] = []
    symbol_indexes = []
    others: list[str] = []
    for node in nodes:
        head = node.head
        if head == "symbol":
            if len(placed_units(node)) > 1:
                raise InputError(
                    f"The symbol {_describe(node)} shows an other unit for each sheet path: "
                    "KiCad uses the pins of the unit of the sheet that the editor shows. "
                    "Delete it in KiCad."
                )
            index = symbol_index(root, node)
            symbol_indexes.append(index)
            points += sheet.symbols[index].points
            references = sorted({i.reference for i in symbols.get(node.start, [])})
            if len(references) > 1:
                others.append(", ".join(references))
            removed.append(node)
        elif head in ("wire", "bus"):
            line = next(ln for ln in sheet.lines if ln.node is node)
            points += [line.start, line.end]
            remove_line(sheet, line)
        elif head == "junction":
            point = node_point(node.first("at"))
            points.append(point)
            sheet.junctions.remove(point)
            deleted_junctions.append(point)
            # The node of this junction goes first (delete_junction takes the first).
            group = sheet.junction_nodes[point]
            group.remove(node)
            group.insert(0, node)
        elif head == "no_connect":
            point = node_point(node.first("at"))
            points.append(point)
            sheet.no_connects.remove(point)
            removed.append(node)
        else:
            point = node_point(node.first("at"))
            points.append(point)
            kind = "directive_label" if head == "netclass_flag" else head
            label = next(
                lb
                for lb in sheet.labels
                if lb.kind == kind and lb.position == point and lb.text == node.value(0, "")
            )
            sheet.labels.remove(label)
            removed.append(node)
        if head not in ("wire", "bus") and item_uuid(node) in sheet.groups:
            sheet.group_changes.append((sheet.groups[item_uuid(node)], item_uuid(node), False))
    for index in sorted(symbol_indexes, reverse=True):
        del sheet.symbols[index]
    _check_near_junctions(sheet, points)
    notes = delete_items(
        sheet,
        points,
        deleted_junctions,
        _junction_rules(version),
        is_bus_label,
        kicad_cli_version_sync,
    )
    # SCH_SCREEN::Remove: the definition in lib_symbols that no other symbol uses goes.
    deleted_symbols = [n for n in nodes if n.head == "symbol"]
    library = root.first("lib_symbols")
    kept = {
        definition_key(n) for n in placed_symbols(root) if not any(n is d for d in deleted_symbols)
    }
    gone = []
    for key in dict.fromkeys(definition_key(n) for n in deleted_symbols):
        if key in kept or library is None:
            continue
        for definition in library.children("symbol"):
            if definition.value(0, "") == key:
                removed.append(definition)
                gone.append(key)
    content = _apply_sheet(content, sheet, version, removed)
    library = parse(content).first("lib_symbols")
    if (
        library is not None
        and not library.children()
        and content[library.start : library.end] != "(lib_symbols)"
    ):
        content = content[: library.start] + "(lib_symbols)" + content[library.end :]
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, saved = write_with_warning(write_schematic, screen.file, content, screen.stamp)
    if open_error:
        return open_error
    answer = (
        f"✅ Deleted {len(nodes)} item{'s' if len(nodes) > 1 else ''} (as the Delete of the "
        "schematic editor of KiCad)\n\n"
    )
    answer += f"**File:** {screen.file}\n\n" + "".join(f"- {_describe(n)}\n" for n in nodes)
    answer += _junction_report(sheet)
    if gone:
        answer += (
            f"\n**lib_symbols:** no other symbol uses {', '.join(gone)}: the definition goes.\n"
        )
    for note in notes:
        answer += f"\n**Note:** {note}.\n"
    for group in others:
        answer += (
            f"\n**Note:** the deleted symbol had the references {group}: the sheet is used more "
            "than one time, and KiCad keeps one symbol for all of them.\n"
        )
    return answer + saved


def point_text_iu(point: Point) -> str:
    return f"({mm_text(point[0])}, {mm_text(point[1])})"


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def delete_schematic_items(file_path: str, items: list[ItemSelector]) -> str:
    """Delete items of one schematic sheet, as the Delete of the schematic editor of
    KiCad 10 does: placed symbols (also power symbols), wires, buses, junctions,
    no-connect flags and labels.

    Give each item by its UUID (list_schematic_items), or by its kind and position: a
    symbol by its reference (and its unit, when the sheet has more than one unit of the
    reference), a wire or a bus by its two ends, a junction or a no-connect flag by its
    point, a label by its point (and its text). The positions must be the exact
    positions of the file, in mm. The tool refuses an item that it cannot find, and a
    position that fits more than one item (the error lists them: give the UUID).

    As KiCad (SCH_EDIT_TOOL::DoDelete), the tool deletes the items, then at each
    connection point of a deleted item it deletes a junction that the point no longer
    needs (fewer than three wire directions); then two collinear wires that met at the
    junction merge into one wire (DeleteJunction). A deleted junction also merges the
    collinear wires there. The CleanUp of KiCad then runs at these points. The wires
    that went to a deleted symbol stay: their ends are then not connected (ERC). A
    merged wire keeps the UUID of one of the two wires: KiCad takes the one that is first
    in its R-tree, the tool the one that is first in the file (the output tells it).
    The definition of a deleted symbol in lib_symbols goes when no other symbol of the
    sheet uses it. A deleted item leaves its group (an empty group goes).

    A symbol in a sheet that the hierarchy uses more than one time is one item for all
    its references (U201 and U301): the tool deletes it for all of them (the output
    tells it). The tool refuses a symbol that shows an other unit in each sheet path,
    two wires of different strokes that merge, and a decision that depends on data that
    is not in the file (the error tells it). It refuses a file of KiCad 8 or 9; the
    installed KiCad must be KiCad 10.0. KiCad must not have the file open, and the tool
    refuses the write when the file changed after the tool read it.

    Args:
        file_path: The .kicad_sch file of the sheet.
        items: The items, for example [{"kind": "symbol", "reference": "R5"},
            {"kind": "wire", "start": [100.33, 50.8], "end": [110.49, 50.8]},
            {"uuid": "0f3c..."}].

    Returns:
        The deleted items, the removed junctions and the changed wires, the definitions
        that go from lib_symbols, and the notes.
    """
    if not items:
        return "❌ items is empty. Give the items to delete."
    path = Path(file_path)
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {file_path} does not exist or is not a .kicad_sch file."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "delete_schematic_items has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(_delete_sync, cancelled, path, items, kicad)
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except AmbiguousRootError as e:
        return f"❌ {e}. Give the root schematic of the project."
    except UnknownJunctionError as e:
        return f"❌ Cannot delete the items: {e}"
    except Exception as e:
        return error_answer(e, "Error")


# ---------------------------------------------------------------------------
# The move (move_schematic_items)
# ---------------------------------------------------------------------------


def _shifted(node: Node, dx: int, dy: int) -> str:
    """The text of an item with its (at ...) and the (at ...) of its fields moved by the
    delta (SCH_SYMBOL::Move and SCH_LABEL_BASE::Move move the fields too)."""
    ats = [node.first("at")] + [p.first("at") for p in node.children("property")]
    edits = []
    for at in ats:
        if at is None:
            continue
        x, y = node_point(at)
        rest = "".join(f" {a.text}" for a in at.atoms()[2:])
        edits.append((at.start, at.end, f"(at {mm_text(x + dx)} {mm_text(y + dy)}{rest})"))
    return edited(node, edits)


def _move_sync(
    cancelled: threading.Event,
    path: Path,
    selectors: list[ItemSelector],
    dx: int,
    dy: int,
    kicad: str,
) -> str:
    """The work of move_schematic_items (blocks: run it off the event loop)."""
    found = _sheet_for_edit(path, kicad)
    if isinstance(found, str):
        return found
    project, screen, symbols = found
    version = screen.version
    root = screen.root
    content = root.source
    nodes: list[Node] = []
    for selector in selectors:
        node = _select(root, selector, symbols)
        if any(n is node for n in nodes):
            raise InputError(f"The item {_describe(node)} is in the list two times.")
        nodes.append(node)
    settings = schematic_settings(project)
    sheet = read_sheet(root, settings.wire_widths)
    # The sheet with no moved item: recordRedundantJunctions (the selection is
    # STRUCT_DELETED for AnalyzePoint).
    without = read_sheet(root, settings.wire_widths)
    for index in sorted((symbol_index(root, n) for n in nodes if n.head == "symbol"), reverse=True):
        del without.symbols[index]
    for node in nodes:
        if node.head in ("wire", "bus"):
            without.lines = [ln for ln in without.lines if ln.node is not node]
        elif node.head == "junction":
            without.junctions.remove(node_point(node.first("at")))
        elif node.head == "no_connect":
            without.no_connects.remove(node_point(node.first("at")))
        elif node.head != "symbol":
            point = node_point(node.first("at"))
            without.labels = [
                lb
                for lb in without.labels
                if not (lb.position == point and lb.text == node.value(0, ""))
            ]
    moved_line_nodes = [n for n in nodes if n.head in ("wire", "bus")]
    moved_lines = [ln for ln in sheet.lines if any(ln.node is n for n in moved_line_nodes)]
    hidden = hidden_junctions(without, moved_lines, _junction_rules(version), is_bus_label)

    old_points: list[Point] = []
    new_points: list[Point] = []
    moved_symbols = []
    texts: dict[str, str] = {}  # the new text of a moved item by its UUID
    others: list[str] = []
    for node in nodes:
        head = node.head
        if head == "symbol":
            if len(placed_units(node)) > 1:
                raise InputError(
                    f"The symbol {_describe(node)} shows an other unit for each sheet path: "
                    "KiCad uses the pins of the unit of the sheet that the editor shows. "
                    "Move it in KiCad."
                )
            index = symbol_index(root, node)
            old = sheet.symbols[index]
            text = _shifted(node, dx, dy)
            definition = definitions(root).get(definition_key(node))
            new = junction_symbol(parse(text), definition)
            sheet.symbols[index] = new
            old_points += old.points
            new_points += new.points
            moved_symbols.append(new)
            texts[item_uuid(node)] = text
            references = sorted({i.reference for i in symbols.get(node.start, [])})
            if len(references) > 1:
                others.append(", ".join(references))
        elif head in ("wire", "bus"):
            line = next(ln for ln in sheet.lines if ln.node is node)
            old_points += [line.start, line.end]
            line.start = (line.start[0] + dx, line.start[1] + dy)
            line.end = (line.end[0] + dx, line.end[1] + dy)
            line.changed = True
            new_points += [line.start, line.end]
        else:
            point = node_point(node.first("at"))
            new = (point[0] + dx, point[1] + dy)
            old_points.append(point)
            new_points.append(new)
            if head == "junction":
                sheet.junctions[sheet.junctions.index(point)] = new
                group = sheet.junction_nodes[point]
                group.remove(node)
                if not group:
                    del sheet.junction_nodes[point]
                sheet.junction_nodes.setdefault(new, []).append(node)
            elif head == "no_connect":
                sheet.no_connects[sheet.no_connects.index(point)] = new
            else:
                label = next(
                    lb
                    for lb in sheet.labels
                    if lb.position == point and lb.text == node.value(0, "")
                )
                label.position = new
            texts[item_uuid(node)] = _shifted(node, dx, dy)
    _check_near_junctions(sheet, old_points + new_points)
    moves = finish_move(
        sheet,
        old_points,
        new_points,
        moved_symbols,
        moved_lines,
        hidden,
        _junction_rules(version),
        is_bus_label,
        kicad_cli_version_sync,
    )
    # A junction that migrateHiddenJunctions moves keeps its UUID: its new (at ...).
    for _old, new in moves:
        for junction in sheet.junction_nodes.get(new, []):
            if item_uuid(junction) not in texts:
                texts[item_uuid(junction)] = _shifted(
                    junction,
                    new[0] - node_point(junction.first("at"))[0],
                    new[1] - node_point(junction.first("at"))[1],
                )
    removed = {item_uuid(n) for n in sheet.removed_junctions}
    content = _apply_sheet(content, sheet, version)
    for uuid_text, text in texts.items():
        if uuid_text in removed:
            continue
        for node in parse(content).children():
            if item_uuid(node) == uuid_text and node.head != "wire" and node.head != "bus":
                content = (
                    content[: node.start] + _relayout(content, node, text) + content[node.end :]
                )
                break
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, saved = write_with_warning(write_schematic, screen.file, content, screen.stamp)
    if open_error:
        return open_error
    answer = (
        f"✅ Moved {len(nodes)} item{'s' if len(nodes) > 1 else ''} by "
        f"({mm_text(dx)}, {mm_text(dy)}) mm (as the move of the schematic editor of KiCad, "
        f"the key M)\n\n**File:** {screen.file}\n\n" + "".join(f"- {_describe(n)}\n" for n in nodes)
    )
    answer += _junction_report(sheet)
    for old, new in moves:
        answer += (
            f"\n**Note:** the junction at {point_text_iu(old)} moves to {point_text_iu(new)} "
            "with the end of its wire (migrateHiddenJunctions).\n"
        )
    for group in others:
        answer += (
            f"\n**Note:** the moved symbol has the references {group}: the sheet is used more "
            "than one time, and KiCad keeps one symbol for all of them.\n"
        )
    return answer + saved


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def move_schematic_items(
    file_path: str, items: list[ItemSelector], dx: float, dy: float
) -> str:
    """Move items of one schematic sheet by a delta, as the move of the schematic editor of
    KiCad 10 (the key M, not the drag G): placed symbols with their fields, wires, buses,
    junctions, no-connect flags and labels.

    Give each item by its UUID (list_schematic_items), or by its kind and position, as
    for delete_schematic_items. Each item moves as one piece: a wire moves with its two
    ends. Items that are not in the list do not move: a wire that went to a pin of a
    moved symbol stays where it is, thus it is then not connected there (the drag of
    KiCad, the key G, moves the wire ends; this tool does not drag).

    After the move, as KiCad (SCH_MOVE_TOOL::finalizeMoveOperation): a junction comes
    where an end point of a moved item was and three wire directions still meet there;
    a wire that holds two pins of a moved symbol loses the part between them; a junction
    at the end of a moved wire that is not needed there goes with the wire end when the
    new end needs one; a junction comes at each connection point of the moved items that
    needs one (also a pin or a wire end of the sheet on a moved wire); then the CleanUp
    of KiCad removes the junctions that are not needed and merges collinear wires that
    touch (also a moved wire with a wire that it touches now). The output tells each
    change. The UUIDs of the moved items stay. Move by a multiple of the connection grid
    (1.27 mm by default) to keep the pins and the wire ends on the grid.

    A symbol in a sheet that the hierarchy uses more than one time is one item for all
    its references: the tool moves it for all of them (the output tells it). The tool
    refuses a symbol that shows an other unit in each sheet path and a decision that
    depends on data that is not in the file. It refuses a file of KiCad 8 or 9; the
    installed KiCad must be KiCad 10.0. KiCad must not have the file open, and the tool
    refuses the write when the file changed after the tool read it.

    Args:
        file_path: The .kicad_sch file of the sheet.
        items: The items, as for delete_schematic_items.
        dx, dy: The delta in mm (the Y axis goes down on the sheet).

    Returns:
        The moved items, the junctions and the changed wires, and the notes.
    """
    if not items:
        return "❌ items is empty. Give the items to move."
    path = Path(file_path)
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {file_path} does not exist or is not a .kicad_sch file."
    try:
        delta = iu(dx), iu(dy)
    except InputError:
        return f"❌ The delta ({dx}, {dy}) is not a delta in mm."
    if delta == (0, 0):
        return "❌ The delta is (0, 0): nothing moves."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "move_schematic_items has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(_move_sync, cancelled, path, items, *delta, kicad)
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except AmbiguousRootError as e:
        return f"❌ {e}. Give the root schematic of the project."
    except UnknownJunctionError as e:
        return f"❌ Cannot move the items: {e}"
    except Exception as e:
        return error_answer(e, "Error")
