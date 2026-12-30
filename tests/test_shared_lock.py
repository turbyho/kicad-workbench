"""Tests of the lock between the servers (utils/shared_lock.py)."""

import subprocess
import sys
import threading
import time

import pytest

from kicad_workbench.utils.shared_lock import SharedLock

# An other server: it takes the lock, tells it, and ends when its input ends.
OTHER = """
import sys
from pathlib import Path
from kicad_workbench.utils import shared_lock
shared_lock.cache_home = lambda: Path(sys.argv[1])
with shared_lock.SharedLock("a"):
    print("in", flush=True)
    sys.stdin.read()
"""


@pytest.fixture
def other(cache_of_the_test):
    process = subprocess.Popen(
        [sys.executable, "-c", OTHER, str(cache_of_the_test)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout.readline() == "in\n"
    yield process
    process.kill()
    process.communicate()


def take(name, events):
    def wait():
        with SharedLock(name):
            events.append(name)

    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    return thread


@pytest.mark.parametrize("crash", [False, True])
def test_a_change_waits_for_the_other_server(other, crash):
    events = []
    waiting = take("a", events)
    take("b", events).join(5)
    time.sleep(0.2)
    assert events == ["b"]
    other.kill() if crash else other.stdin.close()
    waiting.join(5)
    assert events == ["b", "a"]


def test_a_thread_can_take_its_lock_again():
    lock, events = SharedLock("a"), []
    with lock:
        with lock:
            pass
        waiting = take("a", events)
        time.sleep(0.1)
        assert not events  # The inner end does not open the lock.
    waiting.join(5)
    assert events == ["a"]


def test_an_error_opens_the_lock():
    lock, events = SharedLock("a"), []
    with pytest.raises(ValueError), lock:
        raise ValueError
    take("a", events).join(5)
    assert events == ["a"]
