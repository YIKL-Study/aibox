"""Descriptor-free USB board fixtures. Never access the machine's HID endpoints."""
import json
from pathlib import Path
import threading

import pytest

from aibox.cli.__main__ import main
from aibox.core import usb_hid as hid
from aibox.core.automation import TaskRunner, validate_task


def item(path=b'demo', serial='sample', interface=1, **extra):
    return dict(dict(vendor_id=0x1234, product_id=0xDEAD, path=path, serial_number=serial,
                     interface_number=interface, usage_page=0xFF01, usage=1, bus_type=1,
                     product_string='开发板', manufacturer_string='Example'), **extra)


class Fake:
    def __init__(self):
        self.devices = [item()]
        self.calls = []
        self.inputs = [[0x02, 0x10, 0x20]]
        self.feature = [0, 0, 0x20]
        self.partial = False

    def enumerate(self):
        return self.devices

    def device(self):
        return self

    def open_path(self, path):
        self.calls.append(('open', path))

    def write(self, data):
        self.calls.append(('write', bytes(data)))
        return len(data) - int(self.partial)

    def read(self, size, timeout_ms):
        self.calls.append(('read', size, timeout_ms))
        if not self.inputs:
            return []
        return self.inputs.pop(0)

    def get_feature_report(self, number, size):
        self.calls.append(('get', number, size))
        return self.feature

    def send_feature_report(self, data):
        self.calls.append(('set', bytes(data)))
        return len(data)

    def close(self):
        self.calls.append(('close',))


@pytest.fixture
def driver(tmp_path, monkeypatch):
    fake = Fake()
    monkeypatch.setattr('aibox.core.runtime_info._runtime_dir', lambda: tmp_path)
    monkeypatch.setattr(hid, '_driver', lambda: fake)
    monkeypatch.setattr(hid, '_isolated', lambda p, cancel, register: hid.native(p))
    return fake


BASE = dict(vid='1234', pid='DEAD', length=2)
WRITE = dict(BASE, action='write', hex='00 FF')


def test_enumerate_and_choose_exact_path_without_logging_it(driver):
    driver.devices += [item(b'other', 'sample', 2), item(b'bt', bus_type=2)]
    result = hid.execute({'action':'list'})
    assert len(result['devices']) == 2 and not driver.calls
    info = result['devices'][1]
    assert info['interface'] == 2 and 'path' not in info and info['vid'] == '1234'
    with pytest.raises(ValueError, match='多个'):
        hid.execute(WRITE)
    assert not driver.calls
    result = hid.execute(dict(WRITE, device=info['device']))
    assert result['hex'] == '00 FF' and result['payload_bytes'] == 2
    assert driver.calls == [('open', b'other'), ('write', b'\x00\x00\xff'), ('close',)]
    driver.devices.pop(1)
    with pytest.raises(ValueError, match='未找到'):
        hid.execute(dict(WRITE, device=info['device']))
    assert len(driver.calls) == 3


def test_selector_includes_serial_not_just_usb_path(driver):
    key = hid.execute({'action':'list'})['devices'][0]['device']
    driver.devices = [item(serial='other')]
    with pytest.raises(ValueError):
        hid.execute(dict(WRITE, device=key))
    driver.devices += [item(b'next', 'original', 3)]
    hid.execute(dict(WRITE, serial='original', interface=3))
    assert driver.calls[0][1] == b'next'


@pytest.mark.parametrize('page,usage', [(1, 2), (1, 6), (7, 0), (12, 1), (0xF1D0, 1)])
def test_system_collections_never_open_even_with_duplicate_path(driver, page, usage):
    driver.devices.append(item(usage_page=page, usage=usage))
    with pytest.raises(ValueError):
        hid.execute(WRITE)
    assert not driver.calls


