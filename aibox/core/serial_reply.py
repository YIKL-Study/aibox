"""Serial reply collection and the result seen by CLI clients and task reports."""
import queue
import re
import time


def send_result(reply, expect):
    """A successful write alone cannot confirm an expected device reply."""
    if reply.get('ok') is not True:
        return dict(reply, ok=False, error=reply.get('error') or '串口发送失败，未自动重试')
    if expect and reply.get('expected_found') is not True:
        reason = ('串口等待回应超时，未命中 expect' if reply.get('expected_found') is False
                  else '命令桥未确认 expect 命中')
        return dict(reply, ok=False, expected=expect, expected_found=False,
                    error=f'{reason}，未自动重试')
    return reply


class ReplyBuffer:
    """Incremental byte matching shared by physical ports, the GUI bridge and simulations."""

    def __init__(self, expect_bytes=b'', match='contains', max_bytes=None):
        if match not in ('line', 'contains'):
            raise ValueError('未知串口匹配方式')
        self.data = bytearray()
        self.expected = expect_bytes
        self.match = match
        self.max_bytes = max_bytes
        self.line_start = 0
        self.found = False

    def feed(self, chunk):
        previous = len(self.data)
        if self.max_bytes is not None and previous + len(chunk) > self.max_bytes:
            raise ValueError('串口任务接收超过 1 MiB')
        self.data.extend(chunk)
        if self.found or not self.expected:
            return self.found
        if self.match == 'line':
            # A read ending after a prefix is not a line terminator.
            for separator in re.finditer(rb'[\r\n]', chunk):
                end = previous + separator.start()
                if self.data[self.line_start:end] == self.expected:
                    self.found = True
                    break
                self.line_start = end + 1
        else:
            offset = max(0, previous - len(self.expected) + 1)
            self.found = self.data.find(self.expected, offset) >= 0
        return self.found


def wait_expect(capture_get, expect_bytes, timeout, deadline_start=None, *, max_bytes=None, match='contains'):
    """Collect until a match, deadline or disconnect. An empty pattern means capture only."""
    buf = ReplyBuffer(expect_bytes, match, max_bytes)
    start = time.monotonic() if deadline_start is None else deadline_start
    deadline = start + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            chunk = capture_get(remaining)
        except queue.Empty:
            continue
        if chunk is None:
            break
        if not chunk:
            continue
        if buf.feed(chunk):
            break
    return buf.found, bytes(buf.data)


def read_reply(port, expect, timeout, log_rx, *, check=None, max_bytes=None, match='contains'):
    """Wait for one byte on idle serial ports, then drain available bytes promptly."""
    def read(remaining):
        if check:
            check()
        waiting = getattr(port, 'in_waiting', None)
        if waiting == 0 and getattr(port, 'timeout', None) is not None and port.timeout > remaining:
            port.timeout = remaining
        chunk = port.read(4096 if waiting is None else min(waiting or 1, 4096))
        if chunk:
            log_rx(chunk)
        return chunk

    return wait_expect(read, (expect or '').encode('utf-8'), timeout, max_bytes=max_bytes, match=match)
