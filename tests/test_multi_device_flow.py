"""Bounded, declarative flow control. All real device calls use injected handlers."""
import json
from pathlib import Path
import threading
import time

import pytest

from aibox.core.automation import TaskRunner, validate_task, task_settings
from aibox.core.task_preflight import preflight


def step(key, kind='mark', **params):
    return dict(id=key, type=kind, params=params)


def task(*steps):
    return dict(version=1, name='flow', steps=list(steps), timeout_s=5)


def port(key, name, **options):
    return step(key, 'serial', port=name, **options)


def read_current(key='meter'):
    return step(key, 'debug', operation='scpi', parameters=dict(host='meter.invalid', command='MEAS:CURR?'))


def test_parallel_independent_devices_join_before_branch_and_repeat(tmp_path):
    barrier = threading.Barrier(2)
    events = []
    def uart(p, ctx):
        events.append(p['port'])
        barrier.wait(timeout=3)
        return dict(expected_found=True, reply_text='OK')
    value = iter([.3, .4, .5])
    def measure(p, ctx):
        assert len(events) == 2
        return dict(number=next(value))
    document = task(
        step('pair', 'parallel', branches=[[port('start', 'COM3', text='START')],
                                          [port('ready', 'COM4', expect='READY')]]),
        step('check', 'assert', source='pair.values.ready.expected_found', op='eq', value=True),
        step('sample', 'repeat', count=3, steps=[read_current()]),
        step('verify', 'branch', source='sample.values.meter.number', op='le', value=.5,
             then=[step('ok', text='in range')], **{'else': [step('bad', 'fail', message='over limit')]}),
        step('done', 'assert', source='verify.values.ok.text', op='eq', value='in range'))
    result = TaskRunner(tmp_path, handlers={'serial': uart, 'debug': measure}).run(document)
    assert result['status'] == 'passed', result
    assert sorted(events) == ['COM3', 'COM4']
    assert result['steps'][3]['result']['selected'] == 'then'
    assert [item['iteration'] for item in result['steps'][2]['children']] == [1, 2, 3]
    assert [item['branch'] for item in result['steps'][0]['children']] == [1, 2]
    assert json.loads(Path(result['report']).read_text('utf8')) == result


def test_explicit_failure_saves_snapshot_and_stops_without_retry(tmp_path):
    calls = []
    document = task(read_current(), step('protected', 'try', steps=[
        step('check', 'branch', source='meter.number', op='gt', value=.5,
             then=[step('abort', 'fail', message='current too high')])],
        on_error=[step('evidence', 'snapshot', limit=20)]), step('never'))
    result = TaskRunner(tmp_path, handlers={
        'debug': lambda p, c: calls.append('read') or dict(number=2.0),
        'snapshot': lambda p, c: calls.append('saved') or dict(lines=['sample'])
    }).run(document)
    assert result['status'] == 'failed' and calls == ['read', 'saved']
    failed = result['steps'][-1]
    assert failed['id'] == 'protected' and 'current too high' in failed['error']
    assert failed['children'][-1]['result']['lines'] == ['sample']
    assert failed['children'][-1]['phase'] == 'on_error'


def test_sibling_failure_cancels_waiting_driver_and_keeps_root_cause(tmp_path):
    entered = threading.Event()
    stopped = threading.Event()
    def driver(params, ctx):
        if params['port'] == 'A':
            entered.set()
            assert ctx.cancel_event.wait(3)
            stopped.set()
            ctx.check()
        assert entered.wait(1)
        raise ValueError('B refused')
    result = TaskRunner(tmp_path, handlers={'serial': driver}).run(task(
        step('pair', 'parallel', branches=[[port('a', 'A', text='a')], [port('b', 'B', text='b')]])))
    assert result['status'] == 'failed'
    assert 'B refused' in result['steps'][0]['error'] and stopped.is_set()
    assert {e['status'] for e in result['steps'][0]['children']} == {'failed', 'cancelled'}


