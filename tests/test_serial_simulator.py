"""Virtual UART contract. No driver, GUI bridge, or real process is needed."""
import json
from pathlib import Path
import threading
import time

import pytest

from aibox.core.automation import TaskRunner, validate_task
from aibox.core.serial_simulator import VirtualSerial, from_capture, make_task, scenario, bind_task


def trace():
    def record(t, direction, data, channel='A', source='serial'):
        return dict(time_s=t, source=source, channel=channel, direction=direction, data=data.hex())
    return [
        record(0, 'RX', b'READY\n'), record(.02, 'TX', b'AT\r\n'),
        record(.022, 'RX', b'ignored', source='tcp'), record(.023, 'RX', b'O'),
        record(.024, 'TX', b'other', 'B'), record(.028, 'RX', b'K\r\n'),
        record(.035, 'TX', b'\x02'), record(.04, 'RX', b'\xff\x00'),
    ]


def test_channel_selection_initial_rx_split_reply_and_export(tmp_path):
    with pytest.raises(ValueError, match='通道'):
        from_capture(trace())
    value = from_capture(trace(), 'A')
    assert len(value['exchanges']) == 3
    assert value['exchanges'][0]['tx'] == ''
    assert [r['at_ms'] for r in value['exchanges'][1]['rx']] == [3, 8]
    assert from_capture(trace(), 'A', first=2, last=2)['exchanges'] == value['exchanges'][1:2]
    task = make_task(value)
    assert all(s['params']['port'] == '@sim' for s in task['steps'])
    run = TaskRunner(tmp_path, handlers={'serial': lambda *_: pytest.fail('physical dispatch')})
    result = run.run(task)
    assert result['status'] == 'passed' and result['simulated'] is True
    assert [row['result']['received_bytes'] for row in result['steps']] == [6, 4, 2]
    assert result['steps'][1]['result']['chunks'] == 2


def test_mismatch_identifies_first_offset_and_does_not_consume():
    dev = VirtualSerial(from_capture(trace(), 'A', first=2, last=2))
    with pytest.raises(ValueError, match='偏移 1'):
        dev.exchange(b'AX\r\n', .1)
    assert dev.index == 0
    seen = []
    assert dev.exchange(b'AT\r\n', .1, on_rx=seen.append)['data'] == b'OK\r\n'
    assert seen == [b'O', b'K\r\n']
    with pytest.raises(ValueError, match='结束'):
        dev.exchange(b'AT\r\n', .1)


def test_timeout_partial_disconnect_and_reset():
    value = scenario('delays', [
        dict(tx='01', rx=[dict(at_ms=0, data='ff'), dict(at_ms=150, data='02')]),
        dict(tx='02', rx=[], disconnect_ms=1),
    ])
    dev = VirtualSerial(value)
    first = dev.exchange(b'\x01', .05)
    assert first['event'] == 'timeout' and first['data'] == b'\xff'
    assert dev.exchange(b'\x02', .1)['event'] == 'disconnect'
    with pytest.raises(ValueError, match='断开'):
        dev.exchange(b'\x03', .1)
    dev.reset()
    assert dev.index == 0 and dev.connected


def test_scripted_failure_events_are_testable(tmp_path):
    value = scenario('errors', [dict(tx='01', rx=[]), dict(tx='02', rx=[], disconnect_ms=0)])
    plan = make_task(value)
    assert TaskRunner(tmp_path).run(plan)['status'] == 'passed'
    plan['steps'][0]['params']['expect_event'] = 'reply'
    result = TaskRunner(tmp_path).run(plan)
    assert result['status'] == 'failed' and len(result['steps']) == 1
    assert result['steps'][0]['result']['event'] == 'timeout'


def test_expected_bytes_independent_of_simulated_fault(tmp_path):
    plan = make_task(from_capture(trace(), 'A', first=3))
    plan['simulation']['exchanges'][0]['rx'][0]['data'] = 'ff 01'
    failed = TaskRunner(tmp_path).run(plan)
    assert failed['status'] == 'failed' and '偏移 1' in failed['steps'][0]['error']
    assert failed['steps'][0]['result']['received_bytes'] == 2


def test_cancel_while_waiting_never_completes_a_reply(tmp_path):
    task = make_task(scenario('slow', [dict(tx='01', rx=[dict(at_ms=5000, data='00')])]))
    started = threading.Event()
    runner = TaskRunner(tmp_path, on_step=lambda e: started.set() if e['state'] == 'step_start' else None)
    results = []
    thread = threading.Thread(target=lambda: results.append(runner.run(task)))
    thread.start()
    assert started.wait(2)
    runner.cancel()
    thread.join(1)
    assert not thread.is_alive() and results[0]['status'] == 'cancelled'


