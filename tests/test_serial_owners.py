"""Serial claims must match across GUI, CLI routing, and runtime discovery."""
import json
import os
import threading

import pytest

from aibox.cli.__main__ import main
from aibox.core import runtime_info as runtime
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial
from tests.test_modbus import GuiClient, set_field


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    runtime.write_runtime(tmp_path, bridge_port=12345)
    opened = []

    def opener(port, baud, **kwargs):
        driver = FastFakeSerial()
        opened.append((port, driver))
        return driver

    win = MainWindow(open_port_fn=opener)
    qtbot.addWidget(win)
    win.port_box.setCurrentText('COM3')
    try:
        yield win, opened
    finally:
        win.close()
        runtime.clear_runtime()


def open_lane(qtbot, win, port, key='a'):
    lane = win.dual_serial_page.lanes[key]
    lane.port.setEditText(port)
    lane.toggle()
    qtbot.waitUntil(lane.send_button.isEnabled)
    return lane


def test_where_and_ctrl_show_observers_separately_from_owners(window, qtbot, capsys):
    win, opened = window
    win.handle_open()
    view = win.dual_serial_page.lanes['a']
    view.port.setEditText('COM3')
    view.toggle()
    right = open_lane(qtbot, win, 'COM4', 'b')
    assert main(['where']) == 0
    instance, = json.loads(capsys.readouterr().out)
    claims = instance['serial_owners']
    assert [(c['port'], c['owner'], c['observers']) for c in claims] == [
        ('COM3', 'main', ['dual_a']), ('COM4', 'dual_b', [])]
    assert all(c['state'] == 'connected' and c['pid'] == os.getpid() for c in claims)
    assert win._bridge_handle({'cmd': 'status'})['serial_owners'] == claims
    status = win._bridge_handle({'cmd': 'status', 'port': 'COM4'})
    assert status['ok'] and status['port'] == 'COM4' and status['owner'] == 'dual_b'
    assert not win._bridge_handle({'cmd': 'close', 'port': 'COM4'})['ok']
    assert runtime.select_gui_bridge('status', 'COM4')['pid'] == os.getpid()
    assert runtime.select_gui_bridge('send', 'COM3')['pid'] == os.getpid()
    assert len(opened) == 2
    view.toggle()
    right.toggle()
    qtbot.waitUntil(lambda: view.session is None and right.session is None)
    assert main(['where']) == 0
    remaining, = json.loads(capsys.readouterr().out)[0]['serial_owners']
    assert remaining['owner'] == 'main' and not remaining['observers']


@pytest.mark.parametrize('action', ['send', 'open', 'close'])
def test_independent_lane_cannot_be_mistaken_for_idle_main(monkeypatch, action):
    instance = dict(pid=os.getpid() + 1, bridge_port=4444, connected=False,
                    serial_lanes=[dict(owner='dual_a', port='COM3', baud=9600, state='opening')])
    monkeypatch.setattr(runtime, 'list_runtime', lambda: [instance])
    requested = r'\\.\com3' if os.name == 'nt' else 'COM3'
    with pytest.raises(ValueError, match='双串口 A'):
        runtime.select_gui_bridge(action, requested, owner_only=True)
    assert runtime.serial_port_in_use(requested)
    assert not runtime.serial_port_in_use('COM30')


def test_occupancy_dialog_lists_independent_and_foreign_owners(window, qtbot, monkeypatch):
    win, _ = window
    open_lane(qtbot, win, 'COM5')
    remote = dict(pid=os.getpid() + 1, modbus=dict(mode='rtu', connected=True, port='COM8'))
    monkeypatch.setattr(runtime, 'list_runtime', lambda **kw: [remote])
    win.btn_serial_owners.click()
    dialog = win.serial_owners_dialog
    assert dialog.isVisible() and dialog.table.rowCount() == 2
    rows = {dialog.table.item(i, 0).text(): i for i in range(dialog.table.rowCount())}
    dialog.table.selectRow(rows['COM8'])
    assert not dialog.locate.isEnabled()
    dialog.table.selectRow(rows['COM5'])
    dialog.locate.click()
    assert win.toolbox.current_tool == 'dual_serial'
    assert win.dual_serial_page.lanes['a'].send_button.isEnabled()


