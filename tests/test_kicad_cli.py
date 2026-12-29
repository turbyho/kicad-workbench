"""Tests of utils/kicad_cli.py: the selection of the kicad-cli of KiCad 11."""

import pytest

from kicad_workbench.errors import InputError
from kicad_workbench.utils import kicad_cli


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.delenv(kicad_cli.CLI_ENV, raising=False)
    kicad_cli.find_kicad_cli.cache_clear()
    yield
    kicad_cli.find_kicad_cli.cache_clear()


def installed(monkeypatch, versions):
    monkeypatch.setattr(kicad_cli, "_candidates", lambda: list(versions))
    monkeypatch.setattr(kicad_cli, "_version", lambda cli: versions.get(cli, ""))


@pytest.mark.parametrize(
    ("version", "expected"),
    [("11.0.0", True), ("11.0.0-rc1", True), ("10.99.0-7054", True), ("10.0.9", False),
     ("1.1", False), ("12.0.0", False), ("", False)],
)  # fmt: skip
def test_kicad_11_and_its_nightly_builds(version, expected):
    assert kicad_cli.is_kicad_11(version) is expected


def test_a_kicad_10_before_the_nightly_build_is_not_used(monkeypatch):
    installed(monkeypatch, {"/kicad-cli": "10.0.9", "/kicad-cli-nightly": "11.0.0"})
    assert kicad_cli.find_kicad_cli() == "/kicad-cli-nightly"


def test_the_named_program_has_priority(monkeypatch):
    installed(monkeypatch, {"/kicad-cli": "11.0.0", "/other": "11.0.1", "/old": "10.0.9"})
    monkeypatch.setenv(kicad_cli.CLI_ENV, "/other")
    assert kicad_cli.find_kicad_cli() == "/other"
    kicad_cli.find_kicad_cli.cache_clear()
    monkeypatch.setenv(kicad_cli.CLI_ENV, "/old")
    with pytest.raises(InputError, match=r"names /old.*10\.0\.9"):
        kicad_cli.find_kicad_cli()


def test_with_no_kicad_11_the_error_names_what_is_installed(monkeypatch):
    installed(monkeypatch, {"/kicad-cli": "10.0.9"})
    with pytest.raises(InputError, match=r"/kicad-cli \(10\.0\.9\).*kicad-workbench<1"):
        kicad_cli.find_kicad_cli()


@pytest.mark.parametrize("variables", [{"LC_NUMERIC": "cs_CZ.UTF-8"}, {"LC_ALL": "cs_CZ.UTF-8"}])
def test_the_decimal_point_is_only_for_one_start(monkeypatch, variables):
    environment = {"LANG": "en_US.UTF-8", **variables}
    monkeypatch.setattr(kicad_cli.os, "environ", dict(environment))

    with pytest.raises(OSError), kicad_cli.decimal_point():
        inside = dict(kicad_cli.os.environ)
        raise OSError

    assert inside == {"LANG": variables.get("LC_ALL", "en_US.UTF-8"), "LC_NUMERIC": "C"}
    assert kicad_cli.os.environ == environment
