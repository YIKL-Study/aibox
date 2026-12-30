"""Exercise the BLE page against an existing CLI connection, without a radio."""
import threading
from types import SimpleNamespace

import pytest

from aibox.ui.ble import BLEPage


class Endpoint:
    kind = 'ble'
    session_id = 'cli-7'
    connection_id = 'connection-2'
    services = [dict(uuid='service', description='Sensor', characteristics=[
        dict(uuid='char', description='Value', properties=['read', 'write', 'notify'])])]

    def __init__(self):
        self.state = dict(connected=True, device='SENSOR-1')
        self.calls = []
        self.threads = []
        self.events = [dict(seq=3, characteristic='char', text='CLI notification')]

    def status(self):
        return self.state.copy()

    def call(self, name, **params):
        self.threads.append(threading.current_thread())
        self.calls.append((name, params))
        if name == 'ble_events':
            events = [event for event in self.events if event['seq'] > params['after']]
            return dict(events=events, next_cursor=3, lost=2 if events else 0, connected=True)
        if name == 'ble_read':
            return dict(text='read result')
        if name == 'ble_write':
            return dict(bytes=2)
        if name == 'ble_subscribe':
            return dict(characteristic=params['characteristic'], subscribed=params['enabled'])
        raise AssertionError(name)


@pytest.fixture
def page(qtbot):
    requests = []
    manager = SimpleNamespace(request_disconnect=lambda kind: requests.append(('disconnect', kind)),
                              detach=lambda kind: requests.append(('detach', kind)), requests=requests)
    widget = BLEPage(SimpleNamespace(shared_connections=manager))
    qtbot.addWidget(widget)
    # These tests drive poll() explicitly. Binding a link starts its timer.
    widget.timer.blockSignals(True)
    yield widget
    widget.shutdown()


def test_binding_keeps_local_profile_and_routes_connection_buttons(page):
    page.device.addItem('OLD | Local | -42 dBm', 'OLD')
    page.characteristic.setText('local-char')
    page.payload.setText('local command')
    page.mode.setCurrentText('文本')
    saved = page.settings()
    link = Endpoint()
    page.attach_shared(link)
    assert page.active and not page.shared_busy and page.session is None
    assert link.session_id in page.shared_status.text() and 'SENSOR-1' in page.shared_status.text()
    assert not page.connect_button.isEnabled() and not page.scan_button.isEnabled()
    assert not page.payload.text() and not page.characteristic.text()
    assert page.tree.topLevelItem(0).child(0).text(0) == 'char'
    page.characteristic.setText('char')
    page.mode.setCurrentText('HEX')
    page.payload.setText('ff')
    page.response.setChecked(False)
    page.chunk.setValue(8)
    assert page.settings() == saved
    page.disconnect_button.click()
    page.detach_button.click()
    assert page.owner.shared_connections.requests == [('disconnect', 'ble'), ('detach', 'ble')]
    page.detach_shared()
    assert not page.active and page.connect_button.isEnabled() and not page.tree.topLevelItemCount()
    assert page.settings() == saved and page.payload.text() == 'local command'
    assert page.device.currentData() == 'OLD' and link.calls == []


def test_shared_gatt_operations_use_worker_and_never_stop_cli_notifications(qtbot, page):
    link = Endpoint()
    page.attach_shared(link)
    page.select(page.tree.topLevelItem(0).child(0), 0)
    page.operation('unsubscribe')
    assert not page.unsubscribe_button.isEnabled() and not link.calls
    page.read_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    assert 'read result' in page.output.toPlainText()
    page.subscribe_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    assert not page.subscribe_button.isEnabled() and page.unsubscribe_button.isEnabled()
    page.response.setChecked(False)
    page.chunk.setValue(1)
    page.interval.setValue(10)
    page.payload.setText('41 54')
    page.write_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    page.unsubscribe_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    assert link.calls == [
        ('ble_read', dict(characteristic='char')),
        ('ble_subscribe', dict(characteristic='char', enabled=True)),
        ('ble_write', dict(characteristic='char', hex_data='41 54', response=False, chunk_size=1, interval_ms=10)),
        ('ble_subscribe', dict(characteristic='char', enabled=False)),
    ]
    assert all(worker is not threading.current_thread() for worker in link.threads)


def test_subscription_buttons_follow_equivalent_uuid_spellings(qtbot, page):
    link = Endpoint()
    page.attach_shared(link)
    page.characteristic.setText('2A37')
    page.subscribe_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    for alias in ('00002a37', '00002a37-0000-1000-8000-00805f9b34fb', '00002A3700001000800000805F9B34FB'):
        page.characteristic.setText(alias)
        assert page.unsubscribe_button.isEnabled() and not page.subscribe_button.isEnabled()
        page.operation('subscribe')
    assert len(link.calls) == 1
    page.characteristic.setText('00002a37-0000-1000-8000-00805f9b34fc')
    assert page.subscribe_button.isEnabled() and not page.unsubscribe_button.isEnabled()
    page.characteristic.setText('00002a37')
    page.unsubscribe_button.click()
    qtbot.waitUntil(lambda: not page.shared_busy)
    page.characteristic.setText('2a37')
    assert page.subscribe_button.isEnabled() and not page.unsubscribe_button.isEnabled()
    assert len(link.calls) == 2


