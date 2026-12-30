"""The differences between two states of a design.

The API of KiCad gives each item of a document with all its data and its UUID, thus the module
compares the items by their UUID. "kicad-cli sch diff" and "pcb diff" are not sufficient: they do
not find an other net or place of a pad, an other graphic of a footprint, a hidden field, and the
values of a variant.
"""

import io
import json
import re
import subprocess
import tarfile
import tempfile
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ..errors import InputError
from .board_reader import number, title_values
from .counts import count_of
from .custom_rules import rules_text
from .design_rules import DesignRules, read_rules
from .documents import Project, find_any_project
from .net_names import shown_name
from .schematic_reader import Netlist, natural_key, read_netlist
from .session import OpenDocument, open_board, open_schematic, open_server
from .variants import variants_of

LIMIT = 120  # Seconds for one run of git.
NM = 1_000_000
PLACES = ("position.x_nm", "position.y_nm", "orientation.value_degrees")
TRACKS = {"Track": "track", "ArcTrack": "track", "Via": "via"}
PARTS = {"Pad": "pads", "SchematicPin": "pins", "Footprint3DModel": "3D models"}
# The path in a message, and the name for the user.
BLOBS = {
    "filled_polygons": "fill",
    "outline": "outline",
    "symbol_path": "symbol of the schematic",
    "symbol_units": "units of the symbol",
}
# What a footprint knows about its symbol. The board itself does not use it.
SYMBOL_DATA = {
    "symbol_sheet_name": "sheet name",
    "symbol_sheet_filename": "sheet file",
    "symbol_footprint_filters": "footprint filters",
    "units of the symbol": "units",
    "pins of the symbol": "pin names",
}
# The items that belong to an item, by its class and the path.
MEMBERS = (("Group", "items"), ("TuningPattern", "members"), ("ViaStitchArea", "members"))
PAD_NET = "net of pad "
NET_PATHS = ("net.name", "copper_settings.net.name")
PinKey = tuple[str, str]
Values = dict[str, Any]


@dataclass(frozen=True)
class Item:
    """An item of a document.

    values: the data by their path in the message of KiCad. blobs: data that a person cannot read as
    a value (the pads, the graphics, the fill of a zone), by their names.
    """

    type: str
    name: str
    sheet: str
    values: Values
    blobs: dict[str, str]

    def same_as(self, other: "Item") -> bool:
        return self.values == other.values and self.blobs == other.blobs


@dataclass
class State:
    """A document: its items by their UUIDs, its settings, and the netlist or the design rules."""

    items: dict[str, Item]
    settings: dict[str, Values]
    source: str = ""
    layers: dict[str, str] = field(default_factory=dict)
    netlist: Netlist | None = None
    rules: DesignRules | None = None


@dataclass(frozen=True)
class CopperChange:
    """The tracks and the vias of a net: the numbers of the old and the new ones."""

    net: str
    gone: Counter
    new: Counter
    layers: tuple[str, ...]
    box: tuple[float, float, float, float]


@dataclass
class Comparison:
    """The differences of a schematic or of a board, ready for the user.

    general: the changes of the document. components: the texts for each component, by its reference.
    source: where the state of today comes from.
    """

    source: str = ""
    general: list[str] = field(default_factory=list)
    components: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    pins: list[tuple[str, str, str]] = field(default_factory=list)
    renamed: list[tuple[str, str]] = field(default_factory=list)
    copper: list[CopperChange] = field(default_factory=list)
    others: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not any(
            (self.general, self.components, self.pins, self.renamed, self.copper, self.others)
        )


