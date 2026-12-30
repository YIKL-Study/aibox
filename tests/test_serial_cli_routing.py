"""CLI serial commands must never guess a window or claim an unconfirmed reply."""
import json
import os
import time
from pathlib import Path

import pytest

from aibox.cli.__main__ import main
from aibox.core import ai_bridge, runtime_info
from aibox.core.automation import TaskRunner, validate_task
from aibox.core.serial_reader import SerialReader
from aibox.core.tool_service import ToolService
from tests.test_cli_send_mark import FakePort


def window(pid, port, **extra):
    return dict(pid=pid, port=port, connected=bool(port), bridge_port=30000 + pid, bridge_protocol=2) | extra


@pytest.fixture
def route(monkeypatch, tmp_path):
    windows = [window(11, 'COM3'), window(22, 'COM9')]
    calls = []
    response = dict(ok=True, expected_found=True, sent_bytes=2, reply_text='OK')

    def send(host, port, request, timeout=10):
        calls.append((port, request, timeout))
        return response.copy()

    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setattr(runtime_info, 'list_runtime', lambda: windows)
    monkeypatch.setattr(ai_bridge, 'send_via_bridge', send)
    monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **k: pytest.fail('unexpected direct serial'))
    return windows, calls, response


def test_send_selects_exact_owner_and_waits_for_requested_reply(route, capsys):
    windows, calls, _ = route
    assert main(['send', '--port', 'COM9', '--text', 'AT', '--expect', 'OK', '--timeout', '20']) == 0
    assert json.loads(capsys.readouterr().out)['ok']
    assert len(calls) == 1 and calls[0][0] == windows[1]['bridge_port']
    assert calls[0][1]['target_pid'] == 22 and calls[0][2] > 20


@pytest.mark.parametrize('action', [['ctrl', 'open'], ['send', '--text', 'AT']])
@pytest.mark.parametrize('confirmed', [None, 9600])
def test_explicit_baud_requires_matching_confirmation(route, capsys, action, confirmed):
    _, calls, reply = route
    if confirmed is not None:
        reply['baud'] = confirmed
    assert main([*action, '--port', 'COM9', '--baud', '115200']) == 1
    assert len(calls) == 1 and int(calls[0][1]['baud']) == 115200
    outcome = json.loads(capsys.readouterr().out)
    assert not outcome['ok'] and '波特率' in outcome['error']


@pytest.mark.parametrize('args', [
    ['ctrl', 'open'], ['ctrl', 'close'], ['ctrl', 'status'],
    ['send', '--port', 'COM8', '--text', 'AT'],
])
def test_ambiguous_commands_request_a_pid_without_contacting_any_window(route, capsys, args):
    _, calls, _ = route
    assert main(args) == 1
    result = capsys.readouterr()
    assert '--pid' in result.err and not calls


@pytest.mark.parametrize('args', [
    ['ctrl', 'status'], ['ctrl', 'close'], ['ctrl', 'open', '--port', 'COM9'],
    ['send', '--port', 'COM9', '--text', 'AT'],
])
def test_explicit_pid_controls_only_the_selected_window(route, args):
    _, calls, _ = route
    assert main([*args, '--pid', '22']) == 0
    assert len(calls) == 1 and calls[0][0] == 30022 and calls[0][1]['target_pid'] == 22


@pytest.mark.parametrize('args', [
    ['ctrl', 'open', '--pid', '11', '--port', 'COM9'],
    ['ctrl', 'close', '--pid', '99'],
    ['send', '--port', 'COM9', '--text', 'AT', '--pid', '11'],
    ['send', '--port', 'COM9', '--text', 'AT', '--pid', '99'],
])
def test_wrong_pid_or_port_does_not_retarget(route, args):
    _, calls, _ = route
    assert main(args) == 1
    assert not calls


@pytest.mark.parametrize('problem', ['duplicate', 'no_bridge', 'closing', 'pid_gone'])
def test_missing_or_ambiguous_owner_never_retries(route, problem):
    windows, calls, _ = route
    args = ['send', '--port', 'COM9', '--text', 'AT']
    if problem == 'duplicate':
        windows.append(window(33, 'COM9'))
    if problem == 'no_bridge':
        windows[1]['bridge_port'] = None
    if problem == 'closing':
        windows[1].update(connected=False, closing=True)
    if problem == 'pid_gone':
        windows.clear()
        args += ['--pid', '22']
    assert main(args) == 1
    assert not calls


