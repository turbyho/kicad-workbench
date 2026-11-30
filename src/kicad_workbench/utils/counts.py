"""A number with its noun in the correct form, for the output of the tools."""


def count_of(number: int, noun: str, plural: str = "") -> str:
    """Return the number and the noun in the form for the number: "1 pin", "3 pins".

    Give plural when the plural form is not the noun with "s" (for example "properties").
    """
    if number == 1:
        return f"{number} {noun}"
    return f"{number} {plural or noun + 's'}"
