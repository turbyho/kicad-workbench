"""Tell the user about a newer release, and about a server that does not run the
installed code (the method of datasheet-lens and fw-context-mcp).

- The server does not run the installed code. The MCP server reads __version__
  one time, when it starts. When the user installs a different version while
  the server runs, the server keeps the old code. Only a restart of the LLM
  client helps: the MCP server is a child process of the client. This check
  reads only the local package metadata. The build reads the version of the
  metadata from __version__ (pyproject.toml, [tool.hatch.version]): the two
  values have one source.
- A newer release of the same major version is on PyPI. A new major version is for
  a different KiCad, thus it is not an upgrade of this server. One background
  thread for each server process gets the JSON document of the package from PyPI,
  and writes the newest version into a state file in the cache directory of the user. After a
  request that succeeded, no request goes out for CHECK_INTERVAL. A request
  that failed writes nothing, thus a machine with no network access tries again
  at the next start. The tools read only the state file, never the network: no
  answer waits for PyPI.

The network check is on by default. A value in DISABLE_ENV stops it. An
editable install (PEP 610 direct_url.json) gets no check: its metadata does not
follow the source tree, and a comparison with PyPI can report a release that
the source tree has already. A process with no package metadata, or a source
tree in PYTHONPATH in front of an installed package, gets no check: the
metadata does not tell about the code that runs.

VersionNotes adds the notes to the result of each tool, each note one time for
each server process. A defect of a part of the check does not stop a tool or
the start of the server, and does not stop the other parts: the log gets a
warning, and the agent gets one note for each part.
"""

from __future__ import annotations

import asyncio
import http.client
import importlib.metadata
import json
import logging
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TypeVar

import mcp.types as mt
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult
from packaging.version import InvalidVersion, Version

from . import __version__
from .utils.user_files import cache_home, write_atomic

log = logging.getLogger(__name__)

DISTRIBUTION = "kicad-workbench"
PYPI_URL = "https://pypi.org/pypi/kicad-workbench/json"
# A value other than "" and "0" stops the network check (for CI and tests).
DISABLE_ENV = "KICAD_WORKBENCH_NO_UPDATE_CHECK"
# One request a day is enough for releases that come after days or weeks.
CHECK_INTERVAL = timedelta(hours=24)
TIMEOUT = 5.0
STATE_FILE = "update_check.json"

T = TypeVar("T")


class RequestError(Exception):
    """The request to PyPI failed: no network, an HTTP error, a connection that
    stopped in the answer, or an answer with no valid version. A fact about the
    network, not a defect: it goes to the debug log only."""


