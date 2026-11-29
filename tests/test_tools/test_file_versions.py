"""Tests for the check of the schematic file versions against the installed KiCad
(utils/file_versions.py).

The tests use copies of the fixtures in tmp_path, and set the installed KiCad;
spike/kicad-versions/schematic_versions_check.py compares the check with KiCad 8.0.9,
9.0.9 and 10.
"""

import json
import re
import shutil
from pathlib import Path

import pytest

from kicad_workbench.parsers.kicad_versions import header_version
from kicad_workbench.utils import file_versions
from kicad_workbench.utils.kicad_cli import kicad_cli_version_sync

pytestmark = pytest.mark.file_versions

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
Error = file_versions.FileVersionError


def hier(tmp_path: Path) -> Path:
    """A copy of the hierarchy of KiCad 8 (file version 20231120), with its project."""
    folder = tmp_path / "hier"
    shutil.copytree(FIXTURES / "hier", folder)
    (folder / "root.kicad_pro").write_text("{}", encoding="utf-8")
    return folder


def version(path: Path) -> int | None:
    return header_version(path.read_text(encoding="utf-8"), "kicad_sch")


def set_version(path: Path, old: str, new: str) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def installed(monkeypatch, kicad: str) -> None:
    monkeypatch.setattr(file_versions, "_installed_kicad", lambda: kicad)


def check(path: Path, write: bool = False) -> file_versions.FileVersions:
    return file_versions.check_schematic_versions(path, write)


