"""The properties of a label of a schematic sheet, as the Label Properties dialog of the
schematic editor of KiCad 10.0.8 sets them (DIALOG_LABEL_PROPERTIES::
TransferDataFromWindow): the text, the shape and the orientation, also "Auto-rotate on
placement" (SCH_EDIT_FRAME::AutoRotateItem), then the place of the fields
(SCH_LABEL_BASE::AutoplaceFields).

The rules of the model are in parsers/sch_labels.py. The length of the body of a global
label comes from the SVG of kicad-cli (utils/label_outline.py).
"""

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..errors import InputError
from ..parsers.bus_names import is_bus_label, unescape_string
from ..parsers.cross_references import (
    kiids_to_refs,
    refs_to_kiids,
    symbol_paths,
    symbol_references,
)
from ..parsers.sch_geometry import (
    Point,
    definition_key,
    definitions,
    iu,
    mm_text,
    node_point,
    placed_pins,
    placed_symbols,
    placed_units,
    placement,
    symbol_orientation,
)
from ..parsers.sch_instances import placed_instances
from ..parsers.sch_junctions import clean_up_points, read_sheet
from ..parsers.sch_labels import (
    SPIN_ANGLES,
    SPINS,
    FieldPlace,
    PointItem,
    UnknownLabelError,
    autoplace_fields,
    body_length,
    line_box_holds,
    line_spin,
    netclass_name,
    orientation_for_point,
    pin_spin,
    spin_horizontal_justify,
    spin_of,
    text_offset,
    text_pen_width,
)
from ..parsers.sexpr import Node, edited, parse, parse_maybe_absent_bool, quote
from ..server import mcp
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem, kicad_cli_version_sync
from ..utils.kicad_lock import write_schematic, write_with_warning
from ..utils.kicad_text import read_as_kicad
from ..utils.label_outline import LabelOutlineError, global_label_outline
from ..utils.sch_hierarchy import AmbiguousRootError
from ..utils.schematic_settings import default_line_width, schematic_settings, text_offset_ratio
from ..utils.tool_errors import error_answer
from .schematic_editor import _apply_sheet, _junction_report, _junction_rules, _relayout
from .schematic_items import ItemSelector, _describe, _select, _sheet_for_edit, item_uuid
from .symbol_orientation import symbol_index

Orientation = Literal["right", "up", "left", "down", "auto"]
Shape = Literal["input", "output", "bidirectional", "tri_state", "passive"]

_LABEL_HEADS = ("label", "global_label", "hierarchical_label")
_REFS_FIELD = "Intersheetrefs"


@dataclass
class _Effects:
    """The text attributes of an (effects ...) that the rules use."""

    height: int
    width: int
    thickness: int
    bold: bool
    horizontal: str  # "left", "right" or "center"
    vertical: str  # "top", "bottom" or "center"
    mirror: bool


# The text size of a field with no (effects ...): saveField writes no effects for a
# field with the default formatting and the size of 50 mils (DEFAULT_SIZE_TEXT).
_FIELD_SIZE = 12700


def _effects(node: Node, where: str) -> _Effects:
    effects = node.first("effects")
    if effects is None and node.head == "property":
        return _Effects(_FIELD_SIZE, _FIELD_SIZE, 0, False, "center", "center", False)
    font = effects.first("font") if effects is not None else None
    size = font.first("size") if font is not None else None
    if size is None:
        raise InputError(f"{where} has no (effects (font (size ...))): KiCad saves one.")
    thickness_node = font.first("thickness")
    bold_node = font.first("bold")
    bold = bold_node is not None and bold_node.value(0, "yes") != "no"
    justify = effects.first("justify")
    words = [atom.value for atom in justify.atoms()] if justify is not None else []
    return _Effects(
        height=iu(size.number(0)),
        width=iu(size.number(1)),
        thickness=iu(thickness_node.number(0)) if thickness_node is not None else 0,
        bold=bold,
        horizontal="left" if "left" in words else "right" if "right" in words else "center",
        vertical="top" if "top" in words else "bottom" if "bottom" in words else "center",
        mirror="mirror" in words,
    )


