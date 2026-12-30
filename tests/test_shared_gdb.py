"""Exercise shared and standalone GDB panels without opening a real debugger."""
import json
import threading
from unittest.mock import Mock

import pytest

from aibox.ui.stm32_tools import GdbPanel, STM32ToolsPage


class SharedGdb:
    kind = 'gdb'
    session_id = 'cli-owner'
    connection_id = 'gdb-instance'

    def __init__(self):
        self.state = dict(connected=True, host='probe.example', port=61234, target_state='stopped',
                          elf='target.elf', elf_sha256='a' * 64)
        self.calls = []
        self.close = Mock()

    def status(self):
        return self.state.copy()

    def call(self, method, **kwargs):
        self.calls.append((threading.current_thread(), method, kwargs))
        return dict(value='0x08000001')


@pytest.fixture
def panel(qtbot):
    owner = Mock()
    owner._automation_active.return_value = False
    owner._project = None
    page = GdbPanel(owner)
    qtbot.addWidget(page)
    yield page
    page.shutdown()


def test_shared_identity_is_cached_and_does_not_change_local_settings(qtbot):
    owner = Mock()
    tools = STM32ToolsPage(owner)
    qtbot.addWidget(tools)
    panel = tools.gdb
    panel.values['elf'].setText('local.elf')
    before = panel.settings()
    link = SharedGdb()
    panel.attach_shared(link)
    assert panel.active and not panel.shared_busy
    assert panel.status() == panel.session.status() == link.state
    other = SharedGdb()
    other.session_id = 'other-owner'
    with pytest.raises(ValueError, match='解除'):
        panel.attach_shared(other)
    assert panel.shared_link is link
    assert not link.calls
    for value in ('cli-owner', 'gdb-instance', 'probe.example', '61234', 'target.elf', 'stopped'):
        assert value in panel.shared_banner.text()
    assert not panel.connect_button.isEnabled()
    assert not panel.values['host'].isEnabled()
    assert panel.values['expression'].isEnabled()
    panel.values['expression'].setText('other_project_state')
    tools.select_elf('next-build.elf')
    assert tools.settings()['gdb'] == before
    panel.disconnect_button.click()
    panel.detach_button.click()
    owner.shared_connections.request_disconnect.assert_called_once_with('gdb')
    owner.shared_connections.detach.assert_called_once_with('gdb')
    panel.detach_shared()
    assert not panel.active and panel.session is None and panel.shared_link is None
    assert panel.connect_button.isEnabled() and panel.values['host'].isEnabled()
    assert panel.settings() == before
    assert panel.values['expression'].text() == before['expression']
    link.close.assert_not_called()
    panel.attach_shared(link)
    tools.shutdown()
    assert panel.session is None and panel.shared_link is None
    link.close.assert_not_called()


def test_shared_target_never_inherits_project_arguments_and_restores_snapshot(qtbot, panel):
    local = dict(elf='private.elf', host='local.example', port=5000, location='old.c:102',
                 number='37', expression='local_secret', address='0x40023000', size=400, core='cortex-m7')
    panel.restore_settings(local)
    original = panel.settings()
    link = SharedGdb()
    panel.attach_shared(link)
    assert panel.values['location'].text() == 'main'
    assert panel.values['number'].text() == ''
    assert not panel.operation_buttons['breakpoint_remove'].isEnabled()
    panel.perform('breakpoint_remove')
    assert not link.calls
    for name, expected in [('evaluate', {'expression': '$pc'}),
                           ('memory', {'address': '0x20000000', 'size': 64}),
                           ('fault', {'core': 'cortex-m4'})]:
        panel.operation_buttons[name].click()
        qtbot.waitUntil(lambda: not panel.shared_busy)
        assert link.calls[-1][2] == dict(operation=name, parameters=expected)
    panel.values['number'].setText('9')
    panel.operation_buttons['breakpoint_remove'].click()
    qtbot.waitUntil(lambda: not panel.shared_busy)
    assert link.calls[-1][2] == dict(operation='breakpoint_remove', parameters={'number': '9'})
    panel.values['expression'].setText('shared_symbol')
    panel.attach_shared(link)
    assert panel.values['expression'].text() == 'shared_symbol'
    assert panel.settings() == original
    assert 'local.example' not in panel.shared_banner.text()
    panel.detach_shared()
    assert panel.settings() == original
    assert not panel.shared_banner.text()
    panel.attach_shared(SharedGdb())
    assert panel.values['expression'].text() == '$pc' and not panel.values['number'].text()


