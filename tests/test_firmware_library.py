"""Firmware archives and write evidence. No physical targets."""
from pathlib import Path
from types import SimpleNamespace
import hashlib
import json
import threading

import pytest

from aibox.cli.__main__ import main
from aibox.core.firmware_library import Library, archive_build, flash_file


@pytest.fixture
def lib(tmp_path, monkeypatch):
    monkeypatch.setenv('AIBOX_FIRMWARE_DIR', str(tmp_path / 'local'))
    return Library()


@pytest.fixture
def fw(tmp_path):
    path = tmp_path / 'motor.bin'
    path.write_bytes(b'\x01\x02\x03')
    return path


def test_archive_deduplicates_content_and_survives_rebuild(lib, fw):
    first = lib.add(fw, label='试产版', base=32)
    second = lib.add(fw, label='备份', base=32)
    assert first['id'] != second['id']
    assert first['size'] == 3 and first['sha256'] == hashlib.sha256(fw.read_bytes()).hexdigest()
    assert first['built_at'] and first['saved_at'] and first['origin'] == 'manual'
    assert len(list((lib.root / 'images').glob('*.bin'))) == 1
    fw.write_bytes(b'\x01\x03\x03')
    third = lib.add(fw, base=32)
    assert len(lib.versions()) == 3
    diff = lib.diff(first['id'], third['id'])
    assert diff['different_bytes'] == 1 and diff['samples'][0]['address'] == 33
    with lib.checked(first['id']) as (path, item):
        assert Path(path).read_bytes() == b'\x01\x02\x03' and item == first
    assert not Path(path).exists()


def test_checked_rejects_corruption_before_write(lib, fw):
    selected = lib.add(fw)
    next((lib.root / 'images').glob('*.bin')).write_bytes(b'bad')
    with pytest.raises(ValueError, match='校验'):
        lib.flash(None, 'daplink', lambda p: pytest.fail('wrote corrupt image'),
                  board_id='B1', version_id=selected['id'])
    assert not lib.history()


@pytest.mark.parametrize('value', ['..', 'a' * 31, '/x.bin', None])
def test_no_arbitrary_archive_paths(lib, value):
    with pytest.raises(ValueError):
        lib.get(value)


def test_verified_requires_matching_evidence_and_explicit_board(lib, fw):
    version = lib.add(fw)
    def success(path):
        assert Path(path).name == fw.name
        return dict(ok=True, verified=True, probe_id='D01', sha256=version['sha256'])
    result = lib.flash(None, 'daplink', success, version_id=version['id'], board_id='B1')
    assert result['flash_state'] == 'verified' and result['version_id'] == version['id']
    assert lib.last('B1')['version_id'] == version['id']
    assert lib.last('D01') is None
    untracked = lib.flash(fw, 'daplink', success)
    assert untracked['flash_state'] == 'verified' and lib.last('D01') is None
    with pytest.raises(ValueError, match='校验'):
        lib.flash(fw, 'daplink', lambda p: dict(ok=True, verified=True, sha256='bad'), board_id='B1')
    with pytest.raises(TimeoutError):
        lib.flash(fw, 'daplink', lambda p: (_ for _ in ()).throw(TimeoutError('超时')), board_id='B1')
    for backend, outcome, state in [
            ('ymodem', success(fw), 'transferred'),
            ('xmodem', dict(ok=True), 'transferred'),
            ('daplink', dict(ok=True), 'unverified'),
            ('daplink', dict(ok=False), 'failed'),
            ('daplink', dict(**success(fw), startup={'expected_found': False}), 'boot_failed')]:
        res = lib.flash(fw, backend, lambda p: outcome, board_id='B1')
        assert res['flash_state'] == state
    assert len(lib.history('B1')) == 8
    assert lib.last('B1')['version_id'] == version['id']
    assert lib.history('B1')[0]['state'] == 'boot_failed'


def test_cancellation_during_job_is_not_success(lib, fw):
    stop = threading.Event()
    def action(path):
        stop.set()
        raise ValueError('任务停止')
    with pytest.raises(ValueError):
        lib.flash(fw, 'daplink', action, cancel=stop, board_id='B9')
    assert lib.history()[0]['state'] == 'cancelled' and lib.last('B9') is None


def test_direct_flash_copies_before_access_and_records_evidence(lib, fw):
    digest = hashlib.sha256(fw.read_bytes()).hexdigest()
    def write(path, progress, **options):
        fw.write_bytes(b'changed')
        assert Path(path).read_bytes() == b'\x01\x02\x03'
        assert options['base'] == 0x8000
        return True
    fl = SimpleNamespace(name='daplink', flash=write, verified_sha256=digest, actual_probe_id='P')
    res = flash_file(fl, fw, None, {'base': 0x8000}, board_id='motor')
    assert res['flash_state'] == 'verified'
    assert lib.last('motor')['probe_id'] == 'P'


