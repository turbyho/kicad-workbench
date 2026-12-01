"""The orientation of a placed symbol, as the Symbol Properties dialog of KiCad 10 sets it.

SCH_EDIT_TOOL::EditProperties of KiCad 10.0.8 shows DIALOG_SYMBOL_PROPERTIES. Its OK
(TransferDataFromWindow) sets the orientation (SetOrientation of SYM_ORIENT_0, 90, 270 or
180, then SYM_MIRROR_X or SYM_MIRROR_Y) and copies back the fields with their text
positions relative to the symbol (the offsets in the frame of the symbol: the dialog
reads them with Offset(-position) and writes them with Offset(position)). The saver
writes SCH_FIELD::GetPosition: the offset in the new transform. The dialog does not
change the text angle or the justification of a field, cuts no wire and adds no
junction. The commit runs the CleanUp of the screen (sch_junctions.change_symbol).
After the dialog, EditProperties autoplaces the fields when the setting
"autoplace_fields.enable" is on (the default) and the symbol has autoplaced fields
(fields_autoplaced): the tool cannot do this (it cannot measure the text).
"""

import asyncio
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from ..errors import InputError
from ..parsers.bus_names import is_bus_label
from ..parsers.kicad_versions import release_of_schematic
from ..parsers.lib_symbols import library_pins
from ..parsers.sch_geometry import (
    Placement,
    body_style,
    definition_key,
    definitions,
    iu,
    on_grid,
    placed_symbols,
    placement,
    saved_orientation,
    symbol_transform,
    symbol_unit,
    transform_coordinate,
)
from ..parsers.sch_instances import PlacedInstance, SchematicFile, placed_instances
from ..parsers.sch_junctions import UnknownJunctionError, change_symbol, junction_symbol, read_sheet
from ..parsers.sexpr import Node, edited, parse, property_atoms, quote
from ..parsers.symbol_info import letter_reference
from ..server import mcp
from ..utils.file_versions import with_schematic_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem, kicad_cli_version_sync
from ..utils.kicad_lock import write_schematic, write_with_warning
from ..utils.sch_hierarchy import AmbiguousRootError, schematic_project_file
from ..utils.schematic_settings import schematic_settings
from ..utils.tool_errors import error_answer
from .schematic_editor import (
    _apply_sheet,
    _grid_note,
    _installed_off_grid,
    _junction_report,
    _junction_rules,
    _off_grid_text,
    _orientation_text,
    _relayout,
    _shown,
    _xy,
)
from .symbol_fields import converted_note, dialog_reference_texts, screens_of_files


def oriented_symbol(
    symbol: Node, old: Placement, new: Placement, texts: dict[int, str] | None = None
) -> str:
    """Return the text of a placed symbol with the orientation of new, as the Symbol
    Properties dialog of KiCad 10.0.8 sets it (module docstring).

    The (at x y angle) gets the angle and the (mirror ...) of the form that KiCad saves
    (saved_orientation). Each field keeps its offset in the frame of the symbol: the
    file has old position + T_old * offset, thus the offset is the inverse of T_old (the
    transpose: a TRANSFORM is a rotation or a mirror) of the file offset, and the new
    position is new position + T_new * offset. The text angle of the field stays.
    texts: the new text of a field by the offset of its (property ...)
    (dialog_reference_texts).

    Raises:
        InputError: An (at ...) of the symbol or of a field is not a number.
    """
    x1, y1, x2, y2 = symbol_transform(old)
    inverse = (x1, x2, y1, y2)
    transform = symbol_transform(new)
    angle, mirror = saved_orientation(new)
    at = symbol.first("at")
    edits = [(at.start, at.end, f"(at {at.value(0)} {at.value(1)} {angle})")]
    mirror_text = f"(mirror {mirror})" if mirror else ""
    mirror_node = symbol.first("mirror")
    if mirror_node is not None:
        edits.append((mirror_node.start, mirror_node.end, mirror_text))
    elif mirror_text:
        edits.append((at.end, at.end, " " + mirror_text))
    for prop in symbol.children("property"):
        if texts and prop.start in texts:
            atoms = property_atoms(prop)
            if len(atoms) > 1:
                edits.append((atoms[1].start, atoms[1].end, quote(texts[prop.start])))
            else:
                edits.append((atoms[0].end, atoms[0].end, " " + quote(texts[prop.start])))
        field_at = prop.first("at")
        if field_at is None:
            continue
        offset = transform_coordinate(
            inverse, iu(field_at.number(0, 0.0)) - old.x, iu(field_at.number(1, 0.0)) - old.y
        )
        dx, dy = transform_coordinate(transform, *offset)
        edits.append(
            (
                field_at.start,
                field_at.end,
                f"(at {_xy((old.x + dx, old.y + dy))} {field_at.value(2, '0')})",
            )
        )
    return edited(symbol, edits)


