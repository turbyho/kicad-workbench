"""The write of the fields of components into an open schematic, through the API of KiCad 11.

An update of a symbol normally sends the full symbol with its library definition. KiCad then
makes a second copy of the definition in the file ("R_1"). An update with no definition keeps
the definition, and in the file only the changed fields are different.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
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

    Before is None for a new field. When the units had different texts, it has all of them.
    """

    reference: str
    name: str
    before: str | None
    after: str


@dataclass(frozen=True)
class Placed:
    """A symbol on a sheet of the hierarchy: one unit of a component."""

    sheet: Any
    symbol: Any


def fields_of(symbol: Any) -> dict[str, Any]:
    """The fields of a symbol by their names, without the reference."""
    fields = {name: getattr(symbol, attribute) for name, attribute in OWN_FIELDS.items()}
    return fields | {field.name: field for field in symbol.user_fields}


def set_fields(schematic: Any, changes: dict[str, dict[str, str]]) -> list[FieldWrite]:
    """Write fields into all units of components, as one commit (one step of Ctrl+Z).

    The function checks all changes before the first write. It does not save the schematic.

    Args:
        schematic: The schematic of kicad-python.
        changes: The new texts by the reference and the name of the field.

    Returns:
        Each field with its text before and after. The text can be the same.

    Raises:
        InputError: A change is not possible. The schematic did not change.
        KicadError: KiCad did not make the changes.
    """
    placed = [
        Placed(sheet, symbol)
        for sheet in schematic.iter_sheets()
        for symbol in schematic.get_symbols(sheet_path=sheet)
    ]
    units = {reference: _units(placed, reference) for reference in changes}
    _check_shared(placed, changes)
    writes, updates = [], {}
    for reference, fields in changes.items():
        if len({name.casefold() for name in fields}) != len(fields):
            raise InputError(f"{reference}: two field names are different only in their case.")
        for name, text in fields.items():
            _check_field(reference, name, text, units[reference])
            before = [fields_of(unit.symbol).get(name) for unit in units[reference]]
            writes.append(FieldWrite(reference, name, _joined(before), text))
            for unit, field in zip(units[reference], before, strict=True):
                if field is None or field.text.value != text:
                    # A sheet file that the design uses two times has each symbol one time.
                    updates.setdefault(unit.symbol.id.value, unit)
                    _set(updates[unit.symbol.id.value].symbol, name, text)
    if updates:
        _commit(schematic, list(updates.values()))
        _check_result(schematic, changes)
    return writes


def _joined(fields: list[Any]) -> str | None:
    """The text of a field in all units of a component."""
    texts = list(dict.fromkeys(None if field is None else field.text.value for field in fields))
    if len(texts) == 1:
        return texts[0]
    return " | ".join("(no field)" if text is None else repr(text) for text in texts)


def _units(placed: list[Placed], reference: str) -> list[Placed]:
    """The placed units of a component."""
    if not reference[-1:].isdigit() or reference.startswith("#"):
        raise InputError(
            f"{reference!r} is not the reference of a component (for example U3). Annotate the "
            "schematic in KiCad first."
        )
    units = [item for item in placed if item.symbol.reference == reference]
    if not units:
        raise InputError(f"The schematic has no component {reference!r}.")
    if len({item.symbol.unit for item in units}) != len(units):
        raise InputError(
            f"More than one component has the reference {reference}. Annotate the schematic in "
            "KiCad first."
        )
    return units


def _check_shared(placed: list[Placed], changes: dict[str, dict[str, str]]) -> None:
    """Refuse a change that also changes a component that the caller did not name.

    A sheet file that the design uses two times has one symbol for two references.
    """
    references = defaultdict(set)
    for item in placed:
        references[item.symbol.id.value].add(item.symbol.reference)
    for reference, fields in changes.items():
        for item in placed:
            if item.symbol.reference != reference:
                continue
            others = references[item.symbol.id.value] - {reference}
            if wrong := sorted(other for other in others if changes.get(other) != fields):
                raise InputError(
                    f"{reference} and {', '.join(wrong)} are one symbol: the design uses its "
                    "sheet file more than one time. They have the same fields. Give the same "
                    "change for each of them, when the user wants to change them all."
                )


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


def _commit(schematic: Any, items: list[Placed]) -> None:
    commit = schematic.begin_commit()
    try:
        for item in items:
            _update(schematic.for_sheet(item.sheet), item.symbol)
    except BaseException:
        schematic.drop_commit(commit)
        raise
    schematic.push_commit(commit, COMMIT_TEXT)


def _update(sheet: Any, symbol: Any) -> None:
    """Send a symbol with no definition: KiCad keeps the definition that it has."""
    from kipy.proto.common.commands import editor_commands_pb2 as commands
    from kipy.proto.common.types.base_types_pb2 import ItemRequestStatus

    message = type(symbol.proto)()
    message.CopyFrom(symbol.proto)
    message.ClearField("definition")
    command = commands.UpdateItems()
    command.header.document.CopyFrom(sheet.document)
    command.items.add().Pack(message)
    response = sheet.client.send(command, commands.UpdateItemsResponse)
    states = [item.status for item in response.updated_items]
    if response.status != ItemRequestStatus.IRS_OK or len(states) != 1:
        raise KicadError(f"KiCad refused the change of {symbol.reference}.")
    if states[0].code != commands.ItemStatusCode.ISC_OK:
        reason = states[0].error_message or commands.ItemStatusCode.Name(states[0].code)
        raise KicadError(f"KiCad refused the change of {symbol.reference}: {reason}")


def _check_result(schematic: Any, changes: dict[str, dict[str, str]]) -> None:
    """Read the components again, and compare them with the changes."""
    wrong = []
    for symbol in schematic.get_symbols():
        fields = fields_of(symbol)
        for name, text in changes.get(symbol.reference, {}).items():
            if name not in fields or fields[name].text.value != text:
                wrong.append(f"{symbol.reference} {name}")
    if wrong:
        raise KicadError(
            f"KiCad has a different text in {count_of(len(wrong), 'field')} after the change: "
            f"{', '.join(wrong[:10])}."
        )
