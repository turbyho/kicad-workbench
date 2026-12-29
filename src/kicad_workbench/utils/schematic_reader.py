"""The components and the nets of a schematic, from the netlist that KiCad exports.

The API of KiCad 11 also gives the symbols and the nets as items. The netlist is the better
source: KiCad resolves the text variables of the fields ("${SIM.PARAMS}") and gives the pins of
each net as "Update PCB from Schematic" gets them. A net of the items has only UUIDs.
"""

import re
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .session import KicadError
from .variants import variants_of

# The fields that a component has as an own value.
OWN_FIELDS = ("Footprint", "Datasheet", "Description")


@dataclass(frozen=True)
class Component:
    """A component: all units of one reference. The variants have only what they change."""

    reference: str
    value: str
    footprint: str
    symbol: str
    datasheet: str
    description: str
    sheet: str
    fields: dict[str, str]
    dnp: bool
    in_bom: bool
    on_board: bool
    symbol_pins: list[str]
    variants: dict[str, list[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Pin:
    """A pin of a component on a net. The number is the number of the pad."""

    reference: str
    number: str
    name: str
    type: str


@dataclass(frozen=True)
class Net:
    """A net: its name, its net class and its pins."""

    name: str
    net_class: str
    pins: list[Pin]


@dataclass(frozen=True)
class Sheet:
    """A sheet of the hierarchy."""

    path: str
    file: str
    title: str
    revision: str = ""
    date: str = ""
    company: str = ""
    comments: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Netlist:
    """The content of a schematic, and the message of KiCad about its export.

    The variants are the names of all variants of the design with their descriptions. The wrong
    references are a text about the references that are not one component.
    """

    sheets: list[Sheet] = field(default_factory=list)
    components: list[Component] = field(default_factory=list)
    nets: list[Net] = field(default_factory=list)
    message: str = ""
    variants: dict[str, str] = field(default_factory=dict)
    wrong_references: str = ""


def natural_key(text: str) -> list[tuple[int, int, str]]:
    """The sort key that puts R2 before R10."""
    return [
        (0, int(part), "") if part.isdecimal() else (1, 0, part)
        for part in re.split(r"([0-9]+)", text)
        if part
    ]


def _text(value: str | None) -> str:
    """A text of the netlist. KiCad writes "~" for an empty text."""
    return "" if value in (None, "~") else value


def _symbol_name(source: ET.Element) -> str:
    """The library ID of a symbol. An old schematic can have a symbol with no library."""
    library, name = source.get("lib", ""), source.get("part", "")
    return f"{library}:{name}" if library else name


def _pin_name(node: ET.Element) -> str:
    """The name of a pin. KiCad adds the number to it ("GND_4"), and gives only the number
    for a pin with no name."""
    name, number = _text(node.get("pinfunction")), node.get("pin", "")
    return "" if name == number else name.removesuffix(f"_{number}")


def _component(item: ET.Element) -> Component:
    fields = {f.get("name", ""): _text(f.text) for f in item.iterfind("fields/field")}
    own = {name: fields.pop(name, "") for name in OWN_FIELDS}
    marks = {mark.get("name") for mark in item.iterfind("property")}
    source = item.find("libsource")
    path = item.find("sheetpath")
    return Component(
        reference=item.get("ref", ""),
        value=_text(item.findtext("value")),
        footprint=own["Footprint"],
        symbol="" if source is None else _symbol_name(source),
        datasheet=own["Datasheet"],
        description=own["Description"],
        sheet="" if path is None else path.get("names", ""),
        fields=fields,
        dnp="dnp" in marks,
        in_bom="exclude_from_bom" not in marks,
        on_board="exclude_from_board" not in marks,
        symbol_pins=[pin.get("num", "") for pin in item.iterfind("units/unit/pins/pin")],
    )


def _net(item: ET.Element) -> Net:
    pins = [
        Pin(
            reference=node.get("ref", ""),
            number=node.get("pin", ""),
            name=_pin_name(node),
            type=node.get("pintype", ""),
        )
        for node in item.iterfind("node")
    ]
    pins.sort(key=lambda pin: (natural_key(pin.reference), natural_key(pin.number)))
    return Net(item.get("name", ""), item.get("class", ""), pins)


def _sheet(item: ET.Element) -> Sheet:
    return Sheet(
        path=item.get("name", ""),
        file=_text(item.findtext("title_block/source")),
        title=_text(item.findtext("title_block/title")),
        revision=_text(item.findtext("title_block/rev")),
        date=_text(item.findtext("title_block/date")),
        company=_text(item.findtext("title_block/company")),
        comments={
            int(comment.get("number", "0")): comment.get("value", "")
            for comment in item.iterfind("title_block/comment")
            if comment.get("value")
        },
    )


def parse_netlist(text: str | bytes, message: str = "") -> Netlist:
    """Return the content of a netlist in the XML format of KiCad."""
    root = ET.fromstring(text)
    components = [_component(item) for item in root.iterfind("components/comp")]
    nets = [_net(item) for item in root.iterfind("nets/net")]
    return Netlist(
        sheets=[_sheet(item) for item in root.iterfind("design/sheet")],
        components=sorted(components, key=lambda component: natural_key(component.reference)),
        nets=sorted(nets, key=lambda net: natural_key(net.name)),
        message=message,
    )


def read_netlist(schematic: Any) -> Netlist:
    """Let KiCad export the netlist of an open schematic, and read it.

    Args:
        schematic: The schematic of kicad-python.

    Raises:
        KicadError: KiCad did not make the netlist.
    """
    from kipy.proto.schematic.schematic_jobs_pb2 import SNF_KICAD_XML

    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "netlist.xml"
        result = schematic.export_netlist(str(file), format=SNF_KICAD_XML)
        if not file.is_file():
            raise KicadError(f"KiCad made no netlist: {result.message or 'it gives no reason'}")
        netlist = parse_netlist(file.read_bytes(), message=result.message.strip())
    return replace(netlist, variants=variants_of(schematic))
