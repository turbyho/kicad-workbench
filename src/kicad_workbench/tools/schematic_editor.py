"""Schematic editing tools for KiCad Workbench."""

import asyncio
import dataclasses
import itertools
import math
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path

from ..errors import InputError
from ..parsers.bus_names import is_bus_label
from ..parsers.cross_references import cross_references, refs_to_kiids, symbol_paths
from ..parsers.kicad_fields import rules_for_version
from ..parsers.kicad_versions import (
    KICAD8,
    RELEASES,
    SCHEMATIC_FIELD_FLAGS,
    KicadFileError,
    is_release_schematic,
    kicad_release,
    release_of_schematic,
    release_of_symbol_library,
)
from ..parsers.lib_symbols import (
    LibraryPin,
    PlacedField,
    flatten,
    library_pins,
    placed_fields,
    symbol_pins,
    unit_count,
)
from ..parsers.sch_geometry import (
    SYM_MIRROR_X,
    SYM_MIRROR_Y,
    SYM_ORIENT_0,
    SYM_ORIENT_90,
    SYM_ORIENT_180,
    SYM_ORIENT_270,
    ConnectionPoints,
    Placement,
    Point,
    align,
    definition_key,
    definitions,
    iu,
    on_grid,
    on_segment,
    placed_pins,
    placed_symbols,
    placement,
    saved_orientation,
    symbol_orientation,
    symbol_unit,
    to_mm,
)
from ..parsers.sch_instances import placed_instances
from ..parsers.sch_junctions import (
    Line,
    Sheet,
    UnknownJunctionError,
    finish_wire,
    junction_symbol,
    place_symbol,
    read_sheet,
)
from ..parsers.sexpr import (
    Node,
    edited,
    indent,
    kicad_layout,
    parse,
    property_atoms,
    property_field,
    quote,
)
from ..parsers.sheet_list import kiid, kiid_path
from ..server import mcp
from ..utils import file_versions
from ..utils.counts import count_of
from ..utils.file_stamp import FileStamp, read_for_write_stamped
from ..utils.file_versions import (
    FileVersionError,
    record_library_warnings,
    with_library_versions,
    with_schematic_versions,
)
from ..utils.kicad_cli import installed_kicad_problem, kicad_cli_version_sync
from ..utils.kicad_lock import writable_schematic_version, write_schematic, write_with_warning
from ..utils.kicad_project import (
    PRO_SUFFIX,
)
from ..utils.library_lookup import LibraryLookupError, find_library_symbol
from ..utils.library_saved import SavedLibraryError, SymbolLibraryError, schematic_chain
from ..utils.sch_hierarchy import (
    AmbiguousRootError,
    SheetPath,
    schematic_project_file,
    sheet_paths,
)
from ..utils.schematic_settings import (
    SchematicSettings,
    Severity,
    default_text_size,
    off_grid_severity,
    schematic_settings,
)
from ..utils.tool_errors import error_answer


def _get_date_string() -> str:
    """Get current date in ISO format."""
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d")


def _child_symbol(parent: Node, name: str) -> Node | None:
    """Return the (symbol "<name>" ...) list in a list, or None."""
    for node in parent.children("symbol"):
        if node.value(0) == name:
            return node
    return None


# The items that SCH_IO_KICAD_SEXPR::Format writes before (lib_symbols ...), in
# this order (KiCad 8, 9 and 10).
_HEADER_HEADS = ("version", "generator", "generator_version", "uuid", "paper", "title_block")


def _insert_symbol_into_lib_symbols(content: str, symbol_text: str, version: int) -> str:
    """Insert a symbol definition into the lib_symbols section of a schematic.

    KiCad writes the section in each file, also when it is empty, after the
    header items (_HEADER_HEADS; SCH_IO_KICAD_SEXPR::Format): each symbol on
    its own lines, and the ")" of a section with symbols on its own line. A file
    with no section gets it after the header items at the start of the file.
    The parser of KiCad reads the section at each place. The caller has checked
    the head "kicad_sch" (writable_schematic_version).

    In a file of KiCad 10 the symbol goes to its place in the order of the names:
    SCH_IO_KICAD_SEXPR::Format of KiCad 10.0.8 saves the section from the map of the
    library symbols by name (SCH_SCREEN::GetLibSymbols). A file of KiCad 8 or 9 gets it
    at the end of the section, as before (no check of the save of these releases).
    """
    root = parse(content)
    section = root.first("lib_symbols")
    if section is not None:
        symbols = section.children()
        name = parse(symbol_text).value(0, "")
        after = next((s for s in symbols if s.value(0, "") > name), None)
        if after is not None and release_of_schematic(version).series >= 10:
            line_start = content.rfind("\n", 0, after.start) + 1
            return content[:line_start] + symbol_text + "\n" + content[line_start:]
        if symbols:
            last = symbols[-1].end
            return content[:last] + "\n" + symbol_text + content[last:]
        # "(lib_symbols)": the ")" goes on its own line, with the indent of the section.
        line_start = content.rfind("\n", 0, section.start) + 1
        lead = content[line_start : section.start]
        lead = lead if not lead.strip() else ""
        head_end = section.items[0].end
        return content[:head_end] + "\n" + symbol_text + "\n" + lead + content[section.end - 1 :]
    position = root.items[0].end
    for item in root.items[1:]:
        if not isinstance(item, Node) or item.head not in _HEADER_HEADS:
            break
        position = item.end
    section_text = f"\n\t(lib_symbols\n{symbol_text}\n\t)"
    return content[:position] + section_text + content[position:]


# ---------------------------------------------------------------------------
# Pin anchor geometry (for label placement)
# ---------------------------------------------------------------------------


def _lib_symbols_block(content: str) -> str:
    """Text of the (lib_symbols ...) section, or ''."""
    node = parse(content).first("lib_symbols")
    return content[node.start : node.end] if node else ""


def _symbol_def_block(lib_block: str, lib_id: str) -> str | None:
    """Text of the (symbol "<lib_id>" ...) definition in a lib_symbols section, or None."""
    if not lib_block:
        return None
    node = _child_symbol(parse(lib_block), lib_id)
    return lib_block[node.start : node.end] if node else None


# SPIN_STYLE of KiCad 10.0.6 (sch_label.h) and the angle that the saver writes for each
# (SCH_IO_KICAD_SEXPR::saveText).
_SPIN_LEFT, _SPIN_UP, _SPIN_RIGHT, _SPIN_BOTTOM = 0, 1, 2, 3
_SPIN_ANGLES = {_SPIN_RIGHT: 0, _SPIN_UP: 90, _SPIN_LEFT: 180, _SPIN_BOTTOM: 270}
# orientLabel: the spin of the orientation of the library pin (the angle of its (at ...)).
_PIN_SPINS = {0: _SPIN_LEFT, 90: _SPIN_BOTTOM, 270: _SPIN_UP, 180: _SPIN_RIGHT}
_ROTATE_CCW = {
    _SPIN_LEFT: _SPIN_BOTTOM,
    _SPIN_BOTTOM: _SPIN_RIGHT,
    _SPIN_RIGHT: _SPIN_UP,
    _SPIN_UP: _SPIN_LEFT,
}
_MIRROR_X = {_SPIN_UP: _SPIN_BOTTOM, _SPIN_BOTTOM: _SPIN_UP}
_MIRROR_Y = {_SPIN_LEFT: _SPIN_RIGHT, _SPIN_RIGHT: _SPIN_LEFT}
# orientLabel: (the number of CCW rotations, mirror X, mirror Y) of each orientation of
# GetOrientation. An other orientation (SYM_NORMAL) has no change.
_LABEL_ORIENTS = {
    SYM_ORIENT_0: (0, False, False),
    SYM_ORIENT_90: (1, False, False),
    SYM_ORIENT_180: (2, False, False),
    SYM_ORIENT_270: (3, False, False),
    SYM_MIRROR_X + SYM_ORIENT_0: (0, True, False),
    SYM_MIRROR_X + SYM_ORIENT_90: (1, True, False),
    SYM_MIRROR_Y: (0, False, True),
    SYM_MIRROR_X + SYM_ORIENT_270: (3, True, False),
    SYM_MIRROR_Y + SYM_ORIENT_0: (0, False, True),
    SYM_MIRROR_Y + SYM_ORIENT_90: (1, False, True),
    SYM_MIRROR_Y + SYM_ORIENT_180: (2, False, True),
    SYM_MIRROR_Y + SYM_ORIENT_270: (3, False, True),
}


def pin_label_angle(pin: LibraryPin, where: Placement) -> int:
    """Return the angle of a label on a pin of a placed symbol, as KiCad 10.0.6 orients a
    label that it adds on a pin (orientLabel of eeschema/tools/backannotate.cpp, "Update
    Schematic from PCB").

    The spin comes from the orientation of the library pin: a pin that goes to the right
    from its connection point (PIN_RIGHT) gets a label to the left, thus away from the
    body. Then the spin turns with the orientation of the symbol
    (sch_geometry.symbol_orientation): CCW rotations, then the mirror around X, then
    around Y.

    KiCad uses orientLabel for the local labels of the back annotation. The tools use
    it for the global and the hierarchical labels too: their spin styles have the same
    angles (SCH_GLOBALLABEL::SetSpinStyle and SCH_HIERLABEL::SetSpinStyle call
    SCH_LABEL_BASE::SetSpinStyle, and SCH_IO_KICAD_SEXPR::saveText writes the angle of
    the spin style of each label).

    Raises:
        InputError: The pin has no angle, or its angle is not 0, 90, 180 or 270: the
            parser of KiCad refuses the file (parseSymbolPin).
    """
    if pin.angle not in _PIN_SPINS:
        angle = "no angle" if pin.angle is None else f"the angle {pin.angle}"
        raise InputError(f"pin {pin.number!r} has {angle}, not 0, 90, 180 or 270")
    spin = _PIN_SPINS[pin.angle]
    # GetOrientation gives a value of _LABEL_ORIENTS for each transform of the parser
    # (symbol_orientation); SYM_NORMAL would be a defect of the port.
    rotations, mirror_x, mirror_y = _LABEL_ORIENTS[symbol_orientation(where)]
    for _ in range(rotations):
        spin = _ROTATE_CCW[spin]
    if mirror_x:
        spin = _MIRROR_X.get(spin, spin)
    if mirror_y:
        spin = _MIRROR_Y.get(spin, spin)
    return _SPIN_ANGLES[spin]


def _pin_anchor(content: str, reference: str, pin: str) -> tuple[Point, int] | None:
    """Return the position (IU) of a pin of a placed symbol, and the angle of a label on it.

    The symbols are the symbols with this Reference field: each unit of a
    part is a symbol of its own. The pin is the first pin with the number in
    the unit and the body style of a symbol, with its rotation and mirror
    (sch_geometry). The angle is the angle of KiCad for a label on the pin
    (pin_label_angle). None: no symbol has the pin, or the definition is not in
    lib_symbols.
    """
    root = parse(content)
    defs = definitions(root)
    for symbol in placed_symbols(root):
        fields = dict(
            field for prop in symbol.children("property") if (field := property_field(prop))
        )
        definition = defs.get(definition_key(symbol))
        if fields.get("Reference") != reference or definition is None:
            continue
        where = placement(symbol)
        for lib_pin, (x, y) in placed_pins(symbol, definition, {symbol_unit(symbol)}):
            if lib_pin.number != pin:
                continue
            return (x, y), pin_label_angle(lib_pin, where)
    return None


