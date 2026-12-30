"""The build/flash boundary must reject stale, substituted or unselected output."""
import json
import os
from pathlib import Path
import time

import pytest

from aibox.cli.__main__ import main
from aibox.core.automation import TaskRunner, validate_task
from aibox.core.device_profiles import DeviceProfiles, execute
from aibox.core.process_tools import fingerprint
from aibox.core.workspace import MemoryStore, Project


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    p = Project.create(tmp_path / 'board.json', 'board', {})
    (tmp_path / 'out').mkdir()
    DeviceProfiles(p).save('STM', dict(port='SIM', baud=57600,
        stm32=dict(build=dict(project_dir='.', build_dir='out', backend='cmake', configure_args='[]'))),
        'unit', board_config=dict(firmware='unit.bin', flash=dict(backend='daplink', probe_id='fixture'),
                                  verify=dict(boot='READY', command='version', expect='v2', timeout=2)))
    return p


def flow(lab):
    return execute(lab, 'workflow', 'unit')['document']


def test_preview_cli_and_explicit_execution_are_separate(lab, tmp_path, capsys):
    target = tmp_path / 'generated.json'
    args = ['device', 'workflow', '--project', str(lab.path), '--id', 'unit',
            '--parameters', json.dumps(dict(output='generated.json'))]
    assert main(args) == 0
    plan = json.loads(capsys.readouterr().out)
    doc = json.loads(target.read_text(encoding='utf8'))
    assert doc == plan['document'] and validate_task(doc)
    assert [step['id'] for step in doc['steps']] == ['build', 'flash', 'boot', 'version']
    assert doc['steps'][1]['params']['firmware_from'] == 'build'
    assert doc['steps'][1]['params']['startup']['reset'] is True
    assert doc['steps'][0]['params']['parameters']['configure_args'] == []
    assert doc['steps'][-1]['params']['crlf'] is True
    assert not (tmp_path / 'out' / 'unit.bin').exists()
    assert main(args) == 1
    assert json.loads(target.read_text(encoding='utf8')) == doc


@pytest.mark.parametrize('case', ['compile_error', 'unchanged', 'future', 'missing', 'substitution',
                                  'wrong_digest', 'other_output', 'cancelled', 'wrong_usb', 'success',
                                  'boot_failed', 'version_failed'])
def test_evidence_gate_and_stop_on_failure(lab, tmp_path, case, monkeypatch):
    document = flow(lab)
    path = tmp_path / 'out' / 'unit.bin'
    path.write_bytes(b'old')
    if case == 'future':
        os.utime(path, (time.time() + 1000,) * 2)
    burned, sent = [], []

    def build(*args, **kwargs):
        if case == 'compile_error':
            return dict(status='failed', artifacts=[])
        if case == 'missing':
            return dict(status='passed', artifacts=[])
        if case not in ('unchanged', 'future'):
            path.write_bytes(b'current-firmware')
        item = dict(fingerprint(path), modified_during_build=True)
        if case == 'wrong_digest':
            item['sha256'] = '0' * 64
        if case == 'other_output':
            item['path'] = str(tmp_path / 'other.bin')
        return dict(status='passed', build_dir=str(path.parent), artifacts=[item])

    def before_flash(event):
        if event['step_id'] == 'flash' and event['state'] == 'step_start':
            if case == 'substitution':
                path.write_bytes(b'modified-between-steps')
            if case == 'cancelled':
                runner.request_cancel()

    def flash(**params):
        staged = Path(params['firmware_path'])
        assert staged.name == path.name and staged != path
        burned.append(staged.read_bytes())
        return dict(ok=True, verified=True, startup=dict(expected_found=case != 'boot_failed'))

    def serial(params, ctx):
        sent.append(params['text'])
        if case == 'version_failed':
            raise ValueError('no reply')
        return dict(expected_found=True)

    if case == 'wrong_usb':
        document['steps'][1]['params']['usb'] = dict(serial='missing')
        monkeypatch.setattr('aibox.core.board_profiles.enumerate_ports', lambda: [])
    monkeypatch.setattr('aibox.core.build_tools.build', build)
    monkeypatch.setattr('aibox.core.flash_job.run_flash', flash)
    runner = TaskRunner(tmp_path, tmp_path, handlers=dict(serial=serial), on_step=before_flash)
    result = runner.run(document)
    assert result['status'] == ('passed' if case == 'success' else 'cancelled' if case == 'cancelled' else 'failed')
    if case in ('success', 'boot_failed', 'version_failed'):
        assert burned == [b'current-firmware']
        assert result['steps'][1]['result']['artifact']['sha256'] == fingerprint(path)['sha256']
        assert sent == ([] if case == 'boot_failed' else ['version'])
    else:
        assert not sent and not burned
    assert Path(result['report']).is_file()


@pytest.mark.parametrize('change', ['forward_reference', 'both', 'absolute', 'traversal', 'inspect', 'bad_monitor'])
def test_invalid_flow_rejected_before_dispatch(lab, change):
    doc = flow(lab)
    build, flash = [s['params'] for s in doc['steps'][:2]]
    if change == 'forward_reference':
        flash['firmware_from'] = 'version'
    if change == 'both':
        flash['firmware_path'] = 'old.bin'
    if change == 'absolute':
        build['artifact'] = '/tmp/file.bin'
    if change == 'traversal':
        build['artifact'] = '../file.bin'
    if change == 'inspect':
        build['operation'] = 'inspect'
    if change == 'bad_monitor':
        flash['startup']['reset'] = 'yes'
    with pytest.raises(ValueError):
        validate_task(doc)


