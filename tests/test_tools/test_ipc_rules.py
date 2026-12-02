"""Tests of the parts of the IPC client that need no kicad-python: the rules of each
KiCad version, the install check, the socket, and the texts of the IPC tools."""

import pytest

from kicad_workbench.tools import ipc
from kicad_workbench.utils import ipc_client
from kicad_workbench.utils.ipc_client import IpcError


def test_rules_of_the_known_version():
    rules = ipc_client.rules_for("10.0.6")
    assert rules.name == "10.0.6"
    assert rules.has_limit("schematic_editor_commit")
    assert all(key in ipc_client.LIMITS for key in rules.limits)


@pytest.mark.parametrize(
    "version, rules",
    [
        ("10.0.6-rc1", "10.0.6"),
        ("10.0.6-12-g1234abc", "10.0.6"),
        ("10.0.6-1", "10.0.6"),
        ("10.0.7", "10.0.7"),
        ("10.0.7-3-gabcdef0", "10.0.7"),
        ("10.0.8", "10.0.8"),
        ("10.0.9", "10.0.8"),
        ("10.0.12-rc1", "10.0.8"),
    ],
)
def test_a_later_build_of_series_10(version, rules):
    """Each build of series 10 from 10.0.6 gets the newest rules that are not newer than
    the build (user decision 2026-11-28, "KiCad series")."""
    assert ipc_client.rules_for(version).name == rules


def test_the_limits_of_10_0_7_and_10_0_8():
    """10.0.7 removes the limits of the commit (bug #24966 with the document header), of
    the delete results, of the free via, of the data of tables and reference points and
    of the implicit net classes (it has the limit net_classes in its place); 10.0.8 also
    the loss of data of a footprint update (plans/roadmap.md, "Step 3F")."""
    old, seven, eight = (ipc_client.IPC_RULES[(10, 0, n)] for n in (6, 7, 8))
    removed = {
        "schematic_editor_commit",
        "commit_header",
        "delete_results",
        "free_via",
        "no_data_tables_points",
        "net_classes_implicit",
    }
    assert set(old.limits) - set(seven.limits) == removed
    assert set(seven.limits) - set(old.limits) == {"net_classes"}
    assert set(seven.limits) - set(eight.limits) == {"footprint_update_loses_data"}
    assert set(eight.limits) <= set(seven.limits)
    for rules in (old, seven, eight):
        assert all(key in ipc_client.LIMITS for key in rules.limits)


def test_known_versions():
    """One text for each series: the first build with rules."""
    assert ipc_client.known_versions() == "10.0.6 and the later builds 10.0.x"


@pytest.mark.parametrize("version", ["10.0.5", "10.0.5-rc1", "9.0.9", "10.99.0", "11.0.0"])
def test_a_build_with_no_rules(version):
    """A build before the first rules, and the builds of an other series. A release
    candidate gets the rules of its patch release, as each rule of the server."""
    message = f"no IPC rules for KiCad {version}. It knows KiCad 10.0.6 and the later"
    with pytest.raises(IpcError, match=message):
        ipc_client.rules_for(version)


def test_no_kicad_python(monkeypatch):
    monkeypatch.setattr(ipc_client, "kicad_python_version", lambda: None)
    with pytest.raises(IpcError, match=r"kicad-python is not installed\. Tell the user: install"):
        ipc_client._import_kipy()


def test_an_other_kicad_python(monkeypatch):
    monkeypatch.setattr(ipc_client, "kicad_python_version", lambda: "0.8.0")
    with pytest.raises(IpcError, match="needs kicad-python 0.9.2, but 0.8.0 is installed"):
        ipc_client._import_kipy()


def test_ipc_status_with_no_kicad_python(monkeypatch):
    import asyncio

    monkeypatch.setattr(ipc_client, "kicad_python_version", lambda: None)
    text = asyncio.run(ipc.ipc_status())
    assert text.startswith("❌ kicad-python is not installed.")
    assert "Traceback" not in text


def test_the_socket_of_kicad_api_socket(monkeypatch):
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///x/api.sock")
    assert ipc_client.socket_path() == ("ipc:///x/api.sock", "KICAD_API_SOCKET")
    assert ipc_client.socket_text() == "`ipc:///x/api.sock` (KICAD_API_SOCKET)"


@pytest.mark.parametrize(
    "system, flatpak, expected",
    [
        ("Linux", False, "ipc:///tmp/kicad/api.sock"),
        ("Darwin", False, "ipc:///tmp/kicad/api.sock"),
        ("Linux", True, "ipc://{home}/.var/app/org.kicad.KiCad/cache/tmp/kicad/api.sock"),
        ("Windows", False, "ipc://{temp}\\kicad\\api.sock"),
    ],
)
def test_the_default_socket(monkeypatch, tmp_path, system, flatpak, expected):
    """The rules of _default_socket_path of kicad-python 0.9.2."""
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(ipc_client.platform, "system", lambda: system)
    monkeypatch.setattr(ipc_client, "gettempdir", lambda: "T")
    if flatpak:
        socket = tmp_path / ".var/app/org.kicad.KiCad/cache/tmp/kicad/api.sock"
        socket.parent.mkdir(parents=True)
        socket.touch()
    path, _ = ipc_client.socket_path()
    assert path == expected.format(home=tmp_path, temp="T")


def test_mm():
    assert ipc._mm(1_500_000) == "1.5"
    assert ipc._mm(-2_000_000) == "-2"
    assert ipc._mm(100_000_001) == "100.000001"
    assert ipc._mm(-1) == "-0.000001"
    assert ipc._mm(0) == "0"