def _append_top_level(content: str, entry: str) -> str:
    """Add items at the end of the root list (kicad_sch), before its ")".

    The parser gives the ")" of the root list: a text after it (a comment) stays
    after it.
    """
    end = parse(content).end - 1
    return content[:end] + entry + "\n" + content[end:]


# The save order of the items of a sheet of KiCad 10: SCH_IO_KICAD_SEXPR::Format of
# KiCad 10.0.8 saves them in a multiset by the type (the order of KICAD_T in
# include/core/typeinfo.h), then by the UUID (KIID operator<). The heads of the items in
# the file, for each type in that order. A top-level polyline with 2 points is a
# SCH_LINE (a graphic line), with more points a SCH_SHAPE ("polyline+",
# SCH_IO_KICAD_SEXPR_PARSER::ParseSchematic). KiCad 8.0.9 and 9.0.9 have an other order
# of the types (typeinfo.h), and their kicad-cli cannot save a schematic again ("sch
# upgrade" is from KiCad 10): the rule is only for a file of KiCad 10 and later, which
# spike/kicad-versions/save_order_check.py compares with the save of KiCad. Series 11
# has the order of 10 (step 4 of "KiCad series: plan" waits).
_SAVE_ORDER = {
    head: rank
    for rank, heads in enumerate(
        (
            ("arc", "circle", "rectangle", "bezier", "polyline+"),  # SCH_SHAPE_T
            ("text",),  # SCH_TEXT_T
            ("text_box",),  # SCH_TEXTBOX_T
            ("junction",),  # SCH_JUNCTION_T
            ("no_connect",),  # SCH_NO_CONNECT_T
            ("bus_entry",),  # SCH_BUS_WIRE_ENTRY_T
            ("wire", "bus", "polyline"),  # SCH_LINE_T
            ("image",),  # SCH_BITMAP_T
            ("table",),  # SCH_TABLE_T
            ("label",),  # SCH_LABEL_T
            ("global_label",),  # SCH_GLOBAL_LABEL_T
            ("hierarchical_label",),  # SCH_HIER_LABEL_T
            ("rule_area",),  # SCH_RULE_AREA_T
            ("netclass_flag",),  # SCH_DIRECTIVE_LABEL_T
            ("symbol",),  # SCH_SYMBOL_T
            ("group",),  # SCH_GROUP_T
            ("sheet",),  # SCH_SHEET_T
        )
    )
    for head in heads
}


# The lists that SCH_IO_KICAD_SEXPR::Format saves after the items of a sheet.
_AFTER_ITEMS = ("sheet_instances", "symbol_instances", "embedded_fonts", "embedded_files")


def _save_rank(node: Node) -> int | None:
    """The rank of a top-level item in the save order (_SAVE_ORDER), or None for a
    header or trailer item (version, lib_symbols, sheet_instances, embedded_fonts and
    the others)."""
    head = node.head
    if head == "polyline":
        pts = node.first("pts")
        if pts is not None and len(pts.children("xy")) > 2:
            head = "polyline+"
    return _SAVE_ORDER.get(head)


def _insert_in_save_order(content: str, item: str, version: int) -> str:
    """Insert a new top-level item (item: its text, any layout) in the layout of KiCad
    (sexpr.kicad_layout) at its place in the save order of KiCad 10 (_SAVE_ORDER, then
    the UUID): a save in KiCad then keeps the item as it is. The other items stay where
    they are. In a file of KiCad 8 or 9 the item goes at the end of the sheet, as
    before (no check of the save order of these releases, see _SAVE_ORDER).

    The item goes before the first item that KiCad saves after it, else after the last
    item of the sheet, else before the first list that KiCad saves after the items
    (_AFTER_ITEMS: sheet_instances, embedded_fonts and the others), else at the end of
    the root list.
    """
    node = parse(item)
    entry = kicad_layout(item, 1)
    uuid_node = node.first("uuid")
    item_uuid = uuid_node.value(0, "") if uuid_node is not None else ""
    if release_of_schematic(version).series < 10:
        return _append_top_level(content, entry)
    root = parse(content)
    rank = _save_rank(node)
    last = None
    for node in root.children():
        node_rank = _save_rank(node)
        if node_rank is None:
            continue
        uuid_node = node.first("uuid")
        node_uuid = uuid_node.value(0, "") if uuid_node is not None else ""
        if node_rank > rank or (node_rank == rank and node_uuid > item_uuid):
            start = content.rfind("\n", 0, node.start) + 1
            return content[:start] + entry + content[start:]
        last = node
    if last is None:
        after = next((n for n in root.children() if n.head in _AFTER_ITEMS), None)
        # Before that list, else before the ")" of the root list, on a line of its own.
        start = after.start if after is not None else root.end - 1
        line_start = content.rfind("\n", 0, start) + 1
        if content[line_start:start].strip():
            return content[:start] + "\n" + entry + content[start:]
        return content[:line_start] + entry + content[line_start:]
    end = content.find("\n", last.end)
    end = len(content) if end < 0 else end + 1
    return content[:end] + entry + content[end:]


def _relayout(content: str, node: Node, text: str) -> str:
    """The text of a changed list of the file (text: any layout) in the layout of
    KiCad at the place of node: the indent of the line of the node."""
    line_start = content.rfind("\n", 0, node.start) + 1
    before = content[line_start : node.start]
    depth = len(before) - len(before.lstrip("\t"))
    return kicad_layout(text, depth).lstrip("\t").rstrip("\n")


_LABEL_SHAPES = ("input", "output", "bidirectional", "tri_state", "passive")

# SCH_LABEL_BASE::SetSpinStyle (KiCad 8, 9 and 10): the text of a label goes away from
# its point, to the right (0), up (90), to the left (180) or down (270); KiCad keeps the
# text upright. Thus the horizontal justify is "left" at 0 and 90 and "right" at 180 and
# 270. The vertical justify of a local label is "bottom" (the text is on the wire); a
# global or a hierarchical label has the center (SCH_GLOBALLABEL::SetSpinStyle,
# SCH_HIERLABEL::SetSpinStyle), which EDA_TEXT::Format does not write. The saver writes
# the angle of the spin style (SCH_IO_KICAD_SEXPR::saveText), and the parser reads only
# 0, 90, 180 and 270.
LABEL_ANGLES = (0, 90, 180, 270)


def label_justify(kind: str, angle: int) -> str:
    """The text of (justify ...) that KiCad writes for a label at an angle.

    Raises:
        InputError: The kind is not a label, or the angle is not 0, 90, 180 or 270.
    """
    if kind not in ("label", "global_label", "hierarchical_label") or angle not in LABEL_ANGLES:
        raise InputError(f"KiCad writes no {kind} at the angle {angle}.")
    horizontal = "left" if angle in (0, 90) else "right"
    return f"{horizontal} bottom" if kind == "label" else horizontal


def _project_files(path: Path) -> list[Path]:
    """Return the project file of a schematic, or the project files of all its root
    schematics when the schematic is in more than one project (AmbiguousRootError)."""
    try:
        return [schematic_project_file(path)]
    except AmbiguousRootError as e:
        return [root.with_suffix(PRO_SUFFIX) for root in e.roots]


def _one_value(path: Path, values: list[str], what: str) -> str:
    """Return the value that each project of the schematic gives, or raise InputError
    when the projects give different values (the schematic editor uses the project
    that the user opens)."""
    if len(set(values)) > 1:
        raise InputError(
            f"{path.name} is in more than one project, and the projects give different "
            f"{what} ({', '.join(repr(v) for v in dict.fromkeys(values))}): the value "
            "depends on the project that the user opens in KiCad."
        )
    return values[0]


def _dialog_text(path: Path, text: str) -> str:
    """Return a text of a dialog of the schematic editor of KiCad 10 as KiCad saves it:
    each reference to a field of an other symbol ("${R1:VALUE}") with the KIID path of
    that symbol (SCHEMATIC::ConvertRefsToKIIDs, parsers/cross_references).

    Raises:
        InputError: The installed KiCad is not known, the tool cannot read the full
            sheet hierarchy, the symbol of a reference is not known
            (cross_references.symbol_paths), or the projects of the schematic give
            different texts.
    """
    if not cross_references(text):
        return text
    kicad = kicad_cli_version_sync()
    if kicad is None or (problem := installed_kicad_problem(kicad)):
        raise InputError(
            f"The text {text!r} refers to a field of an other symbol, and the tool needs the "
            f"installed KiCad to find that symbol: {problem or 'KiCad is not found'}"
        )
    texts = []
    for project in _project_files(path):
        placed, _screens, problems = placed_instances(project, kicad, "gui")
        if problems:
            raise InputError(
                f"The text {text!r} refers to a field of an other symbol, and the tool cannot "
                f"read the full sheet hierarchy to find that symbol: {'; '.join(problems)}"
            )
        texts.append(refs_to_kiids(text, symbol_paths(placed)))
    return _one_value(path, texts, "texts for the references to other symbols")


@dataclasses.dataclass(frozen=True)
class _LabelText:
    """The text and the text size of a new label, as KiCad saves them."""

    text: str
    size: str  # mm

    def note(self, given: str) -> str:
        """The output note when the file has an other text than the given one."""
        if self.text == given:
            return ""
        return (
            f"\n\nThe file has the text {self.text!r}: the label dialog of KiCad saves "
            '"/" as "{slash}", and a reference to a field of an other symbol with the KIID '
            "path of that symbol (KiCad shows the given text)."
        )


def _default_text_size(path: Path) -> str:
    """The default text size of the schematic in mm, as the file has it
    (SCHEMATIC_SETTINGS::m_DefaultTextSize of its project)."""
    kicad = kicad_cli_version_sync()
    sizes = [_mm(default_text_size(project, kicad)) for project in _project_files(path)]
    return _one_value(path, sizes, "default text sizes")


def _label_text(path: Path, text: str, version: int) -> _LabelText:
    """Return the text and the text size of a new label as the schematic editor of
    KiCad 10 saves them: the default text size of the schematic
    (SCH_DRAWING_TOOLS::createNewLabel), and the text of DIALOG_LABEL_PROPERTIES:
    EscapeString with CTX_NETNAME ("/" as "{slash}"; the tools refuse a line break,
    _multiline_label_error), then ConvertRefsToKIIDs (_dialog_text). A file of KiCad 8
    or 9 keeps the text as it is and the size 1.27 mm (the rules of KiCad 10 only).
    """
    if release_of_schematic(version).series < 10:
        return _LabelText(text, "1.27")
    return _LabelText(_dialog_text(path, text.replace("/", "{slash}")), _default_text_size(path))

def _intersheet_refs_field(point: Point, version: int) -> str:
    """The field of the references to the other sheets of a new global label, as the
    constructor of SCH_GLOBALLABEL makes it: at the point of the label, hidden, the
    vertical justify the center (the horizontal one too, thus no justify is written).

    When the user shows the references (schematic setting), KiCad sets the visibility
    of the field and shows it next to the label (the GUI of KiCad 10.0.6, 2026-11-17).
    The schematic editor places the field of a label that the user draws at once
    (fields_autoplaced); this tool cannot measure the text, thus it writes the state of
    the constructor.

    The format follows the file version: from SCHEMATIC_FIELD_FLAGS (KiCad 10) hide,
    show_name and do_not_autoplace are in the property, before it "(hide yes)" is in the
    effects (SCH_IO_KICAD_SEXPR::saveField; the demos of KiCad 8 and 9 files).
    """
    at = f"(at {_xy(point)} 0)"
    font = "(effects (font (size 1.27 1.27))"
    if version >= SCHEMATIC_FIELD_FLAGS:
        body = f"{at} (hide yes) (show_name no) (do_not_autoplace no) {font})"
    else:
        body = f"{at} {font} (hide yes))"
    return f'\t\t(property "Intersheetrefs" "${{INTERSHEET_REFS}}" {body})\n'