@pytest.mark.parametrize('change', ['lost', 'physical', 'flash', 'usb', 'http', 'extra', 'invalid'])
def test_cannot_fall_back_to_hardware(change):
    plan = make_task(from_capture(trace(), 'A'))
    if change == 'lost':
        del plan['simulation']
    elif change == 'physical':
        plan['steps'][1]['params']['port'] = 'COM9'
    elif change == 'usb':
        plan['steps'][1]['params']['usb'] = dict(serial='abc')
    elif change == 'flash':
        plan['steps'].append(dict(id='burn', type='flash', params=dict(backend='daplink', firmware_path='a.bin')))
    elif change == 'http':
        plan['steps'].append(dict(id='web', type='http', params=dict(method='GET', url='http://localhost')))
    elif change == 'invalid':
        plan['simulation'] = None
    else:
        plan['steps'].pop()
    with pytest.raises(ValueError):
        validate_task(plan)


@pytest.mark.parametrize('row', [
    dict(tx='zz', rx=[]), dict(tx='', rx=[]), dict(tx='01', rx=''),
    dict(tx='01', rx=[dict(at_ms=True, data='00')]),
    dict(tx='01', rx=[dict(at_ms=10, data='ff'), dict(at_ms=9, data='22')]),
    dict(tx='01', rx=[], disconnect_ms=60001), dict(tx='01', rx=[], port='COM3'),
    dict(tx='01', rx=[dict(at_ms=10, data='01')], disconnect_ms=9)
])
def test_malformed_scenarios_rejected(row):
    with pytest.raises(ValueError):
        scenario('invalid', [row])


def template():
    return dict(version=1, name='test', steps=[dict(id='query', type='serial', params=dict(
        port='COM9', text='AT', crlf=True, expect='OK', match='line', timeout=.5, usb=dict(serial='board')))])


