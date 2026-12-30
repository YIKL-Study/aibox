import json
import shutil
import threading
from pathlib import Path

import pytest
from aibox.core.config import ConfigStore
from aibox.core.workspace import Project, ProjectStore, MemoryStore, FORMAT, project_values
from aibox.core.log_writer import LogWriter
from aibox.core.runtime_info import read_runtime, write_runtime
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def test_project_relative_paths_move_and_backup(tmp_path):
    root = tmp_path / 'original'
    root.mkdir()
    firmware = root / '固件.bin'
    firmware.write_bytes(b'ABC')
    project = Project.create(root / 'board.aibox.json', '板子', dict(
        port='COM9', baud=57600, flash={'boot_firmware': str(firmware)},
        firmware_tools={'sources': [[str(firmware), '0x08000000']], 'output': str(root / 'out.hex')},
    ))
    assert project.data['settings']['flash']['boot_firmware'] == '固件.bin'
    project.save({**project.settings(), 'port': 'COM10'})
    backup = project.path.with_suffix('.json.bak')
    assert backup.exists()
    assert json.loads(backup.read_text(encoding='utf-8'))['settings']['port'] == 'COM9'
    moved = tmp_path / 'moved'
    shutil.copytree(root, moved)
    reopened = Project.open(moved / project.path.name)
    assert reopened.settings()['flash']['boot_firmware'] == str(moved / '固件.bin')
    assert reopened.log_dir == moved / 'logs' / 'board.aibox'
    assert project.log_dir != reopened.log_dir
    with pytest.raises(ValueError):
        Project.create(project.path, 'duplicate', {})


def test_layered_preferences_do_not_leak_projects(tmp_path):
    global_store = MemoryStore(dict(port='GLOBAL', baud=115200, calculators={'global': True},
                                    ui={'font_size': 14, 'plot_pattern': 'old'}, custom='keep'))
    project = Project.create(tmp_path / 'board.json', 'Board', dict(port='P', baud=9600, ui={'plot_pattern': 'temp=(.*)'}))
    store = ProjectStore(project, global_store, dict(port='DEFAULT', serial_params={'databits': '8'}, clean={'keep_days': 0}, ui={'plot_pattern': '', 'frame_fields': ''}))
    assert store.load()['ui']['font_size'] == 14
    assert store.load()['port'] == 'P'
    loaded = store.load()
    loaded['port'] = 'P2'
    loaded['ui']['font_size'] = 16
    loaded['ui']['plot_pattern'] = 'new=(.*)'
    store.save(loaded)
    assert global_store.load()['port'] == 'GLOBAL'
    assert global_store.load()['ui']['plot_pattern'] == 'old'
    assert global_store.load()['ui']['font_size'] == 16
    assert global_store.load()['custom'] == 'keep'
    assert project.settings()['port'] == 'P2'
    assert 'calculators' not in project.data['settings']


@pytest.mark.parametrize('change', [
    {'version': 2}, {'format': 'other'}, {'settings': []},
    {'settings': {'baud': -1}}, {'settings': {'ui': {'frame_fields': 123}}},
    {'settings': {'clean': {'total_mb': -1}}}, {'log_dir': ''},
])
def test_invalid_or_future_project_rejected(tmp_path, change):
    data = dict(format=FORMAT, version=1, name='board', log_dir='logs/board', settings={})
    data.update(change)
    path = tmp_path / 'bad.json'
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        Project.open(path)


def test_export_rebases_paths_preserves_extensions(tmp_path):
    source = Project.create(tmp_path / 'a.json', 'A', dict(flash={'probe_firmware': str(tmp_path / 'fw.hex')}))
    source.data['extension'] = {'future': True}
    exported = source.export(tmp_path / 'elsewhere' / 'copy.json')
    assert exported.settings()['flash']['probe_firmware'] == str(tmp_path / 'fw.hex')
    assert exported.log_dir == source.log_dir
    assert exported.data['extension'] == {'future': True}


