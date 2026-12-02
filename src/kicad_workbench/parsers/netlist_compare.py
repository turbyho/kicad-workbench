"""The comparison of two KiCad XML netlists (kicad-cli sch export netlist --format
kicadxml): the components, the connections of their pins, and the pin names and types.

KiCad has no function that compares two netlists of a schematic: this module compares
the data of the two netlists of kicad-cli. It does not copy a rule of KiCad. The facts
of the netlist come from NETLIST_EXPORTER_XML and NETLIST_EXPORTER_BASE of KiCad 10.0.8:

- A component is the same component in the two netlists when it has the same symbol: the
  same UUID of a unit (<tstamps>) on the same sheet path (<sheetpath tstamps>). Thus a
  new reference (annotation) is a change of the reference, not an other component.
  KiCad writes one <comp> for a reference of a symbol with more than one unit: the
  <comp> of the first sheet of the hierarchy with a unit of it (findNextSymbol:
  m_referencesAlreadyFound), with the UUIDs of the units on that sheet only
  (makeSymbols: extra_units). When the units are on more than one sheet, an edit can
  give the <comp> other UUIDs. Thus a component with no common UUID is the same
  component when the two netlists have it with the same reference, and no other
  component took that reference.
- A pin is a pin number of a component. kicad-cli writes each pin on a net (a pin with
  no connection gets its own net "unconnected-(...)"), and a pin number can be on more
  than one net (two pins with one number, or a common pin of units on different nets:
  KiCad removes the same pin only in one net).
- The connections compare only the pins of the components of the two netlists. A group
  of nets is the nets that share pins (before and after). A group with the same nets and
  pins before and after has no change; one net before and one net after with the same
  pins and an other name is a renamed net.
- KiCad writes the symbols of one reference on one sheet as one <comp> (makeSymbols: a
  set by reference), and merges their pins. Thus the module refuses a netlist with a
  reference that ends with "?" (not annotated) or with more UUIDs than units of its
  library symbol (two symbols with one reference on one sheet).
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from functools import cmp_to_key

from ..errors import InputError
from .kicad_versions import version_triple
from .netlist_parser import pin_name_of_node
from .sheet_list import str_num_cmp

_KEY = cmp_to_key(str_num_cmp)
# The properties of the sheet of a component (NETLIST_EXPORTER_XML::addSymbolFields):
# the sheet path of the component gives the change.
_SHEET_PROPERTIES = ("Sheetname", "Sheetfile")


def _pin_key(pin: tuple[str, str]):
    return (_KEY(pin[0]), _KEY(pin[1]))


@dataclass
class Component:
    """A component of a netlist (<comp>)."""

    reference: str
    value: str
    footprint: str
    library: str  # "<lib>:<part>" of <libsource>
    sheet: str  # <sheetpath names>
    sheet_tstamps: str
    units: tuple[str, ...]  # the UUIDs of the units (<tstamps>)
    fields: dict[str, str] = field(default_factory=dict)
    properties: dict[str, str] = field(default_factory=dict)

    @property
    def keys(self) -> set[str]:
        """The keys of the symbol: the sheet path and the UUID of each unit."""
        return {f"{self.sheet_tstamps}{uuid}" for uuid in self.units}


@dataclass(frozen=True)
class Pin:
    """A node of a net: the pin of a component, with its name and electrical type."""

    reference: str
    number: str
    name: str
    type: str


@dataclass
class Netlist:
    """The data of one netlist for the comparison."""

    kicad: str | None  # The KiCad of <design><tool>, for example "10.0.8"
    components: dict[str, Component]  # by reference
    nets: dict[str, list[Pin]]  # by net name, the pins in the netlist order


def read_netlist(data: bytes, origin: str) -> Netlist:
    """Read an XML netlist of KiCad.

    Args:
        origin: The origin for the messages, for example "of kicad-cli for <file>".

    Raises:
        InputError: The data is not an XML netlist of KiCad, the annotation is not
            complete (the module docstring), or a node has no component.
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError as error:
        raise InputError(f"The netlist {origin} is not valid XML: {error}") from error
    if root.tag != "export":
        raise InputError(f"The netlist {origin} is not an XML netlist of KiCad (kicadxml).")
    tool = root.findtext("design/tool") or ""
    kicad = tool.removeprefix("Eeschema ").strip() or None
    components: dict[str, Component] = {}
    duplicates = []
    for comp in root.findall("components/comp"):
        reference = comp.get("ref", "")
        units = tuple((comp.findtext("tstamps") or "").split())
        library_units = len(comp.findall("units/unit"))
        if (
            reference in components
            or reference.endswith("?")
            or (library_units and len(units) > library_units)
        ):
            duplicates.append(reference)
        libsource = comp.find("libsource")
        sheet = comp.find("sheetpath")
        components[reference] = Component(
            reference=reference,
            value=comp.findtext("value", ""),
            footprint=comp.findtext("footprint", ""),
            library=(
                f"{libsource.get('lib', '')}:{libsource.get('part', '')}"
                if libsource is not None
                else ""
            ),
            sheet=sheet.get("names", "") if sheet is not None else "",
            sheet_tstamps=sheet.get("tstamps", "") if sheet is not None else "",
            units=units,
            fields={f.get("name", ""): f.text or "" for f in comp.findall("fields/field")},
            properties={
                p.get("name", ""): p.get("value", "")
                for p in comp.findall("property")
                if p.get("name", "") not in _SHEET_PROPERTIES
            },
        )
    if duplicates:
        raise InputError(
            f"The annotation of the netlist {origin} is not complete: "
            f'{", ".join(sorted(set(duplicates), key=_KEY))} (a reference with "?", or '
            "more than one symbol with one reference: KiCad merges their pins). Annotate "
            "the schematic first."
        )
    nets: dict[str, list[Pin]] = {}
    unknown = set()
    for net in root.findall("nets/net"):
        pins = []
        for node in net.findall("node"):
            reference, number = node.get("ref", ""), node.get("pin", "")
            if reference not in components:
                unknown.add(reference)
            pintype = node.get("pintype", "").removesuffix("+no_connect")
            name = pin_name_of_node(node.get("pinfunction", ""), number, kicad)
            pins.append(Pin(reference, number, name, pintype))
        nets[net.get("name", "")] = pins
    if unknown:
        raise InputError(
            f"The netlist {origin} has the pins of {', '.join(sorted(unknown, key=_KEY))} "
            "but no component (a symbol with no library symbol): the tool cannot compare "
            "them."
        )
    return Netlist(kicad, components, nets)


