"""The update of a board from its schematic, and the comparison of the two.

KiCad exports the netlist of the schematic and imports it into the board. This is the same work as
"Update PCB from Schematic", but the schematic and the board can be in two different KiCads: for
example, one of them in a window and the other one only as a file.
"""

import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_edit import commit
from .board_reader import Footprint, number, read_footprints, read_net_classes
from .component_edit import placed_symbols, wrong_references
from .net_names import shown_name
from .schematic_reader import Netlist, natural_key, read_netlist
from .session import KicadError

Pad = tuple[str, str]  # The reference and the number.
OLD_NAME = "kicad_workbench_old"  # The temporary name of a footprint that KiCad loads again.


@dataclass(frozen=True)
class NetlistFile:
    """The netlist of a schematic: the file for the board, and its content."""

    path: Path
    content: Netlist


@dataclass(frozen=True)
class BoardState:
    """The parts of a board that an update changes. The nets are by the UUID of the footprint and
    the number of the pad: more than one pad can have the same number."""

    footprints: list[Footprint]
    pads: dict[Pad, frozenset[str]]
    copper: dict[str, str]
    classes: dict[str, str] = field(default_factory=dict)  # The net class of each net with a pad.


@dataclass(frozen=True)
class Imported:
    """The numbers that KiCad gives for an update."""

    errors: int
    warnings: int


@dataclass(frozen=True)
class Reloaded:
    """The references of the footprints that KiCad loaded from the library again, or did not load.

    models: those that keep the 3D model of the board, but the library has an other one.
    """

    done: list[str] = field(default_factory=list)
    locked: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Changes:
    """What an update changed: the reference and the lines of each footprint, and the pads by
    their old and new net.

    classes: the old name, the new name, the old class and the new class of each net whose class
    changed with its name. The assignment of a class has the name of the net.
    """

    footprints: list[tuple[str, list[str]]] = field(default_factory=list)
    nets: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    copper: int = 0
    classes: list[tuple[str, str, str, str]] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.footprints or self.nets or self.copper)


@dataclass(frozen=True)
class Differences:
    """Where a board does not agree with the netlist.

    double: references with more than one footprint, where one has the mark "Not in schematic".
    replaced: references with the footprint of an old symbol and the footprint of a new symbol.
    no_pin: the pads that have no net, because the symbol has no pin with their number.
    """

    missing: dict[str, str]
    other_footprint: dict[str, tuple[str, str]]
    extra: list[str]
    double: list[str]
    pins: list[tuple[str, str, str]]
    left_out: list[str]
    checked: int
    replaced: list[str] = field(default_factory=list)
    no_pin: list[str] = field(default_factory=list)


@contextmanager
def netlist_file(schematic: Any) -> Iterator[NetlistFile]:
    """Export the netlist of an open schematic for the board.

    Raises:
        InputError: The references of the schematic are not complete.
        KicadError: KiCad did not make the netlist.
    """
    check_references(schematic)
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder).resolve() / "board.net"
        result = schematic.export_netlist(str(file))
        if not file.is_file():
            raise KicadError(f"KiCad made no netlist: {result.message or 'it gives no reason'}")
        yield NetlistFile(file, read_netlist(schematic))


def check_references(schematic: Any) -> None:
    """Refuse a schematic with a symbol that has no number, or with a double reference.

    The export of a netlist does not refuse them: a footprint gets the reference "R?", and of two
    components with one reference, only one comes to the board.
    """
    if found := wrong_references(placed_symbols(schematic)):
        raise InputError(
            f"The annotation of the schematic is not complete. {found} Nothing changed. "
            "Tell the user to annotate the schematic in KiCad (Tools, Annotate Schematic)."
        )


