import json
import subprocess
import sys
import threading
from pathlib import Path
import pytest
from aibox.core.esp import build_commands, validate_files, run_esp


def test_esp_command_validation_and_sector_overlap(tmp_path):
    a, b = tmp_path / 'a.bin', tmp_path / 'b.bin'
    a.write_bytes(b'A' * 16); b.write_bytes(b'B' * 16)
    with pytest.raises(ValueError, match='扇区'):
        validate_files([(0, a), (16, b)])
    commands = build_commands('flash', 'TEST', [(0, a), (4096, b)])
    assert len(commands) == 2
    assert 'write_flash' in commands[0] and 'verify_flash' in commands[1]
    assert str(a) in commands[0]
    assert build_commands('erase', 'TEST')[0][-1] == 'erase_flash'
    with pytest.raises(ValueError):
        validate_files([(2, a)])
    with pytest.raises(ValueError):
        validate_files([(0, a)], limit=8)


def test_worker_process_version_and_output_file(tmp_path):
    request, log = tmp_path / 'request.json', tmp_path / 'worker.log'
    request.write_text(json.dumps(dict(commands=[['version']], log=str(log))))
    result = subprocess.run([sys.executable, '-m', 'aibox.core.esp_worker', str(request)], timeout=15)
    assert result.returncode == 0
    assert '4.' in log.read_text()


def test_runner_cancel_and_detect(tmp_path):
    states = []
    class Process:
        def __init__(self, args, **kwargs):
            request = json.loads(Path(args[-1]).read_text())
            Path(request['log']).write_text('Detected flash size: 4MB\n')
            self.code = None if cancel.is_set() else 0
            self.terminated = False; states.append(self)
        def poll(self): return self.code
        def terminate(self): self.terminated = True; self.code = -1
        def wait(self, timeout): return self.code
        def kill(self): self.code = -9
    cancel = threading.Event()
    result = run_esp('detect', 'TEST', launcher=Process, cancel=cancel)
    assert result['detected_flash_bytes'] == 4 * 1024 ** 2
    cancel.set()
    with pytest.raises(ValueError, match='取消'):
        run_esp('detect', 'TEST', launcher=Process, cancel=cancel)
    assert states[-1].terminated


def test_esp_gui_releases_and_restores_serial(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    created = []
    def port(*args, **kwargs):
        value = FastFakeSerial(); created.append(value); return value
    win = MainWindow(open_port_fn=port)
    qtbot.addWidget(win)
    win.handle_open()
    page = win.esp_page; page.port.setCurrentText('TEST')
    started, release = threading.Event(), threading.Event()
    def runner(action, **kwargs):
        started.set(); release.wait(3)
        return dict(ok=True, action=action)
    page.runner = runner
    page.run('detect')
    qtbot.waitUntil(started.is_set)
    assert win._reader is None and not created[0].is_open
    assert not win.open_btn.isEnabled()
    assert not win._bridge_handle({'cmd': 'send', 'text': 'AT'})['ok']
    assert not win.create_project(tmp_path / 'blocked.json')
    release.set()
    qtbot.waitUntil(lambda: not page.active)
    assert len(created) == 2 and win._reader is not None
    assert not win._timer_active
    win.close()
