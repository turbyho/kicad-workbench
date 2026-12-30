"""The connection to the KiCad that has a document open: a window, or a server for one call.

A window of KiCad that has the schematic or the board open gives also the changes that are not
saved. When no window has it open, kicad-cli api-server loads the file. The server is only for one
tool call, and it stops at the end of the call.
"""

import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any

from ..errors import InputError, WorkbenchError
from .documents import Project, is_locked
from .kicad_cli import decimal_point, find_kicad_cli

CLIENT_NAME = "kicad-workbench"
SOCKET_ENV = "KICAD_API_SOCKET"
# A window answers in some milliseconds. A window that shows a dialog does not answer.
WINDOW_TIMEOUT_MS = 2_000
READ_TIMEOUT_MS = 30_000
# One start at a time: a start can change the environment of the process.
_START = Lock()


class KicadError(WorkbenchError):
    """KiCad refuses a request, or it does not answer."""


@dataclass(frozen=True)
class Source:
    """Where the data of an answer comes from."""

    in_window: bool
    modified: bool = False
    locked: bool = False
    variant: str = ""
    document: str = "schematic"

    def text(self) -> str:
        """The line about the source for the answer of a tool."""
        if self.in_window:
            state = "with changes that are not saved" if self.modified else "all changes are saved"
            text = f"Source: the open window of KiCad ({state})."
            return text + (f" It shows the variant {self.variant!r}." if self.variant else "")
        if self.locked:
            return (
                "⚠️ Source: the files on the disk. A window of KiCad has this "
                f"{self.document} open, but its API does not answer: changes that are not saved are not in this result. "
                "To read the window, enable the API in KiCad (Preferences, Plugins) and close "
                "each open dialog."
            )
        return f"Source: the files on the disk (no window of KiCad has the {self.document} open)."


@dataclass(frozen=True)
class OpenDocument:
    """A schematic or a board of kicad-python (kipy.schematic.Schematic, kipy.board.Board), the
    source of its data, and the KiCad that has it open (kipy.KiCad)."""

    api: Any
    source: Source
    kicad: Any = None


def import_kipy() -> Any:
    """Return kicad-python for KiCad 11."""
    try:
        import kipy
        import kipy.schematic  # The version for KiCad 10 has no schematic.
    except ImportError as error:
        raise InputError(
            "The Python package kicad-python for KiCad 11 is not installed (0.10 or later: the "
            "versions for KiCad 10 cannot read a schematic)."
        ) from error
    return kipy


def window_sockets() -> list[str]:
    """The addresses of the API sockets of the running KiCad instances.

    The first instance has the socket api.sock. An instance that finds it in use has the
    socket api-<PID>.sock. On macOS, KiCad has them in /tmp, not in the temporary folder of the
    user. On Windows a socket is a named pipe with no file. KiCad looks for a file, thus only the
    first instance has an API there.
    """
    named = os.environ.get(SOCKET_ENV)
    addresses = [named] if named else []
    if sys.platform == "win32":
        return addresses or [f"ipc://{tempfile.gettempdir()}\\kicad\\api.sock"]
    folder = Path("/tmp" if sys.platform == "darwin" else tempfile.gettempdir()) / "kicad"
    flatpak = Path.home() / ".var/app/org.kicad.KiCad/cache/tmp/kicad"
    for place in (folder, flatpak):
        addresses += [f"ipc://{path}" for path in sorted(place.glob("api*.sock"))]
    return list(dict.fromkeys(addresses))


def _refused(file: Path | str, error: Exception) -> KicadError:
    """The error for a request that KiCad refused, with a hint when KiCad does not know it."""
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode

    text = f"KiCad refused a request for {file}: {error}"
    if isinstance(error, ApiError) and error.code == ApiStatusCode.AS_UNHANDLED:
        text += (
            "\n\nA possible reason is a KiCad 11 that is too old: the release candidate 1 has no API "
            "for the library tables. Tell the user to install a newer build of KiCad 11."
        )
    return KicadError(text)


def _has_open(kicad: Any, project: Project, document_type: Any) -> bool:
    return any(
        document.project.name == project.name
        and Path(document.project.path).resolve() == project.folder
        for document in kicad.get_open_documents(document_type)
    )


def _find_window(project: Project, document_type: Any) -> Any | None:
    """Return a connection to the KiCad that has the document of the project open."""
    kipy = import_kipy()
    from kipy.errors import KiCadError

    for address in window_sockets():
        kicad = kipy.KiCad(
            socket_path=address, client_name=CLIENT_NAME, timeout_ms=WINDOW_TIMEOUT_MS
        )
        try:
            if _has_open(kicad, project, document_type):
                kicad.close()
                return kipy.KiCad(
                    socket_path=address, client_name=CLIENT_NAME, timeout_ms=READ_TIMEOUT_MS
                )
        except KiCadError:
            pass  # A socket of a KiCad that ended, or a KiCad that is busy.
        kicad.close()
    return None


@contextmanager
def open_schematic(project: Project) -> Iterator[OpenDocument]:
    """Give the schematic of a project to read: from its window, else from the files.

    Raises:
        KicadError: KiCad refuses a request, or it does not answer.
        InputError: KiCad 11 or its Python package is not installed.
    """
    with _open(project, project.schematic, "schematic") as opened:
        yield opened