def test_numbered_and_unnumbered_inputs_and_query_share_handle(driver):
    result = hid.execute(dict(WRITE, action='exchange', report_id=5, input_id=2))
    assert result['hex'] == '10 20' and result['report_id'] == 2 and result['sent_hex'] == '00 FF'
    assert [c[0] for c in driver.calls] == ['open', 'write', 'read', 'close']
    assert driver.calls[1][1] == b'\x05\x00\xff'
    driver.inputs = [[0, 1], [0, 2]]
    replies = hid.execute(dict(BASE, action='read', count=2))
    assert [x['hex'] for x in replies['reports']] == ['00 01', '00 02']


def test_feature_report_zero_id_is_a_separate_byte(driver):
    value = hid.execute(dict(BASE, action='get-feature'))
    assert value['hex'] == '00 20' and ('get', 0, 3) in driver.calls
    hid.execute(dict(WRITE, action='set-feature', report_id=0x30))
    assert ('set', b'\x30\x00\xff') in driver.calls
    driver.feature = [1, 0, 0]
    with pytest.raises(ValueError, match='ID'):
        hid.execute(dict(BASE, action='get-feature'))


def test_offline_preview_and_explicit_padding(monkeypatch):
    monkeypatch.setattr(hid, '_isolated', lambda *a: pytest.fail('offline preview opened a device'))
    preview = hid.execute(dict(action='preview', hex='A0 0b', length=4, report_id=3, pad=True))
    assert preview['wire_hex'] == '03 A0 0B 00 00'
    assert preview['payload_bytes'] == 4


@pytest.mark.parametrize('changes', [
    dict(vid=''), dict(pid=0), dict(vid=True), dict(vid='10000'), dict(device='bad'),
    dict(hex='Z1'), dict(hex='123'), dict(hex=''), dict(hex='00 01 02'), dict(length=4),
    dict(report_id=256), dict(report_id=False), dict(length=4097), dict(length=0),
    dict(timeout_ms=0), dict(count=2), dict(action='read'), dict(action='other'),
    dict(pad='true'), dict(input_id=4), dict(unknown=True),
])
def test_bad_inputs_fail_before_any_dispatch(monkeypatch, changes):
    monkeypatch.setattr(hid, '_isolated', lambda *args: pytest.fail('invalid request dispatched'))
    with pytest.raises(ValueError):
        hid.execute(dict(WRITE, **changes))


def test_no_truncation_no_auto_retry_and_always_release(driver):
    driver.partial = True
    with pytest.raises(ValueError, match='不完整'):
        hid.execute(WRITE)
    assert driver.calls[-1] == ('close',) and len(driver.calls) == 3
    with pytest.raises(ValueError, match='ID'):
        hid.execute(dict(BASE, action='read', report_id=1))
    driver.inputs = [[1, 2, 3]]
    with pytest.raises(ValueError, match='长度'):
        hid.execute(dict(BASE, action='read'))
    with pytest.raises(TimeoutError):
        hid.execute(dict(BASE, action='read', timeout_ms=10))
    assert driver.calls[-1] == ('close',)


def test_cancel_before_hardware(driver):
    stop = threading.Event()
    stop.set()
    with pytest.raises(ValueError, match='取消'):
        hid.execute(WRITE, cancel=stop)
    assert not driver.calls


def test_real_cross_process_lease_rejects_second_open(driver, monkeypatch):
    def write(data):
        with pytest.raises(ValueError, match='占用'):
            hid.execute(WRITE)
        return len(data)
    monkeypatch.setattr(driver, 'write', write)
    hid.execute(WRITE)
    assert driver.calls == [('open', b'demo'), ('close',)]


def test_cli_preview_read_exchange_and_selection(driver, capsys):
    assert main(['hid', 'preview', '--hex', 'A1', '--report-id', '0x0A', '--length', '2', '--pad']) == 0
    assert json.loads(capsys.readouterr().out)['wire_hex'] == '0A A1 00'
    assert main(['hid', 'list']) == 0
    device = json.loads(capsys.readouterr().out)['devices'][0]['device']
    assert main(['hid', 'exchange', '--device', device, '--hex', '01 02', '--report-id', '2', '--length', '2']) == 0
    assert json.loads(capsys.readouterr().out)['hex'] == '10 20'
    assert main(['hid', 'read', '--vid', '1234', '--pid', 'DEAD', '--length', '2', '--timeout-ms', '5']) == 1
    assert '超时' in capsys.readouterr().err