@dataclass
class NetGroup:
    """Nets that share pins: the nets before and after, with their pins (as the text
    "<reference>-<number>", with the references of the netlist after)."""

    before: dict[str, list[str]]
    after: dict[str, list[str]]


@dataclass
class Comparison:
    """The differences of two netlists."""

    added: list[Component]
    removed: list[Component]
    renamed: list[tuple[str, str]]  # (reference before, reference after)
    changed: list[tuple[str, list[tuple[str, str, str]]]]  # reference, (what, old, new)
    pins: list[tuple[str, str, str, str]]  # pin, what ("name" or "type"), old, new
    net_renames: list[tuple[str, str]]
    net_changes: list[NetGroup]
    same_nets: int
    # The pins of the added and the removed components: reference -> (pin number, net).
    added_pins: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    removed_pins: dict[str, list[tuple[str, str]]] = field(default_factory=dict)


def _match(before: Netlist, after: Netlist) -> dict[str, str]:
    """The reference after of each component before that is in the two netlists (the
    module docstring)."""
    by_key = {key: ref for ref, comp in after.components.items() for key in comp.keys}
    matched = {}
    for reference, component in before.components.items():
        found = {by_key[key] for key in component.keys if key in by_key}
        if len(found) == 1:
            matched[reference] = found.pop()
    # A component after with two components before (units moved between symbols): the
    # match is not certain.
    counts: dict[str, int] = {}
    for ref in matched.values():
        counts[ref] = counts.get(ref, 0) + 1
    matched = {old: new for old, new in matched.items() if counts[new] == 1}
    # No common UUID: the same reference, when no other component took it.
    taken = set(matched.values())
    for reference in before.components:
        if reference not in matched and reference in after.components and reference not in taken:
            matched[reference] = reference
            taken.add(reference)
    return matched


def _differences(old: Component, new: Component) -> list[tuple[str, str, str]]:
    found = []
    for what in ("value", "footprint", "library", "sheet"):
        if getattr(old, what) != getattr(new, what):
            found.append((what, getattr(old, what), getattr(new, what)))
    for kind, a, b in (
        ("field", old.fields, new.fields),
        ("property", old.properties, new.properties),
    ):
        for name in sorted(set(a) | set(b)):
            if a.get(name) != b.get(name):
                found.append((f"{kind} {name}", a.get(name, "(none)"), b.get(name, "(none)")))
    return found


