"""Board rules, read-only USB discovery and explicit port application."""
import json
from types import SimpleNamespace

import pytest
from serial.tools import list_ports

from aibox.cli.__main__ import main
from aibox.core.device_profiles import DeviceProfiles, execute
from aibox.core.workspace import MemoryStore, Project


RULE = dict(usb=dict(vid='1A86', pid='7523', serial='A'),
            firmware='release/unit.bin', flash=dict(backend='daplink', target='stm32f103c8'),
            verify=dict(boot='READY', command='version', expect='v1.2', timeout=8))


def port(device, serial, vid=0x1a86, pid=0x7523):
    return SimpleNamespace(device=device, vid=vid, pid=pid, serial_number=serial, description='USB')


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))


@pytest.fixture
def board(tmp_path):
    return Project.create(tmp_path / 'fixture.json', 'fixture', dict(port='OLD', baud=115200))


def test_board_roundtrip_rebases_build_but_not_relative_artifact(board, tmp_path):
    manager = DeviceProfiles(board)
    settings = dict(port='COM1', stm32=dict(build=dict(project_dir='source', build_dir='out')))
    manager.save('Board', settings, 'unit', 'F103', board_config=RULE)
    saved = DeviceProfiles(Project.open(board.path)).get('unit')
    assert saved['board_config'] == RULE
    manager.save('Renamed', saved['settings'], 'unit')
    assert manager.get('unit')['board_config'] == RULE
    output = tmp_path / 'parts' / 'device.json'
    manager.export_file('unit', output)
    data = json.loads(output.read_text(encoding='utf8'))
    assert data['board_config'] == RULE
    assert data['settings']['stm32']['build']['project_dir'] == '../source'
    second = DeviceProfiles(Project.create(tmp_path / 'new.json', 'another', {}))
    assert second.import_file(output)['board_config'] == RULE
    manager.save('Legacy', {}, 'old')
    assert 'board_config' not in manager.get('old')


@pytest.mark.parametrize('rule', [
    {'usb': {}}, {'usb': {'vid': '1a86'}}, {'usb': {'vid': True, 'pid': '0001'}},
    {'usb': {'serial': '   '}}, {'usb': {'vid': 'FFFFF', 'pid': '0001'}},
    {'verify': {'command': 'update'}}, {'verify': {'timeout': float('nan')}},
    {'verify': {'boot': 'READY', 'timeout': 61}},
    {'verify': {'command': 'run\nreset', 'expect': 'yes'}},
    {'firmware': '../old.bin'}, {'firmware': 'C:\\old.bin'}, {'firmware': 'tmp/*.bin'},
    {'firmware': 'file.elf'}, {'flash': {'backend': 'unknown'}}, {'tool': 'script'},
])
def test_invalid_board_rule_never_writes(board, rule):
    before = board.path.read_bytes()
    with pytest.raises(ValueError):
        DeviceProfiles(board).save('Bad', {}, 'unit', board_config=rule)
    assert board.path.read_bytes() == before


def test_usb_match_explicit_apply_and_bound_task_do_not_open_serial(board, monkeypatch, capsys):
    ports = [port('COM8', 'B'), port('COM9', 'A'), port('COM10', 'A', pid=0x1000)]
    monkeypatch.setattr(list_ports, 'comports', lambda: ports)
    manager = DeviceProfiles(board)
    task = dict(version=1, name='serial', steps=[dict(id='a', type='serial',
                params=dict(port='@device.port', baud=115200, text='AT'))])
    manager.save('A', dict(port='COM2', automation=dict(document=json.dumps(task))), 'one', board_config=RULE)
    manager.save('B', {}, 'two', board_config=dict(usb=dict(vid=0x1a86, pid='0x7523')))
    manager.save('C', {}, 'three', board_config=dict(usb=dict(serial='MISSING')))
    manager.save('Legacy', {}, 'old')
    initial = board.path.read_bytes()
    assert main(['device', 'scan', '--project', str(board.path)]) == 0
    result = json.loads(capsys.readouterr().out)
    matches = {m['profile_id']: m for m in result['matches']}
    assert matches['one']['ports'] == ['COM9'] and matches['one']['state'] == 'matched'
    assert matches['two']['state'] == 'ambiguous' and set(matches['two']['ports']) == {'COM8', 'COM9'}
    assert matches['three']['state'] == 'missing'
    assert matches['old']['state'] == 'unconfigured'
    assert board.path.read_bytes() == initial
    with pytest.raises(ValueError, match='匹配'):
        execute(board, 'select', 'one', dict(port='COM8'))
    assert board.path.read_bytes() == initial
    execute(board, 'select', 'one', dict(port='COM9'))
    project = Project.open(board.path)
    assert project.settings()['port'] == 'COM9'
    assert DeviceProfiles(project).task('one')['document']['steps'][0]['params']['port'] == 'COM9'
    ports.clear()
    with pytest.raises(ValueError, match='匹配'):
        execute(project, 'select', 'one', dict(port='COM9'))