@contextmanager
def state_before(project: Project, before: str) -> Iterator[tuple[Project, str]]:
    """The project in its state before, and the text that names this state.

    Args:
        project: The project of today.
        before: A folder, a file of a project, a ZIP file, or a revision of git.

    Raises:
        InputError: There is no such state.
    """
    path = Path(before).expanduser()
    if path.exists() and not path.suffix.lower() == ".zip":
        yield _same_name(path.resolve(), project), str(path.resolve())
        return
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as name:
        folder = Path(name).resolve()
        if path.is_file():
            try:
                with zipfile.ZipFile(path) as archive:
                    archive.extractall(folder)
            except zipfile.BadZipFile as error:
                raise InputError(f"{path} is not a ZIP file.") from error
            text = str(path.resolve())
        else:
            text = _extract_revision(project, before, folder)
        yield _same_name(folder, project), text


def _same_name(path: Path, project: Project) -> Project:
    """The project of a path. A folder with more than one project: the one with the same name."""
    if path.is_dir():
        files = sorted(path.rglob(f"{project.name}.kicad_pro"), key=lambda file: len(file.parts))
        return find_any_project(str(files[0] if files else path))
    return find_any_project(str(path))


def _git(folder: Path, *arguments: str) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(folder), *arguments], capture_output=True, timeout=LIMIT, check=False
        )
    except FileNotFoundError as error:
        raise InputError("git is not installed: give a folder or a ZIP file.") from error
    if result.returncode:
        text = result.stderr.decode(errors="replace").strip()
        raise InputError(text or f"git gave the status {result.returncode}.")
    return result.stdout


def _extract_revision(project: Project, revision: str, folder: Path) -> str:
    """Put the project folder of a revision of git into a folder. The repository does not change."""
    try:
        commit = _git(
            project.folder, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"
        )
    except InputError as error:
        raise InputError(
            f"{revision!r} is no folder, no file and no revision of git in {project.folder}: {error}"
        ) from error
    commit = commit.decode().strip()
    data = _git(project.folder, "archive", "--format=tar", commit, ".")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        archive.extractall(folder, filter="data")
    about = _git(project.folder, "log", "-1", "--format=%h, %cs, %s", commit).decode().strip()
    return f"git {revision} ({about})"


def _message(item: Any) -> dict[str, Any]:
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(item, preserving_proto_field_name=True)


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _clean(value: Any) -> Any:
    """The data with no IDs in them, and with one form for each angle.

    KiCad makes many IDs new at each load of a file. It turns the angle of a text that stays upright
    by 180 degrees when its footprint turns: the board shows the same text.
    """
    if isinstance(value, list):
        return [_clean(part) for part in value]
    if not isinstance(value, dict):
        return value
    result = {
        key: _clean(part)
        for key, part in value.items()
        if key != "parent" and not (key == "id" and isinstance(part, dict) and "value" in part)
    }
    if "value_degrees" in result:
        result["value_degrees"] = 180 - (180 - result["value_degrees"]) % 360
    if result.get("keep_upright") and "angle" in result:
        result["angle"] = {"value_degrees": result["angle"].get("value_degrees", 0.0) % 180}
    return result


def _is_field(value: Any) -> bool:
    return isinstance(value, dict) and "name" in value and isinstance(value.get("text"), dict)