def _multiline_label_error(name: str) -> str | None:
    """Return an error if the label name has a line break, else None.

    A KiCad label holds one line of text (``SetMultilineAllowed( false )``
    in ``eeschema/sch_label.cpp``).
    """
    if "\n" in name or "\r" in name:
        return f"❌ The label name {name!r} has a line break. A KiCad label holds one line of text."
    return None


def _field_error(field: str, value: str) -> str | None:
    """Return an error if KiCad does not accept the value of a symbol field, else None.

    A symbol field cannot hold a line break or a tab (``FIELD_VALIDATOR`` in
    ``common/validators.cpp``).
    """
    if any(c in value for c in "\r\n\t"):
        return (
            f"❌ The {field} {value!r} has a line break or a tab. "
            f"A KiCad symbol field cannot hold these characters."
        )
    return None


def _library_error(library: Path, problem: str, library_version: int | None, version: int) -> str:
    """Return the error for the problem of a symbol of a library (SymbolLibraryError)."""
    newest = RELEASES[-1]
    if is_release_schematic(version):
        own = f"a symbol library of {release_of_schematic(version).title}"
    else:
        own = "a symbol library of the nightly build of KiCad that saved the schematic"
    # Only a newer KiCad can save the schematic in the format of the library.
    if library_version is not None and library_version > version:
        if library_version > newest.symbol_library:
            newer = "the nightly build of KiCad that saved the library"
        else:
            newer = release_of_symbol_library(library_version).title
        advice = f"Open the schematic in {newer} and save it, or use {own}."
    else:
        advice = f"Use {own}."
    return f"❌ Cannot add component from {library}: {problem} {advice}"


def _library_definition(
    project: Path, library_name: str, symbol_name: str, kicad: str, version: int
) -> tuple[str, Path, list[str]] | str:
    """Return the lib_symbols definition of a library symbol, its library and the
    problems of the library tables, or the error.

    The library comes from the library tables of the installed KiCad and of
    the project of the schematic, as in the symbol chooser of KiCad. A derived
    symbol gets the items of its parents (lib_symbols.flatten).
    """
    lib_id = f"{library_name}:{symbol_name}"
    error = f"❌ Cannot add component {lib_id}:"
    try:
        chain, row, problems = find_library_symbol(library_name, symbol_name, kicad, project)
        files = [(symbol.file, symbol.version) for symbol in chain]
        warnings = file_versions.check_library_files("symbol", {row.path: files}, kicad)
    except (LibraryLookupError, FileVersionError) as e:
        return f"{error} {e}"
    # flatten copies the text of the file: the text of a save in KiCad 10, which KiCad
    # must read in the schematic in the same way (library_saved.schematic_chain).
    try:
        saved = schematic_chain(chain, row.path, kicad, version)
        text = flatten(saved, lib_id, rules_for_version(version).kicad)
    except SymbolLibraryError as e:
        return _library_error(e.symbol.file, e.problem, e.symbol.version, version)
    except (KicadFileError, SavedLibraryError) as e:
        return f"{error} {e}"
    record_library_warnings(warnings)
    return indent(text, 2), row.path, problems


def _same_path(wanted: str, sheet: SheetPath) -> bool:
    """Return True if a text gives the sheet path: its names or its UUID path.

    The slashes at the start and the end are optional ("Power", "/Power/").
    A KiCad sheet name cannot hold "/". The UUIDs are compared as KiCad reads them
    (KIID_PATH): with or without the dashes, in upper or lower case.
    """
    names = tuple(name for name in wanted.split("/") if name)
    if sheet.uuids is not None and kiid_path(wanted) == tuple(kiid(u) for u in sheet.uuids):
        return True
    return SheetPath(sheet.file, None, names).shown == sheet.shown


def _sheet_path(path: Path, project: Path, wanted: str) -> tuple[SheetPath, int] | str:
    """Return the sheet path that gets the reference of a new symbol and the number
    of sheet paths of the file, or the error.

    KiCad gives a new symbol the reference of the sheet that it shows. A sheet
    file that the hierarchy uses more than one time thus needs the sheet path.
    A KiCad sheet name cannot hold "/".
    """
    paths, problems = sheet_paths(project)
    target = path.resolve()
    mine = [sheet for sheet in paths if sheet.file is not None and sheet.file.resolve() == target]
    if not mine:
        return f"the schematic is not in the sheet hierarchy of the project {project}." + "".join(
            f" {problem}" for problem in problems
        )

    def listed(sheet: SheetPath) -> str:
        # KiCad gives a file or a sheet on the path a new UUID at each load.
        return f"{sheet.shown} ({sheet.path if sheet.uuids else 'no fixed UUID path'})"

    if wanted:
        found = [sheet for sheet in mine if _same_path(wanted, sheet)]
        if len(found) != 1:
            state = "is not a sheet path" if not found else "gives more than one sheet"
            names = ", ".join(listed(sheet) for sheet in mine)
            return f"{wanted!r} {state} of this schematic. The sheet paths are: {names}."
        chosen = found[0]
    elif len(mine) > 1:
        return (
            f"the hierarchy uses this schematic {len(mine)} times. Give sheet_path, the "
            f"sheet that gets the reference: {', '.join(listed(sheet) for sheet in mine)}."
        )
    else:
        chosen = mine[0]
    if chosen.uuids is None:
        return (
            f"KiCad has no fixed sheet path for the sheet {chosen.shown} of this schematic. "
            + " ".join(problems)
        )
    return chosen, len(mine)


def _mm(value: float) -> str:
    """Return a length in mm as KiCad writes it: 4 decimals at most (100 nm)."""
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


# ---------------------------------------------------------------------------
# The connection grid
# ---------------------------------------------------------------------------


def _xy(point: Point) -> str:
    """Return a point in IU as the text "x y" in mm, for the file."""
    return f"{_mm(to_mm(point[0]))} {_mm(to_mm(point[1]))}"


def _shown(point: Point) -> str:
    """Return a point in IU as the text "(x, y)" in mm, for the output."""
    return f"({_mm(to_mm(point[0]))}, {_mm(to_mm(point[1]))})"


@dataclasses.dataclass(frozen=True)
class _NoGrid:
    """The connection grid of a schematic is not known: the reason, and the range of
    the wire widths of the net classes of all its projects (sch_junctions)."""

    reason: str
    wire_widths: tuple[int, int]


def _project_settings(path: Path) -> SchematicSettings | _NoGrid:
    """Return the settings of the project of a schematic, or the error.

    A schematic in more than one project has the settings of these projects
    when they have the same connection grid. Else its connection grid is not
    known. off_grid_severity reads the ERC severities of each project.
    """
    try:
        return schematic_settings(schematic_project_file(path))
    except AmbiguousRootError as e:
        found = [schematic_settings(root.with_suffix(PRO_SUFFIX)) for root in e.roots]
        # The wire widths of the net classes give a range (sch_junctions), thus the
        # range of all the projects applies.
        widths = (
            min(item.wire_widths[0] for item in found),
            max(item.wire_widths[1] for item in found),
        )
        if len({item.connection_grid for item in found}) > 1:
            return _NoGrid(
                f"{e} These projects have different connection grids, thus the connection "
                "grid of the schematic is not known. With snap_to_grid=False the tool "
                "writes the positions as they are.",
                widths,
            )
        problems = dict.fromkeys(item.problem for item in found if item.problem)
        return SchematicSettings(
            connection_grid=found[0].connection_grid,
            problem=" ".join(problems) or None,
            wire_widths=widths,
            bus_widths=(
                min(item.bus_widths[0] for item in found),
                max(item.bus_widths[1] for item in found),
            ),
            erc_severities=tuple(pair for item in found for pair in item.erc_severities),
        )


def _installed_off_grid(settings: SchematicSettings, kicad: str | None, version: int) -> Severity:
    """Return the severity of endpoint_off_grid in the KiCad that runs ERC.

    The key order of the installed KiCad applies when it can open the file.
    Get the severity before the write of the file: an error of kicad-cli then
    changes no file. The function blocks (it can run kicad-cli).

    Args:
        kicad: The installed KiCad version, when the caller has it. Else the tool
            runs kicad-cli for it, but only when the order changes the result. An
            error of kicad-cli goes into the reason: the edit does not need KiCad.
        version: The file version of the schematic.
    """
    severity = off_grid_severity(settings, None)
    if severity.value is not None:
        return severity  # The same in each order.
    if kicad is None:
        try:
            kicad = kicad_cli_version_sync()
        except OSError as e:
            return off_grid_severity(settings, None, f"the installed KiCad (kicad-cli: {e})")
    release = kicad_release(kicad) if kicad else None
    if release is not None and release.schematic < version:
        # KiCad does not open a file of a newer version: a newer KiCad runs ERC.
        return off_grid_severity(
            settings,
            None,
            f"the KiCad that opens the file (the installed KiCad {kicad} cannot open "
            f"version {version})",
        )
    return off_grid_severity(settings, kicad)


def _locked_axes(point: Point, existing: ConnectionPoints) -> set[int]:
    """Return the axes (0: X, 1: Y) on which a point cannot move to the connection grid.

    A point on a connection point of the sheet cannot move: a new item there
    connects to it. A point in the middle of a wire (or for a label of a bus)
    also connects there, thus it moves only along it: on a horizontal one only
    on X, on a vertical one only on Y, on a slanted one not at all.
    """
    if point in existing.points:
        return {0, 1}
    locked: set[int] = set()
    for (x1, y1), (x2, y2) in existing.segments_at(point):
        locked.update({1} if y1 == y2 else {0} if x1 == x2 else {0, 1})
    return locked


def _snapped_label(point: Point, grid: int, existing: ConnectionPoints) -> Point:
    """Return the nearest point of the connection grid for a label (GRID_HELPER::Align).

    The label moves only on the axes that are not locked (_locked_axes). It
    stays when the move takes it away from the item where it connects.
    """
    locked = _locked_axes(point, existing)
    new = tuple(point[axis] if axis in locked else align(point[axis], grid) for axis in (0, 1))
    segments = existing.segments_at(point)
    if segments and not any(on_segment(new, segment) for segment in segments):
        return point
    return new


def _snapped_wire(points: list[Point], grid: int, existing: ConnectionPoints) -> list[Point]:
    """Return the points of a wire on the connection grid (GRID_HELPER::Align).

    Each point moves on the axes that are not locked (_locked_axes).
    Consecutive points with the same X (a vertical segment) or the same Y (a
    horizontal segment) keep the same X or Y: when one of them cannot move on
    that axis, the others get its X or Y. Thus a horizontal or vertical segment
    stays horizontal or vertical. A point that the move takes away from the
    wire where it connects stays where it is.
    """
    locked = [_locked_axes(point, existing) for point in points]
    while True:
        result = [list(point) for point in points]
        for axis in (0, 1):
            start = 0
            while start < len(points):
                end = start + 1
                while end < len(points) and points[end][axis] == points[start][axis]:
                    end += 1
                value = points[start][axis]
                if not any(axis in locked[index] for index in range(start, end)):
                    value = align(value, grid)
                for index in range(start, end):
                    result[index][axis] = value
                start = end
        final = [(x, y) for x, y in result]
        lost = [
            index
            for index, point in enumerate(points)
            if locked[index] != {0, 1}
            and existing.segments_at(point)
            and not any(on_segment(final[index], seg) for seg in existing.segments_at(point))
        ]
        if not lost:
            return final
        for index in lost:
            locked[index] = {0, 1}


