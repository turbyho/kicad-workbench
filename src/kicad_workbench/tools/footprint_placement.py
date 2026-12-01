"""The placement of footprints in a closed board, as the Footprint Properties dialog of
the PCB editor of KiCad 10.0.8 sets it (DIALOG_FOOTPRINT_PROPERTIES::
TransferDataFromWindow): the position, the orientation and the board side.

pcbnew of KiCad does the change (FOOTPRINT::SetPosition, Rotate, Flip) in a child
process and saves the board into a temporary folder. The tool takes only the changed
footprints from that save: the load of a board makes the text of each dimension again
in the locale of the process, which is not the locale of the PCB editor of the user.
Each changed footprint goes into the text of the file at its place in the order of
the save (BOARD_ITEM::ptr_cmp: the layer, then the UUID).
"""

import asyncio
import json
import math
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..errors import InputError, WorkbenchError
from ..parsers.sch_geometry import kiround
from ..parsers.sexpr import Node, parse
from ..server import mcp
from ..utils.file_stamp import read_stamped
from ..utils.file_versions import with_board_versions
from ..utils.kicad_cli import get_kicad_version, kicad_10_problem
from ..utils.kicad_lock import write_board, write_with_warning
from ..utils.kicad_python import (
    KicadPythonError,
    check_same_kicad,
    decode_python_output,
    result_line,
    run_kicad_python_sync,
)
from ..utils.kicad_text import read_kicad_json, text_for_write
from ..utils.library_tables import kicad_environment
from ..utils.tool_errors import error_answer

FlipDirection = Literal["left_right", "top_bottom"]

IU_PER_MM = 1_000_000  # pcbIUScale: 1 nm


class FootprintPlacement(BaseModel):
    """The placement of one footprint (as ipc_place_footprints)."""

    model_config = ConfigDict(extra="forbid")

    reference: str | None = Field(
        default=None, description="The reference of the footprint, for example U3."
    )
    uuid: str | None = Field(default=None, description="The UUID of the footprint (no reference).")
    x_mm: float | None = Field(
        default=None, description="The X position in mm (board coordinates)."
    )
    y_mm: float | None = Field(
        default=None, description="The Y position in mm (board coordinates)."
    )
    rotation_deg: float | None = Field(default=None, description="The orientation in degrees.")
    side: Literal["top", "bottom"] | None = Field(
        default=None, description='The side of the board: "top" or "bottom".'
    )


class PlacementError(WorkbenchError):
    """pcbnew refused the change, or the result needs data that is not in the file."""


_RESULT = "PLACEMENT="
_VERSION = "KICAD_VERSION="