def test_dual_port_blocks_other_tools_before_releasing_main(window, qtbot):
    win, opened = window
    open_lane(qtbot, win, 'COM5')
    win.handle_open()
    main_sender = win._sender
    esp = win.esp_page
    esp.port.setCurrentText('COM5')
    esp.runner = lambda *a, **kw: dict(ok=True)
    esp.run('detect')
    assert not esp.active and '双串口 A' in esp.output.toPlainText()
    assert win._sender is main_sender
    automation = win.automation_page
    automation.editor.setPlainText(json.dumps(dict(version=1, name='conflict', steps=[
        dict(type='serial', id='call', params={'port': 'COM5', 'text': 'AT'})])))
    automation.run()
    assert '双串口 A' in automation.output.toPlainText() and not automation.active
    assert win._sender is main_sender
    win.handle_close()
    qtbot.waitUntil(lambda: win._serial_closing is None)
    modbus = win.modbus_page
    modbus.client_factory = GuiClient
    set_field(modbus, 'mode', 'rtu')
    set_field(modbus, 'port', 'COM5')
    modbus.toggle_connection()
    assert '双串口 A' in modbus.state_label.text() and not modbus.owns_serial
    assert len(opened) == 2


def test_rtu_exclusivity_also_applies_in_the_other_direction(window, qtbot):
    win, opened = window
    modbus = win.modbus_page
    modbus.client_factory = GuiClient
    set_field(modbus, 'mode', 'rtu')
    set_field(modbus, 'port', 'COM5')
    modbus.toggle_connection()
    qtbot.waitUntil(lambda: not modbus._busy)
    assert modbus.owns_serial
    lane = win.dual_serial_page.lanes['a']
    lane.port.setEditText('COM5')
    lane.toggle()
    assert lane.session is None and 'Modbus RTU' in lane.status.text()
    assert not opened
    open_lane(qtbot, win, 'COM6')
    assert len(opened) == 1


def test_driver_release_keeps_original_port_reserved(window, qtbot):
    win, opened = window
    win.handle_open()
    release = threading.Event()
    opened[0][1].close = lambda: release.wait(3)
    win.port_box.setEditText('COM99')
    try:
        win.handle_close()
        state = runtime.read_runtime()
        assert state['port'] == 'COM3' and state['closing']
        assert win._bridge_handle({'cmd': 'status'})['serial_owners'][0]['state'] == 'closing'
        lane = win.dual_serial_page.lanes['a']
        lane.port.setEditText('COM3')
        lane.toggle()
        assert lane.session is None and '释放' in lane.status.text()
    finally:
        release.set()
    qtbot.waitUntil(lambda: win._serial_closing is None)
    assert not win._bridge_handle({'cmd': 'status'})['serial_owners']


def test_activity_reports_dual_port_without_bridge_or_private_fields(window, qtbot):
    from aibox.core.collaboration import device_owners
    win, _ = window
    open_lane(qtbot, win, 'COM6')
    row, = device_owners()
    assert row['owner'] == 'dual_a' and row['port'] == 'COM6'
    assert row['connected'] and 'bridge_port' not in row and 'log_dir' not in row


def test_idle_gui_publishes_recovery_preference_and_no_claims(window, capsys):
    win, _ = window
    assert main(['where']) == 0
    info, = json.loads(capsys.readouterr().out)
    assert not info['serial_reconnect']['enabled'] and info['serial_owners'] == []
    assert info['serial_reconnect'] == win._bridge_handle({'cmd': 'status'})['serial_reconnect']