def test_shared_rpc_runs_once_off_thread_and_blocks_switching(qtbot, panel):
    link = SharedGdb()
    entered, release = threading.Event(), threading.Event()

    def blocked(method, **kwargs):
        result = SharedGdb.call(link, method, **kwargs)
        entered.set()
        release.wait(3)
        return result

    link.call = blocked
    panel.attach_shared(link)
    panel.values['expression'].setText('$sp')
    try:
        panel.perform('evaluate')
        qtbot.waitUntil(entered.is_set)
        assert panel.shared_busy
        assert not panel.detach_button.isEnabled() and not panel.disconnect_button.isEnabled()
        panel.perform('continue')
        with pytest.raises(ValueError):
            panel.detach_shared()
        with pytest.raises(ValueError):
            panel.attach_shared(SharedGdb())
    finally:
        release.set()
    qtbot.waitUntil(lambda: not panel.shared_busy)
    assert panel.last_result == dict(value='0x08000001')
    (thread, method, args), = link.calls
    assert thread is not threading.current_thread()
    assert method == 'gdb_operation' and args == dict(operation='evaluate', parameters={'expression': '$sp'})


def test_lost_shared_target_does_not_retry_or_reconnect(qtbot, panel, monkeypatch):
    factory = Mock()
    monkeypatch.setattr('aibox.core.gdb_bridge.GdbSession', factory)
    link = SharedGdb()

    def lost(method, **kwargs):
        SharedGdb.call(link, method, **kwargs)
        link.state['connected'] = False
        link.state['lost_reason'] = '目标连接已更换'
        raise RuntimeError('共享连接失联')

    link.call = lost
    panel.attach_shared(link)
    panel.last_result = dict(value='previous')
    panel.perform('step')
    qtbot.waitUntil(lambda: not panel.shared_busy)
    assert panel.last_result is None
    assert '失联' in panel.output.toPlainText() and '失联' in panel.shared_banner.text()
    assert '目标连接已更换' in panel.shared_banner.text()
    panel.refresh_shared()
    panel.perform('step')
    panel.connect_server()
    assert panel.shared_link is link and panel.active
    assert len(link.calls) == 1 and panel.detach_button.isEnabled()
    factory.assert_not_called()


def test_local_gdb_keeps_ownership_until_explicit_disconnect(qtbot, panel, monkeypatch):
    local = Mock()
    local.status.return_value = dict(connected=True)
    local.operation.return_value = dict(bytes_read=64)
    monkeypatch.setattr('aibox.core.gdb_bridge.GdbSession', lambda **kwargs: local)
    panel.connect_server()
    qtbot.waitUntil(lambda: panel.session is local)
    assert panel.shared_busy
    with pytest.raises(ValueError):
        panel.attach_shared(SharedGdb())
    panel.perform('memory')
    qtbot.waitUntil(lambda: panel.last_result == dict(bytes_read=64))
    local.operation.assert_called_once_with('memory', dict(address='0x20000000', size=64))
    panel.disconnect_server()
    qtbot.waitUntil(lambda: not panel.active)
    local.close.assert_called_once()
    panel.owner.shared_connections.request_disconnect.assert_not_called()


def test_completed_result_can_be_exported_while_session_stays_open(panel, monkeypatch, tmp_path):
    panel.session = Mock()
    panel.last_result = {'registers': [{'name': 'pc', 'value': '0x08000001'}]}
    output = tmp_path / 'registers.json'
    monkeypatch.setattr('aibox.ui.stm32_tools.QFileDialog.getSaveFileName', lambda *args: (str(output), ''))
    panel.export()
    assert output.is_file()
    assert json.loads(output.read_text(encoding='utf8')) == panel.last_result
    assert panel.active


def test_long_shared_paths_do_not_force_window_wider_than_the_display(qtbot, panel):
    link = SharedGdb()
    link.state['elf'] = '/firmware/' + 'release' * 26 + 'board.elf'
    panel.attach_shared(link)
    panel.show()
    assert panel.minimumSizeHint().width() < 1024
    assert not panel.export_button.isEnabled()
    panel.operation_buttons['memory'].click()
    qtbot.waitUntil(lambda: not panel.shared_busy)
    assert panel.export_button.isEnabled()
    link.state['connected'] = False
    panel.refresh_shared()
    assert not panel.operation_buttons['step'].isEnabled()
    assert not panel.disconnect_button.isEnabled()
    assert panel.detach_button.isEnabled()
