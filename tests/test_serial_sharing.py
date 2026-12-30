"""One physical reader and writer, including GUI, network, and CLI traffic."""
import os
import threading

import pytest

from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


@pytest.fixture
def connected(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    opened = []

    def open_port(port, baud, **options):
        driver = FastFakeSerial()
        opened.append((port, baud, driver))
        return driver

    writer = LogWriter(tmp_path)
    win = MainWindow(open_port_fn=open_port, writer=writer)
    qtbot.addWidget(win)
    win.port_box.setCurrentText('COM3')
    win.baud_box.setCurrentText('57600')
    win.parity_box.setCurrentText('Even')
    win.handle_open()
    assert win._sender is not None
    try:
        yield win, opened
    finally:
        win.close()
        win.wait_serial_release()
        writer.close()


def follow(win, key='a'):
    lane = win.dual_serial_page.lanes[key]
    lane.port.setEditText('COM3')
    lane.open_button.click()
    assert lane.session is not None, lane.status.text()
    return lane


def test_observe_main_port_without_reopening_or_writing(qtbot, connected, tmp_path):
    win, opened = connected
    port = opened[0][2]
    lane = follow(win)
    assert len(opened) == 1
    assert '共享' in lane.state.text() and '只读' in lane.status.text()
    assert lane.baud.value() == 57600 and '8E1' in lane.status.text()
    assert not lane.send_button.isEnabled() and not lane.input.isEnabled()
    lane.input.setText('accidental')
    lane.send()
    assert not port.written
    win.send_input.setText('ping')
    win.handle_send()
    qtbot.waitUntil(lambda: 'ping' in lane.log.toPlainText())
    port._chunks += [b'po', b'ng\n']
    qtbot.waitUntil(lambda: 'pong' in win.log_view.toPlainText())
    qtbot.waitUntil(lambda: lane.totals.text() == 'RX 5 B  TX 4 B')
    assert port.written == [b'ping']
    assert (win._rx_bytes, win._tx_bytes) == (5, 4)
    win._writer.flush()
    files = ''.join(p.read_text('utf-8') for p in tmp_path.glob('serial_*.log'))
    assert files.count('[TX]') == 1 and files.count('ping') == 1
    lane.open_button.click()
    qtbot.waitUntil(lambda: lane.session is None)
    assert port.is_open and win._reader.is_alive()
    assert lane.baud.value() == 115200
    port._chunks.append(b'alone\n')
    qtbot.waitUntil(lambda: 'alone' in win.log_view.toPlainText())
    assert 'alone' not in lane.log.toPlainText()


def test_shared_hex_is_exact_and_terminal_input_is_private(qtbot, connected):
    win, opened = connected
    lane = follow(win, 'b')
    lane.mode.setCurrentText('HEX')
    win._handle_net_data(b'\x00\xff')
    replies = []
    thread = threading.Thread(target=lambda: replies.append(
        win._bridge_handle({'cmd': 'send', 'port': 'COM3', 'text': 'AT', 'crlf': True})))
    thread.start()
    qtbot.waitUntil(lambda: not thread.is_alive())
    thread.join()
    assert replies[0]['ok']
    win._sender.send_bytes(b'private', log=False)
    opened[0][2]._chunks.append(b'\x81\xfe')
    qtbot.waitUntil(lambda: '81 FE' in lane.log.toPlainText())
    log = lane.log.toPlainText()
    assert 'TX  00 FF' in log and 'TX  41 54 0D 0A' in log
    assert '70 72 69 76' not in log
    assert lane.totals.text() == 'RX 2 B  TX 6 B'
    assert opened[0][2].written == [b'\x00\xff', b'AT\r\n', b'private']


def test_main_close_detaches_mirror_but_keeps_independent_lane(qtbot, connected):
    win, opened = connected
    mirror = follow(win)
    right = win.dual_serial_page.lanes['b']
    right.port.setEditText('COM9')
    right.toggle()
    qtbot.waitUntil(right.send_button.isEnabled)
    win.handle_close()
    qtbot.waitUntil(lambda: mirror.session is None and win._serial_closing is None)
    assert not opened[0][2].is_open and opened[1][2].is_open
    assert '数据收发' in mirror.status.text()
    assert win.dual_serial_page.owns('COM9')
    assert not win.dual_serial_page.owns('COM3')
    win.handle_open()
    opened[2][2]._chunks.append(b'new session\n')
    qtbot.waitUntil(lambda: 'new session' in win.log_view.toPlainText())
    assert 'new session' not in mirror.log.toPlainText()


def test_main_port_is_offered_even_when_enumeration_omits_it(connected, monkeypatch):
    win, _ = connected
    monkeypatch.setattr('aibox.ui.dual_serial.list_ports', lambda: ['COM8'])
    win.dual_serial_page.refresh_ports()
    lane = win.dual_serial_page.lanes['a']
    assert lane.port.findText('COM3') >= 0
    lane.port.setEditText(r'\\.\com3' if os.name == 'nt' else 'COM3')
    assert '共享' in lane.open_button.text()
    lane.toggle()
    assert lane.session is not None and not lane.send_button.isEnabled()


def test_shared_observer_has_bounded_backlog_and_no_failed_tx(connected):
    win, opened = connected
    lane = follow(win)
    port = opened[0][2]
    port.write = lambda data: len(data) - 1
    with pytest.raises(OSError):
        win._sender.send_bytes(b'broken')
    for _ in range(160):
        win._on_serial_data(win._sender, win._protocol_serial_channel, b'x' * 16)
    rows, dropped, rx, tx = lane.session.drain()
    assert len(rows) == 32 and dropped == 32 * 16
    assert rx == 160 * 16 and tx == 0


def test_log_uses_vertical_space_when_there_is_no_notice(connected, qtbot):
    win, _ = connected
    win.show()
    win.toolbox.open_tool('dual_serial')
    page = win.dual_serial_page
    qtbot.waitUntil(page.isVisible)
    assert page.notice.isHidden()
    assert page.lanes['a'].height() > page.height() * .75
