"""Tests of utils/net_names.py."""

import pytest

from kicad_workbench.utils.net_names import shown_name


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("/VPP{slash}MCLR", "/VPP/MCLR"),
        ("Net-(U1-~{RST}{slash}A{space}B)", "Net-(U1-~{RST}/A B)"),
        ("/~{slash}", "/~{slash}"),
        ("/~{A{slash}B}", "/~{A/B}"),
        ("/PCIe_{C5x4}.TX+", "/PCIe_{C5x4}.TX+"),
        ("GND", "GND"),
    ],
)
def test_the_name_is_the_one_of_the_editors(name, shown):
    assert shown_name(name) == shown
