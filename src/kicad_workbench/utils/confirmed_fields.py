"""The comparison of the Value and the MPN of each component with their last confirmation.

The hidden fields Value_Confirmed and MPN_Confirmed are the copies of Value and MPN that the user
confirmed. A difference is a change of the design after the confirmation, for example a new value
with the old part number. datasheet-lens uses the same fields.

The texts come from the BOM of KiCad, which knows the variants and the components that are not in
the BOM. The units and the names of the fields come from the symbols: the BOM joins the different
texts of the units of one component in one cell.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from .bom import Bom, export_bom
from .component_edit import Placed, placed_symbols
from .component_fields import fields_of, text_of
from .schematic_reader import natural_key

# The names of the field MPN in different libraries. "Part Number" is not one of them: it often
# has a number of the company. A comparison of names ignores the case, spaces, "_", "." and "-".
MPN_NAMES = (
    "MPN",
    "Manufacturer Part Number",
    "Manufacturer Part Number 1",
    "MPN 1",
    "MP",
    "Mfr Part Number",
    "Mfr PN",
    "Manufacturer PN",
)
ROLES = {
    "Value": ("Value",),
    "MPN": MPN_NAMES,
    "Value_Confirmed": ("Value_Confirmed",),
    "MPN_Confirmed": ("MPN_Confirmed",),
}

CHANGED = "changed"
NOT_CONFIRMED = "not confirmed"
NO_MPN = "no MPN"
CONFIRMED = "confirmed"


@dataclass(frozen=True)
class Finding:
    """The state of one component in one variant, and the fields that a confirmation writes."""

    reference: str
    variant: str
    state: str
    text: str = ""
    write: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Check:
    """All components of a schematic.

    A finding of a variant is only there when it is different from the finding of the default
    variant. The conflicts are the components with more than one text for one field. The skipped
    components are not in the BOM.
    """

    findings: list[Finding]
    conflicts: list[str]
    skipped: list[str]
    variants: list[str]
    messages: list[str]

    def of(self, state: str) -> list[Finding]:
        return [finding for finding in self.findings if finding.state == state]


def _key(name: str) -> str:
    return re.sub(r"[\s_.\-]", "", name).casefold()


ROLE_KEYS = {role: [_key(name) for name in names] for role, names in ROLES.items()}


def names_of(role: str, names: list[str]) -> list[str]:
    """The names that belong to a role, the preferred name first."""
    keys = ROLE_KEYS[role]
    return sorted((name for name in names if _key(name) in keys), key=lambda n: keys.index(_key(n)))


def words(text: str) -> str:
    """A text for a comparison. The number of spaces has no meaning, and "~" is empty."""
    text = " ".join(text.split())
    return "" if text == "~" else text


def items(text: str) -> list[str]:
    """The part numbers of the field MPN for a comparison: the fitted part, then the alternatives.

    The separators are "," and ";". A part number with a comma ("BC847B,215") gives two items.
    This is the same for the two texts of a comparison, thus the result is correct. "TBD" tells
    that no part is selected. "-" (the component needs no part) is an item: the user confirms it.
    """
    parts = (words(part.replace('"', "")) for part in re.split("[,;]", text))
    return [part for part in parts if part and part.casefold() != "tbd"]


def _same(role: str, texts: list[str]) -> bool:
    """True when the texts of a field have one meaning."""
    compared = items if role.startswith("MPN") else words
    return all(compared(text) == compared(texts[0]) for text in texts[1:])


def _finding(reference: str, variant: str, texts: dict[str, str], write: dict[str, str]) -> Finding:
    value, value_confirmed = words(texts["Value"]), words(texts["Value_Confirmed"])
    mpn, mpn_confirmed = items(texts["MPN"]), items(texts["MPN_Confirmed"])
    new_value = value_confirmed and value != value_confirmed
    new_mpn = mpn_confirmed and mpn != mpn_confirmed
    if new_value or new_mpn:
        changes = []
        if new_value:
            changes.append(f"Value {value_confirmed!r} → {value!r}")
        if new_mpn:
            changes.append(f"MPN {words(texts['MPN_Confirmed'])!r} → {words(texts['MPN'])!r}")
        elif mpn and mpn_confirmed:
            changes.append(f"MPN {words(texts['MPN'])!r} is the same: is it still correct?")
        return Finding(reference, variant, CHANGED, "; ".join(changes), write)
    if not mpn:
        return Finding(reference, variant, NO_MPN)
    if not value_confirmed or not mpn_confirmed:
        return Finding(reference, variant, NOT_CONFIRMED, "", write)
    return Finding(reference, variant, CONFIRMED)


def _different_units(units: list[Placed], variant: str) -> list[str]:
    """The roles with different texts in the units of one component. An empty text counts."""
    names = list(dict.fromkeys(name for unit in units for name in fields_of(unit.symbol)))
    lines = []
    for role in ROLES:
        for name in names_of(role, names):
            texts = list(dict.fromkeys(text_of(unit, name, variant) or "" for unit in units))
            if not _same(role, texts):
                lines.append(f"{name} is {' | '.join(map(repr, texts))} in its units")
    return lines


def _check_row(
    row: dict[str, str], units: list[Placed], variant: str
) -> tuple[Finding | None, list[str]]:
    """The finding of one row of the BOM, or its conflicts."""
    reference = row["Reference"]
    conflicts = _different_units(units, variant)
    texts = {}
    for role in ROLES:
        filled = {name: row[name] for name in names_of(role, list(row)) if words(row[name])}
        texts[role] = next(iter(filled.values()), "")
        if not conflicts and not _same(role, list(filled.values())):
            conflicts.append(", ".join(f"{name} is {text!r}" for name, text in filled.items()))
    if conflicts:
        return None, conflicts
    own = list(dict.fromkeys(name for unit in units for name in fields_of(unit.symbol)))
    write = {
        name: words(texts[role])
        for role in ("MPN", "Value")
        for name in names_of(f"{role}_Confirmed", own) or [f"{role}_Confirmed"]
    }
    return _finding(reference, variant, texts, write), []


def _groups(placed: list[Placed]) -> tuple[dict[str, list[Placed]], dict[str, str]]:
    """The units of each component, and the references that are not one component."""
    groups, wrong = defaultdict(list), {}
    for item in placed:
        if not item.symbol.reference.startswith("#"):
            groups[item.symbol.reference].append(item)
    for reference, units in groups.items():
        if not reference[-1:].isdigit():
            wrong[reference] = "it is not annotated. Annotate the schematic in KiCad first"
        elif len({unit.symbol.unit for unit in units}) != len(units):
            wrong[reference] = (
                "more than one component has this reference. Annotate the schematic in KiCad first"
            )
    return groups, wrong


def check_fields(schematic: Any) -> Check:
    """Compare the fields of all components in the BOM with their last confirmation.

    Args:
        schematic: The schematic of kicad-python.
    """
    groups, wrong = _groups(placed_symbols(schematic))
    findings: dict[tuple[str, str], Finding] = {}
    conflicts = [f"{reference}: {text}." for reference, text in wrong.items()]
    in_bom, messages = set(), []
    default = _bom(schematic, "")
    for variant in ("", *default.variants):
        bom = _bom(schematic, variant) if variant else default
        if bom.message and bom.message not in messages:
            messages.append(bom.message)
        for cells in bom.rows:
            row = dict(zip(bom.header, cells, strict=True))
            reference = row["Reference"]
            in_bom.add(reference)
            if reference in wrong or reference not in groups:
                continue
            finding, different = _check_row(row, groups[reference], variant)
            place = f"{reference} (variant {variant!r})" if variant else reference
            conflicts += [
                f"{place}: {text}"
                for text in different
                if not variant or f"{reference}: {text}" not in conflicts
            ]
            first = findings.get((reference, ""))
            if finding and (not first or _content(finding) != _content(first)):
                findings[reference, variant] = finding
    return Check(
        findings=sorted(findings.values(), key=lambda f: (natural_key(f.reference), f.variant)),
        conflicts=sorted(conflicts, key=natural_key),
        skipped=sorted(groups.keys() - in_bom, key=natural_key),
        variants=default.variants,
        messages=messages,
    )


def _content(finding: Finding) -> tuple[str, str, dict[str, str]]:
    return finding.state, finding.text, finding.write


def _bom(schematic: Any, variant: str) -> Bom:
    return export_bom(schematic, ["Reference", "Value", "*"], [], variant=variant)
