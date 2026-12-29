"""The write of the attributes of components (DNP, not in the BOM) through the API of KiCad 11."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .component_edit import Changes, Placed, find_units
from .component_fields import fields_of, text_of
from .counts import count_of
from .session import KicadError

COMMIT_TEXT = "KiCad Workbench: set attributes"
# The names of the attributes for the user, and their names in the API.
ATTRIBUTES = {
    "dnp": "do_not_populate",
    "exclude_from_bom": "exclude_from_bill_of_materials",
    "exclude_from_board": "exclude_from_board",
    "exclude_from_position_files": "exclude_from_position_files",
    "exclude_from_simulation": "exclude_from_simulation",
}


@dataclass(frozen=True)
class AttributeWrite:
    """One attribute of one component, before and after the write.

    Before is None when the units had different values. The other variants have an own value,
    which is different from the new one.
    """

    reference: str
    name: str
    before: bool | None
    after: bool
    other_variants: list[str] = field(default_factory=list)


def value_of(unit: Placed, name: str, variant: str) -> bool:
    """The value of an attribute in a variant."""
    record = unit.variant(variant) if variant else None
    attributes = record.attributes if record else unit.symbol.proto.attributes
    return getattr(attributes, ATTRIBUTES[name])


def variant_changes(units: list[Placed], variants: Iterable[str]) -> dict[str, list[str]]:
    """What each variant changes about the fields and the attributes of a component."""
    result = {}
    for variant in variants:
        lines = []
        for name in dict.fromkeys(name for unit in units for name in fields_of(unit.symbol)):
            for unit in units:
                old, new = text_of(unit, name, ""), text_of(unit, name, variant)
                if new != old:
                    lines.append(f"{name}: {new or '(empty)'}")
        for name in ATTRIBUTES:
            for unit in units:
                new = value_of(unit, name, variant)
                if new != value_of(unit, name, ""):
                    lines.append(f"{name}: {'yes' if new else 'no'}")
        if lines:
            result[variant] = list(dict.fromkeys(lines))
    return result


def set_attributes(
    schematic: Any, changes: dict[str, dict[str, bool]], variant: str = ""
) -> list[AttributeWrite]:
    """Write attributes into all units of components, as one commit (one step of Ctrl+Z).

    The function checks all changes before the first write. It does not save the schematic.

    Args:
        schematic: The schematic of kicad-python.
        changes: The new values by the reference and the name of the attribute.
        variant: The name of a variant. Empty: the default variant.

    Returns:
        Each attribute with its value before and after. The value can be the same.

    Raises:
        InputError: A change is not possible. The schematic did not change.
        KicadError: KiCad did not make the changes.
    """
    units = find_units(schematic, changes, variant)
    writes, updates = [], Changes(variant)
    for reference, attributes in changes.items():
        for name, value in attributes.items():
            before = {value_of(unit, name, variant) for unit in units[reference]}
            others = [] if variant else _other_variants(units[reference], name, value)
            old = before.pop() if len(before) == 1 else None
            writes.append(AttributeWrite(reference, name, old, value, others))
            for unit in units[reference]:
                if value_of(unit, name, variant) != value:
                    _set(updates.item(unit), name, value, variant)
    if updates:
        updates.commit(schematic, COMMIT_TEXT)
        _check_result(schematic, changes, variant)
    return writes


def _other_variants(units: list[Placed], name: str, value: bool) -> list[str]:
    """The variants that have an own, different value. KiCad keeps it."""
    return sorted(
        {
            record.name
            for unit in units
            for record in unit.symbol.proto.variants.variants
            if getattr(record.attributes, ATTRIBUTES[name]) != value
        }
    )


def _set(item: Placed, name: str, value: bool, variant: str) -> None:
    attributes = item.symbol.proto.attributes
    if variant:
        record = item.make_variant(variant)
        if not record.HasField("attributes"):  # The record has all attributes, not only one.
            record.attributes.CopyFrom(attributes)
        attributes = record.attributes
    setattr(attributes, ATTRIBUTES[name], value)


def _check_result(schematic: Any, changes: dict[str, dict[str, bool]], variant: str) -> None:
    """Read the components again, and compare them with the changes."""
    wrong = [
        f"{reference} {name}"
        for reference, units in find_units(schematic, changes, variant).items()
        for name, value in changes[reference].items()
        if any(value_of(unit, name, variant) != value for unit in units)
    ]
    if wrong:
        raise KicadError(
            f"KiCad has a different value in {count_of(len(wrong), 'attribute')} after the "
            f"change: {', '.join(wrong[:10])}."
        )
