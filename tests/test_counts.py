"""Tests of the numbers with their nouns in the output of the tools."""

import pytest

from kicad_workbench.utils.counts import count_of


@pytest.mark.parametrize(
    ("number", "expected"),
    [(0, "0 pins"), (1, "1 pin"), (2, "2 pins"), (-1, "-1 pins")],
)
def test_regular_plural(number, expected):
    assert count_of(number, "pin") == expected


def test_given_plural():
    assert count_of(1, "property", "properties") == "1 property"
    assert count_of(3, "property", "properties") == "3 properties"


def test_noun_with_words_before_it():
    assert count_of(1, "more violation") == "1 more violation"
    assert count_of(4, "excluded violation") == "4 excluded violations"