def _zero_segment(points: list[Point], when: str) -> str | None:
    """Return the error for a wire segment of length 0, or None."""
    for start, end in itertools.pairwise(points):
        if start == end:
            return (
                f"❌ The wire has a segment of length 0 at {_shown(start)}{when}. "
                "Remove one of the two points."
            )
    return None


def _keeps(old: Point, new: Point, existing: ConnectionPoints) -> bool:
    """Return True if a point that moves from old to new keeps its connection.

    A point on a connection point of the sheet must stay there. A point in the
    middle of a wire must stay on that wire.
    """
    if old == new or old not in existing:
        return True
    if old in existing.points:
        return False
    return any(on_segment(new, segment) for segment in existing.segments_at(old))


def _new_connections(moves: list[tuple[Point, Point]], existing: ConnectionPoints) -> list[Point]:
    """Return the moved points that the move puts on a connection point of the sheet."""
    return [new for old, new in moves if new != old and new in existing and old not in existing]


# ---------------------------------------------------------------------------
# Junctions
# ---------------------------------------------------------------------------


def _junction_rules(version: int) -> int:
    """Return the KiCad series (8 to 11) whose junction rules a file version uses.

    The series of the newest release whose schematic version is not newer than the
    file (release_of_schematic): a file of branch master (series 11) gets 11, and a
    file between two release versions gets the release before it. The junction rules
    (sch_junctions) compare the series with >= and <=: series 11 has the rules of 10
    (step 4.5 of "KiCad series: plan" compares them with master).
    """
    return int(release_of_schematic(version).name.split(".")[0])


def _line_text(line: Line) -> str:
    head = "bus" if line.bus else "wire"
    return (
        f"({head} (pts (xy {_xy(line.start)}) (xy {_xy(line.end)})) {line.stroke_text} "
        f'(uuid "{line.uuid}"))'
    )


def _apply_sheet(content: str, sheet: Sheet, version: int, removed: Sequence[Node] = ()) -> str:
    """Write the changes of a sheet (sch_junctions) into the text that it comes from.

    A changed line of the file gets its new ends, a removed line goes, and the new
    lines and junctions go to their place in the save order of KiCad, in the layout of
    KiCad (_insert_in_save_order). A group with no members after the changes goes:
    SCH_IO_KICAD_SEXPR::saveGroup does not write an empty group.

    Args:
        removed: Other items of the file that go (for example deleted items).
    """
    edits = []
    for line in sheet.lines:
        if line.edited_in_file:
            pts = line.node.first("pts")
            text = f"(pts (xy {_xy(line.start)}) (xy {_xy(line.end)}))"
            edits.append((pts.start, pts.end, _relayout(content, pts, text)))
    for node in [line.node for line in sheet.removed] + sheet.removed_junctions + list(removed):
        start = content.rfind("\n", 0, node.start) + 1
        if content[start : node.start].strip():
            start = node.start
        end = node.end
        if content[end : end + 1] == "\n":
            end += 1
        edits.append((start, end, ""))
    # KiCad 10: the members of the groups (SCH_ITEM::Duplicate, SCH_COMMIT).
    members_of: dict[int, tuple] = {}
    for members, member, add in sheet.group_changes:
        names = members_of.setdefault(id(members), (members, [a.value for a in members.atoms()]))[1]
        if add:
            names.append(member)
        elif member in names:
            names.remove(member)
    for members, names in members_of.values():
        if not names and id(members) in sheet.group_nodes:
            group = sheet.group_nodes[id(members)]
            start = content.rfind("\n", 0, group.start) + 1
            end = group.end + (1 if content[group.end : group.end + 1] == "\n" else 0)
            edits.append((start, end, ""))
            continue
        text = "(members" + "".join(f" {quote(name)}" for name in names) + ")"
        edits.append((members.start, members.end, _relayout(content, members, text)))
    for start, end, text in sorted(edits, reverse=True):
        content = content[:start] + text + content[end:]
    items = [_line_text(line) for line in sheet.lines if line.node is None]
    items += [
        f'(junction (at {_xy(point)}) (diameter 0) (color 0 0 0 0) (uuid "{uuid.uuid4()}"))'
        for point in sheet.added_junctions
    ]
    for item in items:
        content = _insert_in_save_order(content, item, version)
    return content


def _junction_report(sheet: Sheet) -> str:
    """Return the output lines about the junctions and the changed wires of the sheet."""
    text = ""
    if sheet.added_junctions:
        text += (
            "\n**Junctions added** (as the schematic editor of KiCad adds them): "
            + ", ".join(_shown(point) for point in sheet.added_junctions)
            + ".\n"
        )
    if sheet.removed_junctions:
        text += (
            f"\n**Junctions removed:** {count_of(len(sheet.removed_junctions), 'junction')} "
            "where fewer than three wire directions meet (KiCad: CleanUp).\n"
        )
    changed = [line for line in sheet.lines if line.edited_in_file]
    pieces = [line for line in sheet.lines if line.node is None and not line.new]
    parts = []
    if changed:
        parts.append(
            "changed: " + ", ".join(f"{_shown(ln.start)} to {_shown(ln.end)}" for ln in changed)
        )
    if pieces:
        parts.append(
            "new parts: " + ", ".join(f"{_shown(ln.start)} to {_shown(ln.end)}" for ln in pieces)
        )
    if sheet.removed:
        parts.append(f"{len(sheet.removed)} removed")
    if parts:
        text += (
            "\n**Wires of the sheet** (KiCad: BreakSegments, CleanUp, TrimWire): "
            f"{'; '.join(parts)}.\n"
        )
    return text


def _symbol_position(requested: Placement, pins: list[LibraryPin], grid: int) -> Placement:
    """Return the nearest position of a new symbol that puts its pins on the connection grid.

    For each axis, the pins can be on the grid when each pin offset has the
    same remainder on the grid. When the offsets have different remainders,
    the pins without the type no_connect decide (KiCad 9 and later do not
    check these pins). Else, and for a symbol with no pins, the position of
    the symbol goes on the grid on that axis, as in the symbol placement of
    KiCad. The offsets of the pins turn with the angle and the mirror of the symbol.
    """
    origin = Placement(0, 0, requested.angle, requested.mirror)
    offsets = [(pin, origin.sheet_position(pin)) for pin in pins]
    connected = [(pin, offset) for pin, offset in offsets if pin.type != "no_connect"]
    position = []
    for axis, value in ((0, requested.x), (1, requested.y)):
        remainder = 0
        for group in (offsets, connected):
            found = {-offset[axis] % grid for _pin, offset in group}
            if len(found) == 1:
                remainder = found.pop()
                break
        position.append(align(value, grid, remainder))
    return Placement(position[0], position[1], requested.angle, requested.mirror)


def _off_grid_text(items: list[str], settings: SchematicSettings, installed: Severity) -> str:
    """Return the warning about pins or wire ends off the connection grid, or "".

    ERC finds them (endpoint_off_grid), except when the project ignores this
    check.

    Args:
        installed: The severity in the KiCad that runs ERC (_installed_off_grid).
    """
    if not items or installed.value == "ignore":
        return ""
    projects = "projects" if len(settings.erc_severities) > 1 else "project"
    return (
        f"\n⚠️ **Warning:** these points are not on the connection grid of "
        f"{_mm(to_mm(settings.connection_grid))} mm: {', '.join(items)}. ERC of the "
        f"{projects} {_gives(installed)}.\n"
    )


def _no_connect_text(no_connect: list[str], settings: SchematicSettings, version: int) -> str:
    """Return the warning about the pins of the type no_connect off the connection grid,
    or "".

    Only KiCad 8 checks these pins, and only a file of KiCad 8 opens in KiCad 8
    (the file version, not the installed KiCad).
    """
    if not no_connect or version > KICAD8.schematic:
        return ""
    kicad8 = off_grid_severity(settings, KICAD8.name)
    if kicad8.value == "ignore":
        return ""
    return (
        f"\n⚠️ **Warning:** these pins of the type no_connect are not on the connection "
        f"grid of {_mm(to_mm(settings.connection_grid))} mm: {', '.join(no_connect)}. ERC "
        f"of KiCad 8 {_gives(kicad8)}. KiCad 9 and later do not check these pins.\n"
    )


def _gives(severity: Severity) -> str:
    """Return what ERC gives for the points off the grid, with a severity that is not
    "ignore"."""
    if severity.value is not None:
        return f"gives endpoint_off_grid ({severity.value})"
    known = f"its severity is not known: {severity.reason}"
    given = " or ".join(value for value in severity.possible if value != "ignore")
    if "ignore" in severity.possible:
        return f"can give endpoint_off_grid ({given}, or no violation; {known})"
    return f"gives endpoint_off_grid ({given}; {known})"


def _grid_note(settings: SchematicSettings | _NoGrid) -> str:
    """Return the note when the settings of the project are not known, or KiCad uses
    the default settings because the project file is bad."""
    if isinstance(settings, _NoGrid):
        return f"\n**Note:** {settings.reason} The tool cannot tell the points off the grid.\n"
    return f"\n**Note:** {settings.problem}\n" if settings.problem else ""


# The mandatory fields that LIB_SYMBOL shows by default. The others are hidden.
_SHOWN_FIELDS = ("Reference", "Value")


def _placed_property(field: PlacedField, where: Placement, text: str | None) -> str:
    """Return the (property ...) of a placed symbol at a placement.

    KiCad copies the field of the definition and puts it at the position of
    the symbol plus the position in the library (SCH_SYMBOL::UpdateFields).
    The library has its Y axis up, the sheet down. The saver writes the position of
    SCH_FIELD::GetPosition: the offset turns with the rotation and the mirror of the
    symbol (Placement.sheet_point). The angle and the justification of the text stay
    as in the library: KiCad draws the text of a field of a symbol at 90 or 270 degrees
    turned by 90 degrees (SCH_FIELD::GetDrawRotation), and justifies it for the
    transform of the symbol.

    Args:
        text: The new text. None keeps the text of the definition.

    Raises:
        InputError: The (at ...) of the field is not a number.
    """
    if text is None:
        text = field.text
    node = field.node
    if node is None:
        # A field with the default values of LIB_SYMBOL (the text size of
        # EDA_TEXT is the default of the parser).
        hide = "" if field.name in _SHOWN_FIELDS else " (effects (hide yes))"
        at = _xy(where.sheet_point(0, 0))
        return f"(property {quote(field.name)} {quote(text or '')} (at {at} 0){hide})"
    atoms = property_atoms(node)
    edits: list[tuple[int, int, str]] = []
    if atoms[0].value != field.name:
        edits.append((atoms[0].start, atoms[0].end, quote(field.name)))
    if text is not None:
        if len(atoms) > 1:
            edits.append((atoms[1].start, atoms[1].end, quote(text)))
        else:
            edits.append((atoms[0].end, atoms[0].end, " " + quote(text)))
    at = node.first("at")
    lx, ly = (at.number(0, 0.0), at.number(1, 0.0)) if at else (0.0, 0.0)
    angle = at.value(2, "0") if at else "0"
    new_at = f"(at {_xy(where.sheet_point(lx, ly))} {angle})"
    if at is not None:
        edits.append((at.start, at.end, new_at))
    else:
        after = atoms[1].end if len(atoms) > 1 else atoms[0].end
        edits.append((after, after, " " + new_at))
    return edited(node, edits)