def read_state(board: Any) -> BoardState:
    pads = defaultdict(set)
    for item in board.get_footprints():
        for pad in item.definition.pads:
            if pad.number:
                pads[item.id.value, pad.number].add(shown_name(pad.net.name))
    copper = [*board.get_tracks(), *board.get_vias(), *board.get_zones()]
    used = frozenset().union(*pads.values())
    nets = [net for net in board.get_nets() if net.name and shown_name(net.name) in used]
    classes = read_net_classes(board, nets)
    return BoardState(
        footprints=read_footprints(board),
        pads={key: frozenset(nets) for key, nets in pads.items()},
        copper={i.id.value: shown_name(i.net.name) if i.net else "" for i in copper},
        classes={shown_name(name): found for name, found in classes.items()},
    )


def import_netlist(
    board: Any, file: NetlistFile, update_footprints: bool, delete_extra: bool
) -> Imported:
    """Let KiCad update the board, as one step of Ctrl+Z. The values and the fields of the
    footprints always follow the schematic."""
    result = board.import_netlist(
        str(file.path),
        update_footprints=update_footprints,
        delete_extra_footprints=delete_extra,
        transfer_groups=False,
        override_locks=False,
    )
    return Imported(result.error_count, result.warning_count)


def load_again(
    board: Any, netlist: Netlist, names: list[str], run: Callable[[], Imported]
) -> tuple[Imported, Reloaded]:
    """Import the netlist (run), and let KiCad load footprints from their library again.

    KiCad keeps a footprint of the board when its name is the one of the schematic. With an other
    name, the import brings the footprint of the library: the place, the UUID and the nets stay.
    Thus the footprints get a temporary name first. The import takes the texts, the teardrops and
    the 3D models from the library: at the end, the footprints get those of the board back.

    Raises:
        InputError: No component has a footprint of the list.
    """
    wanted = {item.reference: item.footprint for item in netlist.components}
    there = [
        item
        for item in board.get_footprints()
        if _name(item) in names and wanted.get(item.reference_field.text.value) == _name(item)
    ]
    if missing := set(names) - {_name(item) for item in there}:
        raise InputError(
            f"No component of the schematic and the board has the footprint "
            f"{', '.join(sorted(missing))}. Nothing changed."
        )
    locked = [item for item in there if item.locked]
    changed = [item for item in there if not item.locked]
    old = {item.reference_field.text.value: type(item)(proto=item.proto) for item in changed}
    result, done, failed, models = Imported(0, 0), [], [], []
    with commit(board, "Load footprints again"):
        for item in changed:
            item.definition.proto.id.entry_name = OLD_NAME
        if changed:
            board.update_items(changed)
    result = run()
    new = [item for item in board.get_footprints() if item.reference_field.text.value in old]
    for item in new:
        name = item.reference_field.text.value
        if item.definition.proto.id.entry_name == OLD_NAME:
            item.definition.proto.id.entry_name = old[name].definition.proto.id.entry_name
            failed.append(name)
            continue
        done.append(name)
        if _bring_back_look(old[name], item):
            models.append(name)
    if new:
        with commit(board, "Bring back the texts of footprints"):
            board.update_items(new)
    return result, Reloaded(
        done=sorted(done, key=natural_key),
        locked=sorted((i.reference_field.text.value for i in locked), key=natural_key),
        failed=sorted(failed, key=natural_key),
        models=sorted(models, key=natural_key),
    )


def _bring_back_look(old: Any, new: Any) -> bool:
    """Give a footprint the texts, the teardrops and the 3D models that it had on the board.

    Return True when the library has an other 3D model.
    """
    from kipy.board_types import Field, Footprint3DModel, Pad

    for name in ("reference_field", "value_field", "datasheet_field", "description_field"):
        _copy_look(getattr(old, name).proto, getattr(new, name).proto)
    items = old.definition.items
    fields = {item.name: item for item in items if isinstance(item, Field)}
    teardrops = {item.number: item.proto.teardrop for item in items if isinstance(item, Pad)}
    for item in new.definition.items:
        if isinstance(item, Field) and item.name in fields:
            _copy_look(fields[item.name].proto, item.proto)
        if isinstance(item, Pad) and item.number in teardrops:
            item.proto.teardrop.CopyFrom(teardrops[item.number])
    models = old.definition.models
    if not models or _files(models) == _files(new.definition.models):
        return False
    new.definition.items = [
        item for item in new.definition.items if not isinstance(item, Footprint3DModel)
    ] + list(models)
    new.proto.embedded_files.CopyFrom(old.proto.embedded_files)
    return True


