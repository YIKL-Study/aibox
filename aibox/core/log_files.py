"""File ordering and serialized appends shared by live GUI and one-shot CLI logs."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import re
import time


def log_key(name):
    match = re.fullmatch(r'serial_(\d{8})(?:_(\d+))?\.log', name)
    return (match.group(1), int(match.group(2) or 1)) if match else None


def daily_files(directory, day):
    """Return numeric sequence order, including days whose first parts were pruned."""
    if not re.fullmatch(r'\d{8}', day):
        return []
    files = []
    for path in Path(directory).glob(f'serial_{day}*.log'):
        key = log_key(path.name)
        if key:
            files.append((key[1], path))
    return sorted(files)


class SerialLogFile:
    """Keep handles for the writer thread, lock only the select/rotate/append operation."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = self.stream = self.day = self.next_path = None

    @contextmanager
    def locked(self):
        if self.lock is None:
            self.directory.mkdir(parents=True, exist_ok=True)
            self.lock = (self.directory / '.serial.lock').open('a+b', buffering=0)
        fd = self.lock.fileno()
        if os.name == 'nt':
            import msvcrt
            self.lock.seek(0)
            lock = lambda: msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unlock = lambda: fcntl.flock(fd, fcntl.LOCK_UN)
        deadline = time.monotonic() + 5
        while True:
            try:
                lock()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or time.monotonic() >= deadline:
                    raise
                time.sleep(.005)
        try:
            yield
        finally:
            unlock()

    def _open(self, day, sequence, path):
        self.reset()
        self.stream = path.open('ab', buffering=0)
        self.day, self.sequence, self.path = day, sequence, path
        self.next_path = self.directory / f'serial_{day}_{sequence + 1:03d}.log'

    def append(self, now, direction, text, limit):
        day = now.strftime('%Y%m%d')
        stamp = now.strftime('%H:%M:%S.%f')[:-3]
        data = f'[{stamp}] [{direction}] {text}{os.linesep}'.encode('utf-8')
        with self.locked():
            if self.stream is None or day != self.day or self.next_path.exists() or not self.path.exists():
                files = daily_files(self.directory, day)
                sequence, path = files[-1] if files else (1, self.directory / f'serial_{day}.log')
                self._open(day, sequence, path)
            size = os.fstat(self.stream.fileno()).st_size
            if limit and size and size + len(data) > limit:
                self._open(day, self.sequence + 1, self.next_path)
            if self.stream.write(data) != len(data):
                raise OSError('日志写入不完整')
            return self.path

    def reset(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None

    def close(self):
        self.reset()
        if self.lock is not None:
            self.lock.close()
            self.lock = None
