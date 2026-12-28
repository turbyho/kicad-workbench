"""The variants of a design, through the API of KiCad 11.

KiCad keeps the list of the variants and their descriptions in the project file. The own fields
and attributes of a variant are in the symbols of the schematic.
"""

from typing import Any

from ..errors import InputError
from .session import KicadError


def variants_of(schematic: Any) -> dict[str, str]:
    """The names of the variants with their descriptions, without the default variant."""
    return {variant.name: variant.description for variant in schematic.get_variants()}


def add_variant(schematic: Any, name: str, description: str) -> dict[str, str]:
    """Add a variant that is equal to the default variant. The function does not save it.

    Returns:
        All variants after the change.

    Raises:
        InputError: The name is not correct, or a variant has it.
        KicadError: KiCad did not add the variant.
    """
    if not name or name != name.strip() or not name.isprintable():
        raise InputError(
            f"The variant name {name!r} is empty, or it has a space at an end or a control "
            "character."
        )
    for known in variants_of(schematic):
        if known.casefold() == name.casefold():
            raise InputError(
                f"The design has the variant {known!r}. The case of the letters makes no "
                "different name."
            )
    # KiCad removes a variant with an empty description from the list of the project file.
    schematic.add_variant(name, description.strip() or None)
    variants = variants_of(schematic)
    if variants.get(name) != description.strip():
        raise KicadError(f"KiCad did not add the variant {name!r} with its description.")
    return variants