def _copy_look(old: Any, new: Any) -> None:
    """The place, the style, the layer and the visibility of a field, but not its content."""
    new.visible = old.visible
    new.text.layer, new.text.knockout = old.text.layer, old.text.knockout
    new.text.text.position.CopyFrom(old.text.text.position)
    new.text.text.attributes.CopyFrom(old.text.text.attributes)


def _files(models: Any) -> list[str]:
    return [model.filename for model in models]


def _name(footprint: Any) -> str:
    lib_id = footprint.definition.proto.id
    return f"{lib_id.library_nickname}:{lib_id.entry_name}"


def changes_between(before: BoardState, after: BoardState) -> Changes:
    """Compare a board before and after its update."""
    old_ids = {item.id: item for item in before.footprints}
    new_ids = {item.id for item in after.footprints}
    # A footprint from the library in the place of an old one can have a new UUID.
    old_names = {item.reference: item for item in before.footprints if item.id not in new_ids}
    pads = defaultdict(list)
    for (key, pad), names in after.pads.items():
        pads[key].append((pad, names))
    footprints, nets, kept = [], defaultdict(list), set()
    for new in after.footprints:
        old = old_ids.get(new.id) or old_names.get(new.reference)
        if old is None:
            text = f"new: {new.name} at ({number(new.x)}, {number(new.y)})"
            footprints.append((new.reference, [text]))
            continue
        kept.add(old.id)
        if lines := _footprint_changes(old, new):
            footprints.append((new.reference, lines))
        for pad, now in pads[new.id]:
            was = before.pads.get((old.id, pad))
            if was is not None and was != now:
                nets[_names(was), _names(now)].append(f"{new.reference}.{pad}")
    for old in before.footprints:
        if old.id not in kept:
            footprints.append((old.reference, [f"removed: {old.name}"]))
    copper = sum(before.copper.get(key, net) != net for key, net in after.copper.items())
    # A pad that goes to an other net that is there already takes the class of that net: this is
    # correct. Only a net that lost its old name can lose its class.
    classes = [
        (was, now, before.classes[was], after.classes[now])
        for was, now in nets
        if was in before.classes and was not in after.classes and now in after.classes
    ]
    return Changes(footprints, dict(nets), copper, [row for row in classes if row[2] != row[3]])


def _names(nets: frozenset[str]) -> str:
    return ", ".join(sorted(net or "no net" for net in nets))


def _footprint_changes(old: Footprint, new: Footprint) -> list[str]:
    values = {
        "reference": (old.reference, new.reference),
        "footprint": (old.name, new.name),
        "Value": (old.value, new.value),
        "DNP": (old.dnp, new.dnp),
        "in BOM": (old.in_bom, new.in_bom),
        "in position files": (old.in_position_files, new.in_position_files),
    }
    for name in sorted({*old.fields, *new.fields}):
        values[name] = old.fields.get(name, ""), new.fields.get(name, "")
    for name in sorted({*old.variants, *new.variants}):
        was, now = (", ".join(item.variants.get(name, [])) for item in (old, new))
        values[f"variant {name}"] = was, now
    return [f"{name}: {_shown(a)} → {_shown(b)}" for name, (a, b) in values.items() if a != b]


def _shown(value: str | bool) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return value or "(empty)"