def read_item(type_name: str, message: dict[str, Any], sheet: str = "") -> Item:
    """An item from its message.

    Args:
        type_name: The class of kicad-python.
        message: The message as a dictionary.
        sheet: The sheet of the item.
    """
    values: Values = {}
    blobs: dict[str, str] = {}
    parts: dict[str, list[str]] = defaultdict(list)
    place = message.get("position", {}) if "Symbol" in type_name else {}

    def add_field(data: dict[str, Any]) -> None:
        text = data["text"].get("text", {})
        name = data["name"]
        if isinstance(text, dict):  # A field of a board has one level more.
            content = text.get("text", "")
            at = text.get("position", {})
        else:
            content, at = text, data["text"].get("position", {})
        values[f"field {name}"] = content
        look = json.loads(_dump(data))
        inner = look["text"]["text"] if isinstance(text, dict) and text else look["text"]
        inner.pop("text", None)
        if at and place:  # The place on the sheet: a moved symbol moves its texts too.
            inner["position"] = [
                int(at.get(axis, 0)) - int(place.get(axis, 0)) for axis in ("x_nm", "y_nm")
            ]
        blobs[f"place or look of {name}"] = _dump(look)

    def walk(data: Any, path: str) -> None:
        if _is_field(data):
            add_field(data)
        elif path in BLOBS:
            blobs[BLOBS[path]] = _dump(data)
        elif isinstance(data, dict):
            for key, part in data.items():
                walk(part, f"{path}.{key}" if path else key)
        elif isinstance(data, list) and path == "definition.items":
            for part in data:
                inner = part.get("item", part)
                if _is_field(inner):
                    add_field(inner)
                    continue
                kind = inner.get("@type", "").rpartition(".")[2]
                if kind == "Pad":
                    pad = inner.get("number", "")
                    if pin := inner.pop("symbol_pin", None):
                        parts["pins of the symbol"].append(_dump([pad, pin]))
                    if net := inner.pop("net", {}).get("name"):
                        values[f"{PAD_NET}{pad}"] = net
                # The order of the parts is not stable.
                parts[PARTS.get(kind, "graphics or texts")].append(_dump(part))
        elif (type_name, path) in MEMBERS:
            blobs["members"] = _dump(sorted(map(_dump, data)))  # The order is not stable.
        elif isinstance(data, list) and all(isinstance(part, dict) for part in data):
            for index, part in enumerate(data):
                if path.rpartition(".")[2] == "variants" and "name" in part:
                    # The description is a setting of the design, and each item repeats it.
                    rest = {k: v for k, v in part.items() if k not in ("name", "description")}
                    walk(rest, f"variant {part['name']},")
                else:
                    walk(part, f"{path} {part.get('name') or index + 1}")
        else:
            values[path] = ", ".join(map(str, data)) if isinstance(data, list) else data

    # The path is the sheet of the item: it changes for each item when a sheet gets a new name.
    walk(_clean({key: part for key, part in message.items() if key not in ("id", "path")}), "")
    blobs |= {name: _dump(sorted(texts)) for name, texts in parts.items()}
    # KiCad removes this mark when a text gets an other place: the place tells it.
    values.pop("fields_autoplaced", None)
    name = values.get("field Reference") or values.get("field Sheetname") or ""
    if not name and isinstance(values.get("text.text"), str):
        name = values["text.text"]
    return Item(type_name, name, sheet, values, blobs)


def _settings(**messages: Any) -> dict[str, Values]:
    return {
        name.replace("_", " "): read_item("", _message(message)).values
        for name, message in messages.items()
    }


def _variants(document: Any) -> Values:
    return {name: text or "no description" for name, text in variants_of(document).items()}


def read_schematic(opened: OpenDocument) -> State:
    """The state of an open schematic."""
    schematic = opened.api
    items = {}
    for sheet in schematic.iter_sheets():
        name = sheet.path.path_human_readable
        place = "/".join(part.value for part in sheet.path.proto.path)  # The name can change.
        for item in schematic.get_items(sheet_path=sheet):
            message = _message(item.proto)
            items[f"{place} {item.id.value}"] = read_item(type(item).__name__, message, name)
    settings = _settings(page=schematic.get_page_settings().proto)
    settings["title block"] = title_values(schematic.get_title_block())
    settings["variants"] = _variants(schematic)
    return State(items, settings, netlist=read_netlist(schematic))