def test_visual_edit_reorder_delete_and_raw_roundtrip(qtbot, lab):
    from aibox.ui.main_window import MainWindow
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    try:
        assert win.open_project(lab.path)
        page = win.automation_page
        raw = dict(version=1, name='draft', report='report.json', timeout_s=123,
                   steps=[dict(id='first', type='mark', params={'text': 'one'}),
                          dict(id='next', type='wait', params={'seconds': 0.1})])
        page.editor.setPlainText(json.dumps(raw))
        designer = page.designer
        assert designer.steps.count() == 2
        designer.steps.setCurrentRow(1)
        designer.step_id.setText('edited')
        designer.params.item(0, 1).setText('0.25')
        designer.up.click()
        doc = json.loads(page.editor.toPlainText())
        assert doc['steps'][0] == dict(id='edited', type='wait', params=dict(seconds=0.25))
        assert doc['report'] == 'report.json' and doc['timeout_s'] == 123
        designer.remove_button.click()
        designer.add_kind.setCurrentText('mark')
        designer.add_button.click()
        doc = json.loads(page.editor.toPlainText())
        assert len(doc['steps']) == 2 and doc['steps'][0] == raw['steps'][0]
        assert validate_task(doc)
        page.editor.setPlainText('{invalid')
        assert designer.steps.count() == 0 and designer.status.text()
        page.run()
        assert not page.active
        win.devices_page.workflow_button.click()
        assert not page.active
        assert json.loads(page.editor.toPlainText()) == flow(lab)
        assert designer.steps.count() == 4
    finally:
        win.close()


def test_visual_progress_and_edits_clear_stale_preview(qtbot, lab):
    from aibox.ui.main_window import MainWindow
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    try:
        assert win.open_project(lab.path)
        page = win.automation_page
        page.preview_board(flow(lab))
        editor = page.designer
        assert 'SIM' in page.output.toPlainText()
        editor.steps.setCurrentRow(3)
        editor.params.item(0, 1).setText('NEW-PORT')
        assert 'SIM' not in page.output.toPlainText()
        assert json.loads(page.editor.toPlainText())['steps'][3]['params']['port'] == 'NEW-PORT'
        page.editor.setPlainText(json.dumps(dict(version=1, name='local', steps=[
            dict(id='s', type='mark', params=dict(text='check')), dict(id='b', type='wait', params=dict(seconds=0))])))
        page.run()
        qtbot.waitUntil(lambda: not page.active)
        assert all('通过' in editor.steps.item(i).text() for i in range(2))
        editor.steps.setCurrentRow(1)
        editor.params.item(0, 1).setText('bad')
        page.run()
        assert not page.active and '待修正' in editor.status.text()
    finally:
        win.close()


@pytest.mark.parametrize('backend', ['xmodem', 'ymodem'])
def test_uart_monitors_existing_handle_without_reset_or_duplicate_write(
        tmp_path, monkeypatch, backend):
    from aibox.core.flash_job import worker
    from aibox.flash import uart
    calls = []

    class Receiver:
        timeout = 1
        def __enter__(self):
            calls.append('open')
            return self
        def __exit__(self, *_):
            calls.append('close')
        def read(self, n):
            calls.append('read')
            return b'READY'

    def transfer(self, path):
        calls.append('transfer')
        return True

    monkeypatch.setattr('serial.Serial', lambda **kwargs: Receiver())
    monkeypatch.setattr(uart.YmodemFlasher, 'flash', transfer)
    monkeypatch.setattr(uart.XmodemFlasher, 'flash', transfer)
    monkeypatch.setenv('APPDATA', str(tmp_path))
    request, reply = tmp_path / 'req.json', tmp_path / 'resp.json'
    request.write_text(json.dumps(dict(backend=backend, firmware_path='sim.bin', port='SIM', baud=115200,
        startup=dict(reset=False, expect='READY', timeout=.2), response=str(reply))))
    assert worker(str(request)) == 0
    data = json.loads(reply.read_text(encoding='utf8'))
    assert data['startup']['expected_found'] and data['verified'] is False
    assert calls == ['open', 'transfer', 'read', 'close']


def test_version_cannot_be_dragged_ahead_of_boot_validation(lab):
    doc = flow(lab)
    doc['steps'].insert(0, doc['steps'].pop())
    with pytest.raises(ValueError, match='after'):
        validate_task(doc)


def test_device_identity_is_checked_again_in_flash_worker_before_io(tmp_path, monkeypatch):
    from aibox.core.flash_job import worker
    monkeypatch.setattr('aibox.core.board_profiles.enumerate_ports', lambda: [])
    monkeypatch.setattr('serial.Serial', lambda **kw: pytest.fail('must not open a swapped port'))
    monkeypatch.setenv('APPDATA', str(tmp_path))
    reply, request = tmp_path / 'result.json', tmp_path / 'req.json'
    request.write_text(json.dumps(dict(port='SIM', baud=115200, usb={'serial': 'removed'},
                                      backend='ymodem', firmware_path='unread.bin', response=str(reply))))
    assert worker(str(request)) == 1
    assert '匹配' in json.loads(reply.read_text(encoding='utf8'))['error']
