"""Bounded, in-memory views of one serial session. No extra reader or writer."""
from collections import deque
import threading
import time


class SerialBuffer:
    """Share a monotonic time base and count bytes even when rendering falls behind."""

    def __init__(self):
        self._pending = deque(maxlen=128)
        self._lock = threading.Lock()
        self._dropped = 0
        self._bytes = {'RX': 0, 'TX': 0}

    def record(self, direction, data, timestamp=None):
        stamp = time.monotonic() if timestamp is None else timestamp
        with self._lock:
            self._bytes[direction] += len(data)
            # A single TX may be much larger than a reader chunk.
            for offset in range(0, len(data), 4096):
                if len(self._pending) == self._pending.maxlen:
                    self._dropped += len(self._pending[0][2])
                self._pending.append((stamp, direction, bytes(data[offset:offset + 4096])))

    def drain(self):
        with self._lock:
            entries = [self._pending.popleft() for _ in range(min(32, len(self._pending)))]
            return entries, self._dropped, self._bytes['RX'], self._bytes['TX']


class SerialFeed:
    """One per physical connection. Only plain byte buffers run on driver threads."""

    def __init__(self):
        self._buffers = set()
        self._lock = threading.Lock()

    def attach(self, buffer):
        with self._lock:
            self._buffers.add(buffer)

    def detach(self, buffer):
        with self._lock:
            self._buffers.discard(buffer)

    def publish(self, direction, data):
        with self._lock:
            if self._buffers:
                stamp = time.monotonic()
                for buffer in self._buffers:
                    buffer.record(direction, data, stamp)