def find_placed(instances: list[PlacedInstance], reference: str, unit: int) -> PlacedInstance:
    """Return the placed symbol of the reference and the unit (0: the only unit).

    Raises:
        InputError: No such symbol, a duplicate reference, or a unit is necessary.
    """
    group = [i for i in instances if i.reference.upper() == reference.upper()]
    if not group:
        raise InputError(f"The project has no symbol with the reference {reference}.")
    name = group[0].reference
    if len({i.unit for i in group}) < len(group) or len({i.unit_count for i in group}) > 1:
        raise InputError(
            f"{name} is a duplicate reference (the same unit two times, or different unit "
            "counts). Annotate the schematic in KiCad first."
        )
    units = sorted(i.unit for i in group)
    if unit == 0:
        if len(units) > 1:
            raise InputError(
                f"{name} has the units {', '.join(map(str, units))}: give the unit. The "
                "dialog changes the orientation of one unit."
            )
        unit = units[0]
    for instance in group:
        if instance.unit == unit:
            return instance
    raise InputError(f"{name} has no unit {unit}: its units are {', '.join(map(str, units))}.")


def symbol_index(root: Node, symbol: Node) -> int:
    """Return the place of a placed symbol in Sheet.symbols (read_sheet: the placed symbols
    with a definition in lib_symbols, in the order of the file)."""
    defs = definitions(root)
    index = 0
    for node in placed_symbols(root):
        if defs.get(definition_key(node)) is None:
            continue
        if node.start == symbol.start:
            return index
        index += 1
    raise InputError("the symbol has no definition in lib_symbols")


@dataclass(frozen=True)
class PlacedForEdit:
    """A placed symbol of a project that a tool changes (placed_for_edit)."""

    project: Path
    instance: PlacedInstance
    screen: SchematicFile
    name: str  # the reference
    unit_text: str  # the letters of the unit of a package with more units, else ""
    others: list[str]  # the other references of the symbol (a shared sheet)
    instances: list[PlacedInstance]  # the placed symbols of the project


