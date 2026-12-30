"""Regression checks from the 4.0 review, with no physical devices."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from aibox.core.automation import TaskRunner, validate_task
from aibox.core.board_workflow import workflow
from aibox.core.device_profiles import device_values, validate_profile
from aibox.core.flash_job import _startup
from aibox.core.serial_params import serial_payload
from aibox.core.serial_reply import wait_expect
from aibox.core.stability import replay


def doc(*steps):
    return dict(version=1, name='review', steps=list(steps))


def serial(text):
    return dict(id='query', type='serial', params=dict(port='SIM', text=text))


@pytest.mark.parametrize('text', ['1.00\r\n', '{"cmd":"read","id":1}\n', '  true  ', '1e10', 'AT+VER?'])
def test_persist_exact_wire_bytes(text, qtbot, monkeypatch):
    from aibox.ui.automation import AutomationPage
    monkeypatch.setattr('aibox.core.runtime_info.update_runtime_automation', lambda _: None)
    page = AutomationPage(Mock())
    qtbot.addWidget(page)
    task = doc(serial(text))
    task['steps'][0]['params'].update(expect='1.00', checksum='XOR8')
    page.editor.setPlainText(json.dumps(task))
    saved = device_values({'automation': page.settings()})
    page.restore_settings(saved['automation'])
    restored = json.loads(page.editor.toPlainText())
    assert restored == task
    assert serial_payload(restored['steps'][0]['params']) == serial_payload(task['steps'][0]['params'])


def test_redacted_payload_cannot_run():
    value = device_values({'automation': dict(document=json.dumps(doc(serial('{"token":"private"}'))))})
    assert 'private' not in str(value)
    with pytest.raises(ValueError):
        validate_task(json.loads(value['automation']['document']))


def board(**options):
    example = Path(__file__).resolve().parents[1] / 'examples/devices/usb-board.device.json'
    p = json.loads(example.read_text(encoding='utf8'))
    p['settings'].update(port='SIM', serial_params=dict(databits='7', parity='Even', stopbits='2'))
    p['board_config'].pop('usb')
    p['board_config']['verify'].update(options)
    return workflow(validate_profile(p))


@pytest.mark.parametrize('boot,reply,expected,writes', [
    (b'NOT READY\r\n', b'v1.0\r\n', 'failed', 0),
    (b'READY\r\n', b'v1.01\r\n', 'failed', 1),
    (b'log\r\nREADY\r\n', b'version\nv1.0\r\n', 'passed', 1),
])
def test_board_line_matching_and_framing(tmp_path, monkeypatch, boot, reply, expected, writes):
    plan = board()
    plan['steps'][0]['params']['parameters']['project_dir'] = str(tmp_path)
    startup = plan['steps'][1]['params']['startup']
    query = plan['steps'][3]['params']
    startup['timeout'] = query['timeout'] = .1
    assert startup['serial_params'] == query['serial_params']
    def fake(data):
        port = Mock(in_waiting=1)
        parts = iter(bytes([b]) for b in data)
        port.read.side_effect = lambda n: next(parts, None)
        port.write.side_effect = len
        return port
    port = fake(reply)
    opened = Mock(return_value=port)
    monkeypatch.setattr('aibox.core.serial_reader.SerialReader.open_port', opened)
    handlers = dict(build=lambda *_: {}, flash=lambda *_: dict(startup=_startup(fake(boot), startup)))
    result = TaskRunner(tmp_path, handlers=handlers).run(plan)
    assert result['status'] == expected
    assert port.write.call_count == writes
    if writes:
        opened.assert_called_once_with('SIM', 115200, timeout=.05, databits=7, parity='E', stopbits=2)
        port.write.assert_called_once_with(b'version\r\n')


@pytest.mark.parametrize('ending,wire', [('none', b'version'), ('lf', b'version\n'), ('crlf', b'version\r\n')])
def test_board_ending_and_explicit_legacy_match(ending, wire):
    steps = board(ending=ending, match='contains')['steps']
    assert serial_payload(steps[-1]['params']) == wire
    assert steps[1]['params']['startup']['match'] == steps[-1]['params']['match'] == 'contains'


def test_line_needs_terminator():
    for chunks, expected in [([b'OK'], False), ([b'OK', b'AY\n'], False),
                             ([b'NO\rO', b'K\r'], True), ([b'OK\nnext'], True)]:
        parts = iter(chunks)
        assert wait_expect(lambda _: next(parts, None), b'OK', 1, match='line')[0] is expected


@pytest.mark.parametrize('path', ['', '  ', 'missing.bin', 'bad.hex', 'empty.bin', '@image.app'])
def test_bad_later_image_prevents_first_write(tmp_path, path):
    (tmp_path / 'bad.hex').write_text('invalid')
    (tmp_path / 'empty.bin').write_bytes(b'')
    calls = []
    runner = TaskRunner(tmp_path, tmp_path, handlers={'serial': lambda *_: calls.append(1),
                                                    'flash': lambda *_: calls.append(2)})
    with pytest.raises(ValueError, match='image'):
        runner.run(doc(serial('PING'), dict(id='image', type='flash',
                                           params=dict(backend='daplink', firmware_path=path))))
    assert not calls


def test_fault_negatives_and_boot_phases(tmp_path):
    path = tmp_path / 'sample.log'
    lines = ['BOOT start', 'BOOT complete', 'error_count=0', 'fault=0', 'no errors', 'errors: 0',
             'default config', '错误数=0', '无异常', 'OK']
    path.write_text(''.join(f'[00:00:00.000] [RX] {s}\n' for s in lines), encoding='utf8')
    result = replay(path)
    assert result['status'] == 'passed'
    assert result['boots'] == 1
    with path.open('a', encoding='utf8') as f:
        for text in ['BOOT start', 'BOOT complete', 'error_count=1', 'fault=0 panic', 'HardFa', 'ult']:
            f.write(f'[00:00:01.000] [RX] {text}\n')
    result = replay(path)
    assert result['faults'] == 3 and result['reboots'] == 1
    assert replay(path, faults=['error_count=0'])['faults'] == 1


def test_ignore_only_the_selected_phrase(tmp_path):
    path = tmp_path / 'serial.log'
    path.write_text('[00:00:00.000] [RX] error cleared\n'
                    '[00:00:01.000] [RX] error cleared, ERROR code=1\n'
                    '[00:00:02.000] [RX] no errors, HardFault\n')
    assert replay(path, ignore_faults=['error cleared'])['faults'] == 2
    assert replay(path)['faults'] == 3


def test_monitor_frames_on_both_transports(monkeypatch):
    from aibox.core.flash_job import _monitor
    params = board()['steps'][1]['params']
    constructor = Mock()
    monkeypatch.setattr('serial.Serial', constructor)
    _monitor(params)
    values = dict(bytesize=7, parity='E', stopbits=2)
    assert values.items() <= constructor.call_args.kwargs.items()
    port = Mock(in_waiting=1)
    port.read.return_value = b'READY\n'
    assert _startup(port, params['startup'])['expected_found']
    port.apply_settings.assert_called_once_with(values)


def test_gui_preflight_reads_only_task_directory(qtbot, tmp_path, monkeypatch):
    from aibox.ui.automation import AutomationPage
    monkeypatch.setattr('aibox.core.runtime_info.update_runtime_automation', lambda _: None)
    owner = Mock()
    page = AutomationPage(owner)
    qtbot.addWidget(page)
    page.runner_factory = Mock()
    page.task_path.setText(str(tmp_path / 'task.json'))
    task = doc(serial('QUERY'), dict(id='burn', type='flash',
               params=dict(backend='daplink', firmware_path='app.bin')))
    page.editor.setPlainText(json.dumps(task))
    page.check_button.click()
    qtbot.waitUntil(lambda: not page.active)
    assert 'burn' in page.output.toPlainText() and 'app.bin' in page.output.toPlainText()
    (tmp_path / 'app.bin').write_bytes(b'\x11')
    page.check_button.click()
    qtbot.waitUntil(lambda: not page.active)
    assert '预检通过' in page.output.toPlainText() and page.last_report is None
    owner.handle_close.assert_not_called()
    page.runner_factory.assert_not_called()
    page.editor.setPlainText(json.dumps(doc(serial('AT'))))
    assert '已失效' in page.output.toPlainText()


def test_board_editor_round_trips_implicit_and_explicit_defaults(qtbot):
    from aibox.ui.board_profiles import BoardFields
    fields = BoardFields()
    qtbot.addWidget(fields)
    assert fields.fields['match'].count() == 2 and fields.fields['ending'].count() == 3
    for verify in [dict(boot='BOOT'), dict(boot='BOOT', match='line', ending='crlf'),
                   dict(boot='BOOT', match='contains', ending='lf')]:
        fields.load(dict(verify=verify))
        assert fields.value() == dict(verify=verify)
    fields.load({})
    assert fields.value() == {}


def test_driver_reports_wrong_frame_before_any_write_or_probe_reset(tmp_path, monkeypatch):
    from aibox.core.flash_job import _monitor
    port = Mock()
    port.get_settings.return_value = dict(bytesize=8, parity='N', stopbits=1)
    monkeypatch.setattr('aibox.core.serial_reader.SerialReader.open_port', lambda *a, **kw: port)
    task = doc(serial('AT'))
    task['steps'][0]['params']['serial_params'] = dict(databits=7, parity='Even')
    result = TaskRunner(tmp_path).run(task)
    assert result['status'] == 'failed' and 'bytesize' in result['steps'][0]['error']
    port.write.assert_not_called()
    port.close.assert_called()
    monkeypatch.setattr('serial.Serial', lambda **kw: port)
    port.reset_mock()
    port.get_settings.return_value = dict(bytesize=8, parity='E', stopbits=2)
    with pytest.raises(ValueError, match='bytesize'):
        _monitor(board()['steps'][1]['params'])
    port.close.assert_called_once()
    port.write.assert_not_called()


@pytest.mark.parametrize('kind,params', [
    ('serial', dict(port='SIM', text='@device.name')),
    ('flash', dict(backend='xmodem', port='', firmware_path='app.bin')),
    ('flash', dict(backend='daplink', firmware_path='app.bin', timeout=0)),
    ('flash', dict(backend='daplink', firmware_path='app.bin', base=2**32)),
    ('esp', dict(action='flash', port='SIM', files=[])),
    ('esp', dict(action='verify', port='@device.port', files=[[0, 'app.bin']])),
    ('build', dict(operation='run', parameters=dict(project_dir='missing'))),
    ('build', dict(operation='run', parameters=dict(jobs=0))),
    ('modbus', dict(unit=1, function=3, address=0, count=1, data_type='u32')),
    ('http', dict(method='INVALID', url='http://localhost')),
    ('http', dict(method='GET', url='http://localhost', headers_env={'token': 'AIBOX_TEST_UNSET'})),
    ('mqtt_publish', dict(host='localhost', topic='bad/#', payload='test')),
    ('ble', dict(device='mock', characteristic='test', action='write', text='abc', interval_ms=-1)),
    ('snapshot', dict(limit=0)), ('diagnose', dict(operation='soak', seconds=-1)),
    ('assert', dict(source='query..value', op='eq', value=1)),
])
def test_invalid_static_inputs_prevent_all_dispatch(tmp_path, monkeypatch, kind, params):
    monkeypatch.delenv('AIBOX_TEST_UNSET', raising=False)
    (tmp_path / 'app.bin').write_bytes(b'\x01\x02')
    called = Mock()
    plan = doc(serial('FIRST'), dict(id='later', type=kind, params=params))
    with pytest.raises(ValueError):
        TaskRunner(tmp_path, tmp_path, handlers={'serial': called, kind: called}).run(plan)
    called.assert_not_called()


def test_nested_production_preflight_rejects_wrong_esp_address(tmp_path):
    from aibox.core.release_tools import build
    image = tmp_path / 'release.bin'
    image.write_bytes(b'\x12\x34')
    build('board', '1.2', [dict(id='app', path=str(image), address=0)], str(tmp_path / 'fw.json'))
    esp = dict(action='flash', port='SIM', files=[[4096, '@image.app']])
    unit = dict(manifest='fw.json', serial='unit1', report_dir='batch',
                document=doc(dict(id='image', type='esp', params=esp)))
    plan = doc(serial('FIRST'), dict(id='unit', type='production', params=unit))
    called = Mock()
    with pytest.raises(ValueError, match='地址'):
        TaskRunner(tmp_path, tmp_path, handlers={'serial': called}).run(plan)
    called.assert_not_called()
    from aibox.core.task_preflight import preflight
    esp['files'][0][0] = 0
    preflight(plan, tmp_path)
    assert not (tmp_path / 'batch').exists()
    assert esp['files'][0][1] == '@image.app'


def test_split_benign_counter_and_line_locator_without_raw_content(tmp_path):
    path = tmp_path / 'split.log'
    records = ['error_', 'cou', 'nt=', '0', 'fa', 'ult=', '0', 'HardFa', 'ult PRIVATE',
               'BOOT start', 'BOOT complete', 'BOOT start', 'error_count=', '2']
    path.write_text(''.join(f'[00:00:00.000] [RX] {s}\n' for s in records))
    result = replay(path)
    assert result['faults'] == 2 and result['reboots'] == 1
    assert [item['line'] for item in result['events']] == [9, 12, 13]
    assert result['events'][0]['rx_record'] == 9 and 'PRIVATE' not in str(result)


def test_pending_fault_at_end_and_separate_sessions():
    from aibox.core.stability import Observation
    obs = Observation()
    obs.consume('[00:00:00.000] [RX] error')
    assert obs.summary()['faults'] == obs.summary()['faults'] == 1
    obs.consume('[00:00:00.001] [RX] _count=0')
    assert obs.summary()['faults'] == 0
    obs.consume('[00:00:00.002] [RX] fault')
    obs.consume('[00:00:00.003] [SESSION] END')
    obs.consume('[00:00:00.004] [RX] =0')
    assert obs.summary()['faults'] == 1
