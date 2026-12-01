"""The drag of the schematic editor of KiCad 10 (the key G): the steps of the cursor.

The drag (SCH_MOVE_TOOL with the mode DRAG, KiCad 10.0.8) moves the selected items and
keeps their connections: the wires at a moved point follow it with one end. The result
depends on the path of the cursor, thus the caller gives the steps of the cursor. The
rules here come from the behavior of KiCad 10.0.8 (eeschema/tools/sch_move_tool.cpp):

The start of the drag (initializeMoveOperation, setupItemsForDrag):

- Each selected item gives its connection points: all pins of the unit of a symbol, the
  selected ends of a line (one end, or the two ends), the point of a junction, a no-connect
  flag or a label. The labels come last.
- At each point (getConnectedDragItems), the items that can connect to the selected item
  join the drag. A wire or bus with an end at the point follows with that end, except when
  a junction that is not selected is at the point. A symbol pin, a junction or a label at
  the point of an item that is not a line gets a new wire of length zero from the point
  (only one for each point): its start follows the item. A selected label in the middle of
  a line gets such a wire too, and the line splits at the label with a new junction. A
  no-connect flag at the point follows. A label on a line that follows with one end moves
  with that line (it tracks the line).
- For each line of the drag (getConnectedItems), the items at its two ends are its
  attachments: only the junction when a junction is there (only the symbol when the
  junction is on a pin), else the lines with an end there that do not follow with that
  end, the symbols with a pin there, the no-connect flags there, and the labels on the
  line.

Each step of the cursor (performItemMove):

- When the sum of the steps changes its sign on an axis, the step goes back to zero on
  that axis first, then the rest. The step moves first on X, then on Y.
- For each part, the lines of the drag go in their order (the middle point by X, then by
  Y, increasing for a positive step, then the UUID). With a line mode of 90 or 45
  degrees, a line with one end in the drag that is not a new wire of the start gets the
  orthogonal drag first (see _ortho). Then each item moves: a line moves only its ends in
  the drag.
- A label that tracks a line keeps its place relative to the fixed end of the line, and
  stays on the line.

The orthogonal drag of a line (orthoLineDrag) when the part is not parallel to the line:
an attachment line that is parallel to the part (or has length zero) extends with the
fixed end; at a junction with no line, a new line from the fixed end does this. Two new
lines that become one again merge back. Else, for an orthogonal line with attachments,
two new lines make a bend one wire grid from the moved end (two grids for the second
line of the same step, and so on). A line with no attachment moves the fixed end too.

Two inputs are not in the file: the line mode and the wire grid of the schematic editor
(settings of the application). The caller gives them. The model refuses a drag whose
result depends on an order that the file does not give (the R-tree and the pointers of
KiCad), and the items that it does not model (sheets, sheet pins, bus entries).
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from ..errors import InputError
from .sch_geometry import Point, kiround, mm_text, on_segment
from .sch_junctions import Label, Line, Sheet, dangling_end, new_line


class UnknownDragError(InputError):
    """The drag depends on data that is not in the file, or on items that the model
    does not know."""


def _where(point: Point) -> str:
    return f"({mm_text(point[0])}, {mm_text(point[1])})"


def _add(a: Point, b: Point) -> Point:
    return (a[0] + b[0], a[1] + b[1])


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _parallel(part: Point, vector: Point) -> bool:
    """EDA_ANGLE( part ).IsParallelTo( EDA_ANGLE( vector ) ) for a part on one axis: a
    vector of length zero has the angle 0 (parallel to X)."""
    if part[1] == 0:  # A part on X.
        return vector[1] == 0
    return vector[0] == 0 and vector[1] != 0


def _vector(line: Line) -> Point:
    return (line.end[0] - line.start[0], line.end[1] - line.start[1])


@dataclass(eq=False)
class _Track:
    """A label that tracks a line of the drag (m_specialCaseLabels)."""

    label: Label
    line: Line | None
    original: Point
    line_start: Point
    line_end: Point
    moving_end: bool = False


@dataclass(eq=False)
class _State:
    """The drag flags of a line."""

    start: bool = False  # STARTPOINT
    end: bool = False  # ENDPOINT
    selected: bool = False  # In the selection of the user.
    by_drag: bool = False  # SELECTED_BY_DRAG
    new: bool = False  # IS_NEW
    changed: bool = False  # In m_changedDragLines (or a line of the selection).
    connector: bool = False  # A new wire of getConnectedDragItems.
    keyed: bool = False  # The line has a key in m_lineConnectionCache.
    stored: Point = (1, 0)  # The direction of the stored angle (StoreAngle).
    cache: list = field(default_factory=list)  # The attachments: (kind, item).


@dataclass
class DragItem:
    """An item of the selection of the user."""

    kind: str  # "symbol", "line", "label", "junction", "no_connect"
    symbol: int = -1  # The index of the symbol in Sheet.symbols.
    unit: int = 0  # The unit of the symbol.
    line: Line | None = None
    start: bool = False  # The start of the line is in the selection.
    end: bool = False  # The end of the line is in the selection.
    label: Label | None = None
    point: Point = (0, 0)  # The position of a junction or a no-connect flag.


@dataclass
class DragResult:
    """The result of the steps: the items that moved, and the new and changed lines."""

    delta: Point  # The sum of the steps.
    # The end points of the items of the drag before it (setupItemsForMove).
    internal_points: list[Point]
    # The junctions of recordRedundantJunctions: (point, line, at the start).
    hidden: list[tuple[Point, Line, bool]]
    labels: list[tuple[Label, Point]]  # Each moved label and its old position.
    no_connects: list[tuple[Point, Point]]  # Each moved no-connect flag: old, new.
    junctions: list[tuple[Point, Point]]  # Each moved junction: old, new.
    # The lines of the selection of the user, the new lines and the changed lines
    # (selectionCopy of finalizeMoveOperation: the drag additions left the selection).
    lines: list[Line]
    cleanup_lines: list[Line]  # All lines that the drag changed or made.
    selected: frozenset[int]  # The ids of the lines of the selection of the user.
    moving: frozenset[int]  # The ids of the lines with IS_MOVING (the lines of the drag).
    new: frozenset[int]  # The ids of the new lines with IS_NEW (getConnectedDragItems).
    selected_junctions: list[Point]  # The new points of the selected junctions.


class _Drag:
    def __init__(
        self,
        sheet: Sheet,
        items: list[DragItem],
        grid: int,
        constrained: bool,
        bus_label: Callable[[str], bool],
    ):
        self.sheet = sheet
        self.items = items
        self.grid = grid
        self.constrained = constrained
        self.bus_label = bus_label
        self.states: dict[int, _State] = {id(line): _State() for line in sheet.lines}
        self.selection: list[Line] = []  # The lines of the selection, in their order.
        self.tracks: dict[int, _Track] = {}  # By id of the label.
        self.labels: list[Label] = []  # The labels of the drag, not tracked.
        self.no_connects: list[Point] = []  # The no-connect flags of the drag.
        self.new_lines: list[Line] = []  # m_newDragLines
        self.changed_lines: list[Line] = []  # m_changedDragLines
        # A line that a selected label splits, and its new piece (not in the selection).
        self.split_lines: list[Line] = []
        self.new_wires: list[Line] = []  # The new lines of makeNewWire (IS_NEW).
        self.offset: Point = (0, 0)
        self.selected_symbols = {item.symbol for item in items if item.kind == "symbol"}
        self.selected_junctions = [item.point for item in items if item.kind == "junction"]
        self.selected_labels = [id(item.label) for item in items if item.kind == "label"]
        self.selected_no_connects = [item.point for item in items if item.kind == "no_connect"]

    # -- the states and the lines ------------------------------------------------

    def state(self, line: Line) -> _State:
        return self.states.setdefault(id(line), _State())

    def _new_line(self, start: Point, end: Point, bus: bool, keyed: bool = True) -> Line:
        """A new line of the drag (IS_NEW). keyed: the drag gives it attachments."""
        line = new_line(start, end, bus)
        self.sheet.lines.append(line)
        self.states[id(line)] = _State(new=True, keyed=keyed)
        return line

    def _in_selection(self, line: Line) -> bool:
        return any(line is other for other in self.selection)

    # -- the tests of KiCad -------------------------------------------------------

    def _hit(self, line: Line, point: Point) -> bool:
        """SCH_LINE::HitTest( point, 1 ): the pen width of a wire with no own width
        comes from its net class, which the file does not give."""
        if point in (line.start, line.end) or on_segment(point, (line.start, line.end)):
            return True
        width = line.stroke[0] if line.stroke and line.stroke[0] else None
        if width is not None:
            limits = (width, width)
        else:
            limits = self.sheet.bus_widths if line.bus else self.sheet.wire_widths
        distance = _distance(line, point)
        if distance <= 1 + limits[0] // 2:
            return True
        if distance > 1 + limits[1] // 2:
            return False
        raise UnknownDragError(
            f"the point {_where(point)} is near the {_line_name(line)} from "
            f"{_where(line.start)} to {_where(line.end)}, not on it: KiCad finds it on the "
            "line only within the pen width of the net class, which the file does not give."
        )

    def _symbol_at(self, index: int, point: Point) -> bool:
        """SCH_SYMBOL::IsConnected: a pin that is not a no-connect pin is at the point."""
        symbol = self.sheet.symbols[index]
        if point in symbol.uncertain:
            raise UnknownDragError(
                f"a symbol has a hidden pin at {_where(point)} outside its box, or a pin there "
                "only in some units: KiCad finds it there only in some cases."
            )
        return point in symbol.connected

    def _check_unknown(self, point: Point) -> None:
        """Refuse a point where the drag meets an item that the model does not know."""
        if any(point in pins for pins in self.sheet.sheet_pins):
            raise UnknownDragError(
                f"a sheet pin is at {_where(point)}: the tool does not drag sheets and sheet pins."
            )
        for entry in self.sheet.entries:
            if point in (entry.position, entry.end):
                raise UnknownDragError(
                    f"a bus entry is at {_where(point)}: the tool does not drag bus entries."
                )

    def _check_line(self, line: Line) -> None:
        for pins in self.sheet.sheet_pins:
            for pin in pins:
                if on_segment(pin, (line.start, line.end)):
                    raise UnknownDragError(
                        f"a sheet pin is at {_where(pin)} on a line of the drag: the tool "
                        "does not drag sheets and sheet pins."
                    )
        for entry in self.sheet.entries:
            for point in (entry.position, entry.end):
                if on_segment(point, (line.start, line.end)):
                    raise UnknownDragError(
                        f"a bus entry is at {_where(point)} on a line of the drag: the tool "
                        "does not drag bus entries."
                    )

    # -- the start of the drag ----------------------------------------------------

    def setup(self) -> None:
        for item in self.items:
            if item.kind == "line":
                state = self.state(item.line)
                state.selected = True
                state.start = state.start or item.start
                state.end = state.end or item.end
                self.selection.append(item.line)
                self._check_line(item.line)
        for item in self.items:
            if item.kind == "label":
                continue
            for point in self._points(item):
                self._connect(item, point)
        for item in self.items:
            if item.kind == "label":
                self._connect(item, item.label.position)

    def _points(self, item: DragItem) -> list[Point]:
        if item.kind == "symbol":
            return list(self.sheet.symbols[item.symbol].unit_points[item.unit])
        if item.kind == "line":
            return [
                p for p, flag in ((item.line.start, item.start), (item.line.end, item.end)) if flag
            ]
        return [item.point]

    def _can_connect(self, kind: str, line: Line | None, item: DragItem) -> bool:
        """CanConnect of a candidate (kind, and its line) with the selected item."""
        selected = item.kind
        selected_line = item.line
        if kind == "line":
            if selected == "line":
                return line.bus == selected_line.bus
            if selected in ("symbol", "no_connect"):
                return not line.bus
            return True  # A junction or a label: a wire or a bus.
        if kind == "symbol":
            if selected == "line":
                return not selected_line.bus
            return selected in ("no_connect", "junction", "symbol", "label")
        if kind == "junction":
            return selected in ("line", "symbol", "label")
        if kind == "label":
            return selected in ("line", "symbol", "label")
        if kind == "no_connect":
            if selected == "line":
                return not selected_line.bus
            return selected == "symbol"
        return False

    def _connect(self, item: DragItem, point: Point) -> None:
        """getConnectedDragItems for one connection point of a selected item."""
        self._check_unknown(point)
        sheet = self.sheet
        unselected_junction = any(
            junction == point and junction not in self.selected_junctions
            for junction in sheet.junctions
        ) and self._can_connect("junction", None, item)
        # The fixed items that get a new wire to the point (the first one of an order
        # that the file does not give), and a selected label in the middle of a line.
        fixed: list[tuple[str, bool]] = []  # (what, on a bus)
        splits: list[Line] = []
        newly: list[Line] = []  # The lines that join the drag at this point.
        for line in list(sheet.lines):
            if item.kind == "line" and line is item.line:
                continue
            if not self._can_connect("line", line, item):
                continue
            state = self.state(line)
            if point in (line.start, line.end):
                if unselected_junction:
                    continue
                if line.start == point:
                    state.start = True
                else:
                    state.end = True
                if state.selected or state.by_drag:
                    continue
                state.by_drag = True
                self.selection.append(line)
                newly.append(line)
                self._check_line(line)
            elif item.kind == "label" and not unselected_junction and self._hit(line, point):
                if not state.selected and not state.by_drag:
                    splits.append(line)
        for index in range(len(sheet.symbols)):
            if index in self.selected_symbols or not self._can_connect("symbol", None, item):
                continue
            if self._symbol_at(index, point):
                fixed.append(("symbol", False))
        for junction in sheet.junctions:
            if junction == point and junction not in self.selected_junctions:
                if self._can_connect("junction", None, item):
                    fixed.append(("junction", self._bus_junction(point)))
        # A label at the point that a new line of the drag also holds: KiCad takes it as a
        # fixed item (a new wire) or tracks it with the line, in the order of the pointers.
        both = [
            label
            for label in sheet.labels
            if newly
            and item.kind != "line"
            and label.position == point
            and label.kind != "directive_label"
            and id(label) not in self.selected_labels
            and id(label) not in self.tracks
            and not any(label is other for other in self.labels)
            and self._can_connect("label", None, item)
        ]
        for line in newly:
            self._track_labels(line)
        for label in sheet.labels:
            if id(label) in self.selected_labels or id(label) in self.tracks:
                continue
            if any(label is other for other in self.labels):
                continue
            if not self._can_connect("label", None, item):
                continue
            if item.kind == "line":
                self._label_on_selected_line(label, item.line)
            elif label.position == point and label.kind != "directive_label":
                fixed.append(("label", self.bus_label(label.text)))
        if both and not fixed:
            raise UnknownDragError(
                f"the label at {_where(point)} is on a wire that follows the drag there: "
                "KiCad adds a new wire to the label or moves the label with the wire, in an "
                "order that the file does not give."
            )
        if both and len({self.bus_label(lb.text) for lb in both} | {b for _w, b in fixed}) > 1:
            raise UnknownDragError(
                f"the items at {_where(point)} give a new wire or a new bus: KiCad selects "
                "one of them in an order that the file does not give."
            )
        for nc in sheet.no_connects:
            if nc == point and nc not in self.selected_no_connects and nc not in self.no_connects:
                if self._can_connect("no_connect", None, item):
                    self.no_connects.append(nc)
        if splits and fixed:
            raise UnknownDragError(
                f"the selected label at {_where(point)} is on a line and on an other item: "
                "KiCad adds one or two new wires there in an order that the file does not give."
            )
        if len(splits) > 1:
            raise UnknownDragError(
                f"the selected label at {_where(point)} is on more than one line: KiCad splits "
                "them in an order that the file does not give."
            )
        selected_bus = (item.kind == "line" and item.line.bus) or (
            item.kind == "label" and self.bus_label(item.label.text)
        )
        if splits:
            self._split(splits[0], point, bool(selected_bus))
        elif fixed:
            if len({bus for _what, bus in fixed}) > 1:
                raise UnknownDragError(
                    f"the items at {_where(point)} give a new wire or a new bus: KiCad selects "
                    "one of them in an order that the file does not give."
                )
            connector = self._new_line(point, point, fixed[0][1] or selected_bus)
            state = self.state(connector)
            state.connector = state.by_drag = state.start = True
            self.selection.append(connector)
            self.new_wires.append(connector)

    def _bus_junction(self, point: Point) -> bool:
        if any(line.bus and on_segment(point, (line.start, line.end)) for line in self.sheet.lines):
            raise UnknownDragError(
                f"the junction at {_where(point)} is on a bus: KiCad gives it the bus layer only "
                "in some cases, which the file does not give."
            )
        return False

    def _split(self, line: Line, point: Point, bus_label: bool) -> None:
        """A selected label in the middle of a line: a new wire that follows the label,
        and the line splits at the point with a new junction."""
        if point not in (line.start, line.end) and not on_segment(point, (line.start, line.end)):
            raise UnknownDragError(
                f"the selected label at {_where(point)} is near a line, not on it: KiCad splits "
                "the line at a point that is not on it."
            )
        connector = self._new_line(point, point, line.bus or bus_label)
        state = self.state(connector)
        state.connector = state.by_drag = state.start = True
        vector = _vector(line)
        state.stored = (-vector[1], vector[0])  # The angle of the line + 90 degrees.
        self.selection.append(connector)
        self.new_wires.append(connector)
        if point in (line.start, line.end):
            self.state(connector).cache = [("line", line)]
            self.state(line).cache = [("line", connector)]
            return
        old_end = line.end
        line.end = point
        line.changed = True
        self.split_lines.append(line)
        piece = self._new_line(point, old_end, line.bus, keyed=False)
        self.split_lines.append(piece)
        self.new_wires.append(piece)
        self.sheet.junctions.append(point)
        self.sheet.added_junctions.append(point)

    def _track_labels(self, line: Line) -> None:
        """The labels on a line that follows with one end track the line."""
        for label in self.sheet.labels:
            if id(label) in self.selected_labels or id(label) in self.tracks:
                continue
            if any(label is other for other in self.labels):
                continue
            if self._hit(line, label.position):
                self.tracks[id(label)] = _Track(label, line, label.position, line.start, line.end)

    def _label_on_selected_line(self, label: Label, line: Line) -> None:
        """A label on a selected line: it moves with the line, or tracks it when one end
        of the line is fixed."""
        if not self._hit(line, label.position):
            return
        state = self.state(line)
        if (not state.start and label.position == line.start) or (
            not state.end and label.position == line.end
        ):
            return
        if state.start and state.end:
            self.labels.append(label)
        else:
            self.tracks[id(label)] = _Track(label, line, label.position, line.start, line.end)

    def caches(self) -> None:
        """StoreAngle and the attachments of each line of the selection."""
        for line in self.selection:
            state = self.state(line)
            state.keyed = True
            if not line.null:
                state.stored = _vector(line)
            for point in (line.start, line.end):
                state.cache += self._attachments(line, point)

    def _attachments(self, line: Line, point: Point) -> list:
        """getConnectedItems: the attachments of a line at one of its ends."""
        sheet = self.sheet
        self._check_unknown(point)
        junctions = [j for j in sheet.junctions if j == point]
        symbols = [i for i in range(len(sheet.symbols)) if self._symbol_at(i, point)]
        if junctions and symbols:
            if len(symbols) > 1:
                raise UnknownDragError(
                    f"more than one symbol has a pin at the junction at {_where(point)}: KiCad "
                    "uses one of them in an order that the file does not give."
                )
            return [("symbol", symbols[0])]
        if junctions:
            return [("junction", point)]
        found: list = []
        for other in sheet.lines:
            if other is line or other.bus != line.bus:
                continue
            state = self.state(other)
            if (state.start and point == other.start) or (state.end and point == other.end):
                continue
            if point in (other.start, other.end):
                found.append(("line", other))
        for label in sheet.labels:
            if self._hit(line, label.position):
                found.append(("label", label))
        if not line.bus:
            found += [("symbol", index) for index in symbols]
            found += [("no_connect", nc) for nc in sheet.no_connects if nc == point]
        return found

    # -- the steps -------------------------------------------------------------------

    def step(self, delta: Point) -> None:
        """performItemMove for one cursor event."""
        parts: list[Point] = []
        for axis in (0, 1):
            old = self.offset[axis]
            new = old + delta[axis]
            if (old < 0) != (new < 0):
                parts += [_axis(axis, -old), _axis(axis, delta[axis] + old)]
            else:
                parts.append(_axis(axis, delta[axis]))
        self.offset = _add(self.offset, delta)
        bends = [1, 1]
        for part in parts:
            if part == (0, 0):
                continue
            for line in self._sorted(delta):
                state = self.state(line)
                if (
                    self.constrained
                    and state.start != state.end
                    and not (state.by_drag and state.new)
                ):
                    self._ortho(line, part, bends)
                if state.start:
                    line.start = _add(line.start, part)
                if state.end:
                    line.end = _add(line.end, part)
            self._move_tracks(part)

    def _sorted(self, delta: Point) -> list[Line]:
        """GetItemsSortedByTypeAndXY for the lines: the middle point, then the KIID."""

        def key(line: Line) -> tuple:
            x = _half(line.start[0] + line.end[0])
            y = _half(line.start[1] + line.end[1])
            return (x if delta[0] >= 0 else -x, y if delta[1] >= 0 else -y, line.uuid.lower())

        return sorted((line for line in self.selection if line in self.sheet.lines), key=key)

    def _ortho(self, line: Line, part: Point, bends: list[int]) -> None:
        """orthoLineDrag for a line with one end in the drag."""
        if _parallel(part, _vector(line)) and not line.null:
            return
        state = self.state(line)
        fixed = line.end if state.start else line.start
        moved = line.start if state.start else line.end
        found_attachment = bool(state.cache)
        found_junction = any(kind == "junction" for kind, _item in state.cache)
        found = self._found_line(state.cache, part)
        prefer_original = (
            found is not None and found.null and line.null and _parallel(part, state.stored)
        )
        if found is None and found_junction:
            found = self._new_line(fixed, fixed, line.bus)
            self.new_lines.append(found)
            self.state(found).cache = state.cache
            state.cache = [("line", found)]
        if found is not None and not prefer_original:
            found_state = self.state(found)
            # aCommit->Modify does not set IS_CHANGED: each found line that is not new
            # and not in the selection joins m_changedDragLines (a set).
            if not found_state.new and not self._in_selection(found):
                found.changed = True
                if not any(found is c for c in self.changed_lines):
                    self.changed_lines.append(found)
            if found.start == fixed:
                found.start = _add(found.start, part)
            elif found.end == fixed:
                found.end = _add(found.end, part)
            # The attachments of the found line exist for a new line and for a line of
            # the selection (m_lineConnectionCache.count is 1): the first one can be the
            # first line of a bend.
            bend = None
            if found_state.keyed:
                if not found_state.cache:
                    raise UnknownDragError(
                        f"the line from {_where(found.start)} to {_where(found.end)} follows "
                        "the drag with no attachment: KiCad reads an attachment that does not "
                        "exist (an undefined result)."
                    )
                kind, first = found_state.cache[0]
                bend = first if kind == "line" else None
            if found_state.new and found.null and bend is not None and self.state(bend).new:
                if state.start:
                    line.end = bend.end
                else:
                    line.start = bend.end
                for track in self.tracks.values():
                    if track.line is bend or track.line is found:
                        track.line = line
                        track.line_start, track.line_end = line.start, line.end
                state.cache = self.state(bend).cache
                self.state(bend).cache = []
                found_state.cache = []
                for gone in (bend, found):
                    self.sheet.lines.remove(gone)
                    self.new_lines = [n for n in self.new_lines if n is not gone]
            elif state.start:
                line.end = _add(line.end, part)
            else:
                line.start = _add(line.start, part)
        elif line.null:
            pass
        elif found_attachment and (line.start[0] == line.end[0] or line.start[1] == line.end[1]):
            x_move = (abs(fixed[0] - moved[0]) - bends[0] * self.grid) * _sign(moved[0] - fixed[0])
            y_move = (abs(fixed[1] - moved[1]) - bends[1] * self.grid) * _sign(moved[1] - fixed[1])
            corner = _add(fixed, (x_move, y_move))
            a = self._new_line(corner, fixed, line.bus)
            b = self._new_line(_add(corner, part), corner, line.bus)
            self.state(b).start = True
            self.new_lines += [a, b]
            bends[0] += part[1] != 0
            bends[1] += part[0] != 0
            shift = (part[0] or x_move, part[1] or y_move)
            if state.start:
                line.end = _add(line.end, shift)
            else:
                line.start = _add(line.start, shift)
            for kind, label in state.cache:
                if kind != "label" or id(label) not in self.tracks:
                    continue
                track = self.tracks[id(label)]
                if label.position == moved:
                    track.moving_end = True
                else:
                    track.line, track.line_start, track.line_end = a, a.start, a.end
            self.state(a).cache = state.cache
            self.state(b).cache.append(("line", a))
            state.cache = [("line", b)]
        elif not found_attachment:
            if state.start:
                line.end = _add(line.end, part)
            else:
                line.start = _add(line.start, part)

    def _found_line(self, cache: list, part: Point) -> Line | None:
        """The attachment line that the orthogonal drag extends: a line parallel to the
        part (the last one), else a line of length zero (the first one)."""
        lines: list[Line] = []
        for kind, item in cache:
            if kind == "line" and not any(item is other for other in lines):
                lines.append(item)
        parallel = [ln for ln in lines if _parallel(part, _vector(ln)) and not ln.null]
        if len(parallel) > 1:
            raise UnknownDragError(
                f"more than one line at {_where(parallel[0].start)} can follow the drag: "
                "KiCad selects one of them in an order that the file does not give."
            )
        if parallel:
            return parallel[0]
        null = [ln for ln in lines if ln.null]
        if len(null) > 1:
            raise UnknownDragError(
                f"more than one line of length zero at {_where(null[0].start)} can follow the "
                "drag: KiCad selects one of them in an order that the file does not give."
            )
        return null[0] if null else None

    def _move_tracks(self, part: Point) -> None:
        """The labels that track a line after each part of a step."""
        for track in self.tracks.values():
            line = track.line
            if line is None:
                continue
            label = track.label
            if track.moving_end:
                label.position = _add(label.position, part)
                if (
                    not line.null
                    and self._hit(line, track.original)
                    and track.original not in (line.start, line.end)
                ):
                    track.moving_end = False
                    label.position = track.original
                    track.line_start, track.line_end = line.start, line.end
                continue
            start_delta = (line.start[0] - track.line_start[0], line.start[1] - track.line_start[1])
            end_delta = (line.end[0] - track.line_end[0], line.end[1] - track.line_end[1])
            if start_delta == end_delta:
                label.position = _add(track.original, start_delta)
                continue
            start_drags = self.state(line).start
            label.position = _add(track.original, end_delta if start_drags else start_delta)
            if not self._hit(line, label.position):
                label.position = _nearest(line, label.position)
                if label.position == (line.start if start_drags else line.end):
                    track.moving_end = True

    # -- the result --------------------------------------------------------------------

    def selection_dangling(self) -> None:
        """setupItemsForMove: the dangling state of each wire of the selection, against
        the end points of the items of the selection only (UpdateDanglingState)."""
        ends: list[tuple[object, Point]] = []
        for line in self.selection:
            if not line.bus:
                ends += [(line, line.start), (line, line.end)]
        for item in self.items:
            if item.kind == "symbol":
                symbol = self.sheet.symbols[item.symbol]
                ends += [(item, p) for p in symbol.unit_points[item.unit]]
            elif item.kind in ("junction", "no_connect"):
                ends.append((item, item.point))
            elif item.kind == "label":
                ends.append((item, item.label.position))
        ends += [(t, t.label.position) for t in self.tracks.values()]
        ends += [(label, label.position) for label in self.labels]
        ends += [(nc, nc) for nc in self.no_connects]
        for line in self.selection:
            if not line.bus:
                line.dangling = tuple(
                    not any(p == point and owner is not line for owner, p in ends)
                    for point in (line.start, line.end)
                )

    def internal_points(self) -> list[Point]:
        """setupItemsForMove: the end points of the items of the drag before the steps."""
        points: list[Point] = []
        for item in self.items:
            if item.kind == "symbol":
                points += self.sheet.symbols[item.symbol].unit_points[item.unit]
            elif item.kind == "junction":
                points.append(item.point)
            elif item.kind == "no_connect":
                points.append(item.point)
            elif item.kind == "label":
                points.append(item.label.position)
        for line in self.selection:
            points += [line.start, line.end]
        points += [track.label.position for track in self.tracks.values()]
        points += [label.position for label in self.labels]
        points += self.no_connects
        return points


def _axis(axis: int, value: int) -> Point:
    return (value, 0) if axis == 0 else (0, value)


def _half(value: int) -> int:
    """VECTOR2I / 2 (operator/( double )): KiROUND of the half."""
    return kiround(value / 2)


def _distance(line: Line, point: Point) -> float:
    (x1, y1), (x2, y2) = line.start, line.end
    dx, dy = x2 - x1, y2 - y1
    px, py = point[0] - x1, point[1] - y1
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, (px * dx + py * dy) / length))
    return ((px - t * dx) ** 2 + (py - t * dy) ** 2) ** 0.5


def _nearest(line: Line, point: Point) -> Point:
    """SEG::NearestPoint for an orthogonal line."""
    (x1, y1), (x2, y2) = line.start, line.end
    if x1 == x2:
        return (x1, min(max(point[1], min(y1, y2)), max(y1, y2)))
    if y1 == y2:
        return (min(max(point[0], min(x1, x2)), max(x1, x2)), y1)
    raise UnknownDragError(
        f"a label tracks the line from {_where(line.start)} to {_where(line.end)}, which is not "
        "horizontal or vertical: the tool does not compute the nearest point on such a line."
    )


def _line_name(line: Line) -> str:
    return "bus" if line.bus else "wire"


def drag(
    sheet: Sheet,
    items: list[DragItem],
    steps: list[Point],
    grid: int,
    constrained: bool,
    bus_label: Callable[[str], bool],
    hidden: Callable[[list[Line], list[DragItem], list[Label], list[Point]], list],
) -> DragResult:
    """Do the drag of the items with the steps of the cursor (the sheet changes).

    Args:
        items: The selection of the user.
        steps: The steps of the cursor, each one a delta in IU.
        grid: The wire grid of the schematic editor in IU.
        constrained: True for the line mode of 90 or 45 degrees, False for free lines.
        hidden: recordRedundantJunctions for the lines, the items, the labels and the
            no-connect flags of the drag (before the steps).

    Raises:
        UnknownDragError: The drag depends on data that is not in the file, or on items
            that the model does not know.
    """
    # The dangling state of each wire as KiCad keeps it after the load (TestDanglingEnds).
    for line in sheet.lines:
        if not line.bus:
            line.dangling = (
                dangling_end(sheet, line, line.start),
                dangling_end(sheet, line, line.end),
            )
    work = _Drag(sheet, items, grid, constrained, bus_label)
    work.setup()
    internal = work.internal_points()
    work.selection_dangling()
    moved_labels = [item.label for item in items if item.kind == "label"] + work.labels
    hidden_found = hidden(
        list(work.selection),
        items,
        moved_labels + [t.label for t in work.tracks.values()],
        work.no_connects,
    )
    work.caches()
    old_labels = [(label, label.position) for label in moved_labels]
    old_labels += [(t.label, t.label.position) for t in work.tracks.values()]
    for delta in steps:
        work.step(delta)
    total = work.offset
    for label in moved_labels:
        label.position = _add(label.position, total)
    no_connects = [(nc, _add(nc, total)) for nc in work.selected_no_connects + work.no_connects]
    _move_points(sheet.no_connects, no_connects)
    junctions = [(j, _add(j, total)) for j in work.selected_junctions]
    _move_points(sheet.junctions, junctions)
    nodes = {old: sheet.junction_nodes.pop(old, []) for old, _new in junctions}
    for old, new in junctions:
        if nodes[old]:
            sheet.junction_nodes.setdefault(new, []).extend(nodes[old])
    in_sheet = [ln for ln in work.selection if ln in sheet.lines]
    for line in in_sheet + work.changed_lines:
        if line.node is not None:
            line.changed = True
    selected = [item.line for item in items if item.kind == "line"]
    lines = list(selected)
    for line in work.new_lines + work.changed_lines:
        if line in sheet.lines and not any(line is other for other in lines):
            lines.append(line)
    cleanup = in_sheet + [
        ln for ln in work.new_lines + work.changed_lines + work.split_lines if ln in sheet.lines
    ]
    return DragResult(
        total,
        internal,
        hidden_found,
        [(label, old) for label, old in old_labels if label.position != old],
        no_connects,
        junctions,
        lines,
        cleanup,
        frozenset(id(line) for line in selected),
        frozenset(id(line) for line in work.selection),
        frozenset(id(line) for line in work.new_wires),
        [new for _old, new in junctions],
    )


def _move_points(points: list[Point], moves: list[tuple[Point, Point]]) -> None:
    """Move the points of a list (each old point once), all at the same time."""
    indexes = []
    for old, _new in moves:
        index = next(i for i, p in enumerate(points) if p == old and i not in indexes)
        indexes.append(index)
    for index, (_old, new) in zip(indexes, moves, strict=True):
        points[index] = new
