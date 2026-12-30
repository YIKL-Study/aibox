"""Receive promptly without trading throughput for unbounded GUI work."""
import threading

import pytest
import serial
from PySide6.QtCore import QTimer

from aibox.core.serial_reader import SerialReader
from aibox.ui import main_window
from aibox.ui.main_window import MainWindow
from aibox.ui.presentation import TX_COLOR, log_foreground


def test_idle_serial_delivers_short_message_before_read_timeout():
    port = serial.serial_for_url('loop://', timeout=2)
    entered = threading.Event()
    delivered = threading.Event()
    received = bytearray()

    class ObservedPort:
        @property
        def in_waiting(self):
            return port.in_waiting

        def read(self, size):
            entered.set()
            return port.read(size)

        def close(self):
            port.close()

    def on_data(raw):
        received.extend(raw)
        if received == b'hello\r\n':
            delivered.set()

    reader = SerialReader(ObservedPort(), on_data=on_data)
    reader.start()
    try:
        assert entered.wait(1)
        port.write(b'hello\r\n')
        # A fixed read(4096) holds this short message until the 2s timeout.
        assert delivered.wait(1), 'short RX was held until the serial read timeout'
        assert bytes(received) == b'hello\r\n'
    finally:
        reader.stop()


def test_serial_drains_available_bytes_in_bounded_chunks():
    payload = bytes(range(256)) * 24
    received = bytearray()
    delivered = threading.Event()

    class AvailablePort:
        def __init__(self):
            self.raw = bytearray(payload)
            self.requests = []
            self.closed = threading.Event()

        @property
        def in_waiting(self):
            return len(self.raw)

        def read(self, size):
            self.requests.append(size)
            result = bytes(self.raw[:size])
            del self.raw[:size]
            if not result:
                self.closed.wait(.01)
            return result

        def close(self):
            self.closed.set()

    def on_data(raw):
        received.extend(raw)
        if len(received) == len(payload):
            delivered.set()

    port = AvailablePort()
    reader = SerialReader(port, on_data=on_data)
    reader.start()
    try:
        assert delivered.wait(1)
        assert received == payload
        assert port.requests[:2] == [4096, 2048]
        assert max(port.requests) <= 4096
    finally:
        reader.stop()


def test_large_receive_burst_yields_and_only_scrolls_once_per_slice(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    # Deterministically force multiple slices even on fast CI machines.
    monkeypatch.setattr(main_window, 'DISPLAY_SLICE_BYTES', 8192)
    payload = b''.join(b'row %04d: %s\n' % (i, b'x' * 80) for i in range(2000))
    win._on_data(payload)
    moved = []
    original = win.log_view.setTextCursor

    def follow(cursor):
        moved.append(cursor.position())
        original(cursor)

    monkeypatch.setattr(win.log_view, 'setTextCursor', follow)
    win._flush_to_view()
    assert win._pending and 0 < win._rx_bytes <= 8192
    assert len(moved) == 1
    assert win._flush_timer.interval() == 1
    heartbeat = []
    QTimer.singleShot(0, lambda: heartbeat.append(win._rx_bytes))
    qtbot.waitUntil(lambda: bool(heartbeat), timeout=3000)
    assert heartbeat[0] < len(payload)
    qtbot.waitUntil(lambda: not win._pending, timeout=10000)
    assert win._rx_bytes == len(payload)
    assert win.log_view.toPlainText() == payload.decode().rstrip('\n')
    assert not win._flush_timer.isActive()  # disconnected burst finishes itself
    assert len(moved) == win.flush_count


def test_receive_slice_yields_on_time_budget(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    monkeypatch.setattr(main_window, 'DISPLAY_SLICE_SECONDS', 0)
    for i in range(3):
        win._on_data(b'item\n')
    win._flush_to_view()
    assert win._rx_bytes == 5
    assert len(win._pending) == 2
    qtbot.waitUntil(lambda: not win._pending)
    assert win.log_view.toPlainText() == 'item\nitem\nitem'


@pytest.mark.parametrize('split', [1, 2])
def test_short_reads_preserve_split_utf8_and_rebuild(qtbot, split):
    win = MainWindow()
    qtbot.addWidget(win)
    word = '温度'.encode()
    win._on_data(word[:split])
    win._flush_to_view()
    assert '\ufffd' not in win.log_view.toPlainText()
    win._on_data(word[split:] + b'=25\r\n')
    win._flush_to_view()
    assert win.log_view.toPlainText() == '温度=25'
    win.set_display_mode('hex')
    win.set_display_mode('text')
    assert win.log_view.toPlainText() == '温度=25'


def test_display_slices_preserve_utf8_and_rx_tx_coloring(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    monkeypatch.setattr(main_window, 'DISPLAY_SLICE_BYTES', 2048)
    payload = ('x' * 2047 + '温度=25\n').encode()
    win._on_data(payload)
    win._flush_to_view()
    assert win._pending
    qtbot.waitUntil(lambda: not win._pending)
    assert win.log_view.toPlainText() == payload.decode().rstrip('\n')
    win._events.append(('tx', b'OK\n'))
    win._ingest('tx', b'OK\n')
    win._on_data(b'RX\n')
    win._flush_to_view()
    document = win.log_view.document()
    tx_color = log_foreground(TX_COLOR).name()
    assert document.findBlockByNumber(1).begin().fragment().charFormat().foreground().color().name() == tx_color
    assert document.findBlockByNumber(2).begin().fragment().charFormat().foreground().color().name() != tx_color


def test_incremental_utf8_does_not_join_different_serial_sessions(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    win._on_data(b'\xe4')
    win._flush_to_view()
    assert win.log_view.toPlainText() == ''
    # Same boundary enqueued by handle_open, behind any previous RX backlog.
    win._pending.append(None)
    win._on_data(b'\xb8\xad\n')
    win._flush_to_view()
    assert win.log_view.toPlainText() == '\ufffd\ufffd\ufffd'
    win.set_display_mode('hex')
    win.set_display_mode('text')
    assert win.log_view.toPlainText() == '\ufffd\ufffd\ufffd'
