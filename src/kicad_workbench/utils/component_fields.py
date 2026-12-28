"""The write of the fields of components into an open schematic, through the API of KiCad 11."""

import re
from dataclasses import dataclass, field
from typing import Any

from ..errors import InputError
from .component_edit import Changes, Placed, find_units
from .counts import count_of
from .session import KicadError

COMMIT_TEXT = "KiCad Workbench: set fields"
# The fields that each symbol has, and their attributes in kicad-python.
OWN_FIELDS = {
    "Value": "value_field",
    "Footprint": "footprint_field",
    "Datasheet": "datasheet_field",
    "Description": "description_field",
}
# "${R1:VALUE}": the field of an other symbol. KiCad stores the UUID of that symbol, not its
# reference, thus a text with the reference is not correct in the file.
CROSS_REFERENCE = re.compile(r"\$\{[^{}:]+:[^{}]+\}")


@dataclass(frozen=True)
class FieldWrite:
    """One field of one component, before and after the write.

    Before is None for a new field. When the units had different texts, it has all of them. The
    other variants have an own text, which is different from the new one.
    """

    reference: str
    name: str
    before: str | None
    after: str
    other_variants: list[str] = field(default_factory=list)


def fields_of(symbol: Any) -> dict[str, Any]:
    """The fields of a symbol by their names, without the reference."""
    fields = {name: getattr(symbol, attribute) for name, attribute in OWN_FIELDS.items()}
    return fields | {field.name: field for field in symbol.user_fields}


def text_of(unit: Placed, name: str, variant: str) -> str | None:
    """The text of a field in a variant, or None when the symbol does not have the field."""
    field = fields_of(unit.symbol).get(name)
    if field is None:
        return None
    record = unit.variant(variant) if variant else None
    return record.fields.get(name, field.text.value) if record else field.text.value


def set_fields(
    schematic: Any, changes: dict[str, dict[str, str]], variant: str = ""
) -> list[FieldWrite]:
    """Write fields into all units of components, as one commit (one step of Ctrl+Z).

    The function checks all changes before the first write. It does not save the schematic.

    Args:
        schematic: The schematic of kicad-python.
        changes: The new texts by the reference and the name of the field.
        variant: The name of a variant. Empty: the default variant.

    Returns:
        Each field with its text before and after. The text can be the same.

    Raises:
        InputError: A change is not possible. The schematic did not change.
        KicadError: KiCad did not make the changes.
    """
    units = find_units(schematic, changes, variant)
    writes, updates = [], Changes(variant)
    for reference, fields in changes.items():
        if len({name.casefold() for name in fields}) != len(fields):
            raise InputError(f"{reference}: two field names are different only in their case.")
        for name, text in fields.items():
            _check_field(reference, name, text, units[reference])
            if variant:
                _check_variant(reference, name, units[reference], variant)
            before = [text_of(unit, name, variant) for unit in units[reference]]
            others = [] if variant else _other_variants(units[reference], name, text)
            writes.append(FieldWrite(reference, name, _joined(before), text, others))
            for unit, old in zip(units[reference], before, strict=True):
                if old == text:
                    continue
                if variant:
                    updates.item(unit).make_variant(variant).fields[name] = text
                else:
                    _set(updates.item(unit).symbol, name, text)
    if updates:
        updates.commit(schematic, COMMIT_TEXT)
        _check_result(schematic, changes, variant)
    return writes


def _other_variants(units: list[Placed], name: str, text: str) -> list[str]:
    """The variants that have an own, different text. KiCad keeps it."""
    return sorted(
        {
            record.name
            for unit in units
            for record in unit.symbol.proto.variants.variants
            if record.fields.get(name, text) != text
        }
    )


def _joined(texts: list[str | None]) -> str | None:
    """The text of a field in all units of a component."""
    texts = list(dict.fromkeys(texts))
    if len(texts) == 1:
        return texts[0]
    return " | ".join("(no field)" if text is None else repr(text) for text in texts)


def _check_field(reference: str, name: str, text: str, units: list[Placed]) -> None:
    if name == "Reference":
        raise InputError("The tool does not change the reference of a component.")
    if not name or name != name.strip():
        raise InputError(f"The field name {name!r} is empty, or it has a space at an end.")
    if CROSS_REFERENCE.search(text):
        raise InputError(
            f"{reference} {name}: the tool does not write a reference to a field of an other "
            f"symbol ({text!r}). The user writes it in KiCad."
        )
    for unit in units:
        for known in ("Reference", *fields_of(unit.symbol)):
            if known != name and known.casefold() == name.casefold():
                raise InputError(
                    f"{reference} has the field {known!r}, not {name!r}. Use its name."
                )


def _check_variant(reference: str, name: str, units: list[Placed], variant: str) -> None:
    for unit in units:
        if name not in fields_of(unit.symbol):
            # KiCad ignores the text of a variant for a field that the symbol does not have.
            raise InputError(
                f"{reference} has no field {name!r}. A variant can only change a field that the "
                "component has: first write the field with no variant (its text can be empty)."
            )
        record = unit.variant(variant)
        if record and record.HasField("symbol_override"):
            raise InputError(
                f"{reference} has an other symbol in the variant {variant!r}, and that symbol gives "
                "its own fields. The user changes them in KiCad."
            )


def _set(symbol: Any, name: str, text: str) -> None:
    from kipy.schematic_types import SchematicField

    field = fields_of(symbol).get(name)
    if field is not None:
        field.text.value = text
        return
    field = SchematicField()
    field.name = name
    field.text.value = text
    field.text.position = symbol.position
    field.visible = False
    field.allow_auto_place = True
    symbol.user_fields.append(field)


def _check_result(schematic: Any, changes: dict[str, dict[str, str]], variant: str) -> None:
    """Read the components again, and compare them with the changes."""
    wrong = [
        f"{reference} {name}"
        for reference, units in find_units(schematic, changes, variant).items()
        for name, text in changes[reference].items()
        if any(text_of(unit, name, variant) != text for unit in units)
    ]
    if wrong:
        raise KicadError(
            f"KiCad has a different text in {count_of(len(wrong), 'field')} after the change: "
            f"{', '.join(wrong[:10])}."
        )
