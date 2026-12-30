import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from aibox.core.automation import TaskRunner, validate_task
from aibox.core.tool_service import ToolService
from tests.ssh_fixture import SSHBoard


@pytest.fixture
def board(tmp_path):
    value = SSHBoard(tmp_path / 'remote')
    try:
        yield value
    finally:
        value.close()


def test_linux_deploy_task_upload_command_assert_and_failure_report(board, tmp_path):
    local = tmp_path / 'app.bin'
    local.write_bytes(b'release')
    document = dict(version=1, name='Linux deployment', steps=[
        dict(id='deploy', type='linux', params=dict(connection=board.connection, operations=[
            dict(operation='upload', parameters=dict(local=str(local), remote='/app.bin')),
            dict(operation='exec', parameters=dict(command='ok'))])),
        dict(id='check', type='assert', params=dict(source='deploy.status', op='eq', value='passed'))])
    validate_task(document)
    result = TaskRunner(tmp_path / 'logs').run(document)
    assert result['status'] == 'passed' and (board.root / 'app.bin').read_bytes() == b'release'
    evidence = result['steps'][0]['result']['results'][0]['result']
    assert evidence['verified'] and len(evidence['sha256']) == 64
    document['steps'][0]['params']['operations'] = [dict(operation='exec', parameters=dict(command='fail'))]
    result = TaskRunner(tmp_path / 'failed').run(document)
    assert result['status'] == 'failed' and len(result['steps']) == 1
    assert result['steps'][0]['result']['results'][0]['result']['exit_code'] == 7
    assert Path(result['report']).is_file()


def test_cli_real_ssh_returns_exit_status_and_json(board, tmp_path):
    argv = [sys.executable, '-m', 'aibox', 'linux', 'exec', '--connection', json.dumps(board.connection),
            '--parameters', json.dumps(dict(command='fail'))]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    assert result.returncode == 1 and json.loads(result.stdout)['results'][0]['result']['exit_code'] == 7


def test_service_disconnect_interrupts_command_and_closes_session(board, tmp_path):
    service = ToolService(tmp_path / 'logs')
    assert service.ssh_connect(board.connection)['connected']
    results = []
    def execute():
        try:
            results.append(service.ssh_operation('exec', dict(command='never')))
        except Exception as exc:
            results.append(str(exc))
    thread = threading.Thread(target=execute)
    thread.start()
    end = time.monotonic() + 3
    while 'never' not in board.commands and time.monotonic() < end:
        time.sleep(.01)
    service.close()
    thread.join(3)
    assert not thread.is_alive() and results and not service.ssh_operation()['connected']


def test_real_session_ssh_discovery_persistent_session_and_sftp(board, tmp_path):
    from tests.session_client import SessionClient
    with SessionClient(tmp_path) as client:
        names = client.tools()
        assert {'linux_tool', 'ssh_connect', 'ssh_operation', 'ssh_disconnect'} <= names
        guide = client.guide('linux')
        assert 'known_hosts' in str(guide)
        result = client.call('ssh_connect', {'connection': board.connection})
        assert result['ok'] and result['data']['connected']
        result = client.call('ssh_operation', {'operation': 'exec', 'parameters': {'command': 'ok'}})
        assert result['ok'] and result['data']['stdout'] == 'READY\n', result
        result = client.call('ssh_operation', {'operation': 'list', 'parameters': {'path': '/'}})
        assert result['ok'] and 'entries' in result['data']
        result = client.call('ssh_disconnect', {})
        assert result['ok'] and (not result['data']['connected'])