def test_bridge_failure_does_not_replay_on_other_window_or_direct(route, capsys):
    _, calls, response = route
    response.update(ok=False, error='bridge lost')
    assert main(['send', '--port', 'COM9', '--text', 'AT']) == 1
    assert [port for port, _, _ in calls] == [30022]
    data = json.loads(capsys.readouterr().out)
    assert not data['ok'] and 'bridge lost' in data['error']


@pytest.mark.parametrize('reply', [dict(port='COM3'), dict(pid=11)])
@pytest.mark.parametrize('args', [
    ['ctrl', 'open', '--pid', '22', '--port', 'COM9'],
    ['send', '--pid', '22', '--port', 'COM9', '--text', 'AT', '--expect', 'OK'],
])
def test_stale_reply_with_wrong_port_or_pid_cannot_confirm_success(route, capsys, args, reply):
    _, calls, response = route
    response.update(reply)
    assert main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result['ok'] and '不一致' in result['error']
    assert len(calls) == 1


def test_invalid_bridge_port_cannot_be_used_for_control_or_send(route):
    windows, calls, _ = route
    windows[1]['bridge_port'] = 'bad'
    assert main(['ctrl', 'close', '--pid', '22']) == 1
    assert main(['send', '--port', 'COM9', '--text', 'AT']) == 1
    assert not calls


@pytest.mark.parametrize('found', [False, None, 'false', 1])
def test_bridge_requires_positive_confirmation(route, capsys, found):
    windows, calls, response = route
    windows.pop(0)
    response.update(expected_found=found, reply_text='BUSY')
    code = main(['send', '--port', 'COM9', '--text', 'AT', '--expect', 'OK'])
    result = json.loads(capsys.readouterr().out)
    assert code == 1 and result['ok'] is False and result['expected_found'] is False
    assert result['sent_bytes'] == 2 and result['reply_text'] == 'BUSY'
    assert result['error'] and len(calls) == 1