# The child process: the steps of the dialog for each footprint, then the checks of the
# commit, then the save. stdin: JSON {"board", "output", "flip", "changes": [{"uuid",
# "x", "y", "angle", "side"}]}; stdout: the KiCad version and the result as JSON.
_SCRIPT = """\
import json
import sys
import pcbnew

data = json.loads(sys.stdin.read())
print("KICAD_VERSION=" + pcbnew.GetMajorMinorPatchVersion(), flush=True)
board = pcbnew.LoadBoard(data["board"])
footprints = {fp.m_Uuid.AsString(): fp for fp in board.GetFootprints()}
directions = {
    "left_right": pcbnew.FLIP_DIRECTION_LEFT_RIGHT,
    "top_bottom": pcbnew.FLIP_DIRECTION_TOP_BOTTOM,
}
problems = []
changed = []


def precision(value):
    # UNIT_BINDER::setPrecision of the orientation (SetPrecision( 3 )): the cast to
    # int64_t cuts the digits after the third decimal.
    return int(value * 1000) / 1000


def shown(value):
    # SetDoubleValue: setPrecision, then StringFromValue of DEGREES ("%.4f").
    return float("%.4f" % precision(value))


for change in data["changes"]:
    fp = footprints.get(change["uuid"])
    if fp is None:
        problems.append("pcbnew finds no footprint with the UUID " + change["uuid"])
        continue
    name = fp.GetReference()
    # Validate: the size and the thickness of each field.
    for field in fp.GetFields():
        size = min(abs(field.GetTextWidth()), abs(field.GetTextHeight()))
        if not 1000 <= field.GetTextWidth() <= 250000000 or not 1000 <= field.GetTextHeight() <= 250000000:
            problems.append(
                "the field " + field.GetName() + " of " + name + " has a text size out of "
                "0.001 mm to 250 mm: the dialog refuses OK"
            )
        if field.GetTextThickness() > int(size * 0.25 + 0.5):
            problems.append(
                "the field " + field.GetName() + " of " + name + " has a thickness that is "
                "too large for its size: the dialog refuses OK (Validate)"
            )
    clearance = fp.GetLocalClearance()
    if clearance is not None and clearance < 0:
        problems.append("the clearance of " + name + " is negative: the dialog refuses OK")
    # TransferDataToWindow: ConvertKIIDsToCrossReferences; TransferDataFromWindow:
    # ConvertCrossReferencesToKIIDs of the text of each field.
    for field in fp.GetFields():
        text = board.ConvertCrossReferencesToKIIDs(
            board.ConvertKIIDsToCrossReferences(field.GetText())
        )
        if text != field.GetText():
            field.SetText(text)
    if change["x"] is not None:
        fp.SetPosition(pcbnew.VECTOR2I(change["x"], change["y"]))
    # The attributes come from the controls of the dialog: the type (through hole, SMD
    # or other), board only, and the exclusions.
    attributes = fp.GetAttributes()
    kept = attributes & (
        pcbnew.FP_BOARD_ONLY
        | pcbnew.FP_EXCLUDE_FROM_POS_FILES
        | pcbnew.FP_EXCLUDE_FROM_BOM
        | pcbnew.FP_DNP
    )
    if attributes & pcbnew.FP_THROUGH_HOLE:
        kept |= pcbnew.FP_THROUGH_HOLE
    elif attributes & pcbnew.FP_SMD:
        kept |= pcbnew.FP_SMD
    if kept != attributes:
        fp.SetAttributes(kept)
    # The orientation: the dialog shows Normalize180 of the orientation and reads the
    # text again (or the typed value), with the precision; then Normalize and Rotate
    # when the value is not the orientation.
    if change["angle"] is None:
        current = pcbnew.EDA_ANGLE(fp.GetOrientation().AsDegrees(), pcbnew.DEGREES_T)
        current.Normalize180()
        value = precision(shown(current.AsDegrees()))
    else:
        value = precision(change["angle"])
    orient = pcbnew.EDA_ANGLE(value, pcbnew.DEGREES_T)
    orient.Normalize()
    if fp.GetOrientation().AsDegrees() != orient.AsDegrees():
        fp.Rotate(fp.GetPosition(), orient - fp.GetOrientation())
    if change["side"] is not None:
        back = change["side"] == "bottom"
        if back != (fp.GetLayer() == pcbnew.B_Cu):
            fp.Flip(fp.GetPosition(), directions[data["flip"]])
    changed.append(fp)
# BOARD_COMMIT::Push: the teardrops of the changed copper go, and the pads with
# teardrops enabled get new teardrops where a track connects. pcbnew of Python has no
# commit.
if any(zone.IsTeardropArea() for zone in board.Zones()):
    problems.append(
        "the board has teardrops: the commit of KiCad removes and makes again the "
        "teardrops at the changed copper (TEARDROP_MANAGER), and the tool cannot do this"
    )
elif not board.LegacyTeardrops():
    board.BuildConnectivity()
    connectivity = board.GetConnectivity()
    for fp in changed:
        for pad in fp.Pads():
            if pad.GetTeardropsEnabled() and len(connectivity.GetConnectedTracks(pad)) > 0:
                problems.append(
                    "the pad " + fp.GetReference() + "." + pad.GetNumber() + " has teardrops "
                    "enabled and a track connects to it: the commit of KiCad adds the "
                    "teardrops (UpdateTeardrops), and the tool cannot do this"
                )
# SaveBoard runs BuildConnectivity: the nets of the tracks, the vias and the copper
# shapes follow the pads (PropagateNets), as RecalculateRatsnest of the commit.
if not problems and not pcbnew.SaveBoard(data["output"], board, True):
    problems.append("pcbnew.SaveBoard failed")
print("PLACEMENT=" + json.dumps({"problems": problems}), flush=True)
"""


def _uuid(node: Node) -> str:
    found = node.first("uuid")
    return (found.value(0, "") if found is not None else "").lower()


