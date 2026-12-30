"""The fixtures for all tests."""

import pytest

from kicad_workbench.utils import shared_lock


@pytest.fixture(autouse=True)
def cache_of_the_test(tmp_path_factory, monkeypatch):
    """The files of the locks do not go into the cache folder of the user."""
    folder = tmp_path_factory.mktemp("cache")
    monkeypatch.setattr(shared_lock, "cache_home", lambda: folder)
    return folder