def read_board(opened: OpenDocument, project: Project) -> State:
    """The state of an open board, with its design rules."""
    from kipy.proto.board.board_commands_pb2 import BoardOriginType
    from kipy.proto.board.board_types_pb2 import BoardLayer

    board = opened.api
    settings = _settings(
        stackup=board.get_stackup().proto,
        plot_settings=board.get_plot_settings().proto,
        grid_origin=board.get_origin(BoardOriginType.BOT_GRID).proto,
        drill_origin=board.get_origin(BoardOriginType.BOT_DRILL).proto,
    )
    rules = _message(board.get_design_rules().rules.proto)
    del rules["constraints"]  # They come with the net classes (compare_rules).
    # The API has no name for some checks: they are one entry.
    severities = defaultdict(list)
    for check in rules.pop("severities", []):
        severities[check.get("rule_type", "other checks")].append(check.get("severity", ""))
    settings["design rules"] = read_item("", rules | {"severity": dict(severities)}).values
    settings["title block"] = title_values(board.get_title_block_info())
    settings["variants"] = _variants(board)
    settings["custom rules"] = {"": rules_text(project)}
    layers = {BoardLayer.Name(x): board.get_layer_name(x) for x in board.get_enabled_layers()}
    settings["name of the layer"] = layers
    items = {
        item.id.value: read_item(type(item).__name__, _message(item.proto))
        for item in board.get_items()
        if type(item).__name__ != "Pad"  # Each pad is also a part of its footprint.
    }
    return State(items, settings, layers=layers, rules=read_rules(board))


def moved_pins(
    before: Netlist, after: Netlist
) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    """The pins with an other net, and the nets with only an other name. The pins of new and removed
    components come last.

    KiCad makes the names of many nets from their pins. Thus a net is the same net when it has the
    most pins of the old net, not when it has the same name.
    """
    old, new = _nets_of_pins(before), _nets_of_pins(after)
    parts = [{c.reference for c in netlist.components} for netlist in (before, after)]
    both = parts[0] & parts[1]
    common = Counter()
    for pin in old.keys() & new.keys():
        if pin[0] in both and old[pin] and new[pin]:
            common[old[pin], new[pin]] += 1
    partner: dict[str, str] = {}
    taken = set()
    order = sorted(common, key=lambda pair: (-common[pair], pair[0] != pair[1], pair))
    for one, two in order:
        if one not in partner and two not in taken:
            partner[one] = two
            taken.add(two)
    moved, others = [], []
    for pin in sorted(old.keys() | new.keys(), key=lambda pin: natural_key(".".join(pin))):
        one, two, name = old.get(pin), new.get(pin), ".".join(pin)
        if pin[0] not in both:
            row = name, _net(one, "(new component)"), _net(two, "(component removed)")
            others.append(row)
        elif one is None or two is None:
            moved.append((name, _net(one, "(no such pin)"), _net(two, "(no such pin)")))
        elif (partner.get(one) != two) if one else bool(two):
            moved.append((name, _net(one), _net(two)))
    renamed = [(one, two) for one, two in partner.items() if one != two]
    return moved + others, sorted(renamed, key=lambda pair: natural_key(pair[0]))


def _net(name: str | None, gone: str = "") -> str:
    return gone if name is None else name or "(no connection)"


def _nets_of_pins(netlist: Netlist) -> dict[PinKey, str]:
    """The net of each pin. Empty: a pin with no connection."""
    result = {}
    for net in netlist.nets:
        alone = len({(pin.reference, pin.number) for pin in net.pins}) == 1
        name = "" if alone and net.name.startswith("unconnected-") else net.name
        result |= {(pin.reference, pin.number): name for pin in net.pins}
    return result


def compare_schematics(before: Project, after: Project) -> Comparison:
    """The differences of two schematics. The state after comes from the window, if there is one."""
    with open_server(before.schematic) as kicad:
        old = read_schematic(OpenDocument(kicad.get_schematic(), None))
    with open_schematic(after) as opened:
        new = read_schematic(opened)
        source = opened.source.text()
    result = compare_states(old, new)
    result.source = source
    result.pins, result.renamed = moved_pins(old.netlist, new.netlist)
    return result