def test_gui_selects_only_after_confirmation_and_rechecks_identity(qtbot, board, monkeypatch):
    from aibox.ui.main_window import MainWindow
    ports = [port('COM7', 'A'), port('COM8', 'B')]
    monkeypatch.setattr(list_ports, 'comports', lambda: ports)
    DeviceProfiles(board).save('Unit', dict(port='COM1', baud=57600), 'unit',
                               board_config=dict(usb=dict(vid='1A86', pid='7523')))
    win = MainWindow(cfg=MemoryStore(), open_port_fn=lambda *_: pytest.fail('No port open'))
    qtbot.addWidget(win)
    try:
        assert win.open_project(board.path)
        page = win.devices_page
        page.scan_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert page.matches.count() == 2 and page.matches.currentIndex() == -1
        assert not page.apply_match.isEnabled() and win.port_box.currentText() == 'OLD'
        page.matches.setCurrentIndex(0)
        ports[0] = port('COM7', 'different')
        page.apply_match.click()
        qtbot.waitUntil(lambda: not page.active)
        assert win.port_box.currentText() == 'OLD' and '变化' in page.output.toPlainText()
        page.scan_button.click()
        qtbot.waitUntil(lambda: not page.active)
        page.matches.setCurrentIndex(1)
        page.apply_match.click()
        qtbot.waitUntil(lambda: not page.active)
        assert win.port_box.currentText() == 'COM8' and win._sender is None
        assert Project.open(board.path).settings()['port'] == 'COM8'
    finally:
        win.close()


def test_gui_reads_identifiers_and_recognizes_another_profile_without_switching(qtbot, board, monkeypatch):
    from aibox.ui.main_window import MainWindow
    ports = [port('COM6', 'A')]
    monkeypatch.setattr(list_ports, 'comports', lambda: ports)
    manager = DeviceProfiles(board)
    manager.save('Not connected', dict(port='COM3'), 'other', board_config={'usb': {'serial': 'Z'}})
    manager.save('Board A', dict(port='COM1', baud=115200), 'unit', board_config=RULE)
    win = MainWindow(cfg=MemoryStore())
    qtbot.addWidget(win)
    try:
        assert win.open_project(board.path)
        page = win.devices_page
        assert page.profile_id() == 'other'
        page.scan_button.click()
        qtbot.waitUntil(lambda: not page.active)
        assert page.matches.count() == 1 and 'Board A' in page.matches.currentText()
        assert page.profile_id() == 'other' and win.port_box.currentText() == 'OLD'
        page.apply_match.click()
        qtbot.waitUntil(lambda: not page.active)
        assert win.port_box.currentText() == 'COM6' and page.profile_id() == 'unit'
        assert page.board_fields.value() == RULE
        ports[:] = [port('COM9', 'new-serial')]
        page.scan_button.click()
        qtbot.waitUntil(lambda: not page.active)
        page.ports.setCurrentIndex(0)
        page.copy_usb.click()
        assert page.board_fields.value()['usb']['serial'] == 'new-serial'
        assert DeviceProfiles(Project.open(board.path)).get('unit')['board_config'] == RULE
        page.save()
        assert DeviceProfiles(Project.open(board.path)).get('unit')['board_config']['usb']['serial'] == 'new-serial'
        assert win._sender is None
    finally:
        win.close()


def test_active_board_context_links_device_actions_without_usb_serial_or_commands(board, tmp_path):
    from aibox.core.collaboration import export_context
    manager = DeviceProfiles(board)
    config = dict(RULE, usb=dict(serial='SERIAL_PRIVATE'),
                  verify=dict(boot='READY', command='private_command', expect='v1.0'))
    manager.save('Sensor', dict(port='COM7', baud=115200), 'a', board='F103', board_config=config)
    assert main(['device', 'select', '--id', 'a', '--project', str(board.path)]) == 0
    target = tmp_path / 'board-summary.json'
    export_context(target, board.log_dir, project=Project.open(board.path))
    summary = json.loads(target.read_text(encoding='utf8'))
    assert summary['device']['board'] == 'F103'
    assert summary['device']['firmware'] == ['unit.bin']
    assert 'private_command' not in str(summary) and 'SERIAL_PRIVATE' not in str(summary)
    assert any(e['operation'] == 'device' for e in summary['events'])