# The flags of a placed symbol, and their values when the library symbol has
# no such flag (the defaults of LIB_SYMBOL). A file of KiCad 10 also gets in_pos_files
# (saveSymbol of KiCad 10.0.8 writes it always); a file of KiCad 8 or 9 gets it only when
# the definition has it.
_PLACED_FLAGS = (("exclude_from_sim", "no"), ("in_bom", "yes"), ("on_board", "yes"))


# The attributes of a property of a placed symbol in the order of
# SCH_IO_KICAD_SEXPR::saveField of KiCad 10.0.8: (at ...), (hide yes) only for a hidden
# field, (show_name ...) and (do_not_autoplace ...) always, then (effects ...).
_FIELD_ORDER = ("at", "hide", "show_name", "do_not_autoplace", "effects")


def _kicad_10_property(text: str) -> str:
    """The (property ...) of a placed symbol of a KiCad 10 file in the order of saveField:
    its tokens, then _FIELD_ORDER, then the other lists. A field with no show_name or
    do_not_autoplace gets "no" (saveField writes the two always), and (hide no) goes
    (saveField writes hide only for a hidden field)."""
    node = parse(text)
    atoms = [item.text for item in node.items if not isinstance(item, Node)]
    lists = {child.head: child for child in node.children()}
    parts = list(atoms)
    for head in _FIELD_ORDER:
        child = lists.get(head)
        if head == "hide":
            if child is not None and child.value(0, "yes") == "yes":
                parts.append("(hide yes)")
        elif head in ("show_name", "do_not_autoplace"):
            parts.append(f"({head} {child.value(0, 'no') if child is not None else 'no'})")
        elif child is not None:
            parts.append(text[child.start : child.end])
    parts += [text[c.start : c.end] for c in node.children() if c.head not in _FIELD_ORDER]
    return "(" + " ".join(parts) + ")"


def _placed_symbol(
    definition: Node,
    fields: list[PlacedField],
    lib_id: str,
    texts: dict[str, str | None],
    where: Placement,
    unit: int,
    pins: list[str],
    instance: tuple[str, str],
    version: int,
) -> str:
    """Return the (symbol ...) of a placed symbol, as KiCad places a library symbol.

    The SCH_SYMBOL constructor copies the fields (UpdateFields) and the flags
    of the definition. The instance holds the reference of the sheet path.

    A file of KiCad 10 gets the symbol of saveSymbol of KiCad 10.0.8: (at x y angle) and
    (mirror ...) of the saved form of the orientation (saved_orientation), (unit ...),
    (body_style 1) (the tool places the first body style), the five flags (also
    in_pos_files and dnp), (uuid ...), the properties in the order of saveField
    (_kicad_10_property), the pins and the instances; insert it with
    _insert_in_save_order (the layout and the place of KiCad). A file of KiCad 8 or 9
    gets the text of before (no check of the save of these releases).

    Args:
        texts: The new text of a field by name. None keeps the library text.
        where: The position, the angle and the mirror. A file of KiCad 8 or 9 gets only
            0 degrees with no mirror (the caller refuses an other orientation).
        pins: The pin numbers (lib_symbols.symbol_pins).
        instance: (project name, sheet UUID path).
        version: The file version of the schematic.
    """
    if release_of_schematic(version).series >= 10:
        flags = [
            f"({head} {nodes[-1].value(0, default) if nodes else default})"
            for head, default in (*_PLACED_FLAGS, ("in_pos_files", "yes"))
            for nodes in [definition.children(head)]
        ]
        properties = [
            _kicad_10_property(_placed_property(field, where, texts.get(field.name)))
            for field in fields
        ]
        project, sheet = instance
        angle, mirror = saved_orientation(where)
        at = f"(at {_xy((where.x, where.y))} {angle})" + (f" (mirror {mirror})" if mirror else "")
        return " ".join(
            [
                f"(symbol (lib_id {quote(lib_id)}) {at} (unit {unit})",
                "(body_style 1)",
                *flags,
                "(dnp no)",
                f'(uuid "{uuid.uuid4()}")',
                *properties,
                *(f'(pin {quote(pin)} (uuid "{uuid.uuid4()}"))' for pin in pins),
                f"(instances (project {quote(project)} (path {quote(sheet)} "
                f"(reference {quote(texts['Reference'])}) (unit {unit}))))",
                ")",
            ]
        )
    flags = []
    for head, default in _PLACED_FLAGS:
        nodes = definition.children(head)
        flags.append(f"({head} {nodes[-1].value(0, default) if nodes else default})")
    pos_files = definition.children("in_pos_files")
    if pos_files:
        flags.append(f"(in_pos_files {pos_files[-1].value(0, 'yes')})")
    if (where.angle, where.mirror) != (0, ""):
        raise InputError("a symbol of a KiCad 8 or 9 file gets only 0 degrees with no mirror")
    properties = [_placed_property(field, where, texts.get(field.name)) for field in fields]
    pin_lines = [f'(pin {quote(pin)} (uuid "{uuid.uuid4()}"))' for pin in pins]
    project, sheet = instance
    lines = [
        f"(symbol (lib_id {quote(lib_id)}) (at {_xy((where.x, where.y))} 0) (unit {unit})",
        " ".join(flags) + " (dnp no)",
        f'(uuid "{uuid.uuid4()}")',
        *properties,
        *pin_lines,
        f"(instances (project {quote(project)} (path {quote(sheet)} "
        f"(reference {quote(texts['Reference'])}) (unit {unit}))))",
        ")",
    ]
    return indent("\n".join(lines), 1)


def _orientation_text(where: Placement) -> str:
    """Return the angle and the mirror of a placed symbol for the output, with the form
    that KiCad saves when it is different (saved_orientation)."""

    def shown(angle: int, mirror: str) -> str:
        return f"{angle}°" + (f", mirror {mirror}" if mirror else ", no mirror")

    text = shown(where.angle, where.mirror)
    saved = saved_orientation(where)
    if saved != (where.angle, where.mirror):
        text += f" (the same orientation as {shown(*saved)}: KiCad saves it so)"
    return text


def _label_position(
    path: Path, content: str, x: float, y: float, snap_to_grid: bool, item: str = "label"
) -> tuple[Point, str, str] | str:
    """Return the position (IU) of a label at x, y, the text that tells it and the
    note about the project settings (_grid_note), or the error. item is the name of
    the item for the messages ("label", "no-connect flag").

    With snap_to_grid, the label goes to the nearest point of the connection
    grid of the project, except on a connection point of the sheet (_snapped).
    A label on a bus names the bus. ERC does not check the position of a
    label, thus without snap_to_grid the tool needs no project settings.
    """
    if not (math.isfinite(x) and math.isfinite(y)):
        return f"❌ The position ({x}, {y}) is not a position in mm."
    requested = (iu(x), iu(y))
    if not snap_to_grid:
        return requested, f"at {_shown(requested)}", ""
    settings = _project_settings(path)
    if isinstance(settings, _NoGrid):
        return f"❌ Cannot add the {item}: {settings.reason}"
    grid = settings.connection_grid
    try:
        existing = read_sheet(parse(content), settings.wire_widths).connection_points(label=True)
    except (InputError, KicadFileError) as e:
        return f"❌ Cannot add the {item}: the sheet has an item that KiCad cannot read: {e}."
    point = _snapped_label(requested, grid, existing)
    text = f"at {_shown(point)}"
    if point != requested:
        text += f", moved to the connection grid of {_mm(to_mm(grid))} mm from {_shown(requested)}"
    if _new_connections([(requested, point)], existing):
        text += ", where it connects to an item of the sheet"
    return point, text, _grid_note(settings)


@dataclasses.dataclass(frozen=True)
class _LabelTarget:
    """The schematic of a new label, and the place of the label."""

    content: str
    stamp: FileStamp  # of the content (read_for_write_stamped)
    point: Point  # IU
    angle: int
    where: str  # the text of the position
    note: str  # about the project settings


def _resolve_label_target(
    path: Path,
    reference: str,
    pin: str,
    x: float | None,
    y: float | None,
    snap_to_grid: bool,
    item: str = "label",
) -> _LabelTarget | str:
    """Return the schematic and the place of a label, or the error.

    The label goes on the pin of the reference, or at explicit x, y. item is the name
    of the item for the messages ("label", "no-connect flag").
    """
    content, stamp = read_for_write_stamped(path)
    if x is not None and y is not None:
        found = _label_position(path, content, x, y, snap_to_grid, item)
        if isinstance(found, str):
            return found
        return _LabelTarget(content, stamp, found[0], 0, found[1], found[2])
    try:
        anchor = _pin_anchor(content, reference, pin)
    except (InputError, KicadFileError) as e:
        return f"❌ Cannot add the {item}: the sheet has an item that KiCad cannot read: {e}."
    if anchor is None:
        return (
            f"❌ Pin '{pin}' not found on component '{reference}' — place the "
            f"component first, or pass explicit x/y coordinates."
        )
    point, angle = anchor
    where = f"anchored on {reference}.{pin} at {_shown(point)}"
    return _LabelTarget(content, stamp, point, angle, where, "")


async def _run_edit(work, *args) -> str:
    """Run the work of an edit tool off the event loop (file reads, the parse, kicad-cli,
    the save).

    A cancel of the tool does not stop the thread. A cancel before the save stops the
    work at the save (_save): the file does not change, as with the awaits of the
    tool before the work went into one thread. A cancel during the save cannot stop
    it.
    """
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(work, cancelled, *args)
    except asyncio.CancelledError:
        cancelled.set()
        raise


def _save(
    cancelled: threading.Event, path: Path, content: str, stamp: FileStamp
) -> tuple[str | None, str]:
    """write_with_warning(write_schematic), but not after a cancel of the tool (_run_edit)."""
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file.", ""
    return write_with_warning(write_schematic, path, content, stamp)


