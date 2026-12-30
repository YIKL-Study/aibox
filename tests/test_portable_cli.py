"""Console entry and portable launch must work without a GUI or system Python fallback."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from aibox import __version__
from aibox.cli.__main__ import main
from aibox.core.runtime_info import read_install, write_install

ROOT = Path(__file__).resolve().parents[1]


def test_console_entry_outputs_utf8_and_exit_status_without_gui(tmp_path):
    env = dict(os.environ, APPDATA=str(tmp_path), PYTHONIOENCODING='ascii', QT_QPA_PLATFORM='invalid-platform')
    entry = [sys.executable, str(ROOT / 'cli_launch.py')]
    version = subprocess.run(entry + ['--version'], env=env, capture_output=True, timeout=20)
    assert version.returncode == 0 and version.stdout.decode('utf-8').strip() == 'aibox-cli ' + __version__
    invalid = subprocess.run(entry + ['not-a-command'], env=env, capture_output=True, timeout=20)
    assert invalid.returncode == 2 and invalid.stderr and not invalid.stdout
    task = tmp_path / '任务.json'
    task.write_text(json.dumps(dict(version=1, name='中文任务', steps=[dict(id='m', type='mark', params=dict(text='中文证据'))]), ensure_ascii=False), encoding='utf-8')
    result = subprocess.run(entry + ['task', 'run', str(task), '--log-dir', str(tmp_path / 'logs')],
                            env=env, capture_output=True, timeout=20)
    data = json.loads(result.stdout.decode('utf-8'))
    assert result.returncode == 0 and data['status'] == 'passed'
    assert data['name'] == '中文任务' and data['steps'][0]['result']['text'] == '中文证据'


@pytest.mark.parametrize('entry', ['launch.py', 'cli_launch.py'])
def test_dns_worker_dispatch_never_initializes_gui(tmp_path, entry):
    response = tmp_path / 'response.json'
    request = tmp_path / 'request.json'
    request.write_text(json.dumps(dict(host='localhost', port=0, response=str(response))), encoding='utf-8')
    result = subprocess.run([sys.executable, str(ROOT / entry), '--aibox-dns-worker', str(request)],
                            env=dict(os.environ, QT_QPA_PLATFORM='invalid-platform'), capture_output=True, timeout=20)
    assert result.returncode == 0 and json.loads(response.read_text(encoding='utf-8'))['ok']


def test_install_registration_refreshes_portable_cli_path(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    write_install('old/aibox', 'old/logs', cli_path='old/aibox-cli')
    assert read_install()['cli_path'] == 'old/aibox-cli'
    write_install('new/aibox', 'new/logs', cli_path='new/aibox-cli')
    assert read_install()['cli_path'] == 'new/aibox-cli'
    write_install('legacy/aibox')
    assert 'cli_path' not in read_install()


def test_frozen_launch_uses_sibling_gui_before_old_registration(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    suffix = '.exe' if os.name == 'nt' else ''
    gui, cli = tmp_path / ('aibox' + suffix), tmp_path / ('aibox-cli' + suffix)
    gui.write_bytes(b'gui');cli.write_bytes(b'cli')
    old = tmp_path / 'old-gui';old.write_bytes(b'old')
    write_install(old)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(cli))
    spawned = []
    monkeypatch.setattr('subprocess.Popen', lambda argv, **kwargs: spawned.append(argv))
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime', lambda: [{'pid': 123}] if spawned else [])
    assert main(['launch']) == 0 and spawned == [[str(gui)]]
    assert json.loads(capsys.readouterr().out)['already_running'] is False


def test_frozen_launch_without_gui_does_not_execute_itself_as_python(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(tmp_path / 'aibox-cli'))
    monkeypatch.setattr('aibox.core.runtime_info.list_runtime', lambda: [])
    def unexpected(*args, **kwargs):raise AssertionError('must not spawn a frozen CLI with -m')
    monkeypatch.setattr('subprocess.Popen', unexpected)
    assert main(['launch']) == 1 and '_internal' in capsys.readouterr().err