def test_changing_connection_requires_explicit_detach_and_online_target(page):
    link, other = Endpoint(), Endpoint()
    other.connection_id = 'connection-3'
    page.attach_shared(link)
    page.attach_shared(link)
    with pytest.raises(ValueError):
        page.attach_shared(other)
    assert page.shared_link is link and link.connection_id in page.shared_status.text()
    page.detach_shared()
    other.state['connected'] = False
    with pytest.raises(ValueError):
        page.attach_shared(other)
    assert not page.active


def test_existing_cli_events_have_independent_cursor_and_throttled_poll(qtbot, page, monkeypatch):
    import aibox.ui.ble as module
    now = [10.]
    monkeypatch.setattr(module, 'monotonic', lambda: now[0])
    link = Endpoint()
    page.attach_shared(link)
    page.poll()
    qtbot.waitUntil(lambda: 'CLI notification' in page.output.toPlainText())
    assert '覆盖 2 条' in page.output.toPlainText()
    for _ in range(10):
        page.poll()
    assert len(link.calls) == 1 and not page.shared_busy
    now[0] += 1
    page.poll()
    qtbot.waitUntil(lambda: len(link.calls) == 2)
    assert [params['after'] for _, params in link.calls] == [0, 3]
    assert all(name == 'ble_events' for name, _ in link.calls)
    assert all(worker is not threading.current_thread() for worker in link.threads)
    page.shutdown()
    assert page.shared_link is None and not page.timer.isActive() and len(link.calls) == 2


def test_late_notification_cannot_cross_bindings(qtbot, page):
    link, other = Endpoint(), Endpoint()
    entered, release, done = threading.Event(), threading.Event(), threading.Event()
    original = link.call

    def delayed(*args, **kwargs):
        entered.set()
        release.wait(3)
        result = original(*args, **kwargs)
        done.set()
        return result

    link.call = delayed
    page.attach_shared(link)
    page.poll()
    try:
        qtbot.waitUntil(entered.is_set)
        assert not page.shared_busy and page.detach_button.isEnabled()
        page.detach_shared()
        other.state['device'] = 'SENSOR-2'
        other.events[0]['text'] = 'new connection'
        page.attach_shared(other)
    finally:
        release.set()
    qtbot.waitUntil(done.is_set)
    page.poll()
    qtbot.waitUntil(lambda: 'new connection' in page.output.toPlainText())
    assert 'CLI notification' not in page.output.toPlainText()
    assert other.calls[0][1]['after'] == 0


def test_failed_write_is_not_retried_and_loss_stops_polling(qtbot, page):
    link = Endpoint()
    release = threading.Event()

    def fail(name, **params):
        link.calls.append((name, params))
        release.wait(3)
        link.state.update(connected=False, lost_reason='CLI closed')
        raise RuntimeError('write outcome unknown')

    link.call = fail
    page.attach_shared(link)
    page.characteristic.setText('char')
    page.mode.setCurrentText('文本')
    page.payload.setText('AT')
    page.operation('write')
    try:
        assert page.shared_busy and not page.detach_button.isEnabled()
        with pytest.raises(ValueError):
            page.detach_shared()
        with pytest.raises(ValueError):
            page.attach_shared(Endpoint())
        page.operation('write')
        page.poll()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not page.shared_busy)
    page.refresh_shared()
    assert 'CLI closed' in page.shared_status.text() and 'write outcome unknown' in page.output.toPlainText()
    assert not page.timer.isActive()
    assert not page.read_button.isEnabled() and page.detach_button.isEnabled()
    page.operation('read')
    page.poll()
    assert len(link.calls) == 1 and link.calls[0][1]['hex_data'] == '41 54'


def test_failed_event_poll_stops_even_if_cached_connection_lags(qtbot, page, monkeypatch):
    import aibox.ui.ble as module
    now = [10.]
    monkeypatch.setattr(module, 'monotonic', lambda: now[0])
    link = Endpoint()

    def fail(name, **params):
        link.calls.append((name, params))
        raise RuntimeError('session unavailable')

    link.call = fail
    page.attach_shared(link)
    page.poll()
    qtbot.waitUntil(lambda: 'session unavailable' in page.output.toPlainText())
    assert not page.timer.isActive()
    now[0] += 10
    page.refresh_shared()
    page.poll()
    page.shutdown()
    assert len(link.calls) == 1 and not page.write_button.isEnabled()
