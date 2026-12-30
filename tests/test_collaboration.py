"""Observable local work, without coupling device success to telemetry."""
import json
import os
from pathlib import Path

import pytest

from aibox.cli.__main__ import main
from aibox.core.log_writer import LogWriter, append_line
from aibox.core.workspace import Project
from tests.session_client import SessionClient


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


def call(*args):
    try:
        return main(list(map(str, args)))
    except SystemExit as exc:
        return exc.code


def test_cli_exports_only_requested_workspace_and_opt_in_log_tail(tmp_path, capsys):
    project = Project.create(tmp_path / 'board.json', 'probe', dict(port='COM7', baud=57600))
    append_line(project.log_dir, 'RX', 'ERROR password=mySecret')
    append_line(tmp_path / 'other', 'RX', 'NEVER MIX')
    output = tmp_path / 'summary.json'
    assert call('activity', 'export', '--project', project.path, '--output', output) == 0
    data = json.loads(output.read_text(encoding='utf-8'))
    assert data['project']['name'] == 'probe' and data['device']['baud'] == 57600
    assert not data['logs'] and 'mySecret' not in str(data)
    original = output.read_bytes()
    assert call('activity', 'export', '--project', project.path, '--output', output) == 1
    assert output.read_bytes() == original
    output = tmp_path / 'with logs.json'
    assert call('activity', 'export', '--project', project.path, '--output', output, '--include-logs') == 0
    text = output.read_text(encoding='utf-8')
    assert 'ERROR' in text and 'mySecret' not in text and 'NEVER MIX' not in text
    assert json.loads(text)['alerts']


def test_execution_history_never_persists_cli_payloads_or_session_auth(tmp_path, capsys):
    assert call('send', '--pid', 0, '--port', 'SIM', '--text', 'HIDDEN_VALUE') == 1
    capsys.readouterr()
    assert call('activity', 'list') == 0
    data = json.loads(capsys.readouterr().out)
    row, = data['events']
    assert row['source'] == 'cli' and row['operation'] == 'send' and row['state'] == 'failed'
    assert row['elapsed_ms'] >= 0 and row['pid'] == os.getpid()
    assert 'HIDDEN_VALUE' not in str(data)
    assert all(b'HIDDEN_VALUE' not in file.read_bytes() for file in (tmp_path / 'aibox').rglob('*') if file.is_file())


def test_one_shot_task_emits_completed_step_counts_and_report(tmp_path, capsys):
    task = tmp_path / 'task.json'
    task.write_text(json.dumps(dict(version=1, name='one', steps=[
        dict(id='start', type='mark', params=dict(text='private data')),
        dict(id='check', type='assert', params=dict(source='start.text', op='eq', value='other'))])))
    assert call('task', 'run', task, '--log-dir', tmp_path / 'logs') == 1
    capsys.readouterr()
    assert call('activity', 'list') == 0
    row, = json.loads(capsys.readouterr().out)['events']
    assert row['state'] == 'failed' and row['step'] == 'check'
    assert row['completed'] == 1 and row['total'] == 2
    assert Path(row['report']).is_file() and 'private data' not in str(row)


