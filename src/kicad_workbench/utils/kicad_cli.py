"""The kicad-cli of KiCad 11: the one that the user names, or the first one that is installed."""

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from ..errors import InputError

CLI_ENV = "KICAD_CLI"
VERSION_LIMIT = 30


def _candidates() -> list[str]:
    """The kicad-cli programs of this machine: a release before a nightly build."""
    found = [shutil.which(name) for name in ("kicad-cli", "kicad-cli-nightly")]
    if sys.platform == "darwin":
        found += [
            f"/Applications/{folder}/KiCad.app/Contents/MacOS/kicad-cli"
            for folder in ("KiCad", "KiCad Nightly")
        ]
    elif sys.platform == "win32":
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "KiCad"
        found += [str(path) for path in sorted(root.glob("*/bin/kicad-cli.exe"), reverse=True)]
    return [path for path in found if path and Path(path).is_file()]


def _version(cli: str) -> str:
    """The version text of a kicad-cli, or "" when the program gives none."""
    try:
        result = subprocess.run(
            [cli, "version"], capture_output=True, text=True, timeout=VERSION_LIMIT, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip()


def is_kicad_11(version: str) -> bool:
    """True for KiCad 11 and its nightly builds (10.99)."""
    numbers = re.match(r"(\d+)\.(\d+)", version)
    return bool(numbers) and (numbers[1] == "11" or numbers.groups() == ("10", "99"))


@contextmanager
def decimal_point() -> Iterator[None]:
    """Let a KiCad that starts in this context write numbers with a decimal point.

    KiCad writes some numbers in the format of the user: with a Czech locale, the job file of the
    Gerber export has "DielectricConstant": "4,1", and a manufacturer cannot read it. Use it only
    for a copy of a board: KiCad also saves the texts of the dimensions in this format, and the
    board of the user must keep them.

    kicad-python starts KiCad with the environment of this process, thus the environment changes
    for the time of the start. LC_ALL has priority over LC_NUMERIC, thus its value goes to LANG.
    """
    old = {name: os.environ.get(name) for name in ("LC_ALL", "LC_NUMERIC", "LANG")}
    if value := os.environ.pop("LC_ALL", None):
        os.environ["LANG"] = value
    os.environ["LC_NUMERIC"] = "C"
    try:
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@lru_cache(maxsize=1)
def find_kicad_cli() -> str:
    """Return the path of the kicad-cli of KiCad 11.

    Raises:
        InputError: KICAD_CLI names no KiCad 11, or no KiCad 11 is installed.
    """
    named = os.environ.get(CLI_ENV)
    if named:
        version = _version(named)
        if is_kicad_11(version):
            return named
        raise InputError(
            f"The environment variable {CLI_ENV} names {named}, which is not the kicad-cli of "
            f"KiCad 11 (its version: {version or 'no answer'})."
        )
    versions = {path: _version(path) for path in _candidates()}
    for path, version in versions.items():
        if is_kicad_11(version):
            return path
    installed = ", ".join(
        f"{path} ({version or 'no answer'})" for path, version in versions.items()
    )
    raise InputError(
        "KiCad 11 is not installed: this server needs it. "
        + (f"Found: {installed}. " if installed else "No kicad-cli was found. ")
        + f'For KiCad 10, install "kicad-workbench<1". When KiCad 11 is in a different folder, '
        f"set the environment variable {CLI_ENV}."
    )
