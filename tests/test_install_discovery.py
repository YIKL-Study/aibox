"""Pre-GUI discovery must work without PATH and must respect other copies."""
import json
from pathlib import Path
import sys

import pytest

from aibox import entrypoint
from aibox.core.runtime_info import read_install, write_install


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'profile'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    app = tmp_path / '自定义 安装目录'
    app.mkdir()
    for filename in ('aibox-cli.exe', 'aibox.exe', 'installed.flag'):
        (app / filename).touch()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(app / 'aibox-cli.exe'))
    return app


def worker(action):
    return entrypoint.main(['--aibox-install-record', action], cli=True)


def test_install_reinstall_and_uninstall_before_gui_launch(installed, tmp_path):
    assert worker('register') == 0
    record = read_install()
    assert Path(record['exe_path']) == installed / 'aibox.exe'
    assert Path(record['cli_path']) == installed / 'aibox-cli.exe'
    assert Path(record['last_log_dir']) == tmp_path / 'local/aibox/logs'
    cfg = tmp_path / 'profile/aibox/config.json'
    cfg.write_text('{"baud": 38400}', encoding='utf-8')
    assert worker('register') == 0
    assert read_install()['cli_path'] == record['cli_path']
    assert worker('remove') == 0 and read_install() is None
    assert worker('remove') == 0
    assert json.loads(cfg.read_text(encoding='utf-8'))['baud'] == 38400


def test_uninstall_preserves_newer_registration(installed, tmp_path):
    assert worker('register') == 0
    other = tmp_path / 'other'
    write_install(other / 'aibox.exe', cli_path=other / 'aibox-cli.exe')
    assert worker('remove') == 0
    assert Path(read_install()['cli_path']) == other / 'aibox-cli.exe'


def test_registration_rejects_a_portable_directory(installed):
    (installed / 'installed.flag').unlink()
    assert worker('register') != 0
    assert read_install() is None