def installed_version() -> str | None:
    """The version in the package metadata on disk now (it follows an upgrade
    while the process runs), or None when the package is not installed."""
    try:
        return importlib.metadata.version(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return None


def runs_installed_code() -> bool:
    """True when the metadata on sys.path belongs to the code that runs: its
    package folder is the folder of this module. A source tree in PYTHONPATH
    can run in front of an installed package: then the metadata tells about a
    different version, and the check does not apply."""
    try:
        distribution = importlib.metadata.distribution(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return False
    try:
        return os.path.samefile(str(distribution.locate_file(__package__)), Path(__file__).parent)
    # The folder of the metadata does not exist (an editable install), the code is in
    # a zip file, or the distribution has no files on disk (NotImplementedError).
    except (OSError, NotImplementedError):
        return False


def _same_version(a: str, b: str) -> bool:
    """True for one version in two spellings (0.2.0-rc1 and 0.2.0rc1)."""
    try:
        return Version(a) == Version(b)
    except InvalidVersion:
        return a == b


def running_version() -> str:
    """The version of the code that this process loaded (__version__)."""
    return __version__


def restart_reason(running: str | None = None) -> str | None:
    """The text that tells the user to restart the LLM client, or None: the
    installed version is not the version that this process loaded (running, or
    running_version). Not for an editable install: its metadata does not follow the
    source tree."""
    if running is None:
        running = running_version()
    installed = installed_version()
    if (
        installed is None
        or _same_version(installed, running)
        or is_editable_install() is not False
        or not runs_installed_code()
    ):
        return None
    return (
        f"The installed kicad-workbench is {installed}, but this MCP server runs {running}, "
        "the version of the start of the LLM client. Tell the user to restart the LLM client "
        "(Claude Code or the client in use): the MCP server is a child process of the client."
    )


def is_editable_install() -> bool | None:
    """True for an editable install (PEP 610). None when the install type is not
    known (no check): the package has no metadata, or direct_url.json is not
    UTF-8 or not JSON. The function reads the metadata at each call: the user
    can change the install while the server runs."""
    try:
        text = importlib.metadata.distribution(DISTRIBUTION).read_text("direct_url.json")
    except (importlib.metadata.PackageNotFoundError, UnicodeDecodeError):
        return None
    if text is None:
        return False
    try:
        data = json.loads(text)
    except ValueError:
        return None
    dir_info = data.get("dir_info") if isinstance(data, dict) else None
    return isinstance(dir_info, dict) and dir_info.get("editable") is True


def check_enabled() -> bool:
    """True when the user lets kicad-workbench ask PyPI, and the install is from
    an index (not editable, with metadata, and its code runs)."""
    if os.environ.get(DISABLE_ENV, "") not in ("", "0"):
        return False
    return is_editable_install() is False and runs_installed_code()


def state_path() -> Path:
    return cache_home() / STATE_FILE


def read_state() -> tuple[datetime, str] | None:
    """(time of the request, newest version) of the last request that
    succeeded, or None. A file that cannot be read gives None."""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
        checked = datetime.fromisoformat(data["checked_at"])
        latest = str(data["latest"])
        Version(latest)
    except (OSError, ValueError, RecursionError, KeyError, TypeError):
        return None
    return (checked, latest) if checked.tzinfo is not None else None


def _newest_release(document: dict, major: int) -> str:
    """The newest release of a major version in the JSON document of PyPI: no
    pre-release, and no release that has no file or only yanked files. RequestError
    when there is none."""
    releases = []
    for text, files in document["releases"].items():
        try:
            version = Version(text)
        except InvalidVersion:  # an old release with a version that PEP 440 does not permit
            continue
        available = any(not file["yanked"] for file in files)
        if version.major == major and not version.is_prerelease and available:
            releases.append(version)
    if not releases:
        raise RequestError(f"PyPI has no release of the major version {major}")
    return str(max(releases))


def refresh_latest_version(now: datetime | None = None) -> None:
    """Ask PyPI for the newest version of the major version of the running code
    (_newest_release) and write it into the state file. No
    request when the stored result is younger than CHECK_INTERVAL. A failed
    request gives RequestError. A different error is a defect."""
    current = now or datetime.now(timezone.utc)
    state = read_state()
    # A time in the future (a clock that moved back) does not stop the check.
    if state is not None and timedelta(0) <= current - state[0] < CHECK_INTERVAL:
        return
    request = urllib.request.Request(PYPI_URL, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            body = response.read()
    except urllib.error.HTTPError as e:  # it holds the open answer
        e.close()
        raise RequestError(f"PyPI gave HTTP {e.code}") from e
    # No network, a stop in the answer, a proxy variable that is not a URL (ValueError).
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise RequestError(f"no answer from PyPI: {e}") from e
    try:
        document = json.loads(body.decode("utf-8"))
        latest = _newest_release(document, Version(running_version()).major)
    # Not UTF-8 or JSON, too deep for the parser, no "releases".
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError) as e:
        raise RequestError(f"PyPI gave no valid version: {e}") from e
    # An error of the write is a defect of this machine, not of the network.
    write_atomic(state_path(), json.dumps({"checked_at": current.isoformat(), "latest": latest}))


def _refresh_in_background() -> None:
    """A failed request is a fact about the network: it goes to the debug log,
    never into a tool answer. A different error is a defect: the log and a note
    tell it."""
    try:
        refresh_latest_version()
    except RequestError:
        log.debug("update check failed", exc_info=True)
    except Exception as error:  # a defect: the log and a note tell it
        _record("request", error)


def _start() -> threading.Thread | None:
    if not check_enabled():
        return None
    thread = threading.Thread(
        target=_refresh_in_background, daemon=True, name="kicad-workbench-update-check"
    )
    thread.start()
    return thread


def start_update_check() -> threading.Thread | None:
    """Start the background request to PyPI when the check applies. The thread
    never keeps the process alive (daemon). A defect does not stop the start of
    the server: the log and a note tell it."""
    return _checked("start", _start)


def newer_release() -> tuple[str, str] | None:
    """(newest, installed) when PyPI has a newer release of the same major version,
    from the state file only. An older server can have written a different major
    version into the file."""
    if not check_enabled():
        return None
    installed, state = installed_version(), read_state()
    if installed is None or state is None:
        return None
    try:
        newest, current = Version(state[1]), Version(installed)
        newer = newest.major == current.major and newest > current
    except InvalidVersion:  # installed metadata with no valid version
        return None
    return (state[1], installed) if newer else None


# The texts of the notes that this MCP server process gave already. A new text,
# for example of a newer release, gives a new note.
_told: set[str] = set()
# Check name -> the text of its first defect. A later defect of the check gives no
# note: a text that changes at each call gives one note only.
_defects: dict[str, str] = {}
# The MCP server runs the tools in more threads, and the request in one more.
_lock = threading.Lock()


def _record(check: str, error: Exception) -> None:
    """Keep the first defect of a check for its note and log it as a warning. A
    later defect of the check goes to the debug log: a text that changes at each
    call does not fill the log."""
    with _lock:
        first = check not in _defects
        if first:
            _defects[check] = f"{type(error).__name__}: {error}"
    if first:
        log.warning("version check %s failed", check, exc_info=error)
    else:
        log.debug("version check %s failed again", check, exc_info=error)


def _checked(check: str, function: Callable[[], T]) -> T | None:
    """The result of function(), or None after a defect (an exception that is not
    an expected condition of the check). The log and the note of _defect_notes
    tell the defect. Each check has its own guard: a defect of one check does not
    stop the other checks."""
    try:
        return function()
    except Exception as error:  # a defect: the log and a note tell it
        _record(check, error)
        return None


def _defect_notes() -> list[str]:
    """One note for each different first defect of the checks. Two checks with the
    same defect (for example of check_enabled) give one note."""
    with _lock:
        texts = dict.fromkeys(_defects.values())
    return [
        f"⚠️ The version check of kicad-workbench failed ({text}). The result of the tool "
        "is complete. Tell the user one time in this session."
        for text in texts
    ]


def version_notes() -> list[str]:
    """The lines for the LLM: a restart of the client, a newer release, or a
    defect of the check. Each note one time for each server process: the agent
    tells the user one time."""
    notes = []
    reason = _checked("restart", restart_reason)
    if reason:
        notes.append(f"⚠️ {reason}")
    found = _checked("release", newer_release)
    if found:
        notes.append(
            f"ℹ️ kicad-workbench {found[0]} is available on PyPI, and this machine has "
            f"{found[1]}. Tell the user one time in this session. Do not upgrade it "
            "yourself: the user upgrades it with the tool that installed it, then restarts "
            "the LLM client."
        )
    notes += _defect_notes()
    with _lock:
        new = [n for n in notes if n not in _told]
        _told.update(new)
    return new


def add_notes(result: ToolResult, notes: list[str]) -> ToolResult:
    """The result with the notes after its text. A tool that returns a text has
    the text two times: in the content and in the structured content
    {"result": text} (FastMCP wraps a return value that is not an object). The
    two get the same notes. A different result gets the notes as one more text
    content item. model_copy keeps the other fields of the result."""
    if not notes:
        return result
    block = "\n\n" + "\n".join(notes)
    structured = result.structured_content
    text = structured.get("result") if isinstance(structured, dict) else None
    content = list(result.content)
    index = next(
        (
            i
            for i, item in enumerate(content)
            if isinstance(text, str) and isinstance(item, mt.TextContent) and item.text == text
        ),
        None,
    )
    if index is None:
        content.append(mt.TextContent(type="text", text=block.lstrip("\n")))
    else:
        content[index] = content[index].model_copy(update={"text": text + block})
        structured = {**structured, "result": text + block}
    return result.model_copy(update={"content": content, "structured_content": structured})


class VersionNotes(Middleware):
    """Adds the version notes to the result of a tool."""

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        result = await call_next(context)
        if not isinstance(result, ToolResult):
            # A task of the MCP task protocol: the result comes later, through a
            # different request.
            return result
        try:
            # version_notes reads the package metadata and the state file (about
            # 0.4 ms). Each part of the check has its own guard (_checked).
            return add_notes(result, await asyncio.to_thread(version_notes))
        except Exception:
            # A defect when the notes go into the result: the result of the tool
            # is complete, thus it goes to the client with no notes. The log tells
            # the defect.
            log.warning("version notes failed", exc_info=True)
            return result