def compare_boards(before: Project, after: Project) -> Comparison:
    """The differences of two boards. The state after comes from the window, if there is one."""
    with open_server(before.board) as kicad:
        old = read_board(OpenDocument(kicad.get_board(), None), before)
    with open_board(after) as opened:
        new = read_board(opened, after)
        source = opened.source.text()
    result = compare_states(old, new)
    result.source = source
    result.general += compare_rules(old.rules, new.rules)
    return result


def compare_states(old: State, new: State) -> Comparison:
    """The differences of the items and of the settings."""
    result = Comparison()
    layers = old.layers | new.layers
    for title in {**old.settings, **new.settings}:
        one, two = old.settings.get(title, {}), new.settings.get(title, {})
        texts = _changes(one, two, layers)
        if title in ("plot settings", "stackup") and texts:
            result.general.append(f"{title.capitalize()}: {'; '.join(texts)}")
        elif title == "custom rules" and texts:
            result.general.append("Custom rules: other text")
        else:
            result.general += [f"{title.capitalize()}, {text}" for text in texts]
    olds, news, about_symbols = _without_symbol_data(old.items, new.items)
    names = _renamed_nets(olds, news)
    olds = {key: _with_nets(item, names) for key, item in olds.items()}
    gone = {key: item for key, item in olds.items() if key not in news}
    made = {key: item for key, item in news.items() if key not in olds}
    _drop_equal(gone, made)
    pairs = [
        (item, news[key])
        for key, item in olds.items()
        if key in news and not item.same_as(news[key])
    ]
    result.renamed = [(shown_name(one), shown_name(two)) for one, two in names.items()]
    _components(result, gone, made, pairs, layers)
    _copper(result, gone, made, pairs, layers)
    _others(result, gone, made, pairs, layers)
    result.others += about_symbols
    return result


def _without_symbol_data(
    old: dict[str, Item], new: dict[str, Item]
) -> tuple[dict[str, Item], dict[str, Item], list[str]]:
    """The items with no data about the symbols of footprints, and one text about these data.

    The update of a board from its schematic writes them for all footprints: they would hide the
    changes of the board.
    """

    def plain(item: Item) -> Item:
        if item.type != "FootprintInstance":
            return item
        values, blobs = (
            {key: value for key, value in part.items() if key not in SYMBOL_DATA}
            for part in (item.values, item.blobs)
        )
        return replace(item, values=values, blobs=blobs)

    count, kinds = 0, set()
    for key, one in old.items():
        two = new.get(key)
        if two is None or one.type != "FootprintInstance":
            continue
        data = [item.values | item.blobs for item in (one, two)]
        found = {
            name for path, name in SYMBOL_DATA.items() if data[0].get(path) != data[1].get(path)
        }
        count += bool(found)
        kinds |= found
    texts = []
    if count:
        names = ", ".join(name for name in SYMBOL_DATA.values() if name in kinds)
        texts.append(
            f"data of the symbols on {count_of(count, 'footprint')} ({names}): the update from the "
            "schematic writes them, and they change nothing on the board"
        )
    return *({key: plain(item) for key, item in side.items()} for side in (old, new)), texts


def _nets(item: Item) -> Iterator[tuple[str, str]]:
    """The paths and the names of the nets of an item."""
    for path, value in item.values.items():
        if value and (path in NET_PATHS or path.startswith(PAD_NET)):
            yield path, value


def _renamed_nets(old: dict[str, Item], new: dict[str, Item]) -> dict[str, str]:
    """The new names of the nets that have only an other name: all items of the net have it."""
    before, after = (
        {net for item in side.values() for _, net in _nets(item)} for side in (old, new)
    )
    found = defaultdict(set)
    for key, item in old.items():
        if key in new:
            for path, net in _nets(item):
                if other := new[key].values.get(path):
                    found[net].add(other)
    names = {net: min(others) for net, others in found.items() if len(others) == 1}
    counts = Counter(names.values())
    return {
        one: two
        for one, two in sorted(names.items(), key=lambda pair: natural_key(pair[0]))
        if one not in after and two not in before and counts[two] == 1
    }