def test_gui_projects_isolate_logs_settings_and_restore_global(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'appdata'))
    global_store = ConfigStore(tmp_path / 'global.json')
    global_store.save(dict(port='GLOBAL', baud=115200, ui={'font_size': 12}, custom_extension='keep'))
    global_writer = LogWriter(tmp_path / 'global-logs')
    write_runtime(global_writer.log_dir, bridge_port=12345)
    win = MainWindow(cfg=global_store, writer=global_writer)
    qtbot.addWidget(win)
    try:
        a, b = tmp_path / 'a.aibox.json', tmp_path / 'b.aibox.json'
        win.port_box.setCurrentText('PORT_A')
        win._set_serial_filters(['global'], [])
        win.plot_pattern_edit.setText('A=(.*)')
        assert win.create_project(a), win.statusBar().currentMessage()
        log_a = Path(win._log_dir)
        win._set_serial_filters(['aa', 'bb'], ['cc'])
        win.filter_mode_box.setCurrentText('HEX')
        win._writer.push('RX', b'only-A')
        win.log_view.setPlainText('only-A')
        win.flash_input.setText(str(tmp_path / 'fw-A.hex'))
        win.quick_btns[0].setProperty('preset', 'CMD-A')
        win._history = ['HISTORY-A']
        win.frame_fields_edit.setText('temp:2:u16le')
        assert win.create_project(b), win.statusBar().currentMessage()
        assert win.log_view.toPlainText() == ''
        assert Path(win._log_dir) != log_a
        win.port_box.setCurrentText('PORT_B')
        win._set_serial_filters([], ['heartbeat', 'DEBUG'])
        win.filter_mode_box.setCurrentText('原文')
        win.plot_pattern_edit.clear()
        win.flash_input.clear()
        win.frame_fields_edit.clear()
        win.quick_btns[0].setProperty('preset', 'CMD-B')
        win._history = []
        win._writer.push('RX', b'only-B')
        log_b = Path(win._log_dir)
        assert win.open_project(a), win.statusBar().currentMessage()
        assert win.port_box.currentText() == 'PORT_A'
        filters = win._collect_settings()['ui']
        assert filters['filter_include'] == ['aa', 'bb']
        assert filters['filter_exclude'] == ['cc']
        assert filters['filter_mode'] == 'HEX'
        assert win.plot_pattern_edit.text() == 'A=(.*)'
        assert win.flash_input.text() == str(tmp_path / 'fw-A.hex')
        assert win.quick_btns[0].property('preset') == 'CMD-A'
        assert win._history == ['HISTORY-A']
        assert win.frame_fields_edit.text() == 'temp:2:u16le'
        info = read_runtime()
        assert info['log_dir'] == str(log_a)
        assert info['project_path'] == str(a)
        assert info['bridge_port'] == 12345
        assert win.open_project(b)
        filters = win._collect_settings()['ui']
        assert filters['filter_include'] == []
        assert filters['filter_exclude'] == ['heartbeat', 'DEBUG']
        assert filters['filter_mode'] == '原文'
        assert win.plot_pattern_edit.text() == ''
        assert win.flash_input.text() == ''
        assert win.frame_fields_edit.text() == ''
        assert win._history == []
        assert win._close_project_action()
        assert win.port_box.currentText() == 'PORT_A'  # 新建 A 前保存的全局现场。
        filters = win._collect_settings()['ui']
        assert filters['filter_include'] == ['global']
        assert filters['filter_exclude'] == []
        assert filters['filter_mode'] == '原文'
        assert win._writer is global_writer
        assert global_store.load()['custom_extension'] == 'keep'
        assert read_runtime()['project_path'] is None
        assert 'only-A' in ''.join(p.read_text() for p in log_a.glob('*.log'))
        assert 'only-B' not in ''.join(p.read_text() for p in log_a.glob('*.log'))
        assert 'only-B' in ''.join(p.read_text() for p in log_b.glob('*.log'))
        assert global_store.load()['recent_projects'][0] == str(b)
    finally:
        win.close()
        global_writer.close()


def test_busy_or_invalid_switch_preserves_current_session(qtbot, tmp_path):
    fake = FastFakeSerial()
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(open_port_fn=lambda *a, **k: fake, writer=writer)
    qtbot.addWidget(win)
    target = Project.create(tmp_path / 'next.json', 'Next', {'port': 'NEW'})
    try:
        win.handle_open()
        reader = win._reader
        assert not win.open_project(target.path)
        assert win._reader is reader and fake.is_open
        assert win._project is None and win._writer is writer
        win.handle_close()
        qtbot.waitUntil(lambda: win._serial_closing is None)
        win._flash_busy = True
        assert not win.open_project(target.path)
        win._flash_busy = False
        assert win.open_project(target.path)
        current = win._writer
        assert not win.open_project(tmp_path / 'missing.json')
        assert win._writer is current and current.is_alive()
        lock = threading.Event()
        lock.set()
        class Busy:
            def is_alive(self):
                return lock.is_set()
        win.data_page._hash_thread = Busy()
        assert not win._close_project_action()
        lock.clear()
        assert win._close_project_action()
    finally:
        win.close()
        writer.close()


