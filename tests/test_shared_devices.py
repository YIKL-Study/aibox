"""GUI views are scoped to one CLI connection and never inherit a replacement."""
import json
import os
import sys
import threading

import pytest

from aibox.cli.operations import invoke, registry
from aibox.core.tool_service import ToolService
from tests.test_gdb_bridge import fake_mi
from tests.test_stm32_tools import arm_elf


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    service = ToolService(tmp_path / 'logs')
    yield service
    service.close()


def call(service, name, **params):
    response = invoke(registry(service)[0], name, params)
    assert response['ok'], response
    return response['data']


def attach(service, kind):
    item = call(service, 'connections')[kind]
    assert item['connected'] and item['connection_id']
    return call(service, 'connection_attach', kind=kind, connection_id=item['connection_id'],
                client_pid=os.getpid())


def reject(service, name, **params):
    response = invoke(registry(service)[0], name, params)
    assert not response['ok'], response
    assert response['error']['code'] == 'CONNECTION_CHANGED'


def test_discovery_is_read_only_and_never_selects_an_empty_device(service):
    data = call(service, 'connections')
    assert set(data) == {'ble', 'gdb', 'ssh'}
    assert all(not row['connected'] and not row['connection_id'] for row in data.values())
    reject(service, 'connection_attach', kind='ssh', connection_id='', client_pid=os.getpid())
    reject(service, 'gdb_operation', view_id='unknown', operation='status')
    reject(service, 'ssh_disconnect', view_id='')
    assert not service.ble and not service._ssh and not service._gdb


def test_gdb_reread_and_disconnect_are_pinned_to_one_exact_connection(service, fake_mi, arm_elf):
    config = dict(elf=str(arm_elf), gdb=sys.executable)
    call(service, 'gdb_connect', **config)
    state = call(service, 'connections')['gdb']
    first = attach(service, 'gdb')
    key = first['view_id']
    assert first['status']['connection_id'] == state['connection_id']
    assert key not in json.dumps(call(service, 'connections'))
    assert call(service, 'gdb_operation', view_id=key, operation='registers')['registers'][1]['name'] == 'pc'
    reject(service, 'ssh_operation', view_id=key, operation='status')
    call(service, 'gdb_disconnect')
    call(service, 'gdb_connect', **config)
    assert call(service, 'connections')['gdb']['connection_id'] != state['connection_id']
    reject(service, 'connection_attach', kind='gdb', connection_id=state['connection_id'], client_pid=os.getpid())
    reject(service, 'connections', view_id=key)
    reject(service, 'gdb_operation', view_id=key, operation='continue')
    reject(service, 'gdb_disconnect', view_id=key)
    assert service.gdb_operation()['connected']
    second = attach(service, 'gdb')['view_id']
    call(service, 'gdb_disconnect', view_id=second)
    assert not service.gdb_operation()['connected']


class SimulatedBLE:
    def __init__(self, device, *args, **kwargs):
        self.device, self.connected = device, False
        self.actions = []

    def connect(self):
        self.connected = True
        return self.services()

    def services(self):
        return [dict(uuid='test-services', description='sim', characteristics=[])]

    def subscribe(self, characteristic, enabled=True):
        self.actions.append((characteristic, enabled))
        return dict(characteristic=characteristic, subscribed=enabled)

    def write(self, characteristic, data, **options):
        self.actions.append((characteristic, data))
        return dict(bytes=len(data))

    def close(self):
        self.connected = False


@pytest.fixture
def ble(service, monkeypatch):
    from aibox.core import ble
    monkeypatch.setattr(ble, 'BLESession', SimulatedBLE)
    result = call(service, 'ble_connect', device='test-board')
    assert result == dict(device='test-board', services=service.ble.services())
    return service.ble


def test_ble_subscriptions_preserve_other_view_and_cli_ownership(service, ble):
    a, b = attach(service, 'ble'), attach(service, 'ble')
    assert a['services'] == ble.services()
    assert a['status']['device'] == 'test-board'
    call(service, 'ble_subscribe', characteristic='shared')
    for view in (a, b):
        for char in ('shared', 'both'):
            assert call(service, 'ble_subscribe', characteristic=char, view_id=view['view_id'])['subscribed']
    assert ble.actions == [('shared', True), ('both', True)]
    assert not call(service, 'ble_subscribe', characteristic='shared', enabled=False, view_id=a['view_id'])['subscribed']
    call(service, 'connection_detach', view_id=a['view_id'])
    assert len(ble.actions) == 2
    reject(service, 'ble_write', view_id=a['view_id'], characteristic='char', hex_data='41')
    reject(service, 'ble_disconnect', view_id=a['view_id'])
    call(service, 'connection_detach', view_id=b['view_id'])
    assert ble.actions == [('shared', True), ('both', True), ('both', False)]
    assert ble.connected
    call(service, 'ble_subscribe', characteristic='shared', enabled=False)
    assert ble.actions[-1] == ('shared', False)


def test_late_ble_write_cannot_reach_a_replacement_under_same_device_name(service, ble):
    key = attach(service, 'ble')['view_id']
    with service._ble_lock:
        started = threading.Event()
        responses = []
        def work():
            started.set()
            responses.append(invoke(registry(service)[0], 'ble_write',
                                    dict(view_id=key, characteristic='char', hex_data='41')))
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        assert started.wait(2)
        service.ble_disconnect()
        service.ble_connect('test-board')
    thread.join(5)
    assert responses[0]['error']['code'] == 'CONNECTION_CHANGED'
    assert not ble.actions and not service.ble.actions
    reject(service, 'ble_disconnect', view_id=key)
    assert service.ble.connected


