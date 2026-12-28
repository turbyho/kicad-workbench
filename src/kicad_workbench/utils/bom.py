"""The BOM of a schematic, as KiCad exports it through its API."""

import csv
import io
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import InputError
from .schematic_reader import natural_key
from .session import KicadError
from .variants import variants_of

ALL_FIELDS = "*"
# The fields that KiCad makes: their names with no "${}".
GENERATED = (
    "QUANTITY",
    "ITEM_NUMBER",
    "DNP",
    "EXCLUDE_FROM_BOM",
    "EXCLUDE_FROM_BOARD",
    "EXCLUDE_FROM_SIM",
)


@dataclass(frozen=True)
class Bom:
    """The CSV file of KiCad and its rows. The variants are all variants of the design."""

    data: bytes
    header: list[str]
    rows: list[list[str]]
    variants: list[str] = field(default_factory=list)
    unit_conflicts: list[str] = field(default_factory=list)
    message: str = ""


def _label(name: str) -> str:
    """The name of a field with no "${}"."""
    return name[2:-1] if name.startswith("${") and name.endswith("}") else name


def _field_name(name: str) -> str:
    return f"${{{name}}}" if name in GENERATED else name


def export_bom(
    schematic: Any,
    fields: list[str],
    group_by: list[str],
    exclude_dnp: bool = False,
    variant: str = "",
) -> Bom:
    """Let KiCad export the BOM of an open schematic, and read it.

    Args:
        schematic: The schematic of kicad-python.
        fields: The fields in their order. "*" adds all other fields.
        group_by: The fields whose equal values put components into one row.
        exclude_dnp: True to leave out the components with DNP.
        variant: The name of a variant. Empty: the default variant.

    Raises:
        InputError: A field of group_by is not in fields, or the variant is not in the design.
        KicadError: KiCad made no BOM.
    """
    from kipy.schematic_jobs import BOMField, BOMFieldSettings, BOMSortDirection

    names = list(dict.fromkeys(_label(name) for name in fields))
    groups = {_label(name) for name in group_by}
    if missing := sorted(groups - {name for name in names if name != ALL_FIELDS}):
        raise InputError(
            f"KiCad groups only by a field that fields names: add {', '.join(missing)} to fields."
        )
    variants = list(variants_of(schematic))
    # KiCad gives the default variant for a name that it does not know, with no message.
    if variant and variant not in variants:
        raise InputError(
            f"The design has no variant {variant!r}. Its variants: {', '.join(variants) or 'none'}."
        )
    settings = BOMFieldSettings()
    columns = []
    for name in names:
        column = BOMField()
        column.name, column.label = _field_name(name), name
        column.group_by = name in groups
        columns.append(column)
    settings.fields = columns
    settings.sort_field = "Reference"
    settings.sort_direction = BOMSortDirection.BSD_ASCENDING
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        file = Path(folder) / "bom.csv"
        result = schematic.export_bom(
            str(file),
            settings,
            exclude_dnp=exclude_dnp,
            group_symbols=bool(groups),
            variant_name=variant,
        )
        if not file.is_file():
            raise KicadError(f"KiCad made no BOM: {result.message or 'it gives no reason'}")
        data = file.read_bytes()
    header, *rows = csv.reader(io.StringIO(data.decode("utf-8"), newline=""))
    return Bom(
        data=data,
        header=[_label(name) for name in header],
        rows=rows,
        variants=variants,
        unit_conflicts=unit_conflicts(schematic),
        message=result.message.strip(),
    )


def empty_fields(bom: Bom, fields: list[str]) -> list[str]:
    """The fields that the caller named and that have no value in a row (a wrong name?)."""
    named = {_label(name) for name in fields} - {ALL_FIELDS, *GENERATED}
    return [
        name
        for number, name in enumerate(bom.header)
        if name in named and bom.rows and not any(row[number] for row in bom.rows)
    ]


def unit_conflicts(schematic: Any) -> list[str]:
    """The fields that are different in the units of one component ("U2 Value: A | B").

    KiCad joins these values in one cell with a comma, and leaves out the empty values. A joined
    MPN looks like a part and its alternative.
    """
    units = defaultdict(list)
    for symbol in schematic.get_symbols():
        # A reference with no number ("U?") is not one component.
        if not symbol.reference.startswith("#") and symbol.reference[-1:].isdigit():
            values = {item.name: item.text.value for item in symbol.user_fields}
            values["Value"] = symbol.value
            values["Footprint"] = symbol.footprint_field.text.value
            values["Datasheet"] = symbol.datasheet_field.text.value
            units[symbol.reference].append(values)
    lines = []
    for reference in sorted(units, key=natural_key):
        names = dict.fromkeys(name for values in units[reference] for name in values)
        for name in names:
            texts = (values.get(name, "") for values in units[reference])
            found = [text for text in dict.fromkeys(texts) if text]
            if len(found) > 1:
                lines.append(f"{reference} {name}: {' | '.join(repr(text) for text in found)}")
    return lines