def _add_pin_label_sync(
    cancelled: threading.Event,
    kind: str,
    file_path: str,
    reference: str,
    pin: str,
    name: str,
    shape: str,
    x: float | None,
    y: float | None,
    snap_to_grid: bool,
) -> str:
    """The work of add_hierarchical_label and add_global_label (kind: "hierarchical_label"
    or "global_label"). The function blocks: the tool runs it with _run_edit."""
    path = Path(file_path)
    if not path.exists():
        return f"❌ The file {file_path} does not exist."
    target = _resolve_label_target(path, reference, pin, x, y, snap_to_grid)
    if isinstance(target, str):
        return target
    content, stamp, point = target.content, target.stamp, target.point
    angle, where, note = target.angle, target.where, target.note

    justify = label_justify(kind, angle)
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        return version
    saved = _label_text(path, name, version)
    # A global label has the field of the references to the other sheets.
    references = _intersheet_refs_field(point, version) if kind == "global_label" else ""
    entry = (
        f"\t({kind} {quote(saved.text)} (shape {shape}) (at {_xy(point)} {angle})\n"
        f"\t\t(effects (font (size {saved.size} {saved.size})) (justify {justify}))\n"
        f'\t\t(uuid "{uuid.uuid4()}")\n'
        f"{references}"
        f"\t)\n"
    )
    content = _insert_in_save_order(content, entry, version)
    open_error, written = _save(cancelled, path, content, stamp)
    if open_error:
        return open_error
    word = "Global label" if kind == "global_label" else "Hierarchical label"
    return f"✅ {word} '{name}' ({shape}) {where} angle {angle}°{saved.note(name)}{note}{written}"


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_hierarchical_label(
    file_path: str,
    reference: str,
    pin: str,
    label_name: str = "",
    shape: str = "input",
    x: float | None = None,
    y: float | None = None,
    snap_to_grid: bool = True,
) -> str:
    """Add a hierarchical label on a pin of a component.

    A hierarchical label in a sub-sheet connects its net to the pin with the same
    name of the sheet symbol in the parent sheet. The tool puts the label on the
    connection point of the pin (with the rotation and the mirror of the symbol). The
    angle comes from the direction of the pin, as KiCad orients a label that "Update
    Schematic from PCB" adds on a pin: the label points away from the body, also on
    the long side of a tall symbol. The text goes from the point to the right at 0
    degrees, up at 90, to the left at 180 and down at 270, as KiCad draws it: a label
    at 180 has its text to the left of the point. This is correct, not a defect. With
    x and y, the angle is 0.

    The tool changes only the sub-sheet. It does not add the sheet pin to the sheet
    symbol in the parent sheet, and KiCad connects the label to the parent sheet only
    through a sheet pin with the same name. Tell the user to add the sheet pin in the
    schematic editor of KiCad: until then, ERC gives hier_label_mismatch. Make sure
    that the connection is in the netlist: generate_netlist.

    The tool finds the symbol by the Reference field in the file, not by the reference
    of each sheet path: in a sheet that the hierarchy uses more than one time, the
    reference of an other sheet path is not found.

    The file gets the text as the label dialog of KiCad 10 saves it: "/" as "{slash}",
    and a reference to a field of an other symbol ("${R1:VALUE}", the reference with the
    unit letter for a symbol of more than one unit: "${U1A:VALUE}") with the KIID path of
    that symbol, thus it stays correct when the symbols get new references. KiCad shows
    the given text: this is correct, not a defect (the output gives the text of the
    file). A reference that no symbol has stays. The tool refuses a reference that more
    than one symbol has (an annotation error), and a reference when it cannot read the
    full sheet hierarchy. The text size is the default text size of the schematic (the
    project setting). A file of KiCad 8 or 9 gets the text as it is, with the size 1.27 mm.

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file of the sub-sheet.
        reference: The reference of the component, for example "U1".
        pin: The pin number.
        label_name: The text of the label. Empty: "<reference>.<pin>" (also with
            x and y).
        shape: The electrical type of the label: "input" (default), "output",
            "bidirectional", "tri_state" or "passive". ERC uses it.
        x, y: Optional position in mm. With x and y, the tool does not use the
            reference and the pin for the position.
        snap_to_grid: Only for x and y. True: move the label to the nearest point
            of the connection grid of the project (default 1.27 mm), except on a
            connection point of the sheet (a pin, a wire, a label).

    Returns:
        The position of the label.
    """
    if shape not in _LABEL_SHAPES:
        return f"❌ Invalid shape '{shape}'. Options: {', '.join(_LABEL_SHAPES)}"
    name = label_name or f"{reference}.{pin}"
    if error := _multiline_label_error(name):
        return error
    try:
        return await _run_edit(
            _add_pin_label_sync,
            "hierarchical_label",
            file_path,
            reference,
            pin,
            name,
            shape,
            x,
            y,
            snap_to_grid,
        )
    except Exception as e:
        return error_answer(e, "Error adding hierarchical label")


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_global_label(
    file_path: str,
    reference: str,
    pin: str,
    label_name: str,
    shape: str = "input",
    x: float | None = None,
    y: float | None = None,
    snap_to_grid: bool = True,
) -> str:
    """Add a global label on a pin of a component.

    A global label connects the nets with its name in all sheets of the project. The
    tool puts the label on the connection point of the pin (with the rotation and the
    mirror of the symbol). The angle comes from the direction of the pin, as KiCad
    orients a label that "Update Schematic from PCB" adds on a pin: the label points
    away from the body, also on the long side of a tall symbol. The text goes from the
    point to the right at 0 degrees, up at 90, to the left at 180 and down at 270, as
    KiCad draws it: a label at 180 has its text to the left of the point. This is
    correct, not a defect. With x and y, the angle is 0.

    A new global label has the hidden field Intersheetrefs at its point, as KiCad
    makes it. KiCad shows the field next to the label only when the schematic setting
    shows the references to other sheets. This is correct, not a defect.

    The tool finds the symbol by the Reference field in the file, not by the reference
    of each sheet path: in a sheet that the hierarchy uses more than one time, the
    reference of an other sheet path is not found.

    The file gets the text as the label dialog of KiCad 10 saves it: "/" as "{slash}",
    and a reference to a field of an other symbol ("${R1:VALUE}", the reference with the
    unit letter for a symbol of more than one unit: "${U1A:VALUE}") with the KIID path of
    that symbol, thus it stays correct when the symbols get new references. KiCad shows
    the given text: this is correct, not a defect (the output gives the text of the
    file). A reference that no symbol has stays. The tool refuses a reference that more
    than one symbol has (an annotation error), and a reference when it cannot read the
    full sheet hierarchy. The text size is the default text size of the schematic (the
    project setting). A file of KiCad 8 or 9 gets the text as it is, with the size 1.27 mm.

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file.
        reference: The reference of the component, for example "U1".
        pin: The pin number.
        label_name: The name of the net.
        shape: The electrical type of the label: "input" (default), "output",
            "bidirectional", "tri_state" or "passive". ERC uses it.
        x, y: Optional position in mm. With x and y, the tool does not use the
            reference and the pin.
        snap_to_grid: Only for x and y. True: move the label to the nearest point
            of the connection grid of the project (default 1.27 mm), except on a
            connection point of the sheet (a pin, a wire, a label).

    Returns:
        The position of the label.
    """
    if shape not in _LABEL_SHAPES:
        return f"❌ Invalid shape '{shape}'. Options: {', '.join(_LABEL_SHAPES)}"
    if error := _multiline_label_error(label_name):
        return error
    try:
        return await _run_edit(
            _add_pin_label_sync,
            "global_label",
            file_path,
            reference,
            pin,
            label_name,
            shape,
            x,
            y,
            snap_to_grid,
        )
    except Exception as e:
        return error_answer(e, "Error adding global label")


def _add_component_from_library_sync(
    cancelled: threading.Event,
    file_path: str,
    library_name: str,
    symbol_name: str,
    reference: str,
    value: str,
    footprint: str,
    x: float,
    y: float,
    unit: int,
    sheet_path: str,
    snap_to_grid: bool,
    angle: int,
    mirror: str,
) -> str:
    """The work of add_component_from_library. The function blocks (file reads, the parse, the
    save): the tool runs it with _run_edit."""
    path = Path(file_path)
    if not path.exists():
        return f"❌ The file {file_path} does not exist."
    content, stamp = read_for_write_stamped(path)
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        return version
    lib_id = f"{library_name}:{symbol_name}"
    if (angle, mirror) != (0, "") and release_of_schematic(version).series < 10:
        return (
            f"❌ Cannot add component {lib_id} at {angle} degrees"
            f"{f' with the mirror {mirror}' if mirror else ''}: the tool rotates and mirrors "
            "a symbol only in a file of KiCad 10 or later. Place it at 0 degrees with no "
            "mirror, or rotate it in KiCad."
        )
    try:
        project = schematic_project_file(path)
    except AmbiguousRootError as e:
        return f"❌ Cannot add component {lib_id}: {e}"

    # A definition in lib_symbols is in the format of the schematic: use it.
    symbol_block = _symbol_def_block(_lib_symbols_block(content), lib_id)
    kicad = None
    if symbol_block is not None:
        definition = "already in lib_symbols"
    else:
        kicad = kicad_cli_version_sync()
        if kicad_problem := installed_kicad_problem(kicad):
            return f"❌ Cannot add component {lib_id}: {kicad_problem}"
        found = _library_definition(project, library_name, symbol_name, kicad, version)
        if isinstance(found, str):
            return found
        symbol_block, library_path, problems = found
        content = _insert_symbol_into_lib_symbols(content, symbol_block, version)
        definition = f"inserted into lib_symbols from {library_path}"
        if problems:
            # KiCad uses no row of these tables, as the tool, and shows the problems.
            definition += "\n**Library table problems (KiCad shows them too):** " + " ".join(
                problems
            )

    definition_node = parse(symbol_block)
    try:
        units = unit_count(definition_node)
    except KicadFileError as e:
        return f"❌ Cannot add component {lib_id}: {e}"
    if not 1 <= unit <= units:
        return (
            f"❌ Cannot add component {lib_id}: the symbol has {units} "
            f"unit{'s' if units > 1 else ''}, thus the unit must be from 1 to {units}, "
            f"not {unit}."
        )
    placed = _sheet_path(path, project, sheet_path)
    if isinstance(placed, str):
        return f"❌ Cannot add component {lib_id}: {placed}"
    sheet, sheet_count = placed
    settings = schematic_settings(project)
    grid = settings.connection_grid
    try:
        items = read_sheet(parse(content), settings.wire_widths)
    except (InputError, KicadFileError) as e:
        return (
            f"❌ Cannot add component {lib_id}: the sheet has an item that KiCad cannot read: {e}."
        )
    try:
        pins = symbol_pins(definition_node)
        unit_pins = library_pins(definition_node, 1, {unit})
        requested = Placement(iu(x), iu(y), angle, mirror)
        where = requested
        touches = False
        connects = []
        if snap_to_grid:
            existing = items.connection_points()
            candidate = _symbol_position(requested, unit_pins, grid)
            # A pin on a connection point of the sheet must stay connected there.
            touches = any(
                not _keeps(requested.sheet_position(pin), candidate.sheet_position(pin), existing)
                for pin in unit_pins
            )
            if not touches:
                where = candidate
                connects = [
                    f"pin {pin.number} at {_shown(where.sheet_position(pin))}"
                    for pin in unit_pins
                    if _new_connections(
                        [(requested.sheet_position(pin), where.sheet_position(pin))], existing
                    )
                ]
        fields = placed_fields(definition_node, rules_for_version(version).kicad)
        component_entry = _placed_symbol(
            definition_node,
            fields,
            lib_id,
            {"Reference": reference, "Value": value, "Footprint": footprint or None},
            where,
            unit,
            pins,
            (project.stem, sheet.path),
            version,
        )
    except (KicadFileError, InputError) as e:
        return f"❌ Cannot add component {lib_id}: {e}"
    try:
        new_pins = junction_symbol(parse(component_entry), definition_node)
    except (InputError, KicadFileError) as e:
        return f"❌ Cannot add component {lib_id}: the library symbol: {e}."
    try:
        place_symbol(
            items, new_pins, _junction_rules(version), is_bus_label, kicad_cli_version_sync
        )
    except UnknownJunctionError as e:
        return f"❌ Cannot add component {lib_id}: {e}"
    content = _apply_sheet(content, items, version)
    if release_of_schematic(version).series >= 10:
        content = _insert_in_save_order(content, component_entry, version)
    else:
        content = _append_top_level(content, "\n" + component_entry)

    off_grid, off_grid_nc = [], []
    for pin in unit_pins:
        position = where.sheet_position(pin)
        if not on_grid(position, grid):
            group = off_grid_nc if pin.type == "no_connect" else off_grid
            group.append(f"pin {pin.number} at {_shown(position)}")
    position = _shown((where.x, where.y))
    if (where.x, where.y) != (requested.x, requested.y):
        position += (
            f", moved to the connection grid of {_mm(to_mm(grid))} mm from "
            f"{_shown((requested.x, requested.y))}"
        )
    if touches:
        position += (
            ", not moved: the move to the connection grid takes a pin away from a "
            "connection point of the sheet"
        )
    elif snap_to_grid and off_grid:
        position += ", the pins of the symbol cannot all be on the connection grid"
    if connects:
        position += (
            "\n**Note:** after the move to the connection grid these pins are on a "
            f"connection point of the sheet, thus they connect there: {', '.join(connects)}."
        )

    off_grid_text = ""
    if off_grid:
        installed = _installed_off_grid(settings, kicad, version)
        off_grid_text = _off_grid_text(off_grid, settings, installed)
    off_grid_text += _no_connect_text(off_grid_nc, settings, version)

    open_error, saved = _save(cancelled, path, content, stamp)
    if open_error:
        return open_error

    shared = ""
    if not project.is_file():
        # sch_hierarchy cannot find a project outside the directory tree.
        shared = (
            f"\n**Note:** The project file {project.name} does not exist. The reference is "
            f"for the sheet {sheet.shown} of {project.with_suffix('.kicad_sch').name} as the "
            "schematic editor opens it with no project. If the schematic is a sub-sheet of a "
            "project in an other directory tree, KiCad shows the Reference field there "
            "until the user annotates the schematic.\n"
        )
    if sheet_count > 1:
        # SCH_SYMBOL::GetRef uses the Reference field for a path with no instance.
        shared += (
            f"\n**Note:** The hierarchy uses this schematic {sheet_count} times. Only "
            f"{sheet.shown} has the reference {reference}. KiCad shows the Reference field, "
            f"{reference}, also for the other sheets until the user annotates the schematic.\n"
        )
    return f"""✅ Component added successfully!

**File:** {file_path}
**Library:** {library_name}
**Symbol:** {symbol_name}
**Reference:** {reference}
**Value:** {value}
**Position:** {position}
**Orientation:** {_orientation_text(where)}
**Lib ID:** {lib_id}
**Sheet:** {sheet.shown}
**Symbol definition:** {definition}
**Pins:** {count_of(len(pins), "pin")} detected
{_junction_report(items)}{off_grid_text}{_grid_note(settings)}{shared}{saved}
"""