@pytest.mark.parametrize('cancel', [True, False])
def test_cancel_and_deadline_never_dispatch_error_actions(tmp_path, cancel):
    started = threading.Barrier(3)
    calls = []
    def driver(params, ctx):
        started.wait(3)
        ctx.cancel_event.wait(3)
        ctx.check()
    runner = TaskRunner(tmp_path, handlers={'serial': driver, 'mark': lambda p, ctx: calls.append(1)})
    document = task(step('guard', 'try', steps=[
        step('pair', 'parallel', branches=[[port('a', 'A', text='a')], [port('b', 'B', text='b')]])],
        on_error=[step('never')]))
    document['timeout_s'] = 1 if not cancel else 5
    results = []
    thread = threading.Thread(target=lambda: results.append(runner.run(document)))
    thread.start()
    started.wait(3)
    if cancel:
        runner.cancel()
    thread.join(4)
    assert results[0]['status'] == ('cancelled' if cancel else 'failed')
    assert not calls and not thread.is_alive()
    if not cancel:
        assert '超时' in results[0]['steps'][0]['error']


def test_inactive_branch_and_serial_params_checked_before_first_action(tmp_path):
    calls = []
    bad = read_current()
    bad['params']['parameters']['command'] = 'NOT_A_QUERY'
    doc = task(step('first', text='go'), step('if', 'branch', source='first.text', op='eq', value='go',
               then=[step('good')], **{'else': [bad]}))
    with pytest.raises(ValueError, match='SCPI|query'):
        TaskRunner(tmp_path, handlers={'mark': lambda p,c: calls.append(1)}).run(doc)
    assert not calls
    bad['params']['parameters']['command'] = 'MEAS:CURR?'
    doc['steps'][1]['params']['else'] = [port('invalid', 'COM5', hex='GG')]
    with pytest.raises(ValueError):
        preflight(doc, tmp_path)


@pytest.mark.parametrize('invalid', [
    step('p', 'parallel', branches=[[port('x', 'A', text='A')], [port('y', 'A', text='B')]]),
    step('p', 'parallel', branches=[[read_current('x')], [read_current('y')]]),
    step('p', 'parallel', branches=[[step('x')], [step('y', 'assert', source='x.text', op='eq')]]),
    step('p', 'parallel', branches=[[step('x')], [step('x')]]),
    step('p', 'parallel', branches=[[step('x')]]),
    step('p', 'parallel', branches=[[step(f'm{i}')] for i in range(9)]),
    step('loop', 'repeat', count=True, steps=[step('item')]),
    step('loop', 'repeat', count=101, steps=[step('item')]),
    step('loop', 'repeat', count=100, steps=[step('again', 'repeat', count=100, steps=[step('item')])]),
    step('t', 'try', steps=[step('item')], on_error=[]),
    step('t', 'try', steps=[step('item')], on_error=[port('s', 'A', text='unsafe')]),
    step('if', 'branch', source='later.text', op='eq', value=1, then=[step('x')]),
    step('fail', 'fail', message=''),
    step('group', 'repeat', count=1, steps=[port('bad', '@sim', text='bad')]),
])
def test_malformed_or_ambiguous_flow_never_runs(invalid):
    with pytest.raises(ValueError):
        validate_task(task(invalid, step('later')))


def test_serial_literals_and_gui_ownership_recurse():
    from aibox.ui.automation import _device_steps
    payload = '{"temp": 1.2000}\r\n'
    doc = task(step('twice', 'repeat', count=2, steps=[port('read', 'COM9', text=payload)]))
    validate_task(doc)
    assert task_settings(doc)['steps'][0]['params']['steps'][0]['params']['text'] == payload
    assert [s['id'] for s in _device_steps(doc)] == ['read']