def test_live_session_gui_progress_cancel_and_history(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    writer = LogWriter(tmp_path / 'gui')
    win = MainWindow(writer=writer)
    qtbot.addWidget(win)
    try:
        assert hasattr(win.toolbox, 'collaboration')
        panel = win.toolbox.collaboration
        with SessionClient(tmp_path) as client:
            assert client.call('task_validate', {'document': {'invalid': 'NEVER LOG'}})['ok'] is False
            job = client.call('task_start', dict(document=dict(version=1, name='demo', steps=[
                dict(id='one', type='mark', params={'text': 'SECRET_MARK'}),
                dict(id='two', type='wait', params={'seconds': 45})])))['data']
            panel.refresh()
            qtbot.waitUntil(lambda: any(e.get('step') == 'two' for e in panel.events), timeout=8000)
            assert len(panel.sessions) == 1 and 'auth' not in str(panel.sessions)
            row = next(i for i, e in enumerate(panel.events) if e.get('job_id') == job['job_id'])
            panel.table.selectRow(row)
            assert panel.progress.value() == 50 and panel.cancel_button.isEnabled()
            assert 'SECRET_MARK' not in str(panel.events) and 'NEVER LOG' not in str(panel.events)
            assert any(e['operation'] == 'task_validate' and e['state'] == 'failed' for e in panel.events)
            panel.cancel_button.click()
            qtbot.waitUntil(lambda: any(e.get('job_id') == job['job_id'] and e['state'] == 'cancelled'
                                        for e in panel.events), timeout=10000)
            assert not panel.cancel_button.isEnabled()
            assert client.call('job_status', {'job_id': job['job_id']})['data']['state'] == 'cancelled'
        panel.refresh()
        qtbot.waitUntil(lambda: not panel.sessions, timeout=8000)
        assert any(e.get('job_id') == job['job_id'] for e in panel.events)
    finally:
        win.close()
        writer.close()


def test_local_gui_job_and_context_use_selected_writer(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(writer=writer)
    qtbot.addWidget(win)
    try:
        assert hasattr(win.toolbox, 'collaboration')
        panel = win.toolbox.collaboration
        win.automation_page.run()
        qtbot.waitUntil(lambda: not win.automation_page.active)
        panel.refresh()
        qtbot.waitUntil(lambda: any(e['source'] == 'gui' and e['state'] == 'passed' for e in panel.events))
        writer.push('RX', 'Fault token=superSecret')
        writer.flush()
        target = tmp_path / 'dashboard.json'
        panel.export(target, include_logs=True)
        qtbot.waitUntil(target.exists, timeout=8000)
        data = json.loads(target.read_text(encoding='utf8'))
        assert data['alerts'] and 'superSecret' not in str(data)
        assert any(e['source'] == 'gui' for e in data['events'])
    finally:
        win.close()
        writer.close()


def test_history_is_bounded_and_stale_processes_are_not_active(tmp_path, monkeypatch):
    from aibox.core import collaboration as c
    monkeypatch.setattr(c, 'HISTORY_LIMIT', 3)
    first = c.Activity('cli', 'send', 'logs')
    for _ in range(6):
        c.Activity('cli', 'flash', tmp_path).finish('passed')
    assert len(c.history(limit=3)) == 3
    assert len(c.history(tmp_path, limit=3)) == 3
    assert Path(first.row['log_dir']).is_absolute()
    monkeypatch.setattr(c, '_pid_alive', lambda pid: False)
    assert c.history(limit=3)[0]['state'] == 'interrupted'
    assert c.history(limit=3)[0]['state'] == 'interrupted'


def test_corrupt_history_does_not_repeat_or_prevent_dispatch(tmp_path):
    from argparse import Namespace
    from aibox.cli.activity import track
    from aibox.core.collaboration import _database

    path = _database()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'not sqlite')
    sent = []
    assert track(Namespace(command='send', port='SIM'), lambda args: sent.append(1) or 0) == 0
    assert sent == [1]


def test_export_masks_prefixed_json_authorization_and_shortens_long_lines(tmp_path):
    from aibox.core.collaboration import export_context
    for i in range(110):
        append_line(tmp_path, 'RX', f'record {i}')
    append_line(tmp_path, 'RX', 'error {"token":"sensitive-token","password": "sensitive password"}')
    append_line(tmp_path, 'RX', 'Authorization: Basic sensitive-basic')
    append_line(tmp_path, 'RX', 'X' * 4096)
    target = tmp_path / 'scrub.json'
    export_context(target, tmp_path, include_logs=True)
    logs = json.loads(target.read_text(encoding='utf-8'))['logs']
    assert len(logs) == 100 and max(map(len, logs)) <= 1024
    assert 'sensitive' not in str(logs)
    assert 'record 0' not in str(logs)


def test_job_export_stays_with_its_parent_and_exact_job(tmp_path):
    from aibox.core.collaboration import Activity, export_context
    key = 'a' * 32
    Activity('session', 'task', tmp_path, job_id=key).finish('passed')
    append_line(tmp_path, 'RX', 'ROOT-ONLY')
    folder = tmp_path / 'jobs' / key
    folder.mkdir(parents=True)
    append_line(folder, 'RX', 'JOB-ONLY')
    out = tmp_path / 'job.json'
    export_context(out, tmp_path, include_logs=True, job_id=key)
    text = out.read_text(encoding='utf8')
    assert 'JOB-ONLY' in text and 'ROOT-ONLY' not in text
    with pytest.raises(ValueError):
        export_context(tmp_path / 'bad.json', tmp_path, job_id='../escape')
    with pytest.raises(ValueError):
        export_context(tmp_path / 'bad.json', tmp_path / 'other', job_id=key)


def test_public_device_ownership_is_scoped_and_excludes_bridge_fields(tmp_path, capsys):
    from aibox.core.runtime_info import write_runtime
    write_runtime(tmp_path, port='COM8', baud=115200, connected=True, bridge_port=12345)
    assert call('activity', 'list', '--log-dir', tmp_path) == 0
    result = json.loads(capsys.readouterr().out)
    owner, = result['devices']
    assert owner == dict(port='COM8', pid=os.getpid(), baud=115200, connected=True)
    assert call('activity', 'list', '--log-dir', tmp_path / 'other') == 0
    assert not json.loads(capsys.readouterr().out)['devices']


def test_gui_cancels_only_selected_session_when_two_are_active(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    writer = LogWriter(tmp_path / 'gui')
    win = MainWindow(writer=writer)
    qtbot.addWidget(win)
    task = dict(document=dict(version=1, name='wait', steps=[
        dict(id='waiting', type='wait', params={'seconds': 50})]))
    try:
        with SessionClient(tmp_path) as first, SessionClient(tmp_path) as second:
            one = first.call('task_start', task)['data']['job_id']
            two = second.call('task_start', task)['data']['job_id']
            panel = win.toolbox.collaboration
            panel.refresh()
            qtbot.waitUntil(lambda: len(panel.sessions) == 2, timeout=8000)
            index = next(i for i, event in enumerate(panel.events) if event.get('job_id') == one)
            panel.table.selectRow(index)
            panel.cancel_button.click()
            qtbot.waitUntil(lambda: any(e.get('job_id') == one and e['state'] == 'cancelled'
                                        for e in panel.events), timeout=8000)
            assert panel.selected()['job_id'] == one and not panel.cancel_button.isEnabled()
            assert second.call('job_status', dict(job_id=two))['data']['state'] == 'running'
    finally:
        win.close()
        writer.close()