def _with_nets(item: Item, names: dict[str, str]) -> Item:
    changed = {path: names[net] for path, net in _nets(item) if net in names}
    return replace(item, values=item.values | changed) if changed else item


def _drop_equal(gone: dict[str, Item], made: dict[str, Item]) -> None:
    """Remove the items that have only an other UUID: a person drew the same item again."""
    keys = defaultdict(list)
    for key, item in made.items():
        keys[item.type, item.sheet, _dump([item.values, item.blobs])].append(key)
    for key, item in list(gone.items()):
        if same := keys[item.type, item.sheet, _dump([item.values, item.blobs])]:
            del gone[key], made[same.pop()]


def _is_component(item: Item) -> bool:
    return item.type in ("SchematicSymbolInstance", "FootprintInstance")


def _components(
    result: Comparison,
    gone: dict[str, Item],
    made: dict[str, Item],
    pairs: list[tuple[Item, Item]],
    layers: dict[str, str],
) -> None:
    """The texts of each changed component. A component that is gone and new is a replaced one."""
    texts = defaultdict(list)
    olds, news = (
        [item for item in side.values() if _is_component(item) and not item.name.startswith("#")]
        for side in (gone, made)
    )
    for item in list(olds):
        partner = next((other for other in news if other.name == item.name), None)
        if partner:
            olds.remove(item)
            news.remove(partner)
            other_sheet = item.sheet != partner.sheet
            texts[item.name].append(
                _change("replaced, sheet", item.sheet, partner.sheet) if other_sheet else "replaced"
            )
            texts[item.name] += component_changes(item, partner, layers)
    for word, items in (("removed", olds), ("new", news)):
        for item in items:
            about = [item.values.get("field Value"), _definition_name(item)]
            texts[item.name].append(f"{word}: {', '.join(filter(None, about))}")
    for one, two in pairs:
        if _is_component(one) and not (one.name.startswith("#") and two.name.startswith("#")):
            texts[one.name] += component_changes(one, two, layers)
    for name in sorted(texts, key=natural_key):
        result.components[name or "(no reference)"] = list(dict.fromkeys(texts[name]))


def _definition_name(item: Item) -> str:
    parts = (item.values.get(f"definition.id.{x}") for x in ("library_nickname", "entry_name"))
    return ":".join(filter(None, parts))


def component_changes(one: Item, two: Item, layers: dict[str, str]) -> list[str]:
    """The texts about the changes of a symbol or of a footprint."""
    result = []
    old, new = dict(one.values), dict(two.values)
    names = _definition_name(one), _definition_name(two)
    replaced = names[0] != names[1]
    if replaced:
        noun = "footprint" if one.type == "FootprintInstance" else "library symbol"
        result.append(_change(noun, *names))
    for values in (old, new):
        for path in list(values):
            # The data of an other library item say nothing about the design.
            other = replaced and path.startswith(("definition.", "symbol_"))
            if other or path.startswith("definition.id."):
                del values[path]
    result += _changes(old, new, layers)
    changed = _changed_blobs(one, two)
    looks = [name for name in changed if name.startswith("place or look of ")]
    # A field with a text is in the changed values already.
    for word, item, other in (("removed", one, two), ("new", two, one)):
        fields = [
            name.removeprefix("place or look of ") for name in looks if name not in other.blobs
        ]
        if empty := [name for name in fields if not item.values.get(f"field {name}")]:
            result.append(f"{word} empty fields: {', '.join(empty)}")
    looks = [name for name in looks if name in one.blobs and name in two.blobs]
    if not replaced:
        result += [f"other {name}" for name in changed if not name.startswith("place or look")]
        if looks:
            fields = ", ".join(name.removeprefix("place or look of ") for name in looks)
            result.append(f"other place or look of the texts: {fields}")
    return result