def test_job_uses_private_copy_and_records_flash(lib, fw, monkeypatch):
    from aibox.core import flash_job
    def fake(backend, firmware_path, **kwargs):
        path = Path(firmware_path)
        assert path != fw
        return dict(ok=True, verified=True, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(flash_job, '_run_flash', fake)
    res = flash_job.run_flash('daplink', str(fw), board_id='lab')
    assert res['version_id'] == lib.last('lab')['version_id']


def test_only_fresh_outputs_archived(lib, fw, monkeypatch):
    from aibox.core.process_tools import fingerprint
    monkeypatch.setattr('aibox.core.firmware_library.git_head', lambda path: 'a' * 40)
    fresh = dict(fingerprint(fw), kind='bin', modified_during_build=True)
    result = dict(project_dir=str(fw.parent), status='passed',
                  artifacts=[fresh, dict(fresh, modified_during_build=False), dict(fresh, kind='map')])
    archive_build(result)
    item, = lib.versions()
    assert item['origin'] == 'build' and item['git_commit'] == 'a' * 40
    assert fresh['version_id'] == item['id']
    fw.write_bytes(b'new')
    archive_build(result)
    assert 'archive_error' in fresh and len(lib.versions()) == 1


def test_cli_can_check_but_never_implicitly_write(lib, fw, monkeypatch, capsys):
    assert main(['library', 'add', str(fw), '--label', 'r01', '--base', '0x4000']) == 0
    item = json.loads(capsys.readouterr().out)
    args = ['flash', '--version-id', item['id']]
    assert main(args + ['--check']) == 0
    assert json.loads(capsys.readouterr().out)['start'] == 0x4000
    calls = []
    def fake(self, path, **kw):
        calls.append(kw['base'])
        return True
    monkeypatch.setattr('aibox.flash.daplink.DaplinkFlasher.flash', fake)
    assert main(args) == main(args + ['--board', 'B1']) == main(args + ['--confirm']) == 1
    assert main(args + ['--board', 'B1', '--confirm', '--base', '0x12']) == 1
    assert not calls and not lib.history()
    assert main(args + ['--board', 'B1', '--confirm']) == 0
    assert calls == [0x4000] and lib.last('B1') is None
    assert main(['library', 'history', '--board', 'B1']) == 0
    assert main(['library', 'diff', item['id'], item['id']]) == 0
    assert main(['library', 'last', 'B1']) == 0


def test_gui_select_compare_and_confirm_before_reflash(lib, fw, qtbot, monkeypatch):
    from PySide6.QtCore import QItemSelectionModel
    from PySide6.QtWidgets import QMessageBox
    from aibox.ui.main_window import MainWindow
    first = lib.add(fw, label='初版')
    fw.write_bytes(b'abc')
    lib.add(fw, label='修订版')
    win = MainWindow()
    qtbot.addWidget(win)
    page = win.library_page
    win.show()
    win.toolbox.open_tool('library')
    qtbot.waitUntil(lambda: page.table.rowCount() == 2 and not page.active)
    page.table.selectRow(0)
    page.table.selectionModel().select(page.table.model().index(1, 0),
                                      QItemSelectionModel.Select | QItemSelectionModel.Rows)
    page.compare.click()
    qtbot.waitUntil(lambda: not page.active)
    assert '3 字节' in page.detail.toPlainText()
    page.table.clearSelection()
    page.table.selectRow(1)
    page.board.setText('B-01')
    page.stage.click()
    qtbot.waitUntil(lambda: first['id'] in win.flash_input.text())
    assert win.flash_board.text() == 'B-01'
    assert not lib.history()
    written = []
    def program(self, path, **kwargs):
        written.append(Path(path).read_bytes())
        self.verified_sha256 = first['sha256']
        return True
    monkeypatch.setattr('aibox.flash.daplink.DaplinkFlasher.flash', program)
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    win.btn_flash.click()
    assert not written and not lib.history()
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    win.btn_flash.click()
    qtbot.waitUntil(lambda: not win._flash_busy)
    assert written == [b'\x01\x02\x03']
    assert lib.last('B-01')['version_id'] == first['id']
    win.close()


def test_gui_boot_history_stays_unverified(lib, fw, qtbot, monkeypatch):
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    fake = SimpleNamespace(name='xmodem', flash=lambda path, **kw: True)
    monkeypatch.setattr(win, '_get_flasher', lambda *args, **kw: fake)
    win._task_params = dict(choice='xmodem', board_id='B-02', port='TEST')
    assert win._do_flash(str(fw), None)
    assert lib.history('B-02')[0]['state'] == 'transferred'
    assert lib.last('B-02') is None


def test_esp_multiple_images_one_verified_board_record(lib, fw, tmp_path, monkeypatch):
    from aibox.core import esp
    app = tmp_path / 'app.bin'
    app.write_bytes(b'app')
    calls = []
    def fake(action, port, files, **kw):
        assert action == 'flash'
        calls.append([(address, Path(path).read_bytes()) for address, path in files])
        return dict(ok=True, verified=kw['verify'])
    monkeypatch.setattr(esp, '_run_esp', fake)
    files = [(0x10000, str(app)), (0x1000, str(fw))]
    res = esp.run_esp('flash', 'TEST', files, chip='esp32s3', board_id='ESP1')
    first = lib.last('ESP1')
    assert first['backend'] == 'esp' and first['record_id'] == res['flash_record_id']
    assert [p['base'] for p in first['parts']] == [0x1000, 0x10000]
    assert len(lib.history()) == 1
    fw.write_bytes(b'new')
    app.unlink()
    args = dict(action='flash', port='TEST', record_id=first['record_id'], board_id='ESP1')
    with pytest.raises(ValueError):
        esp.run_esp(**args)
    with pytest.raises(ValueError):
        esp.run_esp(**args, confirm=True, files=files)
    assert len(calls) == 1
    esp.run_esp(**args, confirm=True, verify=False)
    assert calls[0] == calls[1] == [(0x1000, b'\x01\x02\x03'), (0x10000, b'app')]
    assert lib.history()[0]['state'] == 'unverified' and lib.last('ESP1') == first
    lib._image(first['parts'][1]).write_bytes(b'bad')
    with pytest.raises(ValueError, match='校验'):
        esp.run_esp(**args, confirm=True)
    assert len(calls) == 2
    with pytest.raises(ValueError, match='ESP'):
        lib.flash(None, 'daplink', lambda p: pytest.fail('wrong tool'),
                  board_id='ESP1', version_id=first['version_id'])


def test_board_id_round_trip_and_unit_defaults(lib, fw, qtbot):
    from aibox.ui.board_profiles import BoardFields
    from aibox.core.release_tools import unit_task
    fields = BoardFields()
    qtbot.addWidget(fields)
    profile = {'flash': {'backend': 'daplink', 'board_id': 'MOTOR-9'}}
    fields.load(profile)
    assert fields.value() == profile
    task = dict(name='production', version=1, steps=[dict(id='program', type='flash',
                params=dict(backend='daplink', firmware_path='@image.board'))])
    document = unit_task(task, [dict(id='board', address=0, path=str(fw))], 'ABC123', 'test')
    assert document['steps'][0]['params']['board_id'] == 'ABC123'


def test_historical_cli_and_esp_gui_stage_whole_set(lib, fw, qtbot, monkeypatch, capsys):
    from aibox.core import esp
    from aibox.ui.main_window import MainWindow
    from PySide6.QtWidgets import QMessageBox
    called = []
    def fake(action, port, files, **kw):
        called.append(files)
        return dict(ok=True, verified=True)
    monkeypatch.setattr(esp, '_run_esp', fake)
    first = esp.run_esp('flash', 'TEST', [(0x1000, str(fw))], board_id='ESP2')
    args = ['esp', 'flash', '--port', 'TEST', '--record-id', str(first['flash_record_id']),
            '--board', 'ESP2', '--log-dir', str(fw.parent / 'demo')]
    assert main(args) == 1
    assert main(args + ['--confirm']) == 0
    assert len(called) == 2
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    page = win.library_page
    win.toolbox.open_tool('library')
    qtbot.waitUntil(lambda: not page.active)
    page.mode.setCurrentIndex(1)
    qtbot.waitUntil(lambda: not page.active)
    page.stage.click()
    qtbot.waitUntil(lambda: win.esp_page.record.text() != '')
    assert win.esp_page.board.text() == 'ESP2'
    win.esp_page.port.setCurrentText('TEST')
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    win.esp_page.run('flash')
    assert len(called) == 2
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.Yes)
    win.esp_page.run('flash')
    qtbot.waitUntil(lambda: not win.esp_page.active)
    assert len(called) == 3
    win.close()


def test_custom_adapters_retain_control_of_their_own_formats(lib):
    calls = []
    def program(path, **params):
        calls.append(path)
        return True
    custom = SimpleNamespace(name='external', flash=program)
    result = flash_file(custom, 'board.custom', None, {})
    assert result['ok'] and result['flash_state'] == 'unverified'
    with pytest.raises(ValueError, match='自定义'):
        flash_file(custom, None, None, {}, version_id='a' * 32, board_id='board')
    assert calls == ['board.custom'] and not lib.history()