def differences(netlist: Netlist, state: BoardState) -> Differences:
    """Compare the components and the net of each pin with the board."""
    parts = {item.reference: item for item in netlist.components if item.on_board}
    footprints = {item.reference: item for item in state.footprints}
    counts = Counter(item.reference for item in state.footprints)
    double = [name for name, count in counts.items() if count > 1 and name in parts]
    marked = {item.reference for item in state.footprints if not item.in_schematic}
    names = {item.id: item.reference for item in state.footprints}
    in_netlist = defaultdict(set)
    for net in netlist.nets:
        for pin in net.pins:
            in_netlist[pin.reference].add(pin.number)
    pins = []
    checked = 0
    for net in netlist.nets:
        name = shown_name(net.name)
        for pin in net.pins:
            if pin.reference not in parts or pin.reference not in footprints:
                continue
            checked += 1
            found = state.pads.get((footprints[pin.reference].id, pin.number))
            if found is None or not all(_is_net(net, name) for net in found):
                on_board = "no pad" if found is None else _names(found)
                pins.append((f"{pin.reference}.{pin.number}", name, on_board))
    return Differences(
        missing={name: part.footprint for name, part in parts.items() if name not in footprints},
        other_footprint={
            name: (part.footprint, footprints[name].name)
            for name, part in parts.items()
            if name in footprints and part.footprint != footprints[name].name
        },
        extra=[
            item.reference or f"{item.name} at ({number(item.x)}, {number(item.y)})"
            for item in state.footprints
            if item.in_schematic and item.reference not in parts
        ],
        double=[name for name in double if name in marked],
        replaced=[name for name in double if name not in marked],
        no_pin=sorted(
            {
                f"{names[key]}.{number}"
                for key, number in state.pads
                if names.get(key) in parts
                and number not in in_netlist[names[key]]
                and number not in parts[names[key]].symbol_pins
            },
            key=natural_key,
        ),
        pins=pins,
        left_out=[
            f"{name}.{number}"
            for name, part in parts.items()
            for number in sorted(set(part.symbol_pins) - in_netlist[name], key=natural_key)
        ],
        checked=checked,
    )


def other_libraries(found: dict[str, tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """The references of the footprints with the same name in an other library, by the two libraries."""
    groups = defaultdict(list)
    for reference, names in found.items():
        (one, first), (two, second) = (
            name.split(":", 1) if ":" in name else ("", name) for name in names
        )
        if first == second:
            groups[one, two].append(reference)
    return dict(groups)


def ids_of_new(board: Any, before: BoardState) -> set[str]:
    """The UUIDs of the footprints that are new on the board, and of their parts. A field has none."""
    known = {item.reference for item in before.footprints}
    return {
        part.id.value
        for item in board.get_footprints()
        if item.reference_field.text.value not in known
        for part in (item, *item.definition.items)
        if hasattr(getattr(part, "id", None), "value")
    }


def pins_to_compare(netlist: Netlist, before: BoardState, after: BoardState) -> dict[str, list]:
    """The pins of each component with three or more pins whose footprint has a new name.

    KiCad connects a pin with the pad of the same number. When the new part has its functions on
    other numbers, no check finds it.
    """
    old = {item.reference: item.name for item in before.footprints}
    changed = {
        item.reference
        for item in after.footprints
        if item.reference in old
        and old[item.reference].rpartition(":")[2] != item.name.rpartition(":")[2]
    }
    pins = defaultdict(list)
    for net in netlist.nets:
        for pin in net.pins:
            if pin.reference in changed:
                pins[pin.reference].append((pin.number, pin.name, shown_name(net.name)))
    return {
        name: sorted(rows, key=lambda row: natural_key(row[0]))
        for name, rows in sorted(pins.items(), key=lambda item: natural_key(item[0]))
        if len(rows) > 2
    }


def _is_net(net: str, name: str) -> bool:
    """True when a pad has the net of its pin. When more than one pad of a pin with no connection
    has the same number, KiCad adds a number to the name of the net."""
    return net == name or (name.startswith("unconnected-(") and net.startswith(f"{name}_"))
