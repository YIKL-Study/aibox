"""Idle pages sleep, while active data streams keep their original cadence."""
from types import SimpleNamespace

import pytest

from aibox.core.protocol_recording import ReplayClock
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


@pytest.fixture
def window(qtbot):
    transport = FastFakeSerial()
    win = MainWindow(open_port_fn=lambda *a, **kw: transport)
    qtbot.addWidget(win)
    win.show()
    win.toolbox.open_tool('home')
    yield win
    win.close()


def test_idle_timers_and_timeline_visibility(window):
    term = window.terminal_page
    timeline = window.timeline_page
    timers = [term.timer, term.terminal.timer, window.protocol_page.timer,
              window.ble_page.timer, timeline._timer]
    assert not any(item.isActive() for item in timers)
    window.toolbox.open_tool('timeline')
    assert not timeline._timer.isActive()
    timeline.auto.setChecked(True)
    assert timeline._timer.isActive()
    window.toolbox.open_tool('home')
    assert not timeline._timer.isActive()
    window.toolbox.open_tool('timeline')
    assert timeline._timer.isActive()
    timeline.auto.setChecked(False)
    assert not timeline._timer.isActive()
    window.toolbox.open_tool('terminal')
    assert term.terminal.timer.isActive()
    assert term.timer.isActive() and term.timer.interval() >= 100
    window.toolbox.open_tool('home')
    assert not any(item.isActive() for item in timers)


def test_hidden_terminal_keeps_rx_and_passive_mode_then_stops(window, qtbot):
    page = window.terminal_page
    window.handle_open()
    assert page.timer.isActive() and page.timer.interval() == 20
    assert not page.terminal.timer.isActive()
    window._on_serial_data(window._sender, 'serial', b'BACKGROUND\x1b[6n')
    qtbot.waitUntil(lambda: page.inbox.size == 0)
    assert 'BACKGROUND' in page.terminal.model.text() and window._tx_bytes == 0
    window.toolbox.open_tool('terminal')
    assert page.terminal.timer.isActive() and 'BACKGROUND' in page.terminal.model.text()
    window.toolbox.open_tool('home')
    window.handle_close()
    qtbot.waitUntil(lambda: not page.timer.isActive())
    assert not page.terminal.timer.isActive()


def test_hidden_protocol_capture_stops_on_error_and_replay_finishes(window, qtbot):
    page = window.protocol_page
    assert not page.timer.isActive()
    page.toggle_capture()
    assert page.timer.isActive() and page.timer.interval() == 50
    page.capture.add('serial', 'demo', 'RX', b'abc')
    qtbot.waitUntil(lambda: '3 字节' in page.capture_status.text())
    page.capture.fail('录制测试结束')
    qtbot.waitUntil(lambda: not page.timer.isActive())
    assert '录制测试结束' in page.capture_status.text()
    assert page.capture.snapshot()[0]['data'] == '61 62 63'
    page.capture.clear()
    page.records = [dict(time_s=t, source='serial', channel='demo', direction='RX', data='11 22')
                    for t in (0, 0.3)]
    page.by_record = {}
    page.replay_clock = ReplayClock(page.records)
    page.toggle_play()
    assert page.timer.isActive() and page.play_button.text() == '暂停'
    page.toggle_play()
    assert not page.timer.isActive() and page.play_button.text() == '播放'
    page.toggle_play()
    qtbot.waitUntil(lambda: not page.timer.isActive())
    assert '2/2' in page.position_label.text() and not page.engaged


def test_hidden_ble_session_keeps_notifications_and_detaches(window, qtbot):
    page = window.ble_page
    assert not page.timer.isActive()
    fixture = SimpleNamespace(
        connected=True, connect=lambda: [], close=lambda: None,
        events=lambda cur: dict(next_cursor=1, events=[] if cur else [dict(data='DEMO')], lost=0))
    page.session_factory = lambda *a, **kw: fixture
    page.connect_device()
    qtbot.waitUntil(lambda: page.timer.isActive())
    assert page.timer.interval() == 200
    qtbot.waitUntil(lambda: 'DEMO' in page.output.toPlainText())
    page.disconnect_device()
    qtbot.waitUntil(lambda: not page.timer.isActive())
    link = SimpleNamespace(kind='ble', status=lambda: dict(connected=True, device='sample'),
                           session_id='sample', connection_id='demo', services=[], call=lambda *a, **kw: dict(
                               next_cursor=1, events=[dict(data='SHARED')], lost=0))
    page.attach_shared(link)
    qtbot.waitUntil(lambda: 'SHARED' in page.output.toPlainText())
    page.detach_shared()
    assert not page.timer.isActive()


def test_shared_notifications_poll_without_repeating_a_write(window, qtbot):
    from tests.test_shared_ble import Endpoint
    page = window.ble_page
    endpoint = Endpoint()
    page.attach_shared(endpoint)
    page.select(page.tree.topLevelItem(0).child(0), 0)
    qtbot.waitUntil(lambda: 'CLI notification' in page.output.toPlainText())
    assert {name for name, _ in endpoint.calls} == {'ble_events'}
    page.payload.setText('41 54')
    page.write_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    count = len(endpoint.calls)
    qtbot.waitUntil(lambda: any(name == 'ble_events' for name, _ in endpoint.calls[count:]))
    assert [name for name, _ in endpoint.calls if name != 'ble_events'] == ['ble_write']
    assert page.output.toPlainText().count('CLI notification') == 1
    page.detach_shared()
    assert not page.timer.isActive()
