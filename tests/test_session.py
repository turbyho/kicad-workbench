"""The errors of the connection to KiCad."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode

from kicad_workbench.utils import session
from kicad_workbench.utils.session import KicadError, open_server


class Server:
    _client = SimpleNamespace(send=lambda *_: None)

    def close(self):
        pass


@pytest.mark.parametrize(
    ("code", "hint"), [(ApiStatusCode.AS_UNHANDLED, True), (ApiStatusCode.AS_BAD_REQUEST, False)]
)
def test_only_an_unknown_request_gives_the_hint_about_an_old_kicad(monkeypatch, code, hint):
    monkeypatch.setattr(session, "_start_server", lambda *_: Server())
    with pytest.raises(
        KicadError, match="KiCad refused a request for a new project: a reason"
    ) as e:
        with open_server(None):
            raise ApiError("a reason", code=code)
    assert ("too old" in str(e.value)) == hint


def test_the_windows_of_kicad_on_macos_have_their_sockets_in_tmp(monkeypatch):
    asked = []
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(session.tempfile, "gettempdir", lambda: "/var/folders/a/T")
    monkeypatch.setattr(Path, "glob", lambda path, _: asked.append(path) or [])
    session.window_sockets()
    assert Path("/tmp/kicad") in asked


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_server_on_windows_closes_its_documents_before_its_end(monkeypatch, platform):
    done = []
    kicad = SimpleNamespace(
        _client=SimpleNamespace(send=lambda command, _: done.append(command.force)),
        close=lambda: done.append("end"),
    )
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(session, "_start_server", lambda *_: kicad)
    with open_server(None):
        pass
    assert done == ([True, "end"] if platform == "win32" else ["end"])