@contextmanager
def open_board(project: Project, window: bool = True) -> Iterator[OpenDocument]:
    """Give the board of a project to read: from its window, else from the file.

    Args:
        project: The project.
        window: False: always from the file. A change then stays in the memory of the server.

    Raises:
        KicadError: KiCad refuses a request, or it does not answer.
        InputError: KiCad 11 or its Python package is not installed.
    """
    with _open(project, project.board, "board", window) as opened:
        yield opened


@contextmanager
def copy_of(project: Project, opened: OpenDocument, for_files: bool = False) -> Iterator[Any]:
    """A copy of the open board with its project and its rules, with no window.

    Args:
        project: The project.
        opened: The open board.
        for_files: True: the files that KiCad exports have a decimal point, also when the user has
            a decimal comma.
    """
    with tempfile.TemporaryDirectory(prefix="kicad-workbench-") as folder:
        copy = Project(Path(folder).resolve(), project.name)
        opened.api.save_as(str(copy.board), overwrite=True, include_project=True)
        with open_server(copy.board, for_files) as kicad:
            yield kicad.get_board()


def _start_server(file: Path | None, for_files: bool = False) -> Any:
    """Start kicad-cli api-server with a file. The close of the connection stops the server."""
    kipy, cli = import_kipy(), find_kicad_cli()
    with _START, decimal_point() if for_files else nullcontext():
        return kipy.KiCad(
            headless=True,
            kicad_cli_path=cli,
            file_path=str(file) if file else None,
            client_name=CLIENT_NAME,
            timeout_ms=READ_TIMEOUT_MS,
        )


def _stop_server(kicad: Any) -> None:
    """End a KiCad with no window, with no lock file of the project that stays.

    On Windows, kicad-python ends the process with no time to remove its files.
    """
    from google.protobuf.empty_pb2 import Empty
    from kipy.errors import KiCadError
    from kipy.proto.common.commands.project_commands_pb2 import CloseAllDocuments

    try:
        if sys.platform == "win32":
            kicad._client.send(CloseAllDocuments(force=True), Empty)
    except (KiCadError, TimeoutError):
        pass  # KiCad ended, or it does not answer. The lock file has no lock then.
    finally:
        kicad.close()


@contextmanager
def open_server(file: Path | None, for_files: bool = False) -> Iterator[Any]:
    """Give a KiCad with no window (kipy.KiCad) that has a project file open. None: no project.

    Raises:
        KicadError: KiCad refuses a request, or it does not answer.
        InputError: KiCad 11 or its Python package is not installed.
    """
    import_kipy()
    from kipy.errors import KiCadError

    kicad = None
    try:
        kicad = _start_server(file, for_files)
        yield kicad
    except (KiCadError, TimeoutError) as error:
        raise _refused(file or "a new project", error) from error
    finally:
        if kicad is not None:
            _stop_server(kicad)


@contextmanager
def open_window(project: Project, document: str) -> Iterator[Any | None]:
    """Give the window (kipy.KiCad) that has the "schematic" or the "board" of a project open, or
    None."""
    import_kipy()
    from kipy.proto.common.types import DocumentType

    is_board = document == "board"
    kicad = _find_window(
        project, DocumentType.DOCTYPE_PCB if is_board else DocumentType.DOCTYPE_SCHEMATIC
    )
    try:
        yield kicad
    finally:
        if kicad is not None:
            kicad.close()


def edited_library_items(document_type: Any) -> list[Any]:
    """The documents (DocumentSpecifier) of the symbol editors or the footprint editors that are
    open now."""
    kipy = import_kipy()
    from kipy.errors import KiCadError

    items = []
    for address in window_sockets():
        kicad = kipy.KiCad(
            socket_path=address, client_name=CLIENT_NAME, timeout_ms=WINDOW_TIMEOUT_MS
        )
        try:
            items += kicad.get_open_documents(document_type)
        except KiCadError:
            pass  # A KiCad with no such editor, that ended, or that is busy.
        finally:
            kicad.close()
    return items


@contextmanager
def _open(
    project: Project, file: Path, document: str, window: bool = True
) -> Iterator[OpenDocument]:
    import_kipy()
    from kipy.errors import KiCadError
    from kipy.proto.common.types import DocumentType

    is_board = document == "board"
    kind = DocumentType.DOCTYPE_PCB if is_board else DocumentType.DOCTYPE_SCHEMATIC
    kicad = _find_window(project, kind) if window else None
    in_window = kicad is not None
    try:
        if kicad is None:
            kicad = _start_server(file)
        api = kicad.get_board() if is_board else kicad.get_schematic()
        if in_window:
            source = Source(
                True,
                modified=api.is_document_modified(),
                variant=api.get_current_variant() or "",
                document=document,
            )
        else:
            source = Source(False, locked=is_locked(file), document=document)
        yield OpenDocument(api, source, kicad)
    except (KiCadError, TimeoutError) as error:
        raise _refused(file, error) from error
    finally:
        if in_window:
            kicad.close()
        elif kicad is not None:
            _stop_server(kicad)