def placed_for_edit(
    path: Path, reference: str, unit: int, kicad: str, what: str
) -> PlacedForEdit | str:
    """Find a placed symbol of the project of a schematic for a change: the references of
    the schematic editor (placed_instances, "gui"), one unit (find_placed).

    Returns:
        The symbol, or the error ("❌ ..."): the root is not known, the sheet hierarchy
        cannot be read, the file has more than one screen, or it is a file of KiCad 8 or
        9 (what: the change for the message, for example "the orientation").

    Raises:
        InputError: No such reference or unit, or a duplicate reference.
    """
    try:
        project = schematic_project_file(path)
    except AmbiguousRootError as e:
        return f"❌ {e}. Give the root schematic of the project."
    instances, screens, problems = placed_instances(project, kicad, "gui")
    if problems:
        return (
            "❌ The tool cannot read the full sheet hierarchy, thus it cannot find each "
            "reference of a symbol: " + " ".join(problems) + " Correct it in KiCad first."
        )
    files, shared = screens_of_files(list(screens.values()))
    instance = find_placed(instances, reference, unit)
    name = instance.reference
    if instance.screen.key in shared:
        return (
            f"❌ KiCad loads the file {instance.file} of {name} under more than one name: "
            "KiCad keeps a copy of its symbols for each name, and the save of one copy "
            "removes the changes of the other. The tool does not change such a file. Give "
            "the file one name in all sheets."
        )
    screen = files[instance.file]
    if release_of_schematic(screen.version).series < 10:
        return (
            f"❌ The file {instance.file} is a schematic of KiCad 8 or 9: the tool changes "
            f"{what} only in a file of KiCad 10 or later."
        )
    if instance.symbol.first("uuid") is None:
        return f"❌ {name} has no UUID: save the schematic in KiCad first."
    return PlacedForEdit(
        project,
        instance,
        screen,
        name,
        letter_reference(instance.unit) if instance.unit_count > 1 else "",
        sorted({i.reference for i in instances if i.key == instance.key} - {name}),
        instances,
    )


def shared_note(found: PlacedForEdit, what: str) -> str:
    """The note about the other references of a symbol in a shared sheet, or ""."""
    if not found.others:
        return ""
    return (
        "\n**Note:** the symbol is in a sheet that the hierarchy uses more than one "
        f"time: {', '.join(found.others)} get the same {what} (KiCad keeps one symbol "
        "for all its references).\n"
    )