def test_sparse_project_defaults_do_not_inherit_other_project(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        first = Project.create(tmp_path / 'a.json', 'A', dict(port='A', ui={'forward_addr': '1.2.3.4:5', 'plot_pattern': 'A', 'frame_fields': 'a:1:u8'}))
        empty = Project.create(tmp_path / 'empty.json', 'Empty', {})
        assert win.open_project(first.path)
        assert win.open_project(empty.path)
        assert win.forward_addr_edit.text() == ''
        assert win.plot_pattern_edit.text() == ''
        assert win.frame_fields_edit.text() == ''
    finally:
        win.close()


def test_cli_import_export_and_invalid_project(tmp_path, capsys):
    from aibox.cli.__main__ import main
    legacy = tmp_path / 'config.json'
    legacy.write_text(json.dumps({'port': 'COM7', 'flash': {'probe_firmware': 'fw.hex'}}))
    original = legacy.read_bytes()
    project = tmp_path / 'sub' / 'board.aibox.json'
    assert main(['project', 'create', '--out', str(project), '--name', 'Board', '--config', str(legacy)]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output['settings']['flash']['probe_firmware'] == str(tmp_path / 'fw.hex')
    assert main(['project', 'info', str(project)]) == 0
    assert json.loads(capsys.readouterr().out)['name'] == 'Board'
    exported = tmp_path / 'copy.json'
    assert main(['project', 'export', str(project), '--out', str(exported)]) == 0
    capsys.readouterr()
    assert legacy.read_bytes() == original
    assert main(['project', 'info', str(legacy)]) == 1
    assert capsys.readouterr().err


def test_gui_import_legacy_and_backup_global(qtbot, tmp_path, monkeypatch):
    from aibox.ui.workspace import QFileDialog
    global_store = ConfigStore(tmp_path / 'global.json')
    global_store.save({'port': 'GLOBAL', 'baud': 115200})
    global_original = global_store.path.read_bytes()
    legacy = tmp_path / 'legacy' / 'config.json'
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({'port': 'IMPORTED', 'baud': 57600, 'flash': {'probe_firmware': 'fw.hex'}}))
    original = legacy.read_bytes()
    target = tmp_path / 'new' / 'board.aibox.json'
    win = MainWindow(cfg=global_store)
    qtbot.addWidget(win)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: (str(legacy), ''))
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(target), ''))
    win._import_legacy_dialog()
    assert win._project is not None, win.statusBar().currentMessage()
    assert win._project.name == 'board'
    assert win.port_box.currentText() == 'IMPORTED'
    assert win.flash_input.text() == str(legacy.parent / 'fw.hex')
    assert legacy.read_bytes() == original
    assert global_store.path.with_suffix('.json.bak').read_bytes() == global_original
    win.close()


def test_failed_log_directory_and_queued_tasks_do_not_switch(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    target = Project.create(tmp_path / 'board.json', 'Board', {'port': 'NEW'})
    win.data_page.hash_button.setEnabled(False)  # 线程已退出但完成信号尚未处理。
    assert not win.open_project(target.path)
    win.data_page.hash_button.setEnabled(True)
    bad_dir = tmp_path / 'not-a-directory'
    bad_dir.write_text('preserve')
    data = json.loads(target.path.read_text())
    data['log_dir'] = 'not-a-directory/logs'
    target.path.write_text(json.dumps(data))
    original = win.port_box.currentText()
    assert not win.open_project(target.path)
    assert win._project is None
    assert win.port_box.currentText() == original
    assert bad_dir.read_text() == 'preserve'
    win.close()


def test_switch_keeps_window_size_and_failed_save_keeps_window(qtbot, tmp_path, monkeypatch):
    win = MainWindow(cfg=ConfigStore(tmp_path / 'global.json'))
    qtbot.addWidget(win)
    win.resize(1300, 850)
    target = Project.create(tmp_path / 'board.json', 'Board', {})
    assert win.open_project(target.path)
    assert win.width() == 1300 and win.height() == 850
    win.show()
    saved = win._cfg.save

    def fail(data):
        raise OSError('read-only test')

    monkeypatch.setattr(win._cfg, 'save', fail)
    assert not win.close()
    assert '保存失败' in win.statusBar().currentMessage()
    # 即使原文件不能保存，也可以导出当前现场到新文件。
    win.flash_input.setText(str(tmp_path / 'changed.hex'))
    exported = win._project.export(tmp_path / 'exported.json', win._workspace_snapshot())
    assert exported.settings()['flash']['probe_firmware'] == str(tmp_path / 'changed.hex')
    monkeypatch.setattr(win._cfg, 'save', saved)
    win.close()