def test_cli_and_editor_offline_recipe(qtbot, tmp_path, capsys):
    from aibox.cli.__main__ import main
    from aibox.ui.task_designer import TaskDesigner
    from PySide6.QtWidgets import QPlainTextEdit
    src = Path(__file__).resolve().parents[1] / 'examples/tasks/flow-offline.json'
    assert main(['task', 'preflight', str(src)]) == 0
    assert json.loads(capsys.readouterr().out)['max_steps'] >= 6
    assert main(['task', 'run', str(src), '--log-dir', str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'passed'
    editor = QPlainTextEdit(src.read_text('utf8'))
    qtbot.addWidget(editor)
    design = TaskDesigner(editor)
    qtbot.addWidget(design)
    assert design.add_kind.findText('parallel') >= 0
    design.add_kind.setCurrentText('repeat')
    design.add_button.click()
    current = json.loads(editor.toPlainText())
    assert current['steps'][-1]['params']['steps']
    validate_task(current)


def test_parallel_modbus_recognises_default_tcp_transport(tmp_path):
    def bus(key, host):
        return step(key, 'modbus', host=host, unit=1, function=3, address=0, count=1)
    doc = task(step('bus', 'parallel', branches=[[bus('a', 'a.invalid')], [bus('b', 'b.invalid')]]))
    preflight(doc, tmp_path)
    doc['steps'][0]['params']['branches'][1][0]['params']['host'] = 'A.INVALID'
    with pytest.raises(ValueError, match='重复占用'):
        preflight(doc, tmp_path)


def test_multidevice_recipe_with_local_scpi_and_virtual_senders(tmp_path):
    import socket
    from aibox.core.automation import load_task
    src = Path(__file__).resolve().parents[1] / 'examples/tasks/multi-device.json'
    doc = load_task(src)
    preflight(doc, src.parent)
    arrived = threading.Event()
    sent = []
    def serial(params, ctx):
        if params['port'] == 'PORT_B':
            arrived.set()
            assert params['expect'] == 'READY' and 'text' not in params
            return dict(expected_found=True, reply_text='READY')
        assert params['port'] == 'PORT_A' and arrived.wait(2)
        sent.append(params['text'])
        return dict(sent_bytes=7)
    with socket.socket() as listener:
        listener.bind(('localhost', 0))
        listener.settimeout(4)
        listener.listen()
        options = doc['steps'][0]['params']['steps'][1]['params']['steps'][0]['params']['parameters']
        options.update(host='localhost', port=listener.getsockname()[1])
        requests = []
        def serve():
            for reply in [b'0.31\n', b'0.75\n']:
                with listener.accept()[0] as client:
                    client.settimeout(2)
                    stream = client.makefile('rb')
                    requests.append(stream.readline())
                    client.sendall(reply)
                    stream.close()
        worker = threading.Thread(target=serve)
        worker.start()
        result = TaskRunner(tmp_path, handlers={'serial': serial}).run(doc)
        worker.join(4)
    assert sent == ['START']
    assert requests == [b'MEAS:CURR?\n'] * 2
    assert result['status'] == 'failed' and '0.5 A' in result['steps'][0]['error']
    assert result['steps'][0]['children'][-1]['id'] == 'context'
    assert result['steps'][0]['children'][-1]['status'] == 'passed'
    assert not worker.is_alive()


def test_manual_invalid_edit_can_be_serialized_without_triggering_execution():
    for branches in (None, 0, [None], {}):
        draft = task(step('p', 'parallel', branches=branches))
        assert task_settings(draft)['steps'][0]['type'] == 'parallel'


def test_nested_cancellation_revokes_each_permit(tmp_path):
    entered = threading.Barrier(3)
    released = []
    class Permit:
        def __init__(self, deadline):
            self.info = dict(id=id(self))
        def close(self):
            released.append(self.info['id'])
    def driver(params, ctx):
        with ctx.bridge_permit() as permit:
            entered.wait(timeout=3)
            assert ctx.cancel_event.wait(3)
            assert permit['id'] in released
            ctx.check()
    from unittest.mock import patch
    runner = TaskRunner(tmp_path, handlers={'serial': driver})
    doc = task(step('pair', 'parallel', branches=[[port('a', 'A', text='a')], [port('b', 'B', text='b')]]))
    results = []
    with patch('aibox.core.serial_guard.SerialPermit', Permit):
        thread = threading.Thread(target=lambda: results.append(runner.run(doc)))
        thread.start()
        entered.wait(3)
        runner.request_cancel()
        assert len(set(released)) == 2
        thread.join(4)
    assert results[0]['status'] == 'cancelled'
    assert not runner._children
