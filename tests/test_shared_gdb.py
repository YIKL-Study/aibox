"""Exercise shared and standalone GDB panels without opening a real debugger."""
import json
import threading
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QInputDialog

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


def test_watch_panel_refreshes_after_stop_and_writes_through_bound_session(qtbot, panel):
    link = SharedGdb()
    link.state['stop_id'] = 1
    values = {'counter': '7', 'state.speed': '15', 'locked': '17'}

    def call(method, operation, parameters):
        link.calls.append((threading.current_thread(), method, dict(operation=operation, parameters=parameters)))
        if operation == 'watch_read':
            rows = [dict(expression=name, value=values[name], type='int', writable=name != 'locked')
                    for name in parameters['expressions']]
            return dict(variables=rows, status=link.status())
        if operation == 'watch_write':
            expression = parameters['expression']
            values[expression] = str(int(parameters['value'], 0))
            return dict(expression=expression, type='int', value=values[expression],
                        confirmed=True, status=link.status())
        raise AssertionError(operation)

    link.call = call
    panel.restore_settings({'watch_expressions': ['local_counter', 'local_counter', 'fn()']})
    assert panel.settings()['watch_expressions'] == ['local_counter']
    panel.attach_shared(link)
    assert panel.watch.expressions() == []
    assert panel.settings()['watch_expressions'] == ['local_counter']
    panel.resize(900, 600)
    panel.show()
    panel.debug_tabs.setCurrentWidget(panel.watch)
    for name in values:
        panel.watch.expression.setText(name)
        panel.watch.add_button.click()
        qtbot.waitUntil(lambda: not panel.shared_busy)

    assert panel.watch.table.rowCount() == 3
    assert panel.watch.table.item(0, 1).text() == '7'
    assert panel.watch.table.item(0, 2).text() == 'int'
    assert panel.watch.table.item(2, 3).text() == '只读'
    panel.watch.table.selectRow(2)
    assert not panel.watch.write_button.isEnabled()
    panel.watch.table.selectRow(0)
    assert panel.watch.write_button.isEnabled()

    def confirm():
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QInputDialog)
        assert dialog.okButtonText() == '写入目标'
        dialog.setTextValue('0x2a')
        dialog.accept()

    QTimer.singleShot(20, confirm)
    panel.watch.write_button.click()
    qtbot.waitUntil(lambda: panel.watch.table.item(0, 1).text() == '42')
    assert panel.watch.table.item(0, 3).text() == '已回读'
    writes = [params for _, _, params in link.calls if params['operation'] == 'watch_write']
    assert writes == [dict(operation='watch_write', parameters=dict(
        expression='counter', value='0x2a', stop_id=1, expected_value='7'))]
    assert all(thread is not threading.current_thread() for thread, _, _ in link.calls)

    def advance_before_confirm():
        link.state['stop_id'] = 2
        values['counter'] = '51'
        confirm()

    QTimer.singleShot(20, advance_before_confirm)
    panel.watch.write_button.click()
    assert '暂停位置已变化' in panel.watch.feedback.text()
    qtbot.waitUntil(lambda: panel.watch.table.item(0, 1).text() == '51', timeout=2500)
    assert sum(params['operation'] == 'watch_write' for _, _, params in link.calls) == 1
    link.state['target_state'] = 'running'
    qtbot.waitUntil(lambda: not panel.watch.write_button.isEnabled(), timeout=2500)
    assert panel.watch.table.item(0, 1).text() == '—'
    panel.detach_shared()
    assert panel.watch.expressions() == ['local_counter']


def test_watch_quick_controls_use_selected_value_and_stop(qtbot, panel):
    link = SharedGdb()
    link.state['stop_id'] = 12
    panel.attach_shared(link)
    watch = panel.watch
    watch.restore(['led', 'pwm', 'locked', 'gain'])
    watch.finished('watch_read', dict(status=link.status(), variables=[
        dict(expression='led', type='volatile uint8_t', value=r"1 '\001'", writable=True),
        dict(expression='pwm', type='uint8_t', value="50 '2'", writable=True),
        dict(expression='locked', type='const int', value='0', writable=False),
        dict(expression='gain', type='float', value='1', writable=True),
    ]), '')
    watch.sync(link.status(), False)
    watch.table.selectRow(2)
    assert not any(button.isEnabled() for button in watch.quick_buttons.values())
    watch.table.selectRow(3)
    assert watch.write_button.isEnabled() and not watch.quick_buttons['toggle'].isEnabled()
    watch.table.selectRow(1)
    assert not watch.quick_buttons['toggle'].isEnabled()
    assert watch.quick_buttons['0'].isEnabled() and watch.quick_buttons['1'].isEnabled()
    watch.table.selectRow(0)
    assert watch.quick_buttons['toggle'].isEnabled()
    writes = []

    def call(method, operation, parameters):
        assert method == 'gdb_operation' and operation == 'watch_write'
        writes.append(parameters)
        return dict(expression='led', value=parameters['value'], type='volatile uint8_t',
                    confirmed=True, status=link.status())

    link.call = call
    for action, before, after in [('toggle', r"1 '\001'", '0'), ('1', '0', '1'),
                                  ('0', '1', '0'), ('toggle', '0', '1')]:
        count = len(writes)
        watch.quick_buttons[action].click()
        qtbot.waitUntil(lambda: not panel.shared_busy)
        assert writes[count:] == [dict(expression='led', value=after, expected_value=before, stop_id=12)]
        assert watch.table.item(0, 1).text() == after
    link.state['stop_id'] = 13
    watch.quick_buttons['1'].click()
    assert len(writes) == 4
    assert all(not b.isEnabled() for b in watch.quick_buttons.values())
    assert watch.table.item(0, 1).text() == '—'


def test_watch_search_and_session_guide():
    from aibox.ui.tool_catalog import search
    from aibox.cli.operations import registry

    for term in ('Watch', '变量监视'):
        assert {'gdb', 'stm32_gdb'} <= {entry.key for entry in search(term)}
    guide = json.loads(registry()[1]['stm32']())['gdb']
    assert {'watch_read', 'watch_write'} <= set(guide['operations'])
    assert 'expected_value' in guide['watch_write']


def test_watch_tracks_project_expressions_without_persisting_values(qtbot, tmp_path):
    from aibox.core.workspace import MemoryStore, Project
    from aibox.ui.main_window import MainWindow

    window = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(window)
    try:
        monitor = window.stm32_page.gdb.watch
        monitor.restore(['counter', 'state.speed'])
        monitor._row(0, '42', 'int', '已读取', 'ok')
        path = tmp_path / 'watch-project.json'
        assert window.create_project(path), window.statusBar().currentMessage()
        settings = Project.open(path).data['settings']['stm32']['gdb']
        assert settings['watch_expressions'] == ['counter', 'state.speed']
        assert '42' not in json.dumps(settings)
        assert window._close_project_action()
        monitor.restore(['other'])
        assert window.open_project(path)
        assert monitor.expressions() == ['counter', 'state.speed']
        assert monitor.table.item(0, 1).text() == '—'
        assert not monitor.write_button.isEnabled()
    finally:
        window.close()