def test_binding_does_not_change_real_task_or_touch_devices(tmp_path, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail('Must not touch hardware or GUI')
    monkeypatch.setattr('aibox.core.board_profiles.enumerate_ports', forbidden)
    monkeypatch.setattr('aibox.core.serial_reader.SerialReader.open_port', forbidden)
    monkeypatch.setattr('aibox.core.runtime_info.select_gui_bridge', forbidden)
    source = template()
    value = from_capture(trace(), 'A', first=2, last=2)
    doc = bind_task(value, source)
    assert source == template()
    assert TaskRunner(tmp_path).run(doc)['status'] == 'passed'
    value['exchanges'][0]['rx'] = [dict(at_ms=0, data=b'NOT OK\r\n'.hex())]
    assert TaskRunner(tmp_path).run(bind_task(value, source))['status'] == 'failed'


def test_session_virtual_and_task_report(tmp_path, monkeypatch):
    from aibox.core.tool_service import ToolService
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr('aibox.core.runtime_info.select_gui_bridge', lambda *a, **kw: pytest.fail('real'))
    service = ToolService(tmp_path)
    try:
        key = service.start_task(make_task(from_capture(trace(), 'A')))['job_id']
        service._jobs[key]['thread'].join(3)
        job = service.job_status(key)
        assert job['state'] == 'passed' and job['result']['simulated']
        assert Path(job['result']['report']).with_suffix('.html').is_file()
    finally:
        service.close()


def test_cli_round_trip_and_no_overwrite(tmp_path, monkeypatch, capsys):
    from aibox.cli.__main__ import main
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    capture = tmp_path / 'capture.jsonl'
    capture.write_text('\n'.join(json.dumps(r) for r in trace()))
    scene, task = tmp_path / 'uart.json', tmp_path / 'offline.json'
    args = ['simulate', 'import', str(capture), '--channel', 'A', '--out', str(scene)]
    assert main(args) == 0
    before = scene.read_bytes()
    assert main(args) == 1 and scene.read_bytes() == before
    assert main(['simulate', 'task', str(scene), '--out', str(task)]) == 0
    assert main(['task', 'preflight', str(task)]) == 0
    assert main(['task', 'run', str(task), '--log-dir', str(tmp_path)]) == 0
    capsys.readouterr()
    assert main(['simulate', 'send', str(scene), '--index', '2', '--text', 'AT', '--crlf']) == 0
    assert json.loads(capsys.readouterr().out)['reply_text'] == 'OK\r\n'
    assert main(['simulate', 'run', str(scene), '--log-dir', str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)['simulated'] is True


def test_gui_interaction_and_automation_keep_other_port(qtbot, tmp_path, monkeypatch):
    from aibox.core.workspace import MemoryStore
    from aibox.core.log_writer import LogWriter
    from aibox.ui.main_window import MainWindow
    from tests.test_main_window import FastFakeSerial
    from PySide6.QtWidgets import QFileDialog
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    fake = FastFakeSerial()
    win = MainWindow(writer=LogWriter(tmp_path), cfg=MemoryStore(), open_port_fn=lambda *a, **kw: fake)
    qtbot.addWidget(win)
    win.handle_open()
    reader = win._reader
    try:
        win.toolbox.open_tool('simulator')
        page = win.simulator_page
        assert win.tabs.currentWidget() is page and page.table.rowCount() == 5
        assert page.input.text() == 'AT' and page.crlf.isChecked()
        page.input.setText('AX')
        page.send_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert '偏移 1' in page.output.toPlainText() and page.device.index == 0
        page.input.setText('AT')
        page.send_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert page.last_result['data'] == b'OK\r\n' and page.device.index == 1
        page.run_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert page.last_result['status'] == 'passed'
        path = tmp_path / 'virtual.json'
        monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
        page.save_task()
        auto = win.automation_page
        auto.editor.setPlainText(path.read_text(encoding='utf8'))
        auto.run()
        qtbot.waitUntil(lambda: not auto.active)
        result = json.loads(Path(auto.last_report).read_text(encoding='utf8'))
        assert result['status'] == 'passed' and result['simulated']
        assert win._reader is reader and fake.is_open and not fake.written
        page.set_scene(scenario('slow', [dict(tx='01', rx=[dict(at_ms=5000, data='41')])]))
        page.send_button.click()
        assert page.active and win._workspace_busy()
        page.stop_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert page.device.index == 0 and '取消' in page.output.toPlainText()
    finally:
        win.close()


def test_gui_edit_and_import(qtbot):
    from aibox.ui.serial_simulator import PairEditor, CaptureRange, demo
    page = PairEditor(None, demo()['exchanges'][0])
    qtbot.addWidget(page)
    page.rx.setPlainText('10  41\n20  42')
    page.mode.setCurrentIndex(2)
    page.when.setValue(12)
    page.accept()
    assert page.error.text()
    page.when.setValue(22)
    page.accept()
    assert page.row['disconnect_ms'] == 22 and len(page.row['rx']) == 2
    picker = CaptureRange(None, trace())
    qtbot.addWidget(picker)
    assert picker.channel.count() == 2 and picker.last.value() == 3
    picker.channel.setCurrentIndex(1)
    assert picker.last.value() == 1


def test_independent_at_example_and_failed_version(tmp_path):
    from aibox.core.automation import load_task
    from aibox.core.serial_simulator import load
    here = Path(__file__).resolve().parents[1] / 'examples' / 'simulator'
    value = from_capture(load(here / 'at.jsonl', capture=True))
    checks = load_task(here / 'check-at.json')
    result = TaskRunner(tmp_path).run(bind_task(value, checks))
    assert result['status'] == 'passed' and result['simulated']
    assert '【离线模拟】' in Path(result['report']).with_suffix('.html').read_text(encoding='utf8')
    assert result['steps'][0]['result']['chunks'] == 2
    value['exchanges'][1]['rx'][0]['data'] = b'v1.01\r\n'.hex()
    failure = TaskRunner(tmp_path).run(bind_task(value, checks))
    assert failure['status'] == 'failed' and failure['steps'][-1]['id'] == 'version'
    assert failure['steps'][-1]['result']['expected_found'] is False


def test_text_expect_stops_on_first_complete_matching_line(tmp_path):
    # An unrelated late message must not turn a completed query into a timeout.
    value = from_capture(trace(), 'A', first=2, last=2)
    value['exchanges'][0]['rx'].append(dict(at_ms=1000, data='ff'))
    task = bind_task(value, template())
    task['steps'][0]['params'].update(timeout=.1, capture_s=.001)
    result = TaskRunner(tmp_path).run(task)
    assert result['status'] == 'passed' and result['steps'][0]['result']['chunks'] == 2
    assert result['steps'][0]['result']['received_bytes'] == 4


def test_short_capture_for_unsolicited_packet(tmp_path):
    value = from_capture(trace(), 'A', first=1, last=1)
    task = make_task(value)
    task['steps'][0]['params']['capture_s'] = .01
    assert TaskRunner(tmp_path).run(task)['status'] == 'passed'


def test_simulation_cannot_replace_unit_test_or_physical_baseline(tmp_path):
    from aibox.core.regression import compare
    task = make_task(from_capture(trace(), 'A', first=2, last=2))
    real = dict(version=1, name='ordinary', steps=[dict(id='noop', type='mark')])
    sim_report = TaskRunner(tmp_path).run(task)['report']
    normal_report = TaskRunner(tmp_path).run(real)['report']
    assert compare(sim_report, sim_report)['baseline']['simulated'] is True
    with pytest.raises(ValueError, match='模拟'):
        compare(normal_report, sim_report)
    real['steps'].append(dict(id='unit', type='production',
                              params=dict(manifest='unit.json', serial='abc', document=task)))
    with pytest.raises(ValueError, match='虚拟串口'):
        validate_task(real)


def test_blank_hex_treated_as_unsolicited_and_preserved_in_project():
    from aibox.core.automation import task_settings
    row = dict(tx='  ', rx=[dict(at_ms=10, data='0001')])
    task = make_task(scenario('test', [row]))
    assert task_settings(task)['simulation'] == task['simulation']
    validate_task(task)
    assert task['steps'][0]['params']['port'] == '@sim'
    assert 'capture_s' in task['steps'][0]['params']


def test_profile_template_never_opens_a_real_port(tmp_path, monkeypatch):
    from aibox.core.serial_reader import SerialReader
    from serial import SerialException
    monkeypatch.setattr('serial.Serial', lambda *a, **kw: pytest.fail('driver opened'))
    monkeypatch.setattr('aibox.core.runtime_info.serial_port_in_use', lambda *a: pytest.fail('queried'))
    with pytest.raises(SerialException, match='虚拟'):
        SerialReader.open_port(' @SIM ', 115200)
    source = template()
    source['steps'][0]['params'].update(port='@device.port', baud='@device.baud')
    scene = from_capture(trace(), 'A', first=2, last=2)
    assert TaskRunner(tmp_path).run(bind_task(scene, source))['status'] == 'passed'
    source['steps'][0]['params']['text'] = '@device.name'
    with pytest.raises(ValueError, match='未解析'):
        bind_task(scene, source)


def test_gui_create_edit_remove_and_discard(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from aibox.ui.serial_simulator import PairEditor, SerialSimulatorPage, demo

    class Owner:
        _log_dir = tmp_path

    owner = Owner()
    page = SerialSimulatorPage(owner)
    qtbot.addWidget(page)
    row = dict(tx='ab 00', rx=[dict(at_ms=0, data='01 02')])

    def accept(dialog):
        dialog.row = row
        return True

    monkeypatch.setattr(PairEditor, 'exec', accept)
    page.edit_row(True)
    assert page.table.rowCount() == 6
    assert page.device.rows[-2] == row and page.device.rows[-1]['disconnect_ms'] == 50
    page.remove_row()
    assert page.scene() == demo()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.Cancel)
    page.new_scene()
    assert page.scene() == demo()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.Yes)
    page.new_scene()
    assert page.table.rowCount() == 1 and page.mode.currentText() == 'HEX'
    path = tmp_path / '设备场景.json'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(path), ''))
    page.save_scene()
    assert not page._modified and json.loads(path.read_text(encoding='utf8')) == page.scene()
    page.send_button.click()
    qtbot.waitUntil(lambda: not page.active)
    assert page.last_result['data'] == b'\x01\x02'