def _justify_edit(node: Node, horizontal: str, vertical: str, mirror: bool):
    """The edit of the (justify ...) of the (effects ...) of a node (EDA_TEXT::Format:
    no list when the two justifies are the center and the text is not mirrored)."""
    effects = node.first("effects")
    words = [w for w in (horizontal, vertical) if w != "center"] + (["mirror"] if mirror else [])
    text = f"(justify {' '.join(words)})" if words else ""
    if effects is None:
        # A field with no (effects ...): the justify is not the default any more, thus
        # saveField writes the effects of the field (EDA_TEXT::Format), after its flags.
        size = mm_text(_FIELD_SIZE)
        new = f" (effects (font (size {size} {size})) {text})"
        return (node.end - 1, node.end - 1, new) if text else None
    justify = effects.first("justify")
    if justify is not None:
        return (justify.start, justify.end, text)
    font = effects.first("font")
    return (font.end, font.end, f" {text}") if text else None


def _dialog_text(project: Path, kicad: str, current: str, given: str | None) -> str:
    """The text that the dialog saves: the text control shows UnescapeString and
    ConvertKIIDsToRefs of the text (or the given text), and OK saves EscapeString with
    CTX_NETNAME ("/" as "{slash}", no line breaks) and ConvertRefsToKIIDs.

    Raises:
        InputError: The text is empty ("Label can not be empty."), has a line break, or
            the tool cannot read the sheet hierarchy for a reference to an other symbol.
    """
    shown = unescape_string(current) if given is None else given
    if given is not None and ("\n" in given or "\r" in given):
        raise InputError(f"The text {given!r} has a line break: a KiCad label has one line.")
    needs_symbols = "${" in shown
    placed = []
    if needs_symbols:
        placed, _screens, problems = placed_instances(project, kicad, "gui")
        if problems:
            raise InputError(
                "The text of the label refers to a field of an other symbol, and the tool "
                "cannot read the full sheet hierarchy to find that symbol: " + "; ".join(problems)
            )
        if given is None:
            shown = kiids_to_refs(shown, symbol_references(placed))
    text = shown.replace("/", "{slash}").replace("\n", "").replace("\r", "")
    if needs_symbols:
        text = refs_to_kiids(text, symbol_paths(placed))
    if not text:
        raise InputError(
            "The text of the label is empty: KiCad refuses it (Label can not be empty)."
        )
    return text


def _point_items(root: Node, point: Point, project: Path, kicad: str) -> list[PointItem]:
    """The items at the point of a label that GetLabelOrientationForPoint uses: the lines
    (wires, buses and graphic lines), the pins of the symbols, and the bus entries."""
    settings = schematic_settings(project)
    items: list[PointItem] = []

    def line(start: Point, end: Point, widths: tuple[int, int], what: str) -> None:
        if line_box_holds(start, end, widths[0], point):
            found: bool | None = True
        elif line_box_holds(start, end, widths[1], point):
            found = None
        else:
            return
        spin = line_spin(start, end, point)
        items.append(PointItem(f"the {what} {_ends(start, end)}", frozenset({spin}), found))

    for head in ("wire", "bus"):
        for node in root.children(head):
            ends = _line_points(node)
            if ends is None:
                continue
            width = _stroke_width(node)
            if width > 0:
                widths = (width, width)
            else:
                widths = settings.bus_widths if head == "bus" else settings.wire_widths
            line(*ends, widths, head)
    graphic = default_line_width(project, kicad)
    for node in root.children("polyline"):
        ends = _line_points(node)
        if ends is None:
            continue  # A polyline with more points is a shape (SCH_SHAPE), not a line.
        width = _stroke_width(node) or graphic
        line(*ends, (width, width), "graphic line")
    for node in root.children("bus_entry"):
        at, size = node.first("at"), node.first("size")
        if at is None or size is None:
            continue
        x, y = node_point(at)
        end = (x + iu(size.number(0)), y + iu(size.number(1)))
        widest = max(settings.wire_widths[1], _stroke_width(node))
        if line_box_holds((x, y), end, widest, point):
            items.append(
                PointItem(
                    f"the bus entry at {_mm_point((x, y))} (its bus is data of the connections, "
                    "not of the file)",
                    frozenset(),
                    None,
                )
            )
    defs = definitions(root)
    sheet = read_sheet(root, settings.wire_widths)
    for symbol in placed_symbols(root):
        definition = defs.get(definition_key(symbol))
        if definition is None:
            continue
        orientation = symbol_orientation(placement(symbol))
        units = sorted(placed_units(symbol))
        spins_of_units = []
        for unit in units:
            spins = {
                pin_spin(int(lib_pin.angle or 0), orientation)
                for lib_pin, position in placed_pins(symbol, definition, {unit})
                if position == point
            }
            spins_of_units.append(spins)
        if not any(spins_of_units):
            continue
        reference = _reference(symbol)
        hidden = sheet.symbols[symbol_index(root, symbol)].hidden_outside
        found: bool | None = True
        what = f"a pin of {reference}"
        if not all(spins_of_units):
            found = None
            what = f"a pin of {reference} (only some units of the symbol have it)"
        elif point in hidden:
            found = None
            what = f"a hidden pin of {reference} outside the box of the symbol"
        items.append(PointItem(what, frozenset().union(*spins_of_units), found))
    return items