def test_direct_timeout_preserves_unmatched_reply_and_failed_status(route, monkeypatch, tmp_path, capsys):
    windows, calls, _ = route
    windows.clear()
    port = FakePort(b'BUSY')
    monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **k: port)
    code = main(['send', '--port', 'COM9', '--text', 'AT', '--expect', 'OK',
                 '--timeout', '0.05', '--log-dir', str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert code == 1 and result['ok'] is False and result['expected_found'] is False
    assert '超时' in result['error'] and result['reply_text'] == 'BUSY'
    assert port.written == [b'AT'] and not calls


def test_direct_short_write_must_not_report_a_full_tx(route, monkeypatch, tmp_path, capsys):
    windows, _, _ = route
    windows.clear()
    port = FakePort()
    partial = []
    port.write = lambda data: partial.append(data) or 1
    monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **k: port)
    assert main(['send', '--port', 'COM9', '--text', 'AT', '--log-dir', str(tmp_path)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert not data['ok'] and data['sent_bytes'] == 1 and partial == [b'AT']
    assert not list(tmp_path.glob('serial_*.log'))


def test_split_utf8_reply_matches_on_direct_and_bridge_paths(route, monkeypatch, tmp_path, capsys):
    windows, _, _ = route
    windows.clear()
    expected = '收到 OK'
    raw = ('设备' + expected + '\r\n').encode()
    chunks = [raw[:7], raw[7:-3], raw[-3:]]
    for path in ('direct', 'task', 'bridge'):
        rest = iter(chunks)
        port = FakePort()
        port.read = lambda size: next(rest, b'')
        monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **k: port)
        if path == 'direct':
            assert main(['send', '--port', 'COM9', '--text', 'AT', '--expect', expected,
                         '--timeout', '1', '--log-dir', str(tmp_path)]) == 0
            response = json.loads(capsys.readouterr().out)
            assert response['expected_found'] and response['reply_text'] == raw.decode()
        elif path == 'task':
            report = TaskRunner(tmp_path).run(task(expect=expected))
            assert report['status'] == 'passed'
            assert report['steps'][0]['result']['expected_found']
        else:
            assert ai_bridge.wait_expect(lambda seconds: next(rest, None), expected.encode(), 1) == (True, raw)


def test_explicit_port_selects_its_owner_even_for_control(route):
    windows, calls, _ = route
    assert main(['ctrl', 'status', '--port', 'COM9']) == 0
    assert main(['ctrl', 'close', '--port', 'COM9']) == 0
    assert [c[0] for c in calls] == [windows[1]['bridge_port']] * 2


def test_os_serial_aliases_route_to_the_same_window(route, tmp_path):
    windows, calls, _ = route
    if os.name == 'nt':
        alias = r'\\.\com9'
    else:
        target = tmp_path / 'ttyACM0'
        target.touch()
        link = tmp_path / 'uart'
        link.symlink_to(target)
        windows[1]['port'] = str(target)
        alias = str(link)
        assert not runtime_info.same_serial_port(str(target), str(target).lower())
    assert main(['send', '--port', alias, '--text', 'AT']) == 0
    assert [c[0] for c in calls] == [30022]


def test_slow_open_does_not_consume_reply_timeout(route, monkeypatch, tmp_path):
    windows, _, _ = route
    windows.clear()

    def slow_open(*args, **kwargs):
        time.sleep(.08)
        return FakePort(b'OK')

    monkeypatch.setattr(SerialReader, 'open_port', slow_open)
    report = TaskRunner(tmp_path).run(task(expect='OK'))
    assert report['status'] == 'passed'


def task(**extra):
    return dict(version=1, name='reply required', steps=[
        dict(id='ask', type='serial', params=dict(port='COM9', text='AT', timeout=.05, **extra)),
        dict(id='next', type='mark', params=dict(text='after serial')),
    ])


@pytest.mark.parametrize('confirm', [False, None, 'false'])
def test_session_expect_miss_stops_before_next_step_and_preserves_evidence(route, tmp_path, confirm):
    _, calls, response = route
    response.update(expected_found=confirm, reply_text='BUSY', reply_hex='42 55 53 59')
    service = ToolService(tmp_path)
    try:
        key = service.start_task(task(expect='OK'))['job_id']
        service._jobs[key]['thread'].join(3)
        job = service.job_status(key)
        assert job['state'] == 'failed'
        report = json.loads(Path(job['result']['report']).read_text(encoding='utf-8'))
        assert report['status'] == 'failed'
        step, = report['steps']
        assert step['status'] == 'failed' and step['error']
        assert step['result']['ok'] is False and step['result']['expected_found'] is False
        assert step['result']['reply_text'] == 'BUSY' and 'reply_hex' not in step['result']
        assert [c[0] for c in calls] == [30022]
    finally:
        service.close()


def test_session_without_expect_still_accepts_completed_write(route, tmp_path):
    _, calls, response = route
    response.update(expected_found=None)
    service = ToolService(tmp_path)
    try:
        key = service.start_task(task())['job_id']
        service._jobs[key]['thread'].join(3)
        assert service.job_status(key)['state'] == 'passed' and len(calls) == 1
    finally:
        service.close()


def test_direct_task_timeout_reports_received_bytes(route, tmp_path, monkeypatch):
    windows, _, _ = route
    windows.clear()
    port = FakePort(b'BUSY')
    monkeypatch.setattr(SerialReader, 'open_port', lambda *a, **k: port)
    result = TaskRunner(tmp_path).run(task(expect='OK'))
    step, = result['steps']
    assert result['status'] == 'failed' and '超时' in step['error']
    assert step['result']['reply_text'] == 'BUSY' and not step['result']['expected_found']


@pytest.mark.parametrize('expect', ['', False, 42])
def test_invalid_serial_expectation_rejected_before_start(expect):
    with pytest.raises(ValueError, match='expect'):
        validate_task(task(expect=expect))


@pytest.mark.parametrize('timeout', ['0', '-2', 'nan', 'inf'])
def test_invalid_send_timeout_never_reaches_gui(route, timeout):
    _, calls, _ = route
    assert main(['send', '--port', 'COM9', '--text', 'AT', '--expect', 'OK', '--timeout', timeout]) == 1
    assert not calls