def test_gui_capture_to_check_at_task(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from aibox.ui.serial_simulator import CaptureRange, SerialSimulatorPage
    from aibox.core.protocol_recording import Capture
    import itertools
    from types import SimpleNamespace

    class Owner:
        _log_dir = tmp_path

    owner = Owner()
    capture = Capture(clock=itertools.count(0, .001).__next__)
    owner.protocol_page = SimpleNamespace(capture=capture)
    page = SerialSimulatorPage(owner)
    qtbot.addWidget(page)
    capture.start()
    for direction, data in [('TX', b'AT\r\n'), ('RX', b'OK\r\n'),
                            ('TX', b'AT+VER?\r\n'), ('RX', b'v1.01\r\n')]:
        capture.add('serial', 'COM7/session', direction, data)
    capture.stop()
    monkeypatch.setattr(CaptureRange, 'exec', lambda *_: True)
    page.select_capture(capture.snapshot())
    assert page.table.rowCount() == 2
    template_path = Path(__file__).resolve().parents[1] / 'examples/simulator/check-at.json'
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (str(template_path), ''))
    page.test_file()
    qtbot.waitUntil(lambda: not page.active)
    assert page.last_result['status'] == 'failed' and 'version · 失败' in page.output.toPlainText()
    assert Path(page.last_result['report']).is_file()


def test_max_rounds_complete_in_order(tmp_path):
    value = scenario('边界', [dict(tx=f'{i:02x}', rx=[dict(at_ms=0, data='00')]) for i in range(200)])
    result = TaskRunner(tmp_path).run(make_task(value))
    assert result['status'] == 'passed'
    assert [r['result']['exchange'] for r in result['steps']] == list(range(1, 201))
    with pytest.raises(ValueError, match='200'):
        scenario('超限', value['exchanges'] + [dict(tx='ff', rx=[])])