def _reference(node: Node) -> str | None:
    for prop in node.children("property"):
        if prop.value(0) == "Reference":
            return prop.value(1)
    return None


def _side(node: Node) -> str:
    layer = node.first("layer")
    return "bottom" if layer is not None and layer.value(0) == "B.Cu" else "top"


def _nets(root: Node) -> dict[str, str]:
    """The net of each item of the board that has one, by its UUID: the tracks, the vias,
    the copper shapes and the zones (not the footprints: the tool takes them from the
    save of pcbnew)."""
    nets = {}
    for node in root.children():
        net = node.first("net")
        if node.head != "footprint" and net is not None:
            nets[_uuid(node)] = net.value(0, "")
    return nets


# The lists that PCB_IO_KICAD_SEXPR writes in the order of BOARD_ITEM::ptr_cmp (the type,
# the layer set, the UUID), where the layer set of a footprint or of a group can change.
_SORTED_HEADS = ("footprint", "group", "generator")


def _reordered(content: str, root: Node, saved: Node, texts: dict[str, str]) -> str:
    """The text of the file with the changed footprints (texts, by UUID) and each list of
    _SORTED_HEADS in the order of the save of pcbnew. The other items keep their text.

    Raises:
        PlacementError: The save of pcbnew has other items of such a list.
    """
    edits = []
    for head in _SORTED_HEADS:
        slots = root.children(head)
        order = [_uuid(n) for n in saved.children(head)]
        if sorted(order) != sorted(_uuid(n) for n in slots):
            raise PlacementError(f"the save of pcbnew has other {head} items than the file.")
        by_uuid = {_uuid(n): texts.get(_uuid(n), n.source[n.start : n.end]) for n in slots}
        edits += [(slot, by_uuid[uuid]) for slot, uuid in zip(slots, order, strict=True)]
    for slot, text in sorted(edits, key=lambda edit: edit[0].start, reverse=True):
        content = content[: slot.start] + text + content[slot.end :]
    return content


def _find(footprints: list[Node], placement: FootprintPlacement) -> Node:
    if (placement.reference is None) == (placement.uuid is None):
        raise InputError("Give the reference or the UUID of each footprint (one of the two).")
    if placement.uuid is not None:
        found = [n for n in footprints if _uuid(n) == placement.uuid.lower()]
        what = f"the UUID {placement.uuid}"
    else:
        found = [n for n in footprints if _reference(n) == placement.reference]
        what = f"the reference {placement.reference}"
    if len(found) != 1:
        raise InputError(
            f"The board has {len(found)} footprints with {what}"
            + (": give the UUID." if found else ".")
        )
    return found[0]


def _has_dimension(node: Node) -> bool:
    heads = ("dimension", "gr_dimension", "fp_dimension")
    return any(node.children(head) for head in heads)


def _auto_refill(kicad: str) -> bool:
    """PCBNEW_SETTINGS::m_AutoRefillZones: editing.auto_fill_zones of pcbnew.json of the
    installed KiCad (default false)."""
    path = kicad_environment(kicad).config_dir / "pcbnew.json"
    if not path.is_file():
        return False
    try:
        data = read_kicad_json(path)
    except (OSError, InputError):
        return False
    editing = data.get("editing") if isinstance(data, dict) else None
    value = editing.get("auto_fill_zones") if isinstance(editing, dict) else None
    return value is True


def _describe(node: Node) -> str:
    at = node.first("at")
    values = [a.text for a in at.atoms()] if at is not None else []
    x, y = (values + ["?", "?"])[:2]
    angle = values[2] if len(values) > 2 else "0"
    return f"({x}, {y}) mm, {angle}°, {_side(node)}"