def _line_points(node: Node) -> tuple[Point, Point] | None:
    pts = node.first("pts")
    points = [node_point(xy) for xy in pts.children("xy")] if pts is not None else []
    return (points[0], points[1]) if len(points) == 2 else None


def _stroke_width(node: Node) -> int:
    stroke = node.first("stroke")
    width = stroke.first("width") if stroke is not None else None
    return iu(width.number(0)) if width is not None else 0


def _reference(symbol: Node) -> str:
    for prop in symbol.children("property"):
        if prop.value(0) == "Reference":
            return prop.value(1, "?")
    return "?"


def _mm_point(point: Point) -> str:
    return f"({mm_text(point[0])}, {mm_text(point[1])})"


def _ends(start: Point, end: Point) -> str:
    return f"{_mm_point(start)} to {_mm_point(end)}"


def _field_atoms(prop: Node) -> list:
    """The name and the text of a (property ...): parseSchField skips the token private."""
    atoms = prop.atoms()
    if atoms and not atoms[0].quoted and atoms[0].text == "private":
        atoms = atoms[1:]
    return atoms


def _field_name(prop: Node) -> str:
    """The name of a field of a label as parseSchField gives it: a name of the Netclass
    field in an other language is "Netclass" (SCH_FIELD::IsNetclassLabelFieldName).

    Raises:
        InputError: The name is empty: KiCad does not load the file.
    """
    atoms = _field_atoms(prop)
    name = atoms[0].value if atoms else ""
    if not name:
        raise InputError(
            "A field of the label has an empty name: KiCad cannot load the file (Empty "
            "property name)."
        )
    return netclass_name(name)


def _field_text(prop: Node) -> str:
    atoms = _field_atoms(prop)
    return atoms[1].value if len(atoms) > 1 else ""


def _fields(node: Node) -> list[Node]:
    """The fields of a label in the order of m_fields: the intersheet references field of
    a global label first (the constructor makes it), then the other fields of the file."""
    props = node.children("property")
    refs = [p for p in props if node.head == "global_label" and _field_name(p) == _REFS_FIELD]
    return refs[:1] + [p for p in props if p not in refs[:1]]


def _netclasses(fields: list[Node]) -> list[str]:
    """The texts of the Netclass fields (SCH_LABEL_BASE::HasConnectivityChanges)."""
    return [_field_text(p) for p in fields if _field_name(p) == "Netclass"]