def test_gui_linux_connect_terminal_files_and_password_never_saved(qtbot, board, tmp_path):
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.toolbox.open_tool('linux')
    page = win.linux_page
    for key, value in board.connection.items():
        widget = page.values[key]
        widget.setValue(value) if key in ('port', 'timeout') else widget.setText(str(value))
    page.password.setText('not-persisted')
    assert 'not-persisted' not in json.dumps(page.settings())
    page.password.clear()
    page.connect_ssh()
    qtbot.waitUntil(lambda: page.session is not None, timeout=10000)
    assert page.active and win._workspace_busy()
    page.command.command.setPlainText('ok')
    page.command.run()
    qtbot.waitUntil(lambda: not page.command.active)
    assert 'READY' in page.command.output.toPlainText()
    local = tmp_path / 'gui.bin'
    local.write_bytes(b'gui-upload')
    page.files.local.setText(str(local))
    page.files.remote.setText('/gui.bin')
    page.files.upload()
    qtbot.waitUntil(lambda: not page.files.active)
    assert (board.root / 'gui.bin').read_bytes() == b'gui-upload'
    page.files.deployment_task()
    generated = json.loads(win.automation_page.editor.toPlainText())
    assert generated['steps'][0]['type'] == 'linux' and len(generated['steps'][0]['params']['operations']) == 2
    page.terminal.open_terminal()
    qtbot.waitUntil(lambda: 'BOARD$' in page.terminal.widget.model.text())
    page.terminal.send(b'hello\r')
    qtbot.waitUntil(lambda: b'hello\r' in board.keystrokes)
    page.disconnect()
    qtbot.waitUntil(lambda: not page.active)
    assert not page.password.text()
    win.close()


def test_gui_slow_ssh_connection_keeps_event_loop_responsive(qtbot, monkeypatch):
    from aibox.ui.main_window import MainWindow
    import aibox.ui.linux_workbench as module
    entered = threading.Event()
    def slow(*args, **kwargs):
        entered.set()
        args[2].wait(3)
        raise ValueError('cancelled')
    monkeypatch.setattr(module, 'SSHSession', slow)
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.linux_page
    page.connect_ssh()
    qtbot.waitUntil(entered.is_set)
    heartbeat = []
    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, lambda: heartbeat.append(True))
    qtbot.waitUntil(lambda: bool(heartbeat))
    page.disconnect()
    qtbot.waitUntil(lambda: not page.active)
    win.close()


def test_linux_paths_profiles_and_device_task_bindings(tmp_path):
    from aibox.core.workspace import Project, resolve_settings_paths, _paths
    from aibox.core.device_profiles import DeviceProfiles
    root = tmp_path / 'original'
    root.mkdir()
    (root / 'id_ed25519').write_text('resource path check only')
    connection = dict(host='board.local', username='root', port=22, key_filename='id_ed25519', host_fingerprint='SHA256:'+'A'*43)
    document = dict(version=1, name='bound Linux', steps=[dict(id='remote', type='linux', params=dict(
        connection=dict(host='@device.ssh_host',port='@device.ssh_port',username='@device.ssh_user',
                        key_filename='@device.ssh_key',host_fingerprint='@device.ssh_fingerprint'),
        operations=[dict(operation='exec',parameters=dict(command='uname -a'))]))])
    settings = dict(linux=dict(connection=connection, local_file='app.bin', remote_file='/tmp/app.bin'),
                    automation=dict(document=json.dumps(document)))
    resolved = resolve_settings_paths(settings, root)
    restored = resolve_settings_paths(_paths(resolved, tmp_path/'export', True), tmp_path/'export')
    assert restored['linux']['connection']['key_filename'] == str(root/'id_ed25519')
    assert restored['linux']['remote_file'] == '/tmp/app.bin'
    project = Project.create(root/'board.aibox.json', 'Linux', {})
    profiles = DeviceProfiles(project)
    profiles.save('Linux board', settings, profile_id='linux')
    assert profiles.check('linux')['ok']
    task = profiles.task('linux')['document']
    c = task['steps'][0]['params']['connection']
    assert c['host'] == 'board.local' and c['port'] == 22 and c['key_filename'] == str(root/'id_ed25519')


def test_linux_only_gui_task_keeps_serial_reader(qtbot, board, tmp_path):
    from aibox.ui.main_window import MainWindow
    from aibox.core.log_writer import LogWriter
    from tests.test_main_window import FastFakeSerial
    port = FastFakeSerial()
    writer = LogWriter(tmp_path/'logs')
    win = MainWindow(open_port_fn=lambda *a,**k:port, writer=writer)
    qtbot.addWidget(win)
    win.handle_open()
    reader = win._reader
    doc = dict(version=1, name='Linux only', steps=[dict(id='ssh',type='linux',params=dict(
        connection=board.connection, operations=[dict(operation='exec',parameters=dict(command='ok'))]))])
    win.automation_page.editor.setPlainText(json.dumps(doc))
    win.automation_page.run()
    qtbot.waitUntil(lambda: not win.automation_page.active,timeout=10000)
    assert win.automation_page.last_report and win._reader is reader and port.is_open
    win.close()
    writer.close()
