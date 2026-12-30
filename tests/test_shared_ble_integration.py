"""Real Qt windows and CLI dispatch, with in-memory transport and BLE hardware."""
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from aibox.cli import shared
from aibox.cli.operations import invoke, registry
from aibox.core import ble
from aibox.core.tool_service import ToolService
from aibox.core.workspace import MemoryStore
from aibox.ui import ble as ble_ui, shared_connections
from aibox.ui.main_window import MainWindow
from tests.test_shared_devices import SimulatedBLE, call


class Peripheral(SimulatedBLE):
    # Exercise the production cursor logic without starting an asyncio radio client.
    events = ble.BLESession.events

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._events_lock = threading.Lock()
        self._sequence = 0
        self._events = []

    def services(self):
        return [dict(uuid='test-service', description='Sensor', characteristics=[
            dict(uuid='value', description='Sample', properties=['notify', 'write', 'read']),
            dict(uuid='extra', description='Status', properties=['notify'])])]

    def notify(self, text):
        with self._events_lock:
            self._sequence += 1
            self._events.append(dict(seq=self._sequence, characteristic='value', text=text))

    def read(self, characteristic):
        return dict(characteristic=characteristic, text='sensor-ready')


@pytest.fixture
def bench(qtbot, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ('APPDATA', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setattr(ble, 'BLESession', Peripheral)
    service = ToolService(tmp_path / 'logs')
    commands, _ = registry(service)
    info = dict(session_id='b' * 32, version='4.0.0', pid=os.getpid(), project=None,
                base_dir=str(tmp_path), log_dir=str(service.log_dir))
    windows = []
    env = SimpleNamespace(service=service, requests=[], drop_reply=False, now=0.)

    def send(key, message, **kwargs):
        assert key == info['session_id'] and threading.current_thread() is not threading.main_thread()
        env.requests.append(message)
        result = invoke(commands, message['operation'], message['params'])
        if env.drop_reply and message['operation'] == 'ble_write':
            raise OSError('reply lost after write')
        return result

    monkeypatch.setattr(shared, 'request', send)
    monkeypatch.setattr(shared_connections, 'list_sessions', lambda: [info])
    monkeypatch.setattr(ble_ui, 'monotonic', lambda: env.now)

    def open_window():
        window = MainWindow(cfg=MemoryStore())
        windows.append(window)
        qtbot.addWidget(window)
        # Exercise notification cursors with the test clock and explicit poll calls.
        window.ble_page.timer.blockSignals(True)
        window.toolbox.open_tool('connections')
        panel = window.shared_connections
        qtbot.waitUntil(lambda: not panel.reader.active)
        panel.sessions.setCurrentIndex(panel.sessions.findData(info['session_id']))
        qtbot.waitUntil(lambda: not panel.reader.active)
        assert panel.bind_buttons['ble'].isEnabled()
        panel.bind_buttons['ble'].click()
        qtbot.waitUntil(lambda: not panel.action.active)
        panel.timer.stop()
        assert window.ble_page.shared_link is panel.links['ble']
        assert isinstance(window.ble_page.shared_link, shared.SharedConnection)
        panel.open_buttons['ble'].click()
        assert window.tabs.currentWidget() is window.ble_page
        page = window.ble_page
        page.tree.itemClicked.emit(page.tree.topLevelItem(0).child(0), 0)
        assert page.characteristic.text() == 'value'
        return window

    env.open_window = open_window
    try:
        call(service, 'ble_connect', device='SENSOR')
        yield env
    finally:
        for window in windows:
            window.close()
        qtbot.waitUntil(lambda: call(service, 'connections')['ble']['views'] == 0)
        service.close()


def operate(qtbot, page, button):
    assert button.isEnabled()
    button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)


def test_subscription_is_rejected_on_radio_loss_before_next_refresh(bench, qtbot):
    device = bench.service.ble
    call(bench.service, 'ble_subscribe', characteristic='value')
    window = bench.open_window()
    page = window.ble_page
    device.connected = False
    operate(qtbot, page, page.subscribe_button)
    assert not page.shared_link.status()['connected'] and not page.unsubscribe_button.isEnabled()
    result = invoke(registry(bench.service)[0], 'ble_subscribe', dict(characteristic='value'))
    assert not result['ok'] and result['error']['code'] == 'INVALID_ARGUMENT'
    assert device.actions == [('value', True)]
    # An unsuccessful GUI subscription must not retain an owner.
    call(bench.service, 'ble_subscribe', characteristic='value', enabled=False)
    assert device.actions[-1] == ('value', False)


@pytest.mark.parametrize('close_window', [False, True], ids=['unsubscribe-alias', 'release-view'])
def test_short_and_full_uuid_have_one_physical_subscription(bench, qtbot, monkeypatch, close_window):
    device = bench.service.ble
    full = '00002a37-0000-1000-8000-00805f9b34fb'
    if close_window:
        monkeypatch.setitem(sys.modules, 'bleak.uuids', None)
    call(bench.service, 'ble_subscribe', characteristic='2a37')
    window = bench.open_window()
    page = window.ble_page
    page.characteristic.setText(full)
    operate(qtbot, page, page.subscribe_button)
    assert device.actions == [('2a37', True)]
    if close_window:
        window.close()
        qtbot.waitUntil(lambda: call(bench.service, 'connections')['ble']['views'] == 0)
    else:
        page.characteristic.setText('00002A37')
        operate(qtbot, page, page.unsubscribe_button)
    assert device.actions == [('2a37', True)]
    call(bench.service, 'ble_subscribe', characteristic=full.upper(), enabled=False)
    assert device.actions == [('2a37', True), ('2a37', False)]


@pytest.mark.parametrize('close_first', [False, True], ids=['detach-window', 'close-window'])
def test_two_windows_share_one_cli_connection_with_separate_event_cursors_and_subscriptions(bench, qtbot, close_first):
    device = bench.service.ble
    call(bench.service, 'ble_subscribe', characteristic='value')
    device.notify('initial sample')
    first, second = bench.open_window(), bench.open_window()
    a, b = first.ble_page, second.ble_page
    assert a.shared_link.connection_id == b.shared_link.connection_id
    assert call(bench.service, 'connections')['ble']['views'] == 2
    a.poll()
    qtbot.waitUntil(lambda: 'initial sample' in a.output.toPlainText())
    device.notify('later sample')
    bench.now += 1
    for page in (b, a):
        page.poll()
        qtbot.waitUntil(lambda: 'later sample' in page.output.toPlainText())
        assert page.output.toPlainText().count('initial sample') == 1
        assert not page.unsubscribe_button.isEnabled()
        operate(qtbot, page, page.subscribe_button)
        page.characteristic.setText('extra')
        operate(qtbot, page, page.subscribe_button)
        page.characteristic.setText('value')
    assert [msg['params']['after'] for msg in bench.requests if msg['operation'] == 'ble_events'] == [0, 0, 1]
    assert len(call(bench.service, 'ble_events')['events']) == 2
    assert device.actions == [('value', True), ('extra', True)]
    a.payload.setText('41 54')
    operate(qtbot, a, a.write_button)
    assert device.actions.count(('value', b'AT')) == 1
    if close_first:
        first.close()
    else:
        a.detach_button.click()
        qtbot.waitUntil(lambda: not first.shared_connections.action.active)
    qtbot.waitUntil(lambda: call(bench.service, 'connections')['ble']['views'] == 1)
    assert a.shared_link is None
    assert ('extra', False) not in device.actions
    operate(qtbot, b, b.read_button)
    assert 'sensor-ready' in b.output.toPlainText()
    device.notify('still connected')
    bench.now += 1
    b.poll()
    qtbot.waitUntil(lambda: 'still connected' in b.output.toPlainText())
    second.close()
    qtbot.waitUntil(lambda: ('extra', False) in device.actions)
    assert device.actions == [('value', True), ('extra', True), ('value', b'AT'), ('extra', False)]
    assert bench.service.ble is device and device.connected
    assert call(bench.service, 'ble_read', characteristic='value')['text'] == 'sensor-ready'
    call(bench.service, 'ble_subscribe', characteristic='value', enabled=False)
    assert device.actions[-1] == ('value', False)


@pytest.mark.parametrize('replace_device', [False, True], ids=['lost-reply', 'replaced-connection'])
def test_lost_window_cannot_repeat_write_or_switch_to_replacement(bench, qtbot, replace_device):
    window = bench.open_window()
    page = window.ble_page
    original = bench.service.ble
    if replace_device:
        call(bench.service, 'ble_disconnect')
        call(bench.service, 'ble_connect', device=original.device)
    else:
        bench.drop_reply = True
    page.payload.setText('41')
    operate(qtbot, page, page.write_button)
    assert not page.shared_link.status()['connected']
    assert not page.write_button.isEnabled() and page.detach_button.isEnabled()
    before = len(bench.requests)
    page.operation('write')
    page.poll()
    window.shared_connections.check_links()
    assert len(bench.requests) == before
    assert sum(msg['operation'] == 'ble_write' for msg in bench.requests) == 1
    if replace_device:
        assert not original.actions and not bench.service.ble.actions
    else:
        assert original.actions == [('value', b'A')]
    assert bench.service.ble.connected