def _placement_sync(
    cancelled: threading.Event,
    path: Path,
    placements: list[FootprintPlacement],
    flip_direction: str | None,
    kicad: str,
) -> str:
    """The work of set_footprint_placement (blocks: run it off the event loop)."""
    data, stamp = read_stamped(path)
    content = text_for_write(data, path)
    root = parse(content)
    footprints = root.children("footprint")
    changes = []
    chosen: list[Node] = []
    for placement in placements:
        node = _find(footprints, placement)
        if any(n is node for n in chosen):
            raise InputError(
                f"The footprint {_reference(node) or _uuid(node)} is in the list two times."
            )
        if (placement.x_mm is None) != (placement.y_mm is None):
            raise InputError("Give x_mm and y_mm together (the dialog sets the two).")
        values = (placement.x_mm, placement.y_mm, placement.rotation_deg)
        if any(v is not None and not math.isfinite(v) for v in values):
            raise InputError("x_mm, y_mm and rotation_deg must be finite numbers.")
        if placement.side is not None and flip_direction is None:
            if placement.side != _side(node):
                raise InputError(
                    'A change of the side needs flip_direction: the setting "Flip board '
                    'items" of the PCB editor (Preferences, PCB Editor, Editing Options: '
                    '"Left/right" or "Top/bottom").'
                )
        if _has_dimension(node):
            raise InputError(
                f"The footprint {_reference(node) or _uuid(node)} has a dimension: its text "
                "depends on the locale of KiCad, which is not in the file."
            )
        chosen.append(node)
        changes.append(
            {
                "uuid": _uuid(node),
                "x": None if placement.x_mm is None else kiround(placement.x_mm * IU_PER_MM),
                "y": None if placement.y_mm is None else kiround(placement.y_mm * IU_PER_MM),
                "angle": placement.rotation_deg,
                "side": placement.side,
            }
        )
    if _auto_refill(kicad):
        raise InputError(
            'The PCB editor has "Auto-refill zones" on (pcbnew.json, editing.auto_fill_zones): '
            "KiCad refills the zones at each change, and the tool cannot do this."
        )
    # The thread owns the temporary folder: a cancel does not stop pcbnew.
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as work:
        folder = Path(work)
        board = folder / path.name
        board.write_bytes(data)
        project = path.with_suffix(".kicad_pro")
        if project.is_file():
            shutil.copy(project, folder / project.name)
        output = folder / ("saved-" + path.name)
        request = {
            "board": str(board),
            "output": str(output),
            "flip": flip_direction or "top_bottom",
            "changes": changes,
        }
        result = run_kicad_python_sync(
            ["-c", _SCRIPT], timeout=300.0, input=json.dumps(request).encode("ascii")
        )
        version = result_line(result.stdout, _VERSION)
        line = result_line(result.stdout, _RESULT)
        if result.returncode != 0 or line is None or version is None:
            raise KicadPythonError(
                "pcbnew could not change the board:\n" + decode_python_output(result.stderr).strip()
            )
        check_same_kicad(version.strip(), "the Python with pcbnew", kicad)
        problems = json.loads(line)["problems"]
        if problems:
            raise PlacementError("; ".join(problems) + ".")
        saved = parse(text_for_write(output.read_bytes(), output))
    new_nodes = {_uuid(n): n for n in saved.children("footprint")}
    for node in chosen:
        if _uuid(node) not in new_nodes:
            raise PlacementError(f"the save of pcbnew has no footprint {_uuid(node)}.")
    # RecalculateRatsnest of the commit gives the tracks, the vias and the copper shapes
    # the net of the pads that they touch now (PropagateNets).
    old_nets, new_nets = _nets(root), _nets(saved)
    moved = sorted(u for u in old_nets if u in new_nets and old_nets[u] != new_nets[u])
    if moved:
        raise PlacementError(
            f"after the change, {len(moved)} item(s) of copper have an other net (for example "
            f"{moved[0]}: {old_nets[moved[0]]!r} to {new_nets[moved[0]]!r}): KiCad changes "
            "the net of the tracks, the vias and the copper shapes that touch the pads "
            "(PropagateNets), and the tool does not change items out of the footprints"
        )
    texts = {u: (n := new_nodes[u]).source[n.start : n.end] for u in (_uuid(c) for c in chosen)}
    new_content = _reordered(content, root, saved, texts)
    if new_content == content:
        return "✅ No change: the footprints have this placement already."
    if cancelled.is_set():
        return "❌ The tool call was cancelled: the tool did not change the file."
    open_error, warning = write_with_warning(write_board, path, new_content, stamp)
    if open_error:
        return open_error
    answer = (
        "✅ Placed the footprints (as the Footprint Properties dialog of KiCad)\n\n"
        f"**File:** {path}\n\n| Footprint | Before | After |\n|---|---|---|\n"
    )
    for node in chosen:
        new = new_nodes[_uuid(node)]
        answer += f"| {_reference(node) or _uuid(node)} | {_describe(node)} | {_describe(new)} |\n"
    answer += (
        "\nThe zone fills are not new: KiCad refills the zones at the next fill (DRC "
        "reports zones that are not filled again)."
    )
    return answer + warning


