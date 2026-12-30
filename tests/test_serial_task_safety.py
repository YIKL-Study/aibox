"""Exercise real GUI queueing and CLI/session dispatch, with no serial hardware."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from aibox.cli.__main__ import main
from aibox.core import runtime_info
from aibox.core.ai_bridge import AIBridgeServer
from aibox.core.automation import TaskRunner, validate_task
from aibox.core.serial_guard import SerialPermit, permitted
from aibox.core.serial_reader import SerialReader
from aibox.core.tool_service import ToolService
from tests.test_ai_bridge import Wire, _build_closed


def task(params, **extra):
    return dict(version=1, name='serial safety', steps=[
        dict(id='request', type='serial', params=params),
        dict(id='next', type='mark', params=dict(text='next')),
    ], **extra)


@pytest.fixture
def gui(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    runtime_info.write_runtime(tmp_path, bridge_port=32123)
    win, port, writer = _build_closed(qtbot, tmp_path)
    win.port_box.setCurrentText('COM9')
    win.baud_box.setCurrentText('9600')
    opened = []

    def open_mock(name, baud, **kwargs):
        opened.append((name, baud))
        return port

    win._open_port_fn = open_mock
    server = AIBridgeServer(win._bridge_handle)

    class Client(Wire):
        def sendall(self, message):
            conn = Wire(message)
            server._serve_one(conn)
            self.message = conn.message

    def connect(addr, timeout):
        assert addr == ('127.0.0.1', 32123)
        return Client()

    monkeypatch.setattr('aibox.core.ai_bridge.socket.create_connection', connect)
    monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **kw: pytest.fail('unexpected direct open'))
    service = ToolService(tmp_path / 'jobs')
    try:
        yield win, port, opened, service
    finally:
        win.shutdown()
        service.close()
        writer.close()
        server.stop()


@pytest.mark.parametrize('mode', ['cancel', 'deadline'])
def test_queued_task_must_not_write_after_cancellation(gui, qtbot, mode):
    win, port, opened, service = gui
    win.handle_open()
    entered, release = threading.Event(), threading.Event()
    write = port.write

    def hold_first(data):
        if data == b'PREVIOUS':
            entered.set()
            release.wait(2)
        return write(data)

    port.write = hold_first
    previous = win._tx_queue.submit(lambda: win._sender.send_bytes(b'PREVIOUS'))
    try:
        assert entered.wait(.5)
        doc = task(dict(port='COM9', text='MUST NOT WRITE'), timeout_s=1 if mode == 'deadline' else 10)
        key = service.start_task(doc)['job_id']
        qtbot.waitUntil(lambda: win._tx_queue.pending == 2, timeout=700)
        if mode == 'cancel':
            service.cancel_job(key)
        else:
            assert service._jobs[key]['runner'].cancel_event.wait(1.4)
        assert not port.written
    finally:
        release.set()
    assert previous.result(timeout=1) == len(b'PREVIOUS')
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive(), timeout=2000)
    job = service.job_status(key)
    assert job['state'] == ('cancelled' if mode == 'cancel' else 'failed')
    assert len(job['result']['steps']) == 1
    assert port.written == [b'PREVIOUS']
    assert win._tx_queue.submit(lambda: win._sender.send_bytes(b'AFTER')).result(timeout=1) == 5
    assert port.written == [b'PREVIOUS', b'AFTER']
    assert win._rx_capture is None


def test_cancel_interrupts_bridge_expect_and_reports_already_written_bytes(gui, qtbot):
    win, port, _, service = gui
    win.handle_open()
    doc = task(dict(port='COM9', text='AT', expect='OK', timeout=3))
    key = service.start_task(doc)['job_id']
    qtbot.waitUntil(lambda: bool(port.written) and win._tx_queue.pending == 0)
    win._on_data(b'PARTIAL')
    time.sleep(.06)
    service.cancel_job(key)
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive(), timeout=900)
    job = service.job_status(key)
    step, = job['result']['steps']
    assert job['state'] == 'cancelled' and '取消' in step['error']
    assert step['result']['sent_bytes'] == 2
    assert step['result']['reply_text'] == 'PARTIAL'
    assert win._rx_capture is None and port.written == [b'AT']


def test_cancel_after_dispatch_but_before_driver_write(gui, qtbot):
    win, port, _, service = gui
    win.handle_open()
    with win._sender._write_lock:
        key = service.start_task(task(dict(port='COM9', text='BLOCKED', expect='OK')))['job_id']
        qtbot.waitUntil(lambda: win._tx_queue._current is not None)
        service.cancel_job(key)
        assert not list(runtime_info._runtime_dir().glob('.serial-*'))
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive())
    step, = service.job_status(key)['result']['steps']
    assert step['status'] == 'cancelled' and step['result']['sent_bytes'] == 0
    assert not port.written and win._rx_capture is None
    assert win._tx_queue.submit(lambda: win._sender.send_bytes(b'AFTER')).result(timeout=1) == 5
    assert port.written == [b'AFTER']


def test_permit_is_revocable_and_rejects_malformed_or_orphaned_requests(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    permit = SerialPermit(time.monotonic() + 20)
    try:
        assert permitted(permit.info, check_owner=True)
        for invalid in (dict(key='../arbitrary'), dict(owner=True), dict(deadline=0),
                        dict(deadline=float('nan')), dict(deadline=float('inf')), dict(deadline=10**350)):
            assert not permitted(dict(permit.info, **invalid), check_owner=True)
        monkeypatch.setattr('aibox.core.serial_guard._pid_alive', lambda pid: False)
        assert not permitted(permit.info, check_owner=True)
    finally:
        permit.close()
    permit.close()
    assert not permit.path.exists() and not permitted(permit.info)


@pytest.mark.skipif(os.name != 'nt', reason='Windows delete-on-close')
def test_windows_automatically_revokes_permit_if_worker_exits(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    script = (
        'import json, os, time; from aibox.core.serial_guard import SerialPermit; '
        'p=SerialPermit(time.monotonic()+60); print(json.dumps(p.info), flush=True); os._exit(0)'
    )
    result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, check=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
    info = json.loads(result.stdout)
    assert not permitted(info)
    assert not list(runtime_info._runtime_dir().glob('.serial-*'))


@pytest.mark.parametrize('protocol', [None, 1])
def test_legacy_gui_cannot_receive_guarded_writes_or_baud_changes(gui, qtbot, protocol):
    win, port, _, service = gui
    win.handle_open()
    path = runtime_info._runtime_path()
    record = runtime_info.read_runtime()
    record.pop('bridge_protocol')
    if protocol is not None:
        record['bridge_protocol'] = protocol
    path.write_text(json.dumps(record), encoding='utf-8')
    assert main(['send', '--port', 'COM9', '--text', 'AT', '--baud', '9600']) == 1
    key = service.start_task(task(dict(port='COM9', text='AT')))['job_id']
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive())
    job = service.job_status(key)
    assert job['state'] == 'failed' and '旧版' in job['result']['steps'][0]['error']
    assert not port.written


@pytest.mark.parametrize('requested,actual', [(115200, 115200), (None, 9600)])
def test_send_idle_uses_explicit_baud_or_current_config(gui, capsys, requested, actual):
    win, port, opened, _ = gui
    args = ['send', '--port', 'COM9', '--text', 'AT']
    if requested is not None:
        args += ['--baud', str(requested)]
    assert main(args) == 0
    assert opened == [('COM9', actual)] and port.written == [b'AT']
    assert int(json.loads(capsys.readouterr().out)['baud']) == actual


def test_bridge_verifies_active_framing_and_exact_line(gui, qtbot):
    win, port, opened, service = gui
    win.databits_box.setCurrentText('7')
    win.parity_box.setCurrentText('Even')
    win.handle_open()
    win.parity_box.setCurrentText('None')
    options = dict(port='COM9', text='AT', ending='lf', baud=9600, match='line',
                   serial_params=dict(databits='7', parity='None'), expect='OK', timeout=.3)
    key = service.start_task(task(options))['job_id']
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive())
    assert service.job_status(key)['state'] == 'failed'
    assert '帧参数' in service.job_status(key)['result']['steps'][0]['error']
    assert not port.written
    options['serial_params']['parity'] = 'Even'
    key = service.start_task(task(options))['job_id']
    qtbot.waitUntil(lambda: bool(port.written))
    assert port.written == [b'AT\n']
    port._chunks.append(b'NOT OK\r\n')
    qtbot.waitUntil(lambda: not service._jobs[key]['thread'].is_alive())
    assert service.job_status(key)['state'] == 'failed'


def test_open_connection_uses_real_baud_and_refuses_conflicts(gui, capsys):
    win, port, opened, service = gui
    win.handle_open()
    win.baud_box.setCurrentText('115200')
    assert main(['ctrl', 'status']) == 0
    assert int(json.loads(capsys.readouterr().out)['baud']) == 9600
    for args in (['ctrl', 'open'], ['send', '--text', 'AT']):
        assert main(args + ['--port', 'COM9', '--baud', '115200']) == 1
        assert '波特率' in json.loads(capsys.readouterr().out)['error']
    key = service.start_task(task(dict(port='COM9', text='AT', baud=115200)))['job_id']
    service._jobs[key]['thread'].join(2)
    status = service.job_status(key)
    assert status['state'] == 'failed' and '波特率' in status['result']['steps'][0]['error']
    assert opened == [('COM9', 9600)] and not port.written
    assert main(['send', '--text', 'OK', '--port', 'COM9', '--baud', '9600']) == 0
    assert port.written == [b'OK']


@pytest.mark.parametrize('args', [['ctrl', 'open'], ['send', '--text', 'AT']])
def test_invalid_baud_never_opens_port(gui, args):
    _, port, opened, _ = gui
    assert main(args + ['--port', 'COM9', '--baud', '0']) == 1
    assert not opened and not port.written


@pytest.mark.parametrize('invalid', [
    dict(hex='zz'), dict(text='A', hex='41'), dict(text=1), dict(hex=1),
    dict(port=' '), dict(baud=0), dict(baud=True), dict(baud='115200'),
    dict(crlf='false'), dict(checksum='bad'), dict(text=''), dict(hex=''),
    dict(text='x' * (1024 * 1024), crlf=True),
    dict(timeout=True), dict(timeout=float('nan')), dict(capture_s=-1),
    dict(timeout=.5, capture_s=1), dict(expect='\ud800'),
], ids=['hex', 'both', 'text_type', 'hex_type', 'port', 'zero', 'boolean',
        'baud_type', 'crlf', 'checksum', 'empty_text', 'empty_hex', 'too_large',
        'timeout_type', 'timeout_nan', 'negative_capture', 'over_capture', 'bad_utf8_expect'])
def test_preflight_rejects_invalid_later_step_before_first_io(tmp_path, invalid):
    params = dict(port='COM9', text='AT')
    if 'hex' in invalid:
        params.pop('text')
    params.update(invalid)
    doc = task(params)
    doc['steps'].insert(0, dict(id='first', type='serial', params=dict(port='COM9', text='FIRST')))
    touched = []
    runner = TaskRunner(tmp_path, handlers={'serial': lambda *args: touched.append(1)})
    with pytest.raises(ValueError):
        runner.run(doc)
    assert not touched


@pytest.mark.parametrize('reference', ['first.', 'first..hex', 'first. ', 'unknown.hex'])
def test_preflight_rejects_broken_result_paths_before_first_write(tmp_path, reference):
    doc = task(dict(port='COM9', hex_from=reference))
    doc['steps'].insert(0, dict(id='first', type='serial', params=dict(port='COM9', text='FIRST')))
    touched = []
    runner = TaskRunner(tmp_path, handlers={'serial': lambda *args: touched.append(1)})
    with pytest.raises(ValueError, match='hex_from'):
        runner.run(doc)
    assert not touched


def test_preflight_preserves_passive_receive_and_device_bound_tasks():
    for params in (dict(port='COM9', capture_s=.1), dict(port='COM9', expect='READY'),
                   dict(port='@device.port', baud='@device.baud', text='AT')):
        assert validate_task(task(params))
