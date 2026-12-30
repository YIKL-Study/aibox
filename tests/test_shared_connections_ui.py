"""Drive the real Authenticated SSH CLI session from a Qt window without logging in twice."""
import json
import os
import threading

import pytest
from PySide6.QtWidgets import QMessageBox

from aibox.cli.session import request
from aibox.core.workspace import MemoryStore
from aibox.ui.main_window import MainWindow
from tests.session_client import SessionClient
from tests.ssh_fixture import SSHBoard


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    win.show()
    try:
        yield win
    finally:
        win.close()


def test_opening_shared_page_cannot_create_a_session_or_touch_local_controls(window, qtbot):
    window.toolbox.collaboration.connections_button.click()
    page = window.shared_connections
    assert window.toolbox.current_tool == 'connections'
    qtbot.waitUntil(lambda: not page.reader.active)
    assert not page.links and not page.sessions.currentData()
    assert not any(button.isEnabled() for button in page.bind_buttons.values())
    assert window.linux_page.connect_button.isEnabled() and window.ble_page.connect_button.isEnabled()
    assert window.stm32_page.gdb.connect_button.isEnabled()
    assert not window._workspace_busy()


def connect_session(page, qtbot, key):
    page.refresh()
    qtbot.waitUntil(lambda: not page.reader.active, timeout=10000)
    index = page.sessions.findData(key)
    assert index >= 1
    page.sessions.setCurrentIndex(index)
    qtbot.waitUntil(lambda: not page.reader.active, timeout=10000)


def op(key, name, **params):
    result = request(key, dict(operation=name, params=params), timeout=10)
    assert result['ok'], result
    return result['data']


def test_real_cli_shared_ssh_view_server_and_window_lifetimes(qtbot, tmp_path, monkeypatch):
    # Both child processes must start in the repository, never from the fake board.
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    board = SSHBoard(tmp_path / 'fake-board')
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    win.show()
    try:
        with SessionClient(tmp_path) as client:
            key = client.key
            assert op(key, 'ssh_connect', connection=board.connection)['connected']
            op(key, 'ssh_operation', operation='terminal_open')
            win.toolbox.open_tool('connections')
            page = win.shared_connections
            connect_session(page, qtbot, key)
            assert page.bind_buttons['ssh'].isEnabled()
            assert not page.bind_buttons['gdb'].isEnabled()
            assert '127.0.0.1' in page.targets['ssh'].text()
            assert 'key_filename' not in page.targets['ssh'].toolTip()
            assert not page.links and not board.commands
            page.bind_buttons['ssh'].click()
            qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
            link = page.links['ssh']
            linux = win.linux_page
            assert linux.shared_link is link and win._workspace_busy()
            assert not link.status()['terminal_open']
            assert not link.call('ssh_operation', operation='status')['terminal_open']
            with pytest.raises(RuntimeError, match='SSH'):
                link.call('ssh_operation', operation='status', parameters={'command': 'invalid status input'})
            assert op(key, 'ssh_operation')['terminal_open']
            page.open_buttons['ssh'].click()
            assert win.tabs.currentWidget() is linux
            linux.command.command.setPlainText('uname -a')
            linux.command.run()
            qtbot.waitUntil(lambda: not linux.command.active, timeout=10000)
            assert 'READY' in linux.command.output.toPlainText() and board.commands == ['uname -a']
            linux.terminal.open_terminal()
            qtbot.waitUntil(lambda: 'BOARD$' in linux.terminal.widget.model.text(), timeout=10000)
            linux.terminal.send(b'window-only\r')
            qtbot.waitUntil(lambda: 'window-only' in linux.terminal.widget.model.text(), timeout=10000)
            cli_text = op(key, 'ssh_operation', operation='terminal_read')
            assert b'window-only' not in bytes.fromhex(cli_text['hex'])
            assert b'BOARD$' in bytes.fromhex(cli_text['hex'])
            assert len(board.transports) == 1
            from aibox.core.collaboration import history
            events = [row for row in history() if row['session_id'] == key and row['operation'] == 'ssh_operation']
            assert any(row['gui_pid'] == os.getpid() for row in events)
            assert any(row['gui_pid'] is None for row in events)
            assert 'uname -a' not in json.dumps(events)
            assert 'uname -a' not in json.dumps(linux.settings())
            assert key not in json.dumps(win._collect_settings())
            qtbot.waitUntil(lambda: not linux.shared_busy)
            page.detach('ssh')
            qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
            assert linux.shared_link is None and linux.session is None
            assert op(key, 'ssh_operation')['terminal_open'] and not op(key, 'connections')['ssh']['views']
            win.toolbox.open_tool('connections')
            connect_session(page, qtbot, key)
            page.bind_buttons['ssh'].click()
            qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
            assert len(page.links) == 1
            win.close()
            qtbot.waitUntil(lambda: op(key, 'connections')['ssh']['views'] == 0, timeout=10000)
            assert op(key, 'ssh_operation')['terminal_open']
            assert op(key, 'ssh_operation', operation='exec', parameters={'command': 'after-close'})['exit_code'] == 0
            assert len(board.transports) == 1
    finally:
        win.close()
        board.close()


