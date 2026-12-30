"""A task may revoke a GUI write across processes until the driver takes it."""
import os
import re
import time
import uuid
from concurrent.futures import TimeoutError as FutureTimeout

from aibox.core.runtime_info import _runtime_dir, _pid_alive


def _path(key):
    return _runtime_dir() / ('.serial-' + key)


class SerialPermit:
    """Only a random ID crosses the local bridge. No user-provided file paths."""

    def __init__(self, deadline):
        key = uuid.uuid4().hex
        self.path = _path(key)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        # A Windows task worker can disappear without ever reaching its finally block.
        # Delete on handle close so a dead worker cannot leave a live permission file.
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_TEMPORARY', 0)
        self._fd = os.open(self.path, flags, 0o600)
        self.info = dict(key=key, deadline=deadline, owner=os.getpid())

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if os.name != 'nt':
            self.path.unlink(missing_ok=True)


def permitted(info, *, check_owner=False):
    if info is None:
        return True  # interactive send without a background task
    if not isinstance(info, dict):
        return False
    key, deadline, owner = info.get('key'), info.get('deadline'), info.get('owner')
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        return False
    now = time.monotonic()
    if type(deadline) not in (int, float) or not now < deadline <= now + 86400:
        return False
    if type(owner) is not int or not 0 < owner <= 0xffffffff:
        return False
    try:
        return (not check_owner or _pid_alive(owner)) and _path(key).is_file()
    except (OSError, OverflowError):
        return False


def wait_write(future, info, timeout):
    """Discard just this queue entry. An active driver write cannot be recalled."""
    end = time.monotonic() + timeout
    while info is not None and not future.done():
        if not permitted(info) and future.cancel():
            return 0
        remaining = end - time.monotonic()
        if remaining <= 0:
            break
        try:
            return future.result(timeout=min(.05, remaining))
        except FutureTimeout:
            continue
    return future.result(timeout=max(0, end - time.monotonic()))
