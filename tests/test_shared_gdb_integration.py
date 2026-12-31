"""MainWindow → authenticated CLI worker → simulated GDB/MI, across real process boundaries."""
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

import pytest
from PySide6.QtWidgets import QMessageBox

from aibox.cli.session import _record, request
from aibox.core.process_tools import process_options
from aibox.core.workspace import MemoryStore
from aibox.ui.main_window import MainWindow
from tests.test_gdb_bridge import fake_mi
from tests.test_stm32_tools import arm_elf


# Pytest's monkeypatch does not propagate into a fresh interpreter. Replace only
# the MI launcher there, before starting the normal authenticated session worker.
WORKER = """
import subprocess, sys
from aibox.cli.session import worker
from aibox.core import gdb_bridge
from aibox.core.process_tools import process_options
def simulate(tool):
    return subprocess.Popen([sys.executable, sys.argv[2]], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **process_options())
gdb_bridge.launch_gdb = simulate
raise SystemExit(worker(sys.argv[1]))
"""


@pytest.fixture
def worker_key(qtbot, monkeypatch, tmp_path, fake_mi):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('PYTHONUTF8', '1')
    key = uuid.uuid4().hex
    record = _record(key)
    record.parent.mkdir(parents=True, exist_ok=True)
    script = tmp_path / 'fake_mi.py'
    assert script.is_file()
    proc = subprocess.Popen([sys.executable, '-c', WORKER, key, str(script)], stdin=subprocess.PIPE,
                            cwd=Path(__file__).resolve().parents[1], **process_options())
    try:
        with proc.stdin:
            proc.stdin.write(json.dumps(dict(log_dir=str(tmp_path / 'session'))).encode())
        qtbot.waitUntil(lambda: record.is_file() or proc.poll() is not None, timeout=20000)
        assert proc.poll() is None and proc.pid != os.getpid()
        monkeypatch.chdir(tmp_path)
        yield key
    finally:
        try:
            if proc.poll() is None and record.exists():
                assert request(key, dict(stop=True), timeout=10)['ok']
                assert proc.wait(timeout=10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


def test_window_and_cli_share_exact_gdb_generation(qtbot, worker_key, arm_elf, monkeypatch):
    def call(name, **params):
        result = request(worker_key, dict(operation=name, params=params), timeout=15)
        assert result['ok'], result
        return result['data']

    config = dict(elf=str(arm_elf), gdb=sys.executable, host='simulated.invalid', port=3333)
    assert call('gdb_connect', **config)['connected']
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    win.show()
    page, panel = win.shared_connections, win.stm32_page.gdb

    def bind():
        win.toolbox.open_tool('connections')
        qtbot.waitUntil(lambda: not page.reader.active, timeout=10000)
        index = page.sessions.findData(worker_key)
        assert index >= 1
        page.sessions.setCurrentIndex(index)
        qtbot.waitUntil(lambda: not page.reader.active, timeout=10000)
        assert page.bind_buttons['gdb'].isEnabled(), page.feedback.text()
        page.bind_buttons['gdb'].click()
        qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
        assert panel.shared_link is page.links['gdb'], page.feedback.text()
        page.open_buttons['gdb'].click()
        assert win.stm32_page.tabs.currentWidget() is panel
        assert panel.status()['elf'] == str(arm_elf)
        assert panel.status()['connected'] and not panel.connect_button.isEnabled()
        assert call('connections')['gdb']['views'] == 1
        return panel.shared_link

    def operate(operation):
        panel.operation_buttons[operation].click()
        qtbot.waitUntil(lambda: not panel.shared_busy, timeout=10000)
        assert panel.last_result is not None, panel.output.toPlainText()
        return panel.last_result

    try:
        original = bind()
        assert operate('status')['host'] == config['host']
        assert operate('registers')['registers'][1] == dict(name='pc', number='1', value='0x08000001')
        operate('continue')
        assert call('gdb_operation', operation='wait_stop')['stop_reason'] == 'breakpoint-hit'
        assert sum(item.get('message') == 'running' and item['type'] == 'notify'
                   for item in call('gdb_operation', operation='events')['events']) == 1

        watch = panel.watch
        panel.debug_tabs.setCurrentWidget(watch)
        watch.expression.setText('counter')
        watch.add_button.click()
        qtbot.waitUntil(lambda: watch.table.item(0, 1).text() == '7' and not panel.shared_busy,
                        timeout=10000)
        watch.quick_buttons['1'].click()
        qtbot.waitUntil(lambda: watch.table.item(0, 3).text() == '已回读' and not panel.shared_busy,
                        timeout=10000)
        read = call('gdb_operation', operation='watch_read', parameters={'expressions': ['counter']})
        assert read['variables'][0]['value'] == '1'
        written = call('gdb_operation', operation='watch_write', parameters={
            'expression': 'counter', 'value': '42', 'expected_value': '1',
            'stop_id': read['status']['stop_id'],
        })
        assert written['confirmed'] and written['value'] == '42'
        watch.quick_buttons['0'].click()
        qtbot.waitUntil(lambda: '值已变化' in watch.feedback.text(), timeout=10000)
        assert call('gdb_operation', operation='evaluate', parameters={'expression': 'counter'})['value'] == '42'
        panel.debug_tabs.setCurrentWidget(panel.results)

        assert worker_key not in json.dumps(win._collect_settings())
        panel.detach_button.click()
        qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
        state = call('connections')['gdb']
        assert state['connected'] and state['connection_id'] == original.connection_id and state['views'] == 0
        assert panel.session is None and not page.links
        bound = bind()
        assert bound.connection_id == original.connection_id

        # Reopening the very same endpoint must leave the previous window pinned and inactive.
        call('gdb_disconnect')
        call('gdb_connect', **config)
        replacement = call('connections')['gdb']
        assert replacement['connection_id'] != bound.connection_id
        page.check_links()
        qtbot.waitUntil(lambda: not bound.status()['connected'] and not page.polls['gdb'].active, timeout=10000)
        assert panel.shared_link is bound and not panel.operation_buttons['continue'].isEnabled()
        panel.perform('continue')
        assert not panel.shared_busy and not panel.disconnect_button.isEnabled()
        assert not any(item.get('message') == 'running' for item in call('gdb_operation', operation='events')['events'])
        panel.detach_button.click()
        qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
        assert bind().connection_id == replacement['connection_id']

        monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.No)
        panel.disconnect_button.click()
        assert call('gdb_operation')['connected']
        monkeypatch.setattr(QMessageBox, 'question', lambda *args: QMessageBox.Yes)
        panel.disconnect_button.click()
        qtbot.waitUntil(lambda: not page.action.active, timeout=10000)
        assert not call('gdb_operation')['connected']
        assert not page.links and panel.session is None and panel.connect_button.isEnabled()

        call('gdb_connect', **config)
        closing = bind()
        win.close()
        qtbot.waitUntil(lambda: call('connections')['gdb']['views'] == 0, timeout=10000)
        state = call('connections')['gdb']
        assert state['connected'] and state['connection_id'] == closing.connection_id
        assert call('gdb_operation', operation='evaluate', parameters={'expression': 'counter'})['value'] == '7'
    finally:
        win.close()
