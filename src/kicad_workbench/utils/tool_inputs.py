"""The lists of numbers that the tools take. The client gets their lengths, and FastMCP refuses a list
with an other length before the tool starts."""

from typing import Annotated

from pydantic import Field

Point = Annotated[list[float], Field(min_length=2, max_length=2)]  # [x, y] in mm.
Corner = Annotated[list[float], Field(min_length=2, max_length=3)]  # [x, y] or [x, y, radius].
Vector = Annotated[list[float], Field(min_length=3, max_length=3)]  # [x, y, z].
RegionInput = Annotated[
    list[float], Field(min_length=4, max_length=4)
]  # [left, top, width, height].