def _field_edits(
    node: Node,
    node_text: str,
    label_text: str,
    spin: str,
    project: Path,
    project_text: str | None,
    version: int,
    fields: list[Node],
) -> list[tuple[int, int, str]]:
    """AutoplaceFields for a label: the edits of the (at ...) and the justify of each
    field. label_text is the text of the label item with its final text, shape and
    orientation (for the outline of a global label), node_text its final text."""
    where = f"the label {node.value(0, '')!r}"
    effects = _effects(node, where)
    margin = 2 * text_offset(effects.height, text_offset_ratio(project))
    pen = text_pen_width(effects.width, effects.height, effects.thickness, effects.bold)
    is_refs = [node.head == "global_label" and _field_name(p) == _REFS_FIELD for p in fields]
    length = 0
    if any(is_refs):
        if "${" in node_text:
            raise UnknownLabelError(
                "the text of the global label has a variable or a reference (${...}), and the "
                "place of its intersheet references field depends on the shown text: the tool "
                "measures the label in a sheet of its own, where KiCad cannot show that text."
            )
        try:
            outline = global_label_outline(label_text, project_text, version)
        except LabelOutlineError as e:
            raise UnknownLabelError(str(e)) from e
        length = body_length(outline, pen)
    heights = [
        (flag, _effects(p, f"the field {p.value(0)!r} of {where}").height)
        for p, flag in zip(fields, is_refs, strict=True)
    ]
    places = autoplace_fields(
        spin,
        node.head == "global_label",
        node_point(node.first("at")),
        effects.height,
        margin,
        pen,
        length,
        heights,
    )
    edits = []
    for prop, place in zip(fields, places, strict=True):
        edits += _place_edits(prop, place)
    return edits


def _place_edits(prop: Node, place: FieldPlace) -> list[tuple[int, int, str]]:
    at = prop.first("at")
    x, y = (mm_text(v) for v in place.position)
    edits = [(at.start, at.end, f"(at {x} {y} {place.angle})")]
    old = _effects(prop, f"the field {prop.value(0)!r}")
    justify = _justify_edit(prop, place.justify, old.vertical, old.mirror)
    if justify is not None:
        edits.append(justify)
    return edits


def _autoplaced(node: Node) -> bool:
    """(fields_autoplaced): the parser sets AUTOPLACE_AUTO."""
    flag = node.first("fields_autoplaced")
    return flag is not None and parse_maybe_absent_bool(flag, "fields_autoplaced")


def _cleaned_fields(node: Node) -> tuple[list[Node], list[tuple[int, int, str]], list[str]]:
    """The fields that OK keeps (TransferDataFromWindow): from the last field to the
    first, an empty Netclass field goes when the label has more than one Netclass field.
    A field with no name cannot be in a file that KiCad loads (_field_name). The save
    writes the name that the parser gave: "Netclass" for a name of the Netclass field in
    an other language. Returns the fields, the edits and the notes."""
    kept = _fields(node)
    edits = []
    notes = []
    for index in reversed(range(len(kept))):
        prop = kept[index]
        name, text = _field_name(prop), _field_text(prop)
        netclass = sum(1 for p in kept if _field_name(p) == "Netclass")
        if name == "Netclass" and not text and netclass > 1:
            del kept[index]
            edits.append((prop.start, prop.end, ""))
            notes.append("an empty Netclass field goes (the label has an other one)")
    for prop in kept:
        atom = _field_atoms(prop)[0]
        if atom.value != _field_name(prop):
            edits.append((atom.start, atom.end, quote(_field_name(prop))))
            notes.append(f"the field {atom.value!r} gets the name 'Netclass' (the parser of KiCad)")
    return kept, edits, notes


def _shape_differences(
    root: Node, node: Node, text: str, shape: str | None, key: str, project: Path, kicad: str
) -> list[str]:
    """SCH_LABEL_BASE::SetLabelShape of a hierarchical label (SetShape at each OK): the
    other hierarchical labels of the screen with the text, and the sheet pins with the
    text in each sheet that uses the screen, that have an other shape."""
    found = []
    for other in root.children("hierarchical_label"):
        other_shape = other.first("shape")
        if other.start != node.start and other.value(0, "") == text:
            if (other_shape.value(0) if other_shape is not None else None) != shape:
                found.append(_describe(other))
    _placed, screens, _problems = placed_instances(project, kicad, "gui")
    for parent in screens.values():
        for item in parent.sheets:
            if item.screen is None or item.screen.key != key or item.node is None:
                continue
            for pin in item.node.children("pin"):
                if pin.value(0, "") == text and pin.value(1) != shape:
                    found.append(f"the sheet pin {text!r} ({pin.value(1)}) of {parent.file.name}")
    return found