@mcp.tool()
@with_board_versions("board_path", write=True)
async def set_footprint_placement(
    board_path: str,
    footprints: list[FootprintPlacement],
    flip_direction: FlipDirection | None = None,
) -> str:
    """Set the position, the orientation and the board side of footprints in a closed
    board, as the Footprint Properties dialog of the PCB editor of KiCad 10 (key E, then
    OK) sets them. The board need not be open in KiCad.

    For each footprint (by its reference or its UUID), each value is optional:
    - x_mm and y_mm: the position of the footprint anchor in board coordinates (the
      coordinates of the file; the dialog shows them relative to the origin that the
      user selects for the display, the page origin by default).
    - rotation_deg: the orientation. The dialog keeps 3 decimals (it cuts the others:
      12.3456 gives 12.345) and rotates the footprint around its position by the
      difference (FOOTPRINT::Rotate): the pads and the texts turn with it. With no
      rotation_deg, the dialog reads the shown orientation again: an orientation of the
      file of -90 becomes 270 (a turn by 360 degrees, which can turn texts upright).
    - side: "top" or "bottom". A change of the side flips the footprint around its
      position (FOOTPRINT::Flip): the layers of its items go to the other side, and its
      orientation changes as KiCad flips. flip_direction must then be the setting "Flip
      board items" of the PCB editor (Preferences, PCB Editor, Editing Options):
      "left_right" (around the Y axis, the default of KiCad) or "top_bottom" (around
      the X axis). In pcbnew.json, editing.flip_left_right false is left/right and true
      is top/bottom.
    The dialog sets the values in this order: the position, then the orientation, then
    the side. The dialog also saves the text of each field with the KIID path for each
    reference to an other footprint (ConvertCrossReferencesToKIIDs), and it sets the
    attributes from its controls (a footprint with the two types through hole and SMD
    keeps through hole).

    pcbnew of KiCad does the change and saves the board in a temporary folder. The tool
    takes only the changed footprints from that save: the other items of the file keep
    their text (the PCB editor of the user can write the text of a dimension in an
    other locale). The footprints and the groups go into the order of the save (top
    before bottom, then by UUID). The tracks do not follow the footprint (the dialog
    does not drag them), and the zone fills are not new: refill the zones (KiCad, or
    ipc_refill_zones) and run DRC after the changes.

    The tool refuses a change that gives a track, a via or a copper shape an other net
    (the commit of KiCad gives them the net of the pad that they touch), a board with
    teardrops, a pad with teardrops enabled where a track connects after the change
    (the commit changes the teardrops), the setting "Auto-refill zones" of the PCB
    editor, a footprint with a dimension, a field that the dialog does not accept (a
    text size out of 0.001 to 250 mm, a thickness too large for the size), a negative
    clearance, a value that is not a finite number, and an installed KiCad that is not
    KiCad 10.0. It acts as the dialog with no variant selected. KiCad must not have
    the board open, and the tool refuses the write when the file changed after the tool
    read it.

    Args:
        board_path: The .kicad_pcb file.
        footprints: The footprints and their new values.
        flip_direction: The flip direction of the PCB editor, for a change of the side.

    Returns:
        A table of each footprint before and after, and the notes.
    """
    if not footprints:
        return "❌ footprints is empty. Give the footprints to place."
    path = Path(board_path)
    if path.suffix != ".kicad_pcb" or not path.is_file():
        return f"❌ The board {board_path} does not exist or is not a .kicad_pcb file."
    kicad = await get_kicad_version()
    if kicad_problem := kicad_10_problem(kicad, "set_footprint_placement has"):
        return f"❌ {kicad_problem}"
    cancelled = threading.Event()
    try:
        return await asyncio.to_thread(
            _placement_sync, cancelled, path, footprints, flip_direction, kicad
        )
    except asyncio.CancelledError:
        cancelled.set()
        raise
    except PlacementError as e:
        return f"❌ Cannot place the footprints: {e}"
    except Exception as e:
        return error_answer(e, "Error")