def test_older_files_give_a_warning_for_a_read(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    installed(monkeypatch, "10.0.6")
    root, child = folder / "root.kicad_sch", folder / "child.kicad_sch"
    result = check(child)
    assert result.kicad == "10.0.6"
    assert result.warning.startswith(
        f"⚠️ The schematic files {root} (version 20231120), {child} (version 20231120) have "
        "an older file version than KiCad 10.0.6 writes (20260306). The tool reads the "
        "files as they are, and changes no file. A tool that writes refuses them"
    )
    assert (
        f"To convert them, tell the user: open the project {folder / 'root.kicad_pro'} in "
        "KiCad 10.0.6 and open its schematic editor. Then, in the schematic editor, make one "
        "change" in result.warning
    )
    assert result.warning.endswith("an older KiCad cannot open the files then.")
    # The server changes no file.
    assert version(root) == version(child) == 20231120


def test_older_files_are_an_error_for_a_write(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    installed(monkeypatch, "10.0.6")
    with pytest.raises(Error) as error:
        check(folder / "root.kicad_sch", write=True)
    message = str(error.value)
    assert "have an older file version than KiCad 10.0.6 writes (20260306)." in message
    assert "the tool does not write them in the older version" in message
    assert message.endswith("an older KiCad cannot open the files then. Then do the work again.")
    assert version(folder / "root.kicad_sch") == 20231120


def test_current_files_give_nothing(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    installed(monkeypatch, "8.0.9")
    result = check(folder / "root.kicad_sch", write=True)
    assert result == file_versions.FileVersions("8.0.9", "")


async def test_tool_output_starts_with_the_warning(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    installed(monkeypatch, "10.0.6")

    @file_versions.with_schematic_versions("file_path")
    async def read(file_path: str) -> str:
        return f"# Tool\n\nversion {kicad_cli_version_sync()}"

    @file_versions.with_schematic_versions("file_path", write=True)
    async def write(file_path: str) -> str:
        return pytest.fail("the tool must not run")

    out = await read(str(folder / "root.kicad_sch"))
    assert out.startswith("⚠️ The schematic files")
    # The tool uses the version of kicad-cli of the check.
    assert out.endswith("\n\n# Tool\n\nversion 10.0.6")
    out = await write(str(folder / "root.kicad_sch"))
    assert out.startswith("❌ The schematic files") and "Traceback" not in out


@pytest.mark.parametrize(
    ("kicad", "newer", "step"),
    [
        ("9.0.9", "20260306", "install KiCad 10.0 or later"),
        (
            "10.0.6",
            "20261025",
            "install KiCad 11 (a nightly build 10.99 or a release candidate 11.0.0-rcN) or later",
        ),
    ],
)
def test_newer_file_is_an_error(tmp_path, monkeypatch, kicad, newer, step):
    folder = hier(tmp_path)
    child = folder / "child.kicad_sch"
    set_version(child, "20231120", newer)
    installed(monkeypatch, kicad)
    with pytest.raises(Error) as error:
        check(folder / "root.kicad_sch")
    message = str(error.value)
    assert message.startswith(f"The schematic files {child} (version {newer}) have a newer")
    assert f"KiCad {kicad} cannot open them" in message and step in message
    project = folder / "root.kicad_pro"
    assert f"Tell the user: open the project {project} in the KiCad that saved" in message


def test_newer_schematic_with_no_project_file(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    alone = folder / "alone.kicad_sch"
    text = (folder / "child.kicad_sch").read_text()
    alone.write_text(text.replace("20231120", "20260306"), encoding="utf-8")
    installed(monkeypatch, "9.0.9")
    with pytest.raises(Error) as error:
        check(alone)
    assert (
        f"Tell the user: open {alone} in the KiCad that saved the files, or install KiCad "
        "10.0 or later." in str(error.value)
    )


@pytest.mark.parametrize("kicad", ["8.0.9", "9.0.9"])
def test_the_step_of_kicad_8_and_9(tmp_path, monkeypatch, kicad):
    """KiCad 8 saves no schematic with no change, KiCad 9 only one with an older root."""
    folder = hier(tmp_path)
    for name in ("root.kicad_sch", "child.kicad_sch"):
        set_version(folder / name, "20231120", "20230121")
    installed(monkeypatch, kicad)
    warning = check(folder / "root.kicad_sch").warning
    assert "(version 20230121)" in warning and "eeschema" not in warning
    assert warning.endswith(
        "Without a change, KiCad 8 saves no file, and KiCad 9 saves the files only when "
        "the root sheet has an older version."
    )


@pytest.mark.parametrize("kicad", ["8.0.9", "9.0.9"])
@pytest.mark.parametrize("entry", ["alone.kicad_sch", "alone.kicad_pcb"])
def test_a_schematic_with_no_project_file(tmp_path, monkeypatch, kicad, entry):
    """A schematic that is not a sheet of a project is the root of a project with no
    settings: the user opens it in the schematic editor alone. A board gets the
    schematic of its name."""
    folder = hier(tmp_path)
    alone = folder / "alone.kicad_sch"
    text = (folder / "child.kicad_sch").read_text()
    alone.write_text(text.replace("20231120", "20230121"), encoding="utf-8")
    (folder / "alone.kicad_pcb").write_text("(kicad_pcb)", encoding="utf-8")
    installed(monkeypatch, kicad)
    warning = check(folder / entry).warning
    assert warning.startswith(f"⚠️ The schematic files {alone} (version 20230121) have")
    assert (
        f"tell the user: start the schematic editor of KiCad {kicad} alone (eeschema) and "
        f"open {alone} (File > Open): it has no project file. Then, in the schematic editor"
        in warning
    )


def test_kicad_9_loads_no_top_level_sheets_of_kicad_10(tmp_path, monkeypatch):
    """KiCad 9 loads the schematic of the project name, not the top-level sheets of a
    project file of KiCad 10: an other top-level sheet is open only alone."""
    folder = hier(tmp_path)
    other = folder / "other.kicad_sch"
    shutil.copy(folder / "child.kicad_sch", other)
    sheets = [
        {"filename": "root.kicad_sch", "name": "root", "uuid": "a"},
        {"filename": "other.kicad_sch", "name": "other", "uuid": "b"},
    ]
    project = folder / "root.kicad_pro"
    project.write_text(
        json.dumps({"meta": {"version": 3}, "schematic": {"top_level_sheets": sheets}}),
        encoding="utf-8",
    )
    installed(monkeypatch, "9.0.9")
    warning = check(other).warning
    root, child = folder / "root.kicad_sch", folder / "child.kicad_sch"
    assert warning.startswith(
        f"⚠️ The schematic files {root} (version 20231120), {child} (version 20231120), "
        f"{other} (version 20231120) have"
    )
    assert (
        f"tell the user: open the project {project} in KiCad 9.0.9 and open its schematic "
        "editor, and start the schematic "
        f"editor of KiCad 9.0.9 alone (eeschema) and open {other} (File > Open): it is not "
        "a sheet of the project that KiCad 9.0.9 loads. In each of the two schematic editors"
        in warning
    )
    # KiCad 10 loads the two top-level sheets.
    loaded = file_versions._project_files(project, 10, other)
    files = [(file, 20231120) for file in (root, child, other)]
    assert (loaded.root, loaded.files, loaded.alone) == (root, files, None)


def test_nightly_build(tmp_path, monkeypatch):
    """A build of series 11 before its release (a nightly build 10.99) writes the version
    of branch master that the server knows (20261123) or a newer one: an older file is
    older, a file of that version is a file of the installed KiCad, a newer file can be
    older or newer."""
    folder = hier(tmp_path)
    root, child = folder / "root.kicad_sch", folder / "child.kicad_sch"
    installed(monkeypatch, "10.99.0")
    warning = check(root).warning
    assert (
        "have an older file version than KiCad 10.99.0 writes (a build of series 11 before "
        "its release: 20261123, the version of branch master that the server knows, or a "
        "newer one)." in warning
    )
    set_version(root, "20231120", "20260306")
    with pytest.raises(
        Error,
        match=f"{re.escape(str(child))} \\(version 20231120\\), the tool|{re.escape(str(root))}",
    ):
        check(root, write=True)
    set_version(root, "20260306", "20261123")
    set_version(child, "20231120", "20261123")
    assert check(root, write=True).warning == ""
    set_version(root, "20261123", "20261201")
    set_version(child, "20261123", "20261201")
    warning = check(root, write=True).warning
    assert warning == (
        "⚠️ KiCad 10.99.0 is a build of series 11 before its release: the server knows the "
        "file versions of branch master of the KiCad source up to 20261123, and a newer "
        "build can write a newer version. Thus it cannot tell if the file version of the "
        f"schematic files {root} (version 20261201), {child} (version 20261201) is older "
        "or newer than the version of the installed KiCad."
    )


def test_no_kicad_is_an_error(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    monkeypatch.setattr(file_versions, "kicad_cli_version_sync", lambda: None)
    with pytest.raises(Error, match="kicad-cli was not found"):
        check(folder / "root.kicad_sch")


def test_kicad_7_and_unknown_versions(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    for kicad, text in (
        ("7.0.11", "older than KiCad 8, the minimum of this server. Tell the user: install"),
        ("11.99.0", "is not a build of a series that the server has rules for"),
        ("9.99.0", "is not a build of a series that the server has rules for"),
        ("8.99.0", "is not a build of a series that the server has rules for"),
        ("9.1.0", "is not a build of a series that the server has rules for"),
        ("12.0.0", "is not a build of a series that the server has rules for"),
        ("10.0.0-rc2", "is not a build of a series that the server has rules for"),
    ):
        installed(monkeypatch, kicad)
        with pytest.raises(Error, match=text):
            check(folder / "root.kicad_sch")


async def test_unexpected_error_gives_the_traceback(tmp_path, monkeypatch):
    def defect(path, write):
        raise ValueError("a defect")

    monkeypatch.setattr(file_versions, "check_schematic_versions", defect)

    @file_versions.with_schematic_versions("file_path")
    async def tool(file_path: str) -> str:
        return "# Tool"

    out = await tool(str(tmp_path / "x.kicad_sch"))
    assert out.startswith("❌ Error in the check of the schematic file versions: a defect")
    assert "Traceback" in out


async def test_path_that_is_not_a_project(tmp_path, monkeypatch):
    """A path that is not a schematic project gives no check: the tool gives its own
    error."""
    monkeypatch.setattr(file_versions, "_installed_kicad", lambda: pytest.fail("no call"))
    missing = (
        tmp_path / "none.kicad_sch",
        tmp_path / "x.txt",
        tmp_path / "b.kicad_pcb",
        tmp_path / "missing.kicad_pro",
    )
    for path in missing:
        assert check(path) == file_versions.FileVersions("", "")

    @file_versions.with_schematic_versions("file_path", write=True)
    async def tool(file_path: str) -> str:
        return "❌ The schematic does not exist."

    assert await tool(str(tmp_path / "none.kicad_sch")) == "❌ The schematic does not exist."


def board(tmp_path: Path, version: int = 20240108) -> Path:
    """A board of KiCad 8 (the fixture), with its project, in a different version."""
    folder = tmp_path / "pcb"
    folder.mkdir()
    path = folder / "board.kicad_pcb"
    text = (FIXTURES / "example_pcb.kicad_pcb").read_text(encoding="utf-8")
    path.write_text(text.replace("20240108", str(version), 1), encoding="utf-8")
    (folder / "board.kicad_pro").write_text("{}", encoding="utf-8")
    return path


def check_board(path: Path, write: bool = False) -> file_versions.FileVersions:
    return file_versions.check_board_file_version(path, write)


def test_an_older_board_gives_a_warning_for_a_read(tmp_path, monkeypatch):
    path = board(tmp_path)
    installed(monkeypatch, "10.0.6")
    for entry in (path, path.with_suffix(".kicad_pro"), path.parent):
        warning = check_board(entry).warning
        assert warning == (
            f"⚠️ The board {path} (version 20240108) has an older file version than KiCad "
            "10.0.6 writes (20260206). The tool reads the board as it is, and changes no "
            "file. A tool that writes refuses it until the user converts it in KiCad. To "
            f"convert it, tell the user: open the board {path} in the PCB editor of KiCad "
            "10.0.6 and save it (File > Save). The save writes the board in the version of "
            "KiCad 10.0.6, and an older KiCad cannot open the board then."
        )
    with pytest.raises(Error, match="the tool does not write it in the older version"):
        check_board(path, write=True)
    assert "20240108" in path.read_text(encoding="utf-8")  # no change


@pytest.mark.parametrize(
    ("kicad", "version", "install"),
    [
        ("8.0.9", 20241229, "install KiCad 9.0 or later"),
        (
            "10.0.6",
            20261031,
            "install KiCad 11 (a nightly build 10.99 or a release candidate 11.0.0-rcN) or later",
        ),
    ],
)
def test_a_newer_board_is_an_error(tmp_path, monkeypatch, kicad, version, install):
    path = board(tmp_path, version)
    installed(monkeypatch, kicad)
    with pytest.raises(Error) as error:
        check_board(path)
    message = str(error.value)
    assert message.startswith(f"The board {path} (version {version}) has a newer file")
    assert f"KiCad {kicad} cannot open it" in message
    assert (install in message) if install else ("install" not in message)


def test_a_current_board_and_no_board(tmp_path, monkeypatch):
    path = board(tmp_path, 20241229)
    installed(monkeypatch, "9.0.9")
    assert check_board(path, write=True) == file_versions.FileVersions("9.0.9", "")
    path.unlink()
    for entry in (path, path.with_suffix(".kicad_pro"), tmp_path / "x.kicad_sch"):
        assert check_board(entry) == file_versions.FileVersions("", "")


def test_a_board_of_a_nightly_build(tmp_path, monkeypatch):
    """Series 11: the board version of branch master (20261031) is the version of the
    installed KiCad; a newer board can be older or newer."""
    installed(monkeypatch, "10.99.0")
    path = board(tmp_path, 20260206)
    assert "an older file version than KiCad 10.99.0 writes" in check_board(path).warning
    path.write_text(
        path.read_text(encoding="utf-8").replace("20260206", "20261031", 1), encoding="utf-8"
    )
    assert check_board(path, write=True).warning == ""
    path.write_text(
        path.read_text(encoding="utf-8").replace("20261031", "20261101", 1), encoding="utf-8"
    )
    assert check_board(path, write=True).warning.startswith(
        "⚠️ KiCad 10.99.0 is a build of series 11 before its release: the server knows"
    )


async def test_the_board_tools_start_with_the_warning(tmp_path, monkeypatch):
    from kicad_workbench.tools import pcb

    path = board(tmp_path)
    installed(monkeypatch, "10.0.6")
    out = await pcb.list_pcb_footprints(str(path))
    assert out.startswith(f"⚠️ The board {path} (version 20240108) has an older"), out
    assert "# Footprints in" in out


def test_the_board_of_a_sub_sheet(tmp_path, monkeypatch):
    """A sub-sheet has the board of its project, not a board of its own name."""
    folder = hier(tmp_path)
    path = folder / "root.kicad_pcb"
    shutil.copy(FIXTURES / "example_pcb.kicad_pcb", path)
    installed(monkeypatch, "10.0.6")
    warning = check_board(folder / "child.kicad_sch").warning
    assert warning.startswith(f"⚠️ The board {path} (version 20240108) has an older")


def test_the_version_of_a_footprint_file(tmp_path):
    """parseFOOTPRINT_unchecked reads each (version N) of the footprint and keeps the
    largest; the version can come after the name."""
    path = tmp_path / "R.kicad_mod"
    for text, version in (
        ('(footprint "R" (version 20240108) (layer "F.Cu"))', 20240108),
        ('(footprint "R" (layer "F.Cu") (version 20221018) (version 20241229))', 20241229),
        ('(module "R" (version 20210228))', 20210228),
        ('(footprint "R" (layer "F.Cu"))', None),
        ("(footprint", None),
    ):
        path.write_text(text, encoding="utf-8")
        assert file_versions.library_file_version(path, "footprint") == version, text
    path = tmp_path / "L.kicad_sym"
    path.write_text("(kicad_symbol_lib (version 20241209))", encoding="utf-8")
    assert file_versions.library_file_version(path, "symbol") == 20241209


MASTER_FOOTPRINT = (
    '(kicad_footprint_lib (version 20261031) (generator "kicad_footprint_editor") '
    '(generator_version "10.99") (footprint "R_0402" (layer "F.Cu") (descr "A resistor") '
    '(tags "resistor")))'
)


def test_the_version_of_a_footprint_file_of_series_11(tmp_path):
    """ParseFootprintLib of branch master: the version in the header kicad_footprint_lib,
    before the first footprint, and the largest of the header and the footprint."""
    path = tmp_path / "R.kicad_mod"
    for text, version in (
        (MASTER_FOOTPRINT, 20261031),
        (MASTER_FOOTPRINT.replace('(layer "F.Cu")', '(version 20261101) (layer "F.Cu")'), 20261101),
        # No version, or the version after a footprint: KiCad does not load the file.
        ('(kicad_footprint_lib (footprint "R" (layer "F.Cu")))', None),
        ('(kicad_footprint_lib (footprint "R") (version 20261031))', None),
        ("(kicad_footprint_lib (version 20261031))", None),
    ):
        path.write_text(text, encoding="utf-8")
        assert file_versions.library_file_version(path, "footprint") == version, text


def test_a_footprint_library_of_series_11(tmp_path):
    """KiCad 10 cannot read a footprint library of branch master (measured: "Unable to
    load library"); series 11 writes its version (SEXPR_FOOTPRINT_LIB_FILE_VERSION)."""
    library = tmp_path / "Lib.pretty"
    files = [(library / "R.kicad_mod", 20261031)]
    with pytest.raises(Error, match="KiCad 10.0.8 cannot read them. Tell the user: use the"):
        file_versions.library_versions("footprint", {library: files}, "10.0.8")
    assert file_versions.library_versions("footprint", {library: files}, "10.99.0-12-gabc") == []
    old = [(library / "R.kicad_mod", 20260206)]
    (warning,) = file_versions.library_versions("footprint", {library: old}, "10.99.0")
    assert "has files of an older file version than KiCad 10.99.0 writes" in warning


def test_library_versions(tmp_path):
    library = tmp_path / "Lib.pretty"
    old = [(library / f"F{n}.kicad_mod", 20240108) for n in range(7)]
    warnings = file_versions.library_versions("footprint", {library: old}, "10.0.6")
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.startswith(
        f"⚠️ The footprint library {library} has files of an older file version than KiCad "
        f"10.0.6 writes (20260206): {library / 'F0.kicad_mod'} (version 20240108), "
    )
    assert "(version 20240108) and 2 more files. The tool reads them" in warning
    assert f"run `kicad-cli fp upgrade {library}` of KiCad 10.0.6" in warning
    current = [(library / "F.kicad_mod", 20260206)]
    assert file_versions.library_versions("footprint", {library: current}, "10.0.6") == []
    with pytest.raises(Error, match="KiCad 9.0.9 cannot read them. Tell the user: use the"):
        file_versions.library_versions("footprint", {library: current}, "9.0.9")


async def test_the_library_warnings_of_a_tool_call():
    """The warnings come before the text, also of a tool that gives images; a tool that
    an other decorated tool calls adds no warning."""

    @file_versions.with_library_versions
    async def inner() -> str:
        file_versions.record_library_warnings(["⚠️ inner"])
        return "inner text"

    from fastmcp.utilities.types import Image

    image = Image(data=b"PNG", format="png")

    @file_versions.with_library_versions
    async def images() -> list:
        file_versions.record_library_warnings(["⚠️ a", "⚠️ a", "⚠️ b"])
        return ["text", image]

    @file_versions.with_library_versions
    async def outer() -> str:
        return await inner()

    assert await images() == ["⚠️ a\n\n⚠️ b\n\ntext", image]
    assert await outer() == "⚠️ inner\n\ninner text"
    file_versions.record_library_warnings(["⚠️ outside a tool call"])  # no error


async def test_an_error_of_the_tool_comes_before_the_warnings(tmp_path, monkeypatch):
    folder = hier(tmp_path)
    installed(monkeypatch, "10.0.6")

    @file_versions.with_schematic_versions("file_path")
    async def tool(file_path: str) -> str:
        file_versions.record_library_warnings(["⚠️ library"])
        return "❌ The tool failed."

    out = await file_versions.with_library_versions(tool)(str(folder / "root.kicad_sch"))
    assert out.startswith("❌ The tool failed.\n\n⚠️ The schematic files"), out
    assert out.endswith("\n\n⚠️ library")


def test_the_warnings_and_each_type_of_output():
    """_with_warnings: a text, a list of texts and images, an image; other types are a
    defect of the tool."""
    from fastmcp.utilities.types import Image

    image = Image(data=b"PNG", format="png")
    warn = ["⚠️ A", "⚠️ B"]
    assert file_versions._with_warnings("text", warn) == "⚠️ A\n\n⚠️ B\n\ntext"
    assert file_versions._with_warnings("❌ error", warn) == "❌ error\n\n⚠️ A\n\n⚠️ B"
    assert file_versions._with_warnings(["t", image], warn) == ["⚠️ A\n\n⚠️ B\n\nt", image]
    assert file_versions._with_warnings([image], warn) == ["⚠️ A\n\n⚠️ B", image]
    assert file_versions._with_warnings(image, warn) == ["⚠️ A\n\n⚠️ B", image]
    assert file_versions._with_warnings(image, []) is image
    assert file_versions._with_warnings({"a": 1}, []) == {"a": 1}
    with pytest.raises(TypeError, match="dict"):
        file_versions._with_warnings({"a": 1}, warn)
