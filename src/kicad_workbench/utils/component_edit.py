"""The change of components in an open schematic, through the API of KiCad 11.

An update of a symbol normally sends the full symbol with its library definition. KiCad then
makes a second copy of the definition in the file ("R_1"). An update with no definition keeps
the definition, and in the file only the changed values are different.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any

from ..errors import InputError
from .schematic_reader import natural_key
from .session import KicadError
from .variants import variants_of


@dataclass(frozen=True)
class Placed:
    """A symbol on a sheet of the hierarchy: one unit of a component."""

    sheet: Any
    symbol: Any

    def variant(self, name: str) -> Any | None:
        """What a variant changes about the symbol on this sheet, or None for no change."""
        records = self.symbol.proto.variants.variants
        return next((record for record in records if record.name == name), None)

    def make_variant(self, name: str) -> Any:
        """The same as variant(), with a new record when the symbol has none.

        KiCad gives a new record with no attributes the attributes of the symbol.
        """
        return self.variant(name) or self.symbol.proto.variants.variants.add(name=name)


class Changes:
    """The changed symbols of a schematic, for one commit.

    A sheet file that the design uses two times has one symbol for two references. The symbol
    is the same, and each reference has its own variants.
    """

    def __init__(self, variant: str) -> None:
        self._variant = variant
        self._items: dict[Any, Placed] = {}

    def __bool__(self) -> bool:
        return bool(self._items)

    def item(self, unit: Placed) -> Placed:
        """The symbol to change for a unit."""
        key = unit.symbol.id.value
        if self._variant:
            key = (key, *(part.value for part in unit.sheet.path.proto.path))
        return self._items.setdefault(key, unit)

    def commit(self, schematic: Any, text: str) -> None:
        """Send all changed symbols as one commit (one step of Ctrl+Z)."""
        commit = schematic.begin_commit()
        try:
            for item in self._items.values():
                update_symbol(schematic.for_sheet(item.sheet), item.symbol)
        except BaseException:
            schematic.drop_commit(commit)
            raise
        schematic.push_commit(commit, text)


def placed_symbols(schematic: Any) -> list[Placed]:
    """All symbols on all sheets of the hierarchy, also the power symbols."""
    return [
        Placed(sheet, symbol)
        for sheet in schematic.iter_sheets()
        for symbol in schematic.get_symbols(sheet_path=sheet)
    ]


def wrong_references(placed: list[Placed]) -> str:
    """The references with no number, and the ones of more than one component, or an empty text.

    KiCad makes one component of all symbols with one reference, and the API tells nothing.
    """
    units = Counter(
        (item.symbol.reference, item.symbol.unit)
        for item in placed
        if not item.symbol.reference.startswith("#")
    )
    names = {reference for reference, _ in units}
    no_number = {name for name in names if not name[-1:].isdigit()}
    double = {reference for (reference, _), count in units.items() if count > 1} - no_number
    return " ".join(
        f"{title}: {', '.join(sorted(values, key=natural_key))}."
        for title, values in (
            ("References with no number", no_number),
            ("References of more than one component", double),
        )
        if values
    )


def find_units(
    schematic: Any, changes: dict[str, dict[str, Any]], variant: str
) -> dict[str, list[Placed]]:
    """The units of each component to change.

    Args:
        schematic: The schematic of kicad-python.
        changes: The new values by the reference and the name of the field or the attribute.
        variant: The name of a variant. Empty: the default variant.

    Raises:
        InputError: A reference or the variant is not in the design, or a change also changes a
            component that is not in changes.
    """
    if variant:
        variants = variants_of(schematic)
        if variant not in variants:
            names = ", ".join(variants) or "none"
            raise InputError(
                f"The design has no variant {variant!r}. Its variants: {names}. When the "
                "user wants a new variant, add it with add_variant."
            )
    placed = placed_symbols(schematic)
    units = {reference: _units(placed, reference) for reference in changes}
    if not variant:
        _check_shared(placed, changes)
    return units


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
    check_one_component(reference, [item.symbol for item in units])
    return units


def check_one_component(reference: str, symbols: list[Any]) -> None:
    """Refuse a reference that more than one component has, for example R?.

    Args:
        reference: The reference.
        symbols: All symbols with the reference.
    """
    if len({symbol.unit for symbol in symbols}) != len(symbols):
        raise InputError(
            f"More than one component has the reference {reference}. Nothing changed. Tell the "
            "user to annotate the schematic in KiCad first."
        )


def _check_shared(placed: list[Placed], changes: dict[str, dict[str, Any]]) -> None:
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
                    "sheet file more than one time. They have the same fields and attributes. "
                    "Give the same change for each of them, when the user wants to change them "
                    "all, or write the change into a variant."
                )


def update_symbol(sheet: Any, symbol: Any) -> None:
    """Send one changed symbol. See update_symbols."""
    update_symbols(sheet, [symbol])


def without_descriptions(message: Any) -> None:
    """KiCad removes a variant with an empty description from the list of the project file. Thus no
    description goes to KiCad."""
    for variant in message.variants.variants:
        variant.ClearField("description")


def update_symbols(sheet: Any, symbols: list[Any], with_definition: bool = False) -> None:
    """Send symbols without the values that KiCad must keep: the definition of the symbol and
    the descriptions of the variants.

    with_definition: the symbols get an other library symbol.
    """
    from kipy.proto.common.commands import editor_commands_pb2 as commands
    from kipy.proto.common.types.base_types_pb2 import ItemRequestStatus

    command = commands.UpdateItems()
    command.header.document.CopyFrom(sheet.document)
    for symbol in symbols:
        message = type(symbol.proto)()
        message.CopyFrom(symbol.proto)
        if not with_definition:
            message.ClearField("definition")
        without_descriptions(message)
        command.items.add().Pack(message)
    response = sheet.client.send(command, commands.UpdateItemsResponse)
    states = [item.status for item in response.updated_items]
    if response.status != ItemRequestStatus.IRS_OK or len(states) != len(symbols):
        names = ", ".join(symbol.reference for symbol in symbols)
        raise KicadError(f"KiCad refused the change of {names}.")
    for symbol, state in zip(symbols, states, strict=True):
        if state.code != commands.ItemStatusCode.ISC_OK:
            reason = state.error_message or commands.ItemStatusCode.Name(state.code)
            raise KicadError(f"KiCad refused the change of {symbol.reference}: {reason}")