def _set_label_sync(
    cancelled: threading.Event,
    path: Path,
    selector: ItemSelector,
    text: str | None,
    shape: str | None,
    orientation: str | None,
    kicad: str,
) -> str:
    """The work of set_label_properties (blocks: run it off the event loop)."""
    found = _sheet_for_edit(path, kicad)
    if isinstance(found, str):
        return found
    project, screen, symbols = found
    root = screen.root
    content = root.source
    version = screen.version
    node = _select(root, selector, symbols)
    head = node.head
    where = _describe(node)
    if head not in _LABEL_HEADS:
        raise InputError(
            f"{where} is not a label: the tool changes a label, a global label or a "
            "hierarchical label (not a directive label)."
        )
    if head == "global_label" and not any(
        _field_name(p) == _REFS_FIELD for p in node.children("property")
    ):
        raise InputError(
            f"{where} has no field {_REFS_FIELD}: KiCad 10 saves this field with each "
            "global label. Save the sheet in KiCad first."
        )
    project_text = read_as_kicad(project) if project.is_file() else None
    old_text = node.value(0, "")
    new_text = _dialog_text(project, kicad, old_text, text)
    shape_node = node.first("shape")
    old_shape = shape_node.value(0) if shape_node is not None else None
    if shape is not None and head == "label":
        raise InputError("A label (a net label) has no shape: give no shape.")
    if shape is not None and shape_node is None:
        raise InputError(f"{where} has no (shape ...): KiCad saves one. Save the sheet in KiCad.")
    if shape is not None and head == "hierarchical_label" and shape != old_shape:
        raise InputError(
            "The tool does not change the shape of a hierarchical label: KiCad also changes "
            "the other hierarchical labels with this text and the sheet pins in the parent "
            "sheets (other files). Change it in KiCad."
        )
    new_shape = old_shape if shape is None else shape
    if head == "hierarchical_label":
        differences = _shape_differences(
            root, node, new_text, new_shape, screen.key, project, kicad
        )
        if differences:
            raise InputError(
                f"At each OK, KiCad gives the shape {new_shape} of the hierarchical label to "
                f"the other hierarchical labels with the text {new_text!r} and to the sheet "
                f"pins with that text in the parent sheets (SetLabelShape): "
                f"{'; '.join(differences)} have an other shape. The tool does not change "
                "them (also other files). Give them the same shape in KiCad first."
            )
    at = node.first("at")
    point = node_point(at)
    label_effects = _effects(node, where)
    old_spin = spin_of(at.number(2, 0) or 0, label_effects.horizontal)
    new_spin = old_spin
    others: list[Node] = []
    if orientation == "auto":
        if head == "label":
            raise InputError(
                'The orientation "auto" is for a global or a hierarchical label: the dialog '
                "of a label (a net label) has no Auto-rotate."
            )
        new_spin = orientation_for_point(old_spin, _point_items(root, point, project, kicad))
        if new_spin != old_spin:
            others = [
                n
                for n in root.children("global_label")
                if n.start != node.start and n.value(0, "") == new_text
            ]
    elif orientation is not None:
        new_spin = orientation
    edits: list[tuple[int, int, str]] = []
    notes: list[str] = []
    if new_text != old_text:
        atom = node.atoms()[0]
        edits.append((atom.start, atom.end, quote(new_text)))
    if new_shape != old_shape:
        edits.append((shape_node.start, shape_node.end, f"(shape {new_shape})"))
    if new_spin != old_spin:
        x, y = (a.text for a in at.atoms()[:2])
        edits.append((at.start, at.end, f"(at {x} {y} {SPIN_ANGLES[new_spin]})"))
        vertical = "bottom" if head == "label" else "center"
        justify = _justify_edit(
            node, spin_horizontal_justify(new_spin), vertical, label_effects.mirror
        )
        if justify is not None:
            edits.append(justify)
    old_netclasses = _netclasses(_fields(node))
    kept, cleanup, cleanup_notes = _cleaned_fields(node)
    notes += cleanup_notes
    label_edits = list(edits)
    edits += cleanup
    placed = _autoplaced(node) and bool(kept)
    if placed:
        label_text = edited(node, label_edits)
        edits += _field_edits(
            node, new_text, label_text, new_spin, project, project_text, version, kept
        )
    texts = {item_uuid(node): edited(node, edits)}
    for other in others:
        other_edits = []
        flag = other.first("fields_autoplaced")
        if flag is None:
            other_at = other.first("at")
            other_edits.append((other_at.end, other_at.end, " (fields_autoplaced yes)"))
        elif not _autoplaced(other):
            other_edits.append((flag.start, flag.end, "(fields_autoplaced yes)"))
        other_spin = spin_of(
            other.first("at").number(2, 0) or 0, _effects(other, _describe(other)).horizontal
        )
        other_text = other.source[other.start : other.end]
        other_edits += _field_edits(
            other,
            other.value(0, ""),
            other_text,
            other_spin,
            project,
            project_text,
            version,
            _fields(other),
        )
        texts[item_uuid(other)] = edited(other, other_edits)
    # SCH_COMMIT::Push: a new shown text or new Netclass fields change the connections
    # (HasConnectivityChanges), thus the commit runs the CleanUp of the screen.
    settings = schematic_settings(project)
    sheet = read_sheet(root, settings.wire_widths)
    sheet.bus_widths = settings.bus_widths
    if new_text != old_text or _netclasses(kept) != old_netclasses:
        for label in sheet.labels:
            if label.kind == head and label.position == point and label.text == old_text:
                label.text = new_text
                break
        clean_up_points(
            sheet, [point], _junction_rules(version), is_bus_label, kicad_cli_version_sync
        )
    new_content = _apply_sheet(content, sheet, version)
    for uuid_text, text_of_item in texts.items():
        for item in parse(new_content).children():
            if item.head in _LABEL_HEADS and item_uuid(item) == uuid_text:
                new_content = (
                    new_content[: item.start]
                    + _relayout(new_content, item, text_of_item)
                    + new_content[item.end :]
                )
                break
    if new_content == content:
        return f"✅ No change: {where} has these properties already."
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, saved = write_with_warning(write_schematic, screen.file, new_content, screen.stamp)
    if open_error:
        return open_error
    answer = f"✅ Set the properties of {where} (as the Label Properties dialog of KiCad)\n\n"
    answer += f"**File:** {screen.file}\n\n"
    if new_text != old_text:
        answer += f"- Text: {old_text!r} -> {new_text!r} (the text of the file)\n"
    if new_shape != old_shape:
        answer += f"- Shape: {old_shape} -> {new_shape}\n"
    if new_spin != old_spin:
        how = " (Auto-rotate: the items at the point)" if orientation == "auto" else ""
        answer += f"- Orientation: {old_spin} -> {new_spin}{how}\n"
    elif orientation == "auto":
        answer += f"- Orientation: {old_spin} (Auto-rotate gives no change)\n"
    if placed:
        answer += "- The fields are autoplaced (fields_autoplaced): KiCad places them again.\n"
    for other in others:
        answer += (
            f"- {_describe(other)}: an other global label with the same text; KiCad places its "
            "fields again (AutoRotateItem).\n"
        )
    for note in notes:
        answer += f"- Note: {note}.\n"
    answer += _junction_report(sheet)
    return answer + saved


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def set_label_properties(
    file_path: str,
    label: ItemSelector,
    text: str | None = None,
    shape: Shape | None = None,
    orientation: Orientation | None = None,
) -> str:
    """Set the text, the shape or the orientation of a label of one schematic sheet, as the
    Label Properties dialog of the schematic editor of KiCad 10 (key E, then OK).

    Give the label by its UUID (list_schematic_items), or by its kind ("label",
    "global_label" or "hierarchical_label") and its point, as for move_schematic_items.
    An argument that is not given keeps the value of the label.

    To move a global label to an other pin (for example a swap of two pins), first move
    it with move_schematic_items: the move does not turn a label (KiCad does not save
    the flag "Auto-rotate on placement", thus it is off after the load). Then give
    orientation "auto" here.

    The dialog, as KiCad 10.0.8 (DIALOG_LABEL_PROPERTIES::TransferDataFromWindow):
    - The text: "/" goes into the file as "{slash}", and a reference to a field of an
      other symbol ("${R1:VALUE}") as the KIID path of that symbol. KiCad shows the given
      text. An empty text and a line break are refused. With no text, the dialog saves
      the text of the label again: an escape other than "{slash}" (for example
      "{colon}") becomes the character.
    - The shape of a global label: input, output, bidirectional, tri_state, passive. A
      label (a net label) has no shape. The tool does not change the shape of a
      hierarchical label (KiCad also changes the sheet pins in the parent sheets).
    - The orientation: "right", "up", "left" or "down" is the direction of the text
      from the point of the label. "auto" is "Auto-rotate on placement" (global and
      hierarchical labels only): the orientation that the item at the point of the
      label gives (SCH_SCREEN::GetLabelOrientationForPoint): a pin of a symbol gives
      the direction away from the body (with the rotation and the mirror of the symbol),
      a wire, a bus or a graphic line gives its direction. With no such item, the label
      keeps its orientation. When the orientation changes, each other global label of
      the sheet with the same text gets its fields placed again (KiCad does this too).
    - Fields: an empty Netclass field goes when the label has more than one, and the
      Netclass field gets the name "Netclass" (KiCad reads its name in each language so).
      When the fields of the label are autoplaced (fields_autoplaced, the state of each
      label that the user draws), KiCad places them again
      (SCH_LABEL_BASE::AutoplaceFields). The intersheet references field of a global
      label goes after the end of the label body: the tool measures the body in the
      SVG of kicad-cli.
    - A new text or new Netclass fields change the connections: KiCad then runs its
      CleanUp at the point of the label (a junction that is not needed goes, collinear
      wires merge). The output tells each change of the wires and the junctions.

    The tool refuses a directive label, a hierarchical label when an other hierarchical
    label with its text or a sheet pin with its text in a parent sheet has an other shape
    (at each OK, KiCad gives them the shape of the label: SetLabelShape), a decision that depends on data that is not in
    the file (two items at the point that give different orientations: KiCad takes the
    last in the order of its R-tree; a bus entry at the point; a pen width of a net
    class), and the place of the intersheet references field of a global label with a
    variable in its text (${...}). It refuses a file of KiCad 8 or 9; the installed
    KiCad must be KiCad 10.0. KiCad must not have the file open, and the tool refuses
    the write when the file changed after the tool read it.

    Args:
        file_path: The .kicad_sch file of the sheet.
        label: The label, as an item of move_schematic_items.
        text: The new text of the label (as typed in the dialog). Not given: the text of
            the label (an empty text is refused).
        shape: The new shape of a global label. Not given: no change.
        orientation: "right", "up", "left", "down" or "auto". Not given: no change.

    Returns:
        The changes of the label and of the other labels, and the notes.
    """
    path = Path(file_path)
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {file_path} does not exist or is not a .kicad_sch file."
    if orientation is not None and orientation != "auto" and orientation not in SPINS:
        return f"❌ The orientation {orientation!r} is not right, up, left, down or auto."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "set_label_properties has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(
            _set_label_sync, cancelled, path, label, text, shape, orientation, kicad
        )
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except AmbiguousRootError as e:
        return f"❌ {e}. Give the root schematic of the project."
    except UnknownLabelError as e:
        return f"❌ Cannot set the properties of the label: {e}"
    except Exception as e:
        return error_answer(e, "Error")
