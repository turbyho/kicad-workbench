"""The errors of the connection to KiCad."""

import pytest
from kipy.errors import ApiError
from kipy.proto.common import ApiStatusCode

from kicad_workbench.utils import session
from kicad_workbench.utils.session import KicadError, open_server


class Server:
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