def _changed_blobs(one: Item, two: Item) -> list[str]:
    names = {**one.blobs, **two.blobs}
    return [name for name in names if one.blobs.get(name) != two.blobs.get(name)]


def _changes(old: Values, new: Values, layers: dict[str, str]) -> list[str]:
    """The texts about the changed values. The place of an item is one text."""
    result, moved = [], []
    for path in {**old, **new}:
        one, two = old.get(path), new.get(path)
        if one == two or (not one and not two):
            continue
        texts = [_value(path, value, two if one is None else one, layers) for value in (one, two)]
        if path in PLACES:
            axis = {"x_nm": "x", "y_nm": "y"}.get(path.rpartition(".")[2], "rotation")
            moved.append(f"{axis} {texts[0].removesuffix(' mm')} → {texts[1].removesuffix(' mm')}")
        else:
            result.append(_change(_label(path), *texts))
    return result + ([f"moved: {', '.join(moved)}"] if moved else [])


def _label(path: str) -> str:
    """The name of a value: "attributes.do_not_populate" is "do not populate"."""
    words = [
        re.sub(r"_(nm|degrees)$", "", word).replace("_", " ")
        for word in path.removeprefix("field ").split(".")
        if word not in ("value_nm", "value_degrees", "value", "attributes", "fields")
    ]
    if path.startswith("field "):
        return path.removeprefix("field ")
    if path.startswith(PAD_NET):
        return path
    return " ".join(words[-3:])


def _value(path: str, value: Any, other: Any, layers: dict[str, str]) -> str:
    """A value as a text. KiCad leaves out a value that is 0, "no" or empty."""
    if isinstance(value, bool) or (value is None and isinstance(other, bool)):
        return "yes" if value else "no"
    if path.endswith("_nm"):
        return f"{number(int(value or 0) / NM)} mm"
    if value is None:
        return "0" if isinstance(other, (int, float)) else ""
    if isinstance(value, float):
        return f"{value:g}"
    text = str(value)
    if path.startswith(("field ", PAD_NET)):
        return text
    # The words of an enumeration ("ZCS_FULL") and the layers ("BL_F_Cu, BL_B_Cu").
    words = [layers.get(word, word) for word in text.split(", ")]
    words = [
        re.sub(r"^[A-Z0-9]+_", "", word).replace("_", " ").lower()
        if re.fullmatch(r"[A-Z0-9]{2,6}(_[A-Z0-9]+)+", word)
        else word
        for word in words
    ]
    return ", ".join(words)


def _change(name: str, before: str, after: str) -> str:
    text = f"{before or '(empty)'} → {after or '(empty)'}"
    return f"{name}: {text}" if name else text


def _copper(
    result: Comparison,
    gone: dict[str, Item],
    made: dict[str, Item],
    pairs: list[tuple[Item, Item]],
    layers: dict[str, str],
) -> None:
    """The changed tracks and vias of each net. A changed track is an old one and a new one."""
    counts = defaultdict(Counter), defaultdict(Counter)
    names, points = defaultdict(set), defaultdict(list)
    sides = [*gone.values(), *(one for one, _ in pairs)], [*made.values(), *(x for _, x in pairs)]
    for side, items in enumerate(sides):
        for item in items:
            if item.type not in TRACKS:
                continue
            net = shown_name(item.values.get("net.name") or "(no net)")
            counts[side][net][TRACKS[item.type]] += 1
            if layer := item.values.get("layer"):
                names[net].add(layers.get(layer, layer))
            for place in ("start", "end", "position"):
                if any(path.startswith(f"{place}.") for path in item.values):
                    xy = (int(item.values.get(f"{place}.{axis}_nm") or 0) / NM for axis in "xy")
                    points[net].append(tuple(xy))
    for net in sorted(points, key=natural_key):
        xs, ys = zip(*points[net], strict=True)
        box = min(xs), min(ys), max(xs), max(ys)
        result.copper.append(
            CopperChange(net, counts[0][net], counts[1][net], tuple(sorted(names[net])), box)
        )


