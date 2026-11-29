"""The series of a KiCad build (parsers/kicad_versions.py, user decisions 2026-11-28 and
2026-11-29: a series is one major version, and X.99 is series X + 1)."""

import pytest

from kicad_workbench.parsers.kicad_versions import (
    KICAD8,
    KICAD9,
    KICAD10,
    KICAD11,
    is_nightly,
    kicad_release,
    kicad_series,
)


@pytest.mark.parametrize(
    "version, release",
    [
        ("8.0.9", KICAD8),
        ("9.0.9", KICAD9),
        ("10.0.6", KICAD10),
        ("10.0.8", KICAD10),
        ("10.0.12", KICAD10),
        ("10.0.1-rc1", KICAD10),
        ("10.0.7-15-gabc1234-dirty", KICAD10),
        ("10.99.0", KICAD11),
        ("10.99.0-7054-gb039616b8d", KICAD11),
        ("11.0.0-rc1", KICAD11),
        ("11.0.0", KICAD11),
        ("11.0.3", KICAD11),
    ],
)
def test_the_series_of_a_build(version, release):
    assert kicad_release(version) is release
    assert kicad_series(version) == release.series


@pytest.mark.parametrize(
    "version",
    [
        # A build before the release of a released series: other file versions.
        "10.0.0-rc1",
        "10.0.0-rc2",
        "9.99.0",
        "8.99.1-12-gabc",
        # A series that the server does not know.
        "11.99.0",
        "12.0.0",
        "7.0.11",
        # Not a build of a series (X.0.x or X.99.x).
        "10.1.0",
        "unknown",
    ],
)
def test_a_build_with_no_rules(version):
    assert kicad_release(version) is None
    assert kicad_series(version) is None


def test_series_11_before_its_release():
    """Series 11 has the file versions of branch master (84c039eba9, 2026-11-28)."""
    assert not KICAD11.released and KICAD10.released
    assert (KICAD11.schematic, KICAD11.symbol_library, KICAD11.board) == (
        20261123,
        20261123,
        20261031,
    )
    assert KICAD11.title == "KiCad 11 (a nightly build 10.99 or a release candidate 11.0.0-rcN)"
    assert KICAD10.title == "KiCad 10.0"
    assert (KICAD10.builds, KICAD11.builds) == ("10.0.x", "11 (10.99.x, 11.0.x)")


@pytest.mark.parametrize(
    "version, nightly", [("10.99.0-12-gabc", True), ("9.99.0", True), ("11.0.0", False)]
)
def test_is_nightly(version, nightly):
    assert is_nightly(version) is nightly