def test_selecting_another_session_cannot_retarget_active_link(window, qtbot, monkeypatch):
    import aibox.ui.shared_connections as ui
    from aibox.cli.shared import SharedConnection
    one, two = '1' * 32, '2' * 32
    clients = [dict(session_id=key, pid=i, version='4.0.0', base_dir='.', project=None,
                    log_dir='logs') for i, key in enumerate((one, two), 1)]
    requests = []
    def states(key):
        data = {name: dict(connected=False, connection_id=None, views=0) for name in ('ble', 'ssh', 'gdb')}
        data['gdb'] = dict(connected=True, connection_id='d' + key, host='target-' + key[0], port=3333,
                           elf='fw.elf', target_state='stopped', views=0)
        return data
    def send(key, message, **kwargs):
        requests.append((key, message['operation']))
        if message['operation'] == 'connections':
            return dict(ok=True, data=states(key))
        if message['operation'] == 'gdb_disconnect':
            return dict(ok=True, data=dict(connected=False))
        return dict(ok=True, data=dict(detached=True))
    def attach(info, kind, connection_id):
        return SharedConnection(info, kind, 'bound', states(info['session_id'])[kind], None, send)
    monkeypatch.setattr(ui, 'list_sessions', lambda: clients)
    monkeypatch.setattr(ui, 'inspect_connections', states)
    monkeypatch.setattr(SharedConnection, 'attach', staticmethod(attach))
    page = window.shared_connections
    window.toolbox.open_tool('connections')
    connect_session(page, qtbot, one)
    page.bind_buttons['gdb'].click()
    qtbot.waitUntil(lambda: not page.action.active)
    connect_session(page, qtbot, two)
    assert page.links['gdb'].session_id == one and not page.bind_buttons['gdb'].isEnabled()
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.No)
    page.request_disconnect('gdb')
    assert not any(name == 'gdb_disconnect' for _, name in requests)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    page.request_disconnect('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    assert [key for key, name in requests if name == 'gdb_disconnect'] == [one]
    assert window.stm32_page.gdb.shared_link is None and not page.links
    assert page.bind_buttons['gdb'].isEnabled() and 'target-2' in page.targets['gdb'].text()


def test_all_three_shared_devices_keep_original_serial_bridge_available(window, monkeypatch, qtbot):
    import aibox.ui.shared_connections as ui
    from aibox.cli.shared import SharedConnection
    key = '3' * 32
    info = dict(session_id=key, version='4.0.0', pid=42, log_dir='logs', base_dir='.', project=None)
    states = dict(gdb=dict(connected=True, connection_id='g1', host='debug', port=3333, elf='app.elf'),
                  ssh=dict(connected=True, connection_id='s1', host='board', username='user', port=22,
                           terminal_open=False),
                  ble=dict(connected=True, connection_id='b1', device='sensor'))
    def send(session_id, message, **kwargs):
        if message['operation'] == 'ble_events':
            return dict(ok=True, data=dict(events=[], next_cursor=0, lost=0, connected=True))
        if message['operation'] == 'connections':
            return dict(ok=True, data=states)
        return dict(ok=True, data=dict(detached=True))
    def attach(item, kind, generation):
        return SharedConnection(item, kind, 'view-' + kind, states[kind], [], send)
    monkeypatch.setattr(ui, 'list_sessions', lambda: [info])
    monkeypatch.setattr(ui, 'inspect_connections', lambda sid: states)
    monkeypatch.setattr(SharedConnection, 'attach', staticmethod(attach))
    window.toolbox.open_tool('connections')
    page = window.shared_connections
    connect_session(page, qtbot, key)
    for kind in ('gdb', 'ble', 'ssh'):
        page.bind_buttons[kind].click()
        qtbot.waitUntil(lambda: not page.action.active)
        assert kind in page.links, page.feedback.text()
    for panel in page.panels.values():
        assert panel.detach_button.text() == '解除绑定'
        assert panel.disconnect_button.text() == '断开共享连接…'
    assert window.linux_page.connect_button.isHidden()
    assert window.open_btn.isEnabled()
    assert not any(button.isEnabled() for button in (window.btn_flash, window.btn_boot_flash, window.btn_detect))
    monkeypatch.setattr(window, '_start_task', lambda *a, **kw: pytest.fail('flash while debugging'))
    window.handle_detect()
    assert window._bridge_unavailable('send') is None
    assert window._workspace_busy()
    for kind in ('gdb', 'ble', 'ssh'):
        page.detach(kind)
        qtbot.waitUntil(lambda: not page.action.active)
    assert not window.linux_page.connect_button.isHidden()
    assert window.btn_flash.isEnabled()
    assert not window._workspace_busy()


@pytest.fixture
def gdb_view(window, qtbot, monkeypatch):
    from aibox.ui import shared_connections as ui
    from aibox.cli.shared import SharedConnection
    info = dict(session_id='4' * 32, pid=98, version='4.0.0', base_dir='.', project=None, log_dir='logs')
    state = dict(connected=True, connection_id='initial', host='board', port=3333, elf='main.elf')
    messages = []
    def send(key, message, **kwargs):
        messages.append(message['operation'])
        if message['operation'] == 'connections':
            return dict(ok=True, data={'gdb': state.copy()})
        return dict(ok=True, data=dict(detached=True, connected=False))
    link = SharedConnection(info, 'gdb', 'test-view', state, None, send)
    monkeypatch.setattr(ui, 'list_sessions', lambda: [info])
    monkeypatch.setattr(ui, 'inspect_connections', lambda key: dict(gdb=state.copy()))
    monkeypatch.setattr(SharedConnection, 'attach', staticmethod(lambda *a: link))
    page = window.shared_connections
    window.toolbox.open_tool('connections')
    connect_session(page, qtbot, info['session_id'])
    return page, link, state, messages


def test_lost_binding_never_hides_a_new_connection_or_reenables_an_old_one(gdb_view, qtbot):
    page, link, state, messages = gdb_view
    page.bind('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    link._lost('test failure')
    page.check_links()
    assert '失联' in page.bound['gdb'].text() and '已连接' not in page.targets['gdb'].text()
    assert 'test failure' in page.feedback.text()
    state.update(connection_id='next', host='other')
    page.refresh()
    qtbot.waitUntil(lambda: not page.reader.active)
    page.check_links()
    assert 'other' in page.targets['gdb'].text() and 'board' in page.bound['gdb'].text()
    assert not page.bind_buttons['gdb'].isEnabled() and not messages
    page.detach('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    assert page.bind_buttons['gdb'].isEnabled()
    assert messages == ['connection_detach']


def test_close_while_attach_is_pending_discards_only_the_new_view(gdb_view, window, qtbot, monkeypatch):
    from aibox.cli.shared import SharedConnection
    page, link, state, messages = gdb_view
    started, finish = threading.Event(), threading.Event()
    def attach(*args):
        started.set()
        assert finish.wait(5)
        return link
    monkeypatch.setattr(SharedConnection, 'attach', staticmethod(attach))
    page.bind('gdb')
    assert started.wait(2)
    try:
        window.close()
    finally:
        finish.set()
    qtbot.waitUntil(lambda: bool(messages))
    assert messages == ['connection_detach'] and not page.links


def test_confirmed_disconnect_freezes_target_until_worker_finishes(gdb_view, window, qtbot, monkeypatch):
    page, link, state, messages = gdb_view
    page.bind('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    finish = threading.Event()
    real_disconnect = link.disconnect
    def disconnect():
        assert finish.wait(5)
        return real_disconnect()
    monkeypatch.setattr(link, 'disconnect', disconnect)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
    page.request_disconnect('gdb')
    try:
        assert not window.stm32_page.gdb.isEnabled()
        page.check_links()
        assert not page.polls['gdb'].active
    finally:
        finish.set()
        qtbot.waitUntil(lambda: not page.action.active)
    assert window.stm32_page.gdb.isEnabled() and not page.links
    assert messages == ['gdb_disconnect']


def test_stopped_cli_session_is_removed_without_selecting_a_neighbor(gdb_view, qtbot, monkeypatch):
    import aibox.ui.shared_connections as ui
    page, link, state, messages = gdb_view
    monkeypatch.setattr(ui, 'list_sessions', lambda: [dict(session_id='f' * 32, pid=2, version='4.0.0',
                                                          base_dir='.', project=None, log_dir='logs')])
    page.refresh()
    qtbot.waitUntil(lambda: not page.reader.active)
    assert page.sessions.currentData() is None and '已结束' in page.feedback.text()
    assert not page.bind_buttons['gdb'].isEnabled() and not messages


def test_shutdown_releases_attach_reply_before_qt_delivery(gdb_view, window, qtbot):
    page, link, state, messages = gdb_view
    page.bind('gdb')
    # Deliberately block the Qt event loop until the worker has emitted its reply.
    page.action._thread.join(3)
    assert not page.action._thread.is_alive() and page._claim is link and not page.links
    window.close()
    qtbot.waitUntil(lambda: bool(messages))
    assert messages == ['connection_detach'] and page._claim is None
    assert not page.links and window.stm32_page.gdb.shared_link is None


def test_exited_owner_locks_the_bound_target_until_explicit_detach(gdb_view, window, qtbot):
    page, link, state, messages = gdb_view
    page.bind('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    def exited(key, message, **kwargs):
        messages.append(message['operation'])
        raise ValueError('missing CLI session')
    link._send = exited
    page.check_links()
    qtbot.waitUntil(lambda: not page.polls['gdb'].active)
    panel = window.stm32_page.gdb
    assert '失联' in page.bound['gdb'].text() and '失联' in panel.shared_banner.text()
    assert not panel.disconnect_button.isEnabled() and not panel.connect_button.isEnabled()
    assert not panel.operation_buttons['continue'].isEnabled()
    page.check_links()
    panel.perform('continue')
    assert messages == ['connections']
    page.detach('gdb')
    qtbot.waitUntil(lambda: not page.action.active)
    assert not page.links and panel.connect_button.isEnabled()
    assert messages == ['connections', 'connection_detach']
