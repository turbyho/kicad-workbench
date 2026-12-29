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
def test_kicad_gets_a_locale_with_a_decimal_point(monkeypatch, variables):
    for name in ("LC_ALL", "LC_NUMERIC"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    for name, value in variables.items():
        monkeypatch.setenv(name, value)

    kicad_cli.use_decimal_point()

    assert kicad_cli.os.environ["LC_NUMERIC"] == "C"
    assert "LC_ALL" not in kicad_cli.os.environ
    assert kicad_cli.os.environ["LANG"] == variables.get("LC_ALL", "en_US.UTF-8")