def _others(
    result: Comparison,
    gone: dict[str, Item],
    made: dict[str, Item],
    pairs: list[tuple[Item, Item]],
    layers: dict[str, str],
) -> None:
    """The items that are no components and no tracks: how many, and what changed."""
    found: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for word, items in (("removed", gone.values()), ("new", made.values())):
        for item in items:
            if noun := _noun(item, layers):
                found[noun].append((word, item.name))
    for one, two in pairs:
        if noun := _noun(one, layers):
            changes = _changes(one.values, two.values, layers) + _changed_blobs(one, two)
            word = "only an other fill" if changes == ["fill"] else "changed"
            detail = "" if changes == ["fill"] else "; ".join(changes[:4])
            found[noun].append((word, f"{one.name} ({detail})" if detail else one.name))
    for noun, changes in found.items():
        texts = []
        for word in dict.fromkeys(word for word, _ in changes):
            names = [name for other, name in changes if other == word]
            shown = list(dict.fromkeys(filter(None, names)))
            more = [f"… {len(shown) - 8} more"] if len(shown) > 8 else []
            about = f" [{', '.join([*shown[:8], *more])}]" if shown else ""
            texts.append(f"{len(names)} {word}{about}")
        result.others.append(f"{noun}: {', '.join(texts)}")


def _noun(item: Item, layers: dict[str, str]) -> str:
    """The name of an item for the user. Empty: a component or a track, they have own tables."""
    if item.type in TRACKS or (_is_component(item) and not item.name.startswith("#")):
        return ""
    if _is_component(item):
        noun = "power symbol"
    elif item.type == "SchematicLine":
        noun = _value("type", item.values.get("type", "line"), None, {})
    elif item.values.get("copper_settings.teardrop.type", "ZTDT_NONE") != "ZTDT_NONE":
        noun = "teardrop"  # KiCad makes them, one zone for each.
    elif item.type == "Zone":
        names = _value("layers", item.values.get("layers", ""), None, layers)
        net = shown_name(item.values.get("copper_settings.net.name") or "with no net")
        noun = f"zone {net} on {names}"
    else:
        plain = item.type.removeprefix("Schematic").removeprefix("Board")
        noun = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", plain).lower()
        if "layer" in item.values:
            noun += f" on {layers.get(item.values['layer'], item.values['layer'])}"
    return f"{noun} on {item.sheet}" if item.sheet else noun


def compare_rules(before: DesignRules, after: DesignRules) -> list[str]:
    """The changed values of the minimum rules and of the net classes."""
    result = _numbers("Minimum rule", before.minimums, after.minimums)
    old, new = ({c.name: c for c in rules.classes} for rules in (before, after))
    for name in sorted(old.keys() | new.keys(), key=natural_key):
        if name not in new or name not in old:
            result.append(f"Net class {name}: {'removed' if name in old else 'new'}")
            continue
        result += _numbers(f"Net class {name}", old[name].sizes, new[name].sizes)
    classes = [{net: c.name for c in rules.classes for net in c.nets} for rules in (before, after)]
    for net in sorted(classes[0].keys() & classes[1].keys(), key=natural_key):
        if classes[0][net] != classes[1][net]:
            result.append(
                _change(f"Net class of {shown_name(net)}", classes[0][net], classes[1][net])
            )
    return result


def _numbers(title: str, before: dict[str, float], after: dict[str, float]) -> list[str]:
    return [
        _change(f"{title}, {name}", *(_mm(side.get(name)) for side in (before, after)))
        for name in {**before, **after}
        if _mm(before.get(name)) != _mm(after.get(name))
    ]


def _mm(value: float | None) -> str:
    return "" if value is None else f"{number(value)} mm"
