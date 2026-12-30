"""A lock for all threads of this server and for all other servers of the user.

Each session of an agent starts a server of its own. The operating system holds the lock on a file in
the cache folder, and it opens the lock when a server ends, also after a crash.
"""

import hashlib
import sys
import threading
import time
from io import BufferedRandom
from types import TracebackType

from .user_files import cache_home

if sys.platform == "win32":
    import msvcrt

    def _close(file: BufferedRandom) -> None:
        while True:  # This system has no call that waits without a limit.
            try:
                file.seek(0)
                return msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                time.sleep(0.1)

else:
    import fcntl

    def _close(file: BufferedRandom) -> None:
        fcntl.flock(file, fcntl.LOCK_EX)


class SharedLock:
    """A lock with a name. The thread that has it can take it again."""

    def __init__(self, name: str):
        self._name = hashlib.sha256(name.encode()).hexdigest()[:32]
        self._threads = threading.RLock()
        self._depth = 0
        self._file: BufferedRandom | None = None

    def __enter__(self) -> None:
        self._threads.acquire()
        try:
            if self._depth == 0:
                folder = cache_home() / "locks"
                folder.mkdir(parents=True, exist_ok=True)
                self._file = (folder / self._name).open("a+b")
                _close(self._file)
            self._depth += 1
        except BaseException:
            self._threads.release()
            raise

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._depth -= 1
        if self._depth == 0 and self._file:
            self._file.close()  # The system opens the lock.
        self._threads.release()