def _pins_of(netlist: Netlist, references: set[str]) -> dict[str, list[tuple[str, str]]]:
    found: dict[str, list[tuple[str, str]]] = {ref: [] for ref in references}
    for name, pins in netlist.nets.items():
        for pin in pins:
            if pin.reference in references:
                found[pin.reference].append((pin.number, name))
    for items in found.values():
        items.sort(key=lambda item: (_KEY(item[0]), _KEY(item[1])))
    return found


def compare(before: Netlist, after: Netlist) -> Comparison:
    """Compare two netlists (the module docstring gives the rules)."""
    matched = _match(before, after)
    after_refs = set(matched.values())
    removed = [c for ref, c in before.components.items() if ref not in matched]
    added = [c for ref, c in after.components.items() if ref not in after_refs]
    renamed = [(old, new) for old, new in matched.items() if old != new]
    changed = [
        (new, diffs)
        for old, new in matched.items()
        if (diffs := _differences(before.components[old], after.components[new]))
    ]
    # The nets of each pin of the components of the two netlists, by (reference after,
    # number): a pin number can be on more than one net.
    old_pins: dict[tuple[str, str], list[tuple[str, Pin]]] = {}
    for name, pins in before.nets.items():
        for pin in pins:
            if pin.reference in matched:
                key = (matched[pin.reference], pin.number)
                old_pins.setdefault(key, []).append((name, pin))
    new_pins: dict[tuple[str, str], list[tuple[str, Pin]]] = {}
    for name, pins in after.nets.items():
        for pin in pins:
            if pin.reference in after_refs:
                new_pins.setdefault((pin.reference, pin.number), []).append((name, pin))
    common = sorted(set(old_pins) & set(new_pins), key=_pin_key)
    pin_changes = []
    for key in common:
        text = f"{key[0]}-{key[1]}"
        for what in ("name", "type"):
            old = sorted({getattr(pin, what) for _, pin in old_pins[key]})
            new = sorted({getattr(pin, what) for _, pin in new_pins[key]})
            if old != new:
                pin_changes.append((text, what, ", ".join(old), ", ".join(new)))
    # The groups of nets that share pins (union-find over the nets before and after).
    parent: dict[tuple[str, str], tuple[str, str]] = {}

    def find(node):
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            parent[a] = b

    for key in common:
        nodes = [("b", name) for name, _ in old_pins[key]] + [
            ("a", name) for name, _ in new_pins[key]
        ]
        for node in nodes[1:]:
            union(nodes[0], node)
    collected: dict[tuple[str, str], tuple[dict, dict]] = {}
    for pins, side in ((old_pins, 0), (new_pins, 1)):
        for key, nets in pins.items():
            for name, _ in nets:
                root = find(("b" if side == 0 else "a", name))
                group = collected.setdefault(root, ({}, {}))
                group[side].setdefault(name, set()).add(key)
    net_renames, net_changes, same = [], [], 0
    for before_nets, after_nets in collected.values():
        group = NetGroup(
            {
                name: [f"{r}-{n}" for r, n in sorted(keys, key=_pin_key)]
                for name, keys in sorted(before_nets.items(), key=lambda item: _KEY(item[0]))
            },
            {
                name: [f"{r}-{n}" for r, n in sorted(keys, key=_pin_key)]
                for name, keys in sorted(after_nets.items(), key=lambda item: _KEY(item[0]))
            },
        )
        if group.before == group.after:
            same += len(group.before)
            continue
        if len(group.before) == 1 and len(group.after) == 1:
            (old_name, old_list), (new_name, new_list) = (
                next(iter(group.before.items())),
                next(iter(group.after.items())),
            )
            if old_list == new_list:
                net_renames.append((old_name, new_name))
                continue
        net_changes.append(group)
    net_renames.sort(key=lambda pair: _KEY(pair[1]))
    net_changes.sort(key=lambda g: min(_KEY(name) for name in [*g.after, *g.before]))
    return Comparison(
        added=sorted(added, key=lambda c: _KEY(c.reference)),
        removed=sorted(removed, key=lambda c: _KEY(c.reference)),
        renamed=sorted(renamed, key=lambda pair: _KEY(pair[1])),
        changed=sorted(changed, key=lambda item: _KEY(item[0])),
        pins=pin_changes,
        net_renames=net_renames,
        net_changes=net_changes,
        same_nets=same,
        added_pins=_pins_of(after, {c.reference for c in added}),
        removed_pins=_pins_of(before, {c.reference for c in removed}),
    )


def kicad_major(netlist: Netlist) -> int | None:
    """The major version of the KiCad that wrote the netlist, or None."""
    numbers = version_triple(netlist.kicad) if netlist.kicad else None
    return numbers[0] if numbers else None