@mcp.tool()
@with_schematic_versions("file_path", write=True)
@with_library_versions
async def add_component_from_library(
    file_path: str,
    library_name: str,
    symbol_name: str,
    reference: str,
    value: str,
    footprint: str = "",
    x: float = 100,
    y: float = 100,
    unit: int = 1,
    sheet_path: str = "",
    snap_to_grid: bool = True,
    angle: int = 0,
    mirror: str = "",
) -> str:
    """Add a symbol of a KiCad symbol library to the schematic.

    The library comes from the library tables of the installed KiCad and of the
    project, as in the symbol chooser of KiCad: a library of the project table
    replaces a global library with the same name. A derived symbol gets the
    units, the pins and the drawings of its parents. When the schematic has the
    symbol in its lib_symbols section, the tool uses that definition. The tool
    gets the version of the installed KiCad from kicad-cli, to find the global
    library table.

    The placed symbol gets the fields of the library symbol (Datasheet,
    Description, user fields) at their library positions, the flags
    exclude_from_sim, in_bom, on_board and in_pos_files of the library symbol,
    and the reference of its sheet path, as KiCad places a symbol. The tool
    does not move the fields (KiCad: autoplace).

    The angle and the mirror are the orientation of the Symbol Properties dialog of
    KiCad: first the rotation counterclockwise, then the mirror. The pins and the
    fields turn and mirror with the body around the symbol origin, as the keys R, X
    and Y of the schematic editor do with no autoplace (SCH_SYMBOL::Rotate and
    SetOrientation): each field keeps its place next to the body. The angle and the
    justification of the field text stay as in the library: KiCad draws the text of a
    field at 90 or 270 degrees turned by 90 degrees, thus a text that is horizontal in
    the library is vertical on a symbol at 90 degrees, and KiCad changes the side of
    the justification for the mirror. This is what KiCad shows, not a defect.
    KiCad saves one form for each orientation: for example 180 degrees with the mirror
    x is 0 degrees with the mirror y. The output tells the form that the file gets.

    With KiCad 10.0, the copy of the library symbol and its fields are the text of a
    save of the library in kicad-cli (a library that KiCad did not save gets the
    texts of KiCad: no blanks at the ends of a mandatory field, the canonical field
    names, "<name>_1" for a second field of one name). kicad-cli saves the symbol
    with its parents one time (about 0.2 s), and again after a change of their text; a
    cache keeps the last saves.

    The connection grid is schematic.connection_grid_size of the project file
    (default 1.27 mm). ERC finds a pin off this grid (endpoint_off_grid).

    As the schematic editor of KiCad, the tool removes the part of a wire
    between two pins of the new symbol, and adds a junction where a pin is in
    the middle of a wire. The output tells each junction and each changed wire.
    CleanUp removes a junction at a pin where fewer than three wire directions
    meet (from KiCad 10.0.8, a wire through the point counts its two
    directions).

    The tool places the symbol in body style 1. It cannot place an other body style
    (De Morgan): tell the user to do this in KiCad. A file of KiCad 8 or 9 gets only 0
    degrees with no mirror (the rotation and the mirror are for KiCad 10 and later).
    One call places one unit: for the
    other units of a package, call the tool again with the same reference and the
    next unit. The tool does not check that the reference is unique in the project:
    run_erc finds a duplicate reference.

    When the hierarchy uses the sheet more than one time, only the sheet of
    sheet_path gets the reference. When KiCad loads the schematic, it gives the
    other uses of the sheet the same reference (the output tells it): the user
    annotates the schematic in KiCad to give them their references.

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file.
        library_name: The library name of the library tables.
        symbol_name: The symbol name in the library.
        reference: The reference, for example "R1".
        value: The text of the Value field.
        footprint: The footprint. Empty: the footprint of the library symbol.
        x, y: The position in mm of the symbol origin (the point (0, 0) of the
            library symbol), not of the body center or of a pin.
        unit: The unit, from 1 to the number of units of the symbol.
        sheet_path: Only for a sheet file that the hierarchy uses more than
            one time: the sheet that gets the reference, as the sheet names
            ("/Power/") or the UUID path. The error lists the sheet paths.
        snap_to_grid: True: move the symbol to the nearest position that puts
            its pins on the connection grid. When the move takes a pin away
            from a connection point of the sheet (a pin, a wire, a label), the
            symbol stays at x, y. False: use x, y as they are. The output
            tells the pins off the grid.
        angle: The rotation counterclockwise in degrees: 0, 90, 180 or 270.
        mirror: "" (no mirror), "x" (around the X axis: the top and the bottom
            change places; "Mirror Vertically", key Y in KiCad) or "y" (around the Y
            axis: the left and the right change places; "Mirror Horizontally", key X).

    Returns:
        The placed symbol, its position and orientation, the junctions and the changed wires,
        the pins off the connection grid, and the notes.
    """
    for field, text in (("Reference", reference), ("Value", value), ("Footprint", footprint)):
        if error := _field_error(field, text):
            return error
    if not (math.isfinite(x) and math.isfinite(y)):
        return f"❌ The position ({x}, {y}) is not a position in mm."
    if angle not in (0, 90, 180, 270):
        return f"❌ The angle {angle} is not 0, 90, 180 or 270."
    if mirror not in ("", "x", "y"):
        return f'❌ The mirror {mirror!r} is not "", "x" or "y".'
    try:
        return await _run_edit(
            _add_component_from_library_sync,
            file_path,
            library_name,
            symbol_name,
            reference,
            value,
            footprint,
            x,
            y,
            unit,
            sheet_path,
            snap_to_grid,
            angle,
            mirror,
        )
    except Exception as e:
        return error_answer(e, "Error adding component")