def test_task_hid_read_and_parallel_selector_conflict(tmp_path, driver):
    step = dict(id='sensor', type='hid', params=dict(BASE, report_id=2, action='read'))
    check = dict(id='check', type='assert', params=dict(source='sensor.hex', op='eq', value='10 20'))
    doc = dict(version=1, name='read', steps=[step, check])
    report = TaskRunner(tmp_path).run(doc)
    assert report['status'] == 'passed'
    second = dict(id='other', type='hid', params=dict(WRITE, vid=0x1234, serial='same'))
    doc['steps'] = [dict(id='pair', type='parallel', params=dict(branches=[[step], [second]]))]
    with pytest.raises(ValueError, match='设备'):
        validate_task(doc)
    step['params']['serial'] = 'one'
    assert validate_task(doc)
    second['params']['length'] = 40000
    with pytest.raises(ValueError):
        validate_task(doc)


def test_native_worker_and_frozen_dispatch(tmp_path, driver):
    from aibox.entrypoint import main as entry
    path = tmp_path / 'request.json'
    path.write_text(json.dumps(WRITE), encoding='utf8')
    assert entry(['--aibox-hid-worker', str(path)]) == 0
    reply = json.loads((tmp_path / 'result.json').read_text('utf8'))
    assert reply['ok'] and reply['result']['hex'] == WRITE['hex']
    assert len(driver.calls) == 3


def test_process_lifecycle_offline_without_hardware():
    result = hid._isolated(dict(action='preview', hex='05 04'), None, None)
    assert result['wire_hex'] == '00 05 04'


def test_driver_poll_timeout_never_retries(monkeypatch):
    calls = []
    def run(*args, **kwargs):
        calls.append(args)
        return {'status':'timeout'}
    monkeypatch.setattr(hid, 'run_process', run)
    with pytest.raises(TimeoutError):
        hid.execute(WRITE)
    assert len(calls) == 1


def test_preflight_validates_even_inactive_groups_without_opening(driver, tmp_path):
    from aibox.core.task_preflight import preflight
    task = json.loads(Path('examples/tasks/hid-reports.json').read_text('utf8'))
    preflight(task, tmp_path)
    assert not driver.calls
    result = TaskRunner(tmp_path).run(task)
    assert result['status'] == 'passed'
    assert not driver.calls


def test_gui_hid_explicit_interface_preview_and_confirm(driver, qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win.toolbox.open_tool('hid')
    page = win.hid_page
    win.resize(1024, 720)
    qtbot.waitUntil(lambda: page.report_id.isVisible())
    assert page.report_id.height() >= 26 and page.actions['write'].height() >= 26
    last = page.actions['set-feature']
    assert last.mapTo(page, last.rect().bottomRight()).y() < page.layout().itemAt(2).widget().y()
    assert not page.actions['write'].isEnabled() and not driver.calls
    page.hex_input.setPlainText('AA 10')
    page.length.setValue(2)
    page.report_id.setValue(2)
    page.actions['preview'].click()
    qtbot.waitUntil(lambda: not page.active)
    assert '02 AA 10' in page.output.toPlainText() and not driver.calls
    page.scan.click()
    qtbot.waitUntil(lambda: not page.active and page.table.rowCount() == 1)
    assert not page.actions['write'].isEnabled()
    page.table.selectRow(0)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    page.actions['write'].click()
    assert not driver.calls
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    page.actions['exchange'].click()
    qtbot.waitUntil(lambda: not page.active)
    assert ('write', b'\x02\xaa\x10') in driver.calls
    assert '10 20' in page.output.toPlainText()
    page.vid.setText('1111')
    assert not page.actions['read'].isEnabled()
    win.close()