def test_view_cleanup_leaves_cli_alive_and_does_not_leak_status_fields(service, ble, monkeypatch):
    key = attach(service, 'ble')['view_id']
    call(service, 'ble_subscribe', characteristic='notify', view_id=key)
    assert call(service, 'connections')['ble']['views'] == 1
    service.reap_views(lambda pid: False)
    assert call(service, 'connections')['ble']['views'] == 0
    assert ble.connected and ble.actions == [('notify', True), ('notify', False)]
    reject(service, 'ble_services', view_id=key)
    assert call(service, 'ble_services') == ble.services()


def test_shared_client_drops_stale_binding_without_falling_back(service, ble):
    from aibox.cli.shared import SharedConnection
    captured = []

    def send(key, message, **kwargs):
        captured.append((key, message))
        return invoke(registry(service)[0], message['operation'], message['params'])

    info = dict(session_id='b' * 32, base_dir=str(service.base_dir))
    link = SharedConnection.attach(info, 'ble', call(service, 'connections')['ble']['connection_id'], send=send)
    assert link.status()['device'] == ble.device and link.services
    assert link.call('ble_write', characteristic='char', hex_data='41') == dict(bytes=1)
    assert ble.actions == [('char', b'A')]
    with pytest.raises(ValueError):
        link.call('ssh_disconnect')
    with pytest.raises(ValueError):
        link.call('ble_write', view_id=None, characteristic='char', hex_data='42')
    service.ble_disconnect()
    service.ble_connect('test-board')
    with pytest.raises(RuntimeError):
        link.call('ble_write', characteristic='char', hex_data='43')
    assert not link.status()['connected'] and link.status()['lost_reason']
    before = len(captured)
    with pytest.raises(RuntimeError):
        link.call('ble_write', characteristic='char', hex_data='44')
    assert len(captured) == before and not service.ble.actions
    assert all(item[0] == info['session_id'] for item in captured)


def test_unknown_result_is_latched_and_never_replayed(service, ble):
    from aibox.cli.shared import SharedConnection

    def send(key, message, **kwargs):
        response = invoke(registry(service)[0], message['operation'], message['params'])
        if message['operation'] == 'ble_write':
            raise OSError('lost reply')
        return response

    info = dict(session_id='c' * 32, base_dir=str(service.base_dir))
    link = SharedConnection.attach(info, 'ble', call(service, 'connections')['ble']['connection_id'], send=send)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            link.call('ble_write', characteristic='char', hex_data='41')
    assert not link.status()['connected'] and ble.actions == [('char', b'A')]
    link.close()
    assert ble.connected and call(service, 'connections')['ble']['views'] == 0


def test_detaching_never_replays_failed_notification_stop(service, ble):
    view = attach(service, 'ble')['view_id']
    call(service, 'ble_subscribe', characteristic='char', view_id=view)
    def error(char, enabled):
        ble.actions.append((char, enabled))
        raise TimeoutError('response lost')
    ble.subscribe = error
    with pytest.raises(TimeoutError):
        service.ble_call('subscribe', view_id=view, characteristic='char', enabled=False)
    call(service, 'connection_detach', view_id=view)
    assert ble.actions == [('char', True), ('char', False)]


def test_gdb_nested_status_is_cached_immediately():
    from aibox.cli.shared import SharedConnection
    state = dict(connected=True, connection_id='gen', target_state='stopped')
    answer = dict(result={'class': 'running'}, status=dict(connected=True, target_state='running'))
    def send(key, message, **kwargs):
        return dict(ok=True, data=answer)
    link = SharedConnection(dict(session_id='a' * 32, base_dir='.'), 'gdb', 'view', state, None, send)
    assert link.call('gdb_operation', operation='continue') == answer
    assert link.status()['target_state'] == 'running'


def test_malformed_refresh_latches_failure_without_replaying_commands():
    from aibox.cli.shared import SharedConnection
    messages = []
    def send(key, message, **kwargs):
        messages.append(message['operation'])
        return dict(ok=True, data={})
    state = dict(connected=True, connection_id='active', device='test-device')
    link = SharedConnection(dict(session_id='e' * 32, base_dir='.'), 'ble', 'view', state, [], send)
    with pytest.raises(RuntimeError):
        link.refresh()
    with pytest.raises(RuntimeError):
        link.call('ble_write', characteristic='notify', hex_data='40')
    assert not link.status()['connected'] and messages == ['connections']


def test_reap_when_exited_gui_still_has_an_open_process_handle(service, ble):
    """A launcher may retain the child handle long after a window has crashed."""
    import subprocess
    from aibox.core.process_tools import process_options
    from aibox.core.runtime_info import _pid_alive

    connection_id = call(service, 'connections')['ble']['connection_id']
    with subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.buffer.read(1)'],
                          stdin=subprocess.PIPE, **process_options()) as gui:
        try:
            assert _pid_alive(gui.pid)
            view = call(service, 'connection_attach', kind='ble', connection_id=connection_id, client_pid=gui.pid)
            call(service, 'ble_subscribe', characteristic='sensor', view_id=view['view_id'])
        finally:
            gui.communicate(b'x', timeout=10)
    assert gui.returncode == 0
    assert not _pid_alive(gui.pid)
    service.reap_views(_pid_alive)
    assert call(service, 'connections')['ble']['views'] == 0
    assert ble.connected and ble.actions == [('sensor', True), ('sensor', False)]
    reject(service, 'ble_write', view_id=view['view_id'], characteristic='char', hex_data='41')