def _set_orientation_sync(
    cancelled: threading.Event,
    path: Path,
    reference: str,
    angle: int,
    mirror: str,
    unit: int,
    kicad: str,
) -> str:
    """The work of set_symbol_orientation. The function blocks (file reads, the parse, the
    save): the tool runs it off the event loop."""
    found = placed_for_edit(path, reference, unit, kicad, "the orientation")
    if isinstance(found, str):
        return found
    project, instance, screen = found.project, found.instance, found.screen
    name, unit_text = found.name, found.unit_text
    version = screen.version
    root, symbol = screen.root, instance.symbol
    content = root.source
    # The definition as read_sheet finds it (definitions of lib_symbols).
    definition = definitions(root).get(definition_key(symbol))
    if definition is None:
        return f"❌ {name} has no definition in the lib_symbols of {instance.file}."
    old = placement(symbol)
    new = Placement(old.x, old.y, angle, mirror)
    converted = dialog_reference_texts(instance, screen, found.instances)
    if symbol_transform(old) == symbol_transform(new) and not converted:
        return (
            f"✅ No change: {name}{unit_text} has the orientation "
            f"{_orientation_text(new)} already. The tool did not write the file."
        )
    new_text = oriented_symbol(
        symbol, old, new, {prop.start: after for _name, prop, _before, after in converted}
    )

    settings = schematic_settings(project)
    sheet = read_sheet(root, settings.wire_widths)
    index = symbol_index(root, symbol)
    # The connection points of the sheet without the symbol.
    others_sheet = read_sheet(root, settings.wire_widths)
    del others_sheet.symbols[index]
    existing = others_sheet.connection_points()
    new_pins = junction_symbol(parse(new_text), definition)
    try:
        change_symbol(
            sheet, index, new_pins, _junction_rules(version), is_bus_label, kicad_cli_version_sync
        )
    except UnknownJunctionError as e:
        return f"❌ Cannot change the orientation of {name}{unit_text}: {e}"
    content = _apply_sheet(content, sheet, version)
    uuid_text = symbol.first("uuid").value(0)
    for node in placed_symbols(parse(content)):
        if (node_uuid := node.first("uuid")) is not None and node_uuid.value(0) == uuid_text:
            content = (
                content[: node.start] + _relayout(content, node, new_text) + content[node.end :]
            )
            break

    # The pins of the unit of the symbol, before and after.
    moves = []
    pins = library_pins(definition, body_style(symbol), {symbol_unit(symbol)})
    for pin in pins:
        moves.append((pin, old.sheet_position(pin), new.sheet_position(pin)))
    lost = [
        f"pin {pin.number} at {_shown(before)}"
        for pin, before, after in moves
        if before in existing.points and after not in existing.points
    ]
    gained = [
        f"pin {pin.number} at {_shown(after)}"
        for pin, before, after in moves
        if after in existing.points and before not in existing.points
    ]
    middle = [
        f"pin {pin.number} at {_shown(after)}"
        for pin, _before, after in moves
        if after not in existing.points and existing.segments_at(after)
    ]
    off_grid = [
        f"pin {pin.number} at {_shown(after)}"
        for pin, _before, after in moves
        if pin.type != "no_connect" and not on_grid(after, settings.connection_grid)
    ]

    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, saved = write_with_warning(write_schematic, screen.file, content, screen.stamp)
    if open_error:
        return open_error

    if symbol_transform(old) == symbol_transform(new):
        heading = (
            f"✅ {name}{unit_text} has the orientation already; the OK of the Symbol "
            "Properties dialog of KiCad changes its fields (see the warning)"
        )
    else:
        heading = (
            f"✅ Orientation of {name}{unit_text} changed (as the Symbol Properties dialog "
            "of KiCad sets it)"
        )
    text = (
        f"{heading}\n\n"
        f"**File:** {instance.file}\n"
        f"**Position:** {_shown((old.x, old.y))}\n"
        f"**Before:** {_orientation_text(old)}\n"
        f"**After:** {_orientation_text(new)}\n"
        "**Pins:** "
        + ", ".join(f"{pin.number} {_shown(b)} → {_shown(a)}" for pin, b, a in moves)
        + "\n"
    )
    text += _junction_report(sheet)
    if lost:
        text += (
            "\n⚠️ **Warning:** these pins leave a connection point of the sheet (the wires "
            f"do not move, as in KiCad): {', '.join(lost)}.\n"
        )
    if gained:
        text += (
            f"\n**Note:** these pins are now on a connection point of the sheet, thus they "
            f"connect there: {', '.join(gained)}.\n"
        )
    if middle:
        text += (
            "\n⚠️ **Warning:** these pins are now in the middle of a wire: they do not "
            "connect to it, because the dialog adds no junction (the keys R, X and Y of "
            f"the schematic editor add one): {', '.join(middle)}.\n"
        )
    if off_grid:
        installed = _installed_off_grid(settings, kicad, version)
        text += _off_grid_text(off_grid, settings, installed)
    autoplaced = symbol.first("fields_autoplaced")
    if autoplaced is not None and autoplaced.value(0, "yes") == "yes":
        text += (
            f"\n**Note:** {name} has autoplaced fields (fields_autoplaced). After the "
            'dialog, KiCad with the setting "Automatically place symbol fields" on (the '
            "default) places them again; the tool keeps their offsets to the symbol, as "
            'KiCad with that setting off. To place them, use "Autoplace Fields" in KiCad.\n'
        )
    if converted:
        text += "\n⚠️ " + converted_note(f"{name}{unit_text}", [n for n, *_ in converted]) + "\n"
        if instance.unit_count > 1:
            text += (
                "The OK of the dialog also copies the fields to the other units of "
                f"{name} (SyncOtherUnits): the tool changes only this unit.\n"
            )
    text += shared_note(found, "orientation")
    return text + _grid_note(settings) + saved