def _add_wire_sync(
    cancelled: threading.Event,
    file_path: str,
    points: list[tuple[float, float]],
    snap_to_grid: bool,
) -> str:
    """The work of add_wire. The function blocks (file reads, the parse, the
    save): the tool runs it with _run_edit."""
    if len(points) < 2:
        return "❌ A wire needs two or more points."
    for point in points:
        if not all(math.isfinite(value) for value in point):
            return f"❌ The point {tuple(point)} is not a position in mm."
    requested = [(iu(x), iu(y)) for x, y in points]
    if error := _zero_segment(requested, ""):
        return error

    path = Path(file_path)
    if not path.exists():
        return f"❌ The file {file_path} does not exist."
    content, stamp = read_for_write_stamped(path)
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        return version
    settings = _project_settings(path)
    if isinstance(settings, _NoGrid) and snap_to_grid:
        return f"❌ Cannot add the wire: {settings.reason}"
    try:
        root = parse(content)
        sheet = read_sheet(root, settings.wire_widths)
    except (InputError, KicadFileError) as e:
        return f"❌ Cannot add the wire: the sheet has an item that KiCad cannot read: {e}."
    final = requested
    if snap_to_grid:
        existing = sheet.connection_points()
        final = _snapped_wire(requested, settings.connection_grid, existing)
        if error := _zero_segment(final, " after the move to the connection grid"):
            return error

    segments = [
        Line(start, end, False, (0, "solid", (0.0, 0.0, 0.0, 0.0)), str(uuid.uuid4()), new=True)
        for start, end in itertools.pairwise(final)
    ]
    junctions_before = list(sheet.junctions)
    try:
        finish_wire(sheet, segments, _junction_rules(version), is_bus_label, kicad_cli_version_sync)
    except UnknownJunctionError as e:
        return f"❌ Cannot add the wire: {e}"
    added = [line for line in sheet.lines if line.new and line.node is None]
    # A wire of the file that the new wire extends (a wire inside it: no change), or
    # that a new wire takes in (CleanUp keeps the first line of the pair).
    merged = [line for line in sheet.lines if line.new and line.node is not None and line.moved]
    merged += [
        line
        for line in added
        if any(
            on_segment(old.original[0], (line.start, line.end))
            and on_segment(old.original[1], (line.start, line.end))
            and old.bus == line.bus
            for old in sheet.removed
        )
    ]
    file_changes = [line for line in sheet.lines if line.edited_in_file]
    if not (
        added or file_changes or sheet.removed or sheet.added_junctions or sheet.removed_junctions
    ):
        return (
            "✅ No change: the sheet has this wire already (KiCad: CleanUp removes a "
            "wire with the ends of an other wire)."
        )
    content = _apply_sheet(content, sheet, version)
    off_grid_text = ""
    if not isinstance(settings, _NoGrid):
        off_grid = [
            _shown(point)
            for point in dict.fromkeys(final)
            if not on_grid(point, settings.connection_grid)
        ]
        if off_grid:
            installed = _installed_off_grid(settings, None, version)
            off_grid_text = _off_grid_text(off_grid, settings, installed)
    open_error, saved = _save(cancelled, path, content, stamp)
    if open_error:
        return open_error

    lines = "".join(f"\n- {_shown(line.start)} to {_shown(line.end)}" for line in added)
    text = (
        f"✅ Wire added: {len(added)} segment{'s' if len(added) != 1 else ''}{lines}\n"
        if added
        else "✅ Wire added.\n"
    )
    if merged:
        text += (
            "\nThe wire is merged with a wire of the sheet on the same straight line "
            "(KiCad: CleanUp): "
            + ", ".join(f"{_shown(line.start)} to {_shown(line.end)}" for line in merged)
            + ".\n"
        )
    text += _junction_report(sheet)
    if isinstance(settings, _NoGrid):
        return text + _grid_note(settings) + saved
    grid = settings.connection_grid
    moves = [
        f"{_shown(old)} to {_shown(new)}"
        for old, new in zip(requested, final, strict=True)
        if old != new
    ]
    if moves:
        text += (
            f"\nPoints moved to the connection grid of {_mm(to_mm(grid))} mm: {', '.join(moves)}.\n"
        )
    connects = []
    if snap_to_grid:
        connects = _new_connections(list(zip(requested, final, strict=True)), existing)
        # A label connects anywhere on a wire, also without a junction.
        # A label or a junction connects in the middle of a wire, also without a new
        # junction.
        written = [(line.start, line.end) for line in sheet.lines if line.new]
        old_parts = [
            line.original
            for line in [*sheet.lines, *sheet.removed]
            if line.original and (line.new or line in sheet.removed)
        ]
        middles = [label.position for label in sheet.labels] + [
            point
            for point in junctions_before
            if point in sheet.junctions and point not in sheet.added_junctions
        ]
        for point in dict.fromkeys(middles):
            after = any(on_segment(point, segment) for segment in written)
            # Not new: on the requested wire, or on the part of the file of a wire
            # that the new wire extends.
            before = any(
                on_segment(point, segment)
                for segment in [*itertools.pairwise(requested), *old_parts]
            )
            if after and not before and point not in connects:
                connects.append(point)
    if connects:
        text += (
            "\n**Note:** after the move to the connection grid these points are on a "
            "connection point of the sheet, thus the wire connects there: "
            f"{', '.join(_shown(point) for point in connects)}.\n"
        )
    return text + off_grid_text + _grid_note(settings) + saved


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_wire(
    file_path: str,
    points: list[tuple[float, float]],
    snap_to_grid: bool = True,
) -> str:
    """Add a wire to the schematic: a line through two or more points.

    A KiCad wire has two points (SCH_LINE). The tool adds one wire for each
    segment, as KiCad saves a line with corners.

    As the schematic editor of KiCad, the tool merges the segments that are
    on one straight line, merges a new wire with a wire of the sheet on the
    same straight line that it touches, removes the part of a new wire
    between the two pins of a symbol with two pins, and adds a junction where
    three or more wire directions meet (a wire end or a pin in the middle of
    a wire). The output tells each junction and each changed wire.

    CleanUp removes a junction on a new wire where fewer than three wire
    directions meet. From KiCad 10.0.8 (and in the nightly builds), a wire
    through the junction counts its two directions: thus a junction where two
    wires cross with no break stays. With KiCad 8 to 10.0.7, it goes.

    The connection grid is schematic.connection_grid_size of the project file
    (default 1.27 mm). ERC finds a wire end off this grid (endpoint_off_grid).

    The tool adds wires only, not buses or bus entries. A wire that the sheet has
    already gives "No change".

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file.
        points: The points (x, y) in mm. Each point after the first ends a segment.
        snap_to_grid: True: move each point to the nearest point of the
            connection grid. A point on a connection point of the sheet (a
            pin, a wire end, a junction, a label) stays. A point in the middle
            of a wire moves only along the wire. A horizontal or vertical
            segment stays horizontal or vertical. False: use the points as
            they are. The output tells the points off the grid.

    Returns:
        The new segments, the junctions and the changed wires, the points that
        moved to the connection grid and the points off the grid, or "No change".
    """
    try:
        return await _run_edit(_add_wire_sync, file_path, points, snap_to_grid)
    except Exception as e:
        return error_answer(e, "Error adding wire")


def _add_label_sync(
    cancelled: threading.Event,
    file_path: str,
    text: str,
    x: float,
    y: float,
    orientation: float,
    snap_to_grid: bool,
) -> str:
    """The work of add_label. The function blocks (file reads, the parse, the
    save): the tool runs it with _run_edit."""
    path = Path(file_path)
    if not path.exists():
        return f"❌ The file {file_path} does not exist."
    angle = int(orientation)
    content, stamp = read_for_write_stamped(path)
    found = _label_position(path, content, x, y, snap_to_grid)
    if isinstance(found, str):
        return found
    point, where, note = found
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        return version
    saved = _label_text(path, text, version)
    label_entry = (
        f"\t(label {quote(saved.text)} (at {_xy(point)} {angle})\n"
        f"\t\t(effects (font (size {saved.size} {saved.size})) "
        f"(justify {label_justify('label', angle)}))\n"
        f'\t\t(uuid "{uuid.uuid4()}")\n'
        "\t)\n"
    )
    content = _insert_in_save_order(content, label_entry, version)

    open_error, written = _save(cancelled, path, content, stamp)
    if open_error:
        return open_error
    return f"✅ Label '{text}' added {where}{saved.note(text)}{note}{written}"


def _add_no_connect_sync(
    cancelled: threading.Event,
    file_path: str,
    reference: str,
    pin: str,
    x: float | None,
    y: float | None,
    snap_to_grid: bool,
) -> str:
    """The work of add_no_connect. The function blocks (file reads, the parse, the
    save): the tool runs it with _run_edit."""
    path = Path(file_path)
    if not path.exists():
        return f"❌ The file {file_path} does not exist."
    target = _resolve_label_target(path, reference, pin, x, y, snap_to_grid, "no-connect flag")
    if isinstance(target, str):
        return target
    content, stamp, point = target.content, target.stamp, target.point
    try:
        sheet = read_sheet(parse(content))
    except (InputError, KicadFileError) as e:
        return (
            f"❌ Cannot add the no-connect flag: the sheet has an item that KiCad cannot read: {e}."
        )
    # SCH_DRAWING_TOOLS::SingleClickPlace places no flag where the sheet has one
    # (SCH_SCREEN::GetItem with the accuracy 0), and SCHEMATIC::CleanUp removes a second
    # flag at the same point.
    if point in sheet.no_connects:
        return f"❌ The sheet has a no-connect flag at {_shown(point)}. The tool changed nothing."
    version = writable_schematic_version(path, content)
    if isinstance(version, str):
        return version
    item = f'(no_connect (at {_xy(point)}) (uuid "{uuid.uuid4()}"))'
    content = _insert_in_save_order(content, item, version)
    open_error, saved = _save(cancelled, path, content, stamp)
    if open_error:
        return open_error
    pin_points = {at for symbol in sheet.symbols for at in symbol.points}
    pin_points.update(at for sheet_pins in sheet.sheet_pins for at in sheet_pins)
    ends = {end for line in sheet.lines if not line.bus for end in (line.start, line.end)}
    check = ""
    if point not in pin_points and point not in ends:
        check = (
            "\n\n⚠️ No pin, no sheet pin and no wire end is at the point: ERC gives "
            "no_connect_dangling for a flag that connects to no item. Run run_erc."
        )
    return f"✅ No-connect flag added {target.where}{target.note}{saved}{check}"


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_no_connect(
    file_path: str,
    reference: str = "",
    pin: str = "",
    x: float | None = None,
    y: float | None = None,
    snap_to_grid: bool = True,
) -> str:
    """Add a no-connect flag (the "X" of "Place No Connect") to the schematic.

    Put the flag on a pin that has no connection by intent: ERC then gives no
    pin_not_connected for the pin. ERC gives no_connect_dangling for a flag that
    connects to no item, and no_connect_connected for a flag on a pin of a net with
    other pins: the answer tells when no pin and no wire end is at the point. The
    sheet cannot have two flags at one point: the tool then changes nothing (KiCad
    places no second flag there). A flag has no effect on the junctions. The tool finds
    the symbol by the Reference field in the file, as add_global_label.

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file.
        reference: The reference of the component, for example "U1". The flag goes on
            the connection point of the pin.
        pin: The pin number.
        x, y: Optional position in mm. With x and y, the tool does not use the
            reference and the pin.
        snap_to_grid: Only for x and y. True: move the flag to the nearest point of the
            connection grid of the project (default 1.27 mm), except on a connection
            point of the sheet (a pin, a wire, a label), as the editor does.

    Returns:
        The position of the flag, and a warning when no pin and no wire end is there.
    """
    if (x is None) != (y is None):
        return "❌ Give x and y together, or the reference and the pin."
    if x is None and not (reference and pin):
        return "❌ Give the reference and the pin of the flag, or x and y."
    try:
        return await _run_edit(_add_no_connect_sync, file_path, reference, pin, x, y, snap_to_grid)
    except Exception as e:
        return error_answer(e, "Error adding the no-connect flag")


@mcp.tool()
@with_schematic_versions("file_path", write=True)
async def add_label(
    file_path: str,
    text: str,
    x: float,
    y: float,
    orientation: float = 0,
    snap_to_grid: bool = True,
) -> str:
    """Add a local label (text label) to the schematic.

    The text goes from the point to the right at 0 degrees, up at 90, to the left at 180
    and down at 270, and KiCad keeps it upright: a label at 180 has its text to the left
    of the point (right justified), as KiCad draws it. This is correct, not a defect. The
    point is the connection point: put it on the end of a wire or on a pin. A label
    connects at each point of a wire, also in its middle: the tool adds no junction for
    it. A label on a bus names the bus.

    The file gets the text as the label dialog of KiCad 10 saves it: "/" as "{slash}",
    and a reference to a field of an other symbol ("${R1:VALUE}", the reference with the
    unit letter for a symbol of more than one unit: "${U1A:VALUE}") with the KIID path of
    that symbol, thus it stays correct when the symbols get new references. KiCad shows
    the given text: this is correct, not a defect (the output gives the text of the
    file). A reference that no symbol has stays. The tool refuses a reference that more
    than one symbol has (an annotation error), and a reference when it cannot read the
    full sheet hierarchy. The text size is the default text size of the schematic (the
    project setting). A file of KiCad 8 or 9 gets the text as it is, with the size 1.27 mm.

    KiCad must not have the schematic open: the tool refuses the write (the lock file
    of KiCad). The tool also refuses the write when the file changed after the tool read
    it. A schematic of an older file version than the installed KiCad writes is an
    error: the user converts it in KiCad first (the output gives the step).

    Args:
        file_path: The .kicad_sch file.
        text: The label text.
        x, y: The position in mm of the connection point.
        orientation: The angle: 0, 90, 180 or 270 (KiCad reads no other angle of a
            label). Use the angle that points away from the wire or the pin, thus the
            text does not cover them.
        snap_to_grid: True: move the label to the nearest point of the
            connection grid of the project (default 1.27 mm), except on a
            connection point of the sheet (a pin, a wire, a label). A label in the
            middle of a wire moves only along the wire.

    Returns:
        The position of the label.
    """
    if error := _multiline_label_error(text):
        return error
    if orientation not in LABEL_ANGLES:
        # SCH_IO_KICAD_SEXPR_PARSER: an other angle of a label gives an assert, and KiCad
        # reads the label at 0 (SPIN_STYLE::RIGHT).
        return (
            f"❌ The orientation {orientation} is not 0, 90, 180 or 270. KiCad saves a label "
            "only at these angles, and reads an other angle as 0."
        )
    try:
        return await _run_edit(_add_label_sync, file_path, text, x, y, orientation, snap_to_grid)
    except Exception as e:
        return error_answer(e, "Error adding label")
