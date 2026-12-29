"""The files that a tool exports into a folder of the user."""

import re
from collections.abc import Mapping
from pathlib import Path

from ..errors import InputError
from .documents import Project


def output_folder(output: str, project: Project) -> Path:
    """The folder of the files. A relative path starts at the project folder.

    Raises:
        InputError: The path is a file, or the folder above it does not exist.
    """
    folder = (project.folder / Path(output).expanduser()).resolve()
    if folder.exists() and not folder.is_dir():
        raise InputError(f"The output is a file, not a folder: {folder}")
    if not folder.parent.is_dir():
        raise InputError(f"The folder of the output does not exist: {folder.parent}")
    return folder


def file_stem(project: Project, variant: str) -> str:
    """The name of the project with the variant, which can have characters that a file cannot have."""
    return project.name + (f"-{re.sub(r'[^\w.-]+', '_', variant)}" if variant else "")


def write_files(folder: Path, files: Mapping[str, bytes]) -> str:
    """Write the files, and give the list of them for an answer."""
    folder.mkdir(exist_ok=True)
    rows = []
    for name, data in files.items():
        file = folder / name
        state = "replaced" if file.exists() else "written"
        file.write_bytes(data)
        rows.append(f"- File {state}: `{file}`")
    return "\n".join(rows)