@mcp.tool()
@with_schematic_versions("schematic_path", write=True)
async def set_symbol_orientation(
    schematic_path: str, reference: str, angle: int, mirror: str = "", unit: int = 0
) -> str:
    """Set the orientation (the rotation and the mirror) of a placed symbol, as the
    Symbol Properties dialog of KiCad 10 sets it.

    The angle and the mirror are the orientation of the dialog: first the rotation
    counterclockwise from the library orientation, then the mirror (not a step from the
    current orientation). The position of the symbol does not change. The pins turn and
    mirror around the symbol origin. Each field keeps its place next to the body (its
    offset in the frame of the symbol); the angle and the justification of the field
    text do not change: KiCad draws a text of a field at 90 or 270 degrees turned by 90
    degrees, and changes the side of the justification for the mirror. This is what
    KiCad shows, not a defect. KiCad saves one form for each orientation: for example
    180 degrees with the mirror x is 0 degrees with the mirror y. The output tells the
    form that the file gets.

    As the dialog, the tool does not move the wires, cuts no wire and adds no junction.
    The CleanUp of KiCad then removes a junction where fewer than three wire directions
    meet now, and merges two collinear wires that a pin no longer separates. A pin that
    leaves a connection point of the sheet is no longer connected there (the output
    tells it); a pin that comes to the end of a wire, a label or an other pin connects
    there; a pin in the middle of a wire does not connect (no junction). The keys R, X
    and Y of the schematic editor also add junctions and cut a wire between two pins:
    the tool does not do this.

    The tool changes one unit of a package: give the unit when the reference has more
    than one unit. The dialog of KiCad also copies the fields of the unit to the other
    units (SyncOtherUnits); the tool changes only the orientation. A symbol in a sheet
    that the hierarchy uses more than one time has one orientation for all its
    references (U201 and U301): the output tells the other references. When the symbol
    has autoplaced fields, KiCad places them again after the dialog when the setting
    "Automatically place symbol fields" is on (the default): the tool cannot do this,
    and keeps the field offsets (the output tells it).

    The OK of the dialog also saves each reference text to an other symbol
    ("${R1:VALUE}") in the fields of the unit as the KIID path of that symbol
    ("${/<uuid>/<uuid>:VALUE}"), thus it stays correct when the symbols get new
    references. The tool does this also when the orientation does not change, and the
    output gives a warning. The dialog of KiCad 10.0.8 saves the reference text (a
    defect of KiCad 10): the tool does not copy this defect.

    The tool finds the reference in the full project (the references of the schematic
    editor). It refuses a reference that is not in the project, a duplicate reference, a
    file that KiCad loads under more than one name, a project whose sheet hierarchy it
    cannot read, and a file of KiCad 8 or 9. The installed KiCad must be KiCad 10.0.
    KiCad must not have the schematic open (the lock file of KiCad), and the tool
    refuses the write when the file changed after the tool read it.

    Args:
        schematic_path: A .kicad_sch file of the project. The tool finds the reference
            in the full project.
        reference: The reference of the symbol, for example "R1".
        angle: The rotation counterclockwise in degrees: 0, 90, 180 or 270.
        mirror: "" (no mirror), "x" (around the X axis: the top and the bottom
            change places; "Mirror Vertically", key Y in KiCad) or "y" (around the Y
            axis: the left and the right change places; "Mirror Horizontally", key X).
        unit: The unit (1 for unit A). 0: the only unit of the reference.

    Returns:
        The orientation before and after, the pin positions, the removed junctions and
        the changed wires, the pins that leave or get a connection, and the notes.
    """
    if angle not in (0, 90, 180, 270):
        return f"❌ The angle {angle} is not 0, 90, 180 or 270."
    if mirror not in ("", "x", "y"):
        return f'❌ The mirror {mirror!r} is not "", "x" or "y".'
    if unit < 0:
        return f"❌ The unit {unit} is not a unit (0: the only unit, 1: unit A)."
    path = Path(os.path.abspath(os.path.expanduser(schematic_path)))
    if path.suffix != ".kicad_sch" or not path.is_file():
        return f"❌ The schematic {path} does not exist or is not a .kicad_sch file."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "set_symbol_orientation has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(
            _set_orientation_sync, cancelled, path, reference, angle, mirror, unit, kicad
        )
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except Exception as e:
        return error_answer(e, "Error")
