"""USB recovery never guesses from a COM number or replays an old command."""
import json
import os
import threading

import pytest

from aibox.cli.__main__ import main
from aibox.core import board_profiles, runtime_info
from aibox.core.workspace import MemoryStore, Project
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def device(port='COM3', serial='private-serial'):
    return dict(port=port, vid='1A86', pid='7523', serial=serial)


@pytest.fixture
def rig(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    runtime_info.write_runtime(tmp_path, bridge_port=23456)
    devices = [device()]
    scans = []
    opened = []

    def enumerate_ports():
        scans.append(threading.get_ident())
        return list(devices)

    def opener(port, baud, **kwargs):
        driver = FastFakeSerial()
        opened.append((port, baud, kwargs, driver, threading.get_ident()))
        return driver

    monkeypatch.setattr(board_profiles, 'enumerate_ports', enumerate_ports)
    win = MainWindow(open_port_fn=opener, cfg=MemoryStore())
    qtbot.addWidget(win)
    win.port_box.setCurrentText('COM3')
    win.baud_box.setCurrentText('57600')
    win.databits_box.setCurrentText('7')
    win.parity_box.setCurrentText('Odd')
    win.stopbits_box.setCurrentText('2')
    try:
        yield win, devices, opened, scans
    finally:
        win.close()
        runtime_info.clear_runtime()


def arm(qtbot, win):
    win.chk_auto_reconnect.setChecked(True)
    win.handle_open()
    qtbot.waitUntil(lambda: win.reconnect.state == 'armed')


def disconnect(qtbot, win, opened):
    opened[0][3].fail_on_read = True
    qtbot.waitUntil(lambda: win._serial_closing is None and win.reconnect.state == 'waiting')


def test_default_off_and_explicit_close_never_start_recovery(rig, qtbot):
    win, devices, opened, scans = rig
    assert not win.chk_auto_reconnect.isChecked()
    win.handle_open()
    opened[0][3].fail_on_read = True
    qtbot.waitUntil(lambda: win._reader is None and win._serial_closing is None)
    assert not scans and not win.reconnect.active and not win.reconnect.timer.isActive()
    win.handle_open()
    win.chk_auto_reconnect.setChecked(True)
    qtbot.waitUntil(lambda: win.reconnect.state == 'armed')
    win.handle_close()
    qtbot.waitUntil(lambda: win._serial_closing is None)
    assert not win.reconnect.active and not win.reconnect.timer.isActive()
    assert len(opened) == 2


def test_physical_identity_follows_port_change_without_replaying_commands(rig, qtbot, capsys):
    win, devices, opened, scans = rig
    arm(qtbot, win)
    lane = win.dual_serial_page.lanes['a']
    lane.port.setEditText('COM3')
    lane.toggle()
    old = win._sender
    win.send_input.setText('once')
    win.handle_send()
    qtbot.waitUntil(lambda: win._tx_bytes == 4)
    win._timer.start(60000)
    win._timer_active = True
    win.baud_box.setCurrentText('9600')
    devices[:] = [device('COM3', 'another'), device('COM7')]
    disconnect(qtbot, win, opened)
    assert not win._timer_active and not win._timer.isActive()
    assert win.reconnect.timer.isActive() and '取消' in win.open_btn.text()
    assert main(['where']) == 0
    info = capsys.readouterr().out
    assert 'private-serial' not in info
    instance, = json.loads(info)
    assert instance['serial_reconnect']['state'] == 'waiting'
    assert instance['serial_owners'][0]['state'] == 'waiting'
    assert instance['serial_owners'][0]['observers'] == ['dual_a']
    qtbot.waitUntil(lambda: len(opened) == 2 and win._sender is not None, timeout=4000)
    name, baud, frame, driver, thread_id = opened[1]
    assert (name, baud, frame['databits'], frame['parity'], float(frame['stopbits'])) == ('COM7', 57600, 7, 'O', 2)
    assert thread_id != threading.get_ident() and threading.get_ident() not in scans
    assert win._sender is not old and win._connected_port == 'COM7'
    assert win.port_box.currentText() == win.terminal_page.port.currentText() == 'COM7'
    assert win.baud_box.currentText() == '57600'
    assert lane.port.currentText() == 'COM7' and not lane.send_button.isEnabled()
    assert not opened[0][3].is_open and not driver.written and not win._timer_active
    assert win._fwd is None and win.reconnect.state == 'armed'
    win._on_serial_disconnected(old)
    driver._chunks.append(b'after\n')
    qtbot.waitUntil(lambda: 'after' in lane.log.toPlainText())
    assert 'after' in win.log_view.toPlainText() and len(opened) == 2
    assert runtime_info.read_runtime()['port'] == 'COM7'


@pytest.mark.parametrize('values', [[device(serial=None)], [device(), device('COM6')], []])
def test_incomplete_or_nonunique_initial_identity_requires_manual_open(rig, qtbot, values):
    win, devices, opened, _ = rig
    devices[:] = values
    win.chk_auto_reconnect.setChecked(True)
    win.handle_open()
    qtbot.waitUntil(lambda: win.reconnect.state == 'unavailable')
    assert '手动' in win.reconnect_note.text()
    opened[0][3].fail_on_read = True
    qtbot.waitUntil(lambda: win._reader is None and win._serial_closing is None)
    assert not win.reconnect.active and not win.reconnect.timer.isActive()
    assert len(opened) == 1


def test_wrong_device_and_ambiguous_matches_do_not_open_or_send(rig, qtbot):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    devices[:] = [device('COM3', 'another')]
    disconnect(qtbot, win, opened)
    assert win._workspace_busy()
    with pytest.raises(ValueError, match='重连'):
        runtime_info.select_gui_bridge('send', 'COM3', owner_only=True)
    for cmd in ('open', 'send'):
        result = win._bridge_handle(dict(cmd=cmd, port='COM3', text='unsafe'))
        assert not result['ok'] and '重连' in result['error']
    status = win._bridge_handle(dict(cmd='status'))
    assert not status['connected'] and status['serial_reconnect']['active']
    win.reconnect.timer.start(1)
    qtbot.waitUntil(lambda: win.reconnect.state == 'waiting' and win.reconnect.attempt == 1)
    assert win.reconnect.timer.interval() == 2000
    devices[:] = [device('COM4'), device('COM5')]
    win.reconnect.timer.start(1)
    qtbot.waitUntil(lambda: win.reconnect.state == 'unavailable')
    assert not win.reconnect.active and len(opened) == 1 and '手动' in win.reconnect_note.text()


@pytest.mark.parametrize('cancel', ['button', 'checkbox', 'cli', 'quit'])
def test_cancel_waiting_detaches_observers_and_releases_reservation(rig, qtbot, cancel):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    lane = win.dual_serial_page.lanes['b']
    lane.port.setEditText('COM3')
    lane.toggle()
    devices.clear()
    disconnect(qtbot, win, opened)
    if cancel == 'button':
        win.open_btn.click()
    elif cancel == 'checkbox':
        win.chk_auto_reconnect.setChecked(False)
    elif cancel == 'quit':
        win.shutdown()
    else:
        reply = win._bridge_handle(dict(cmd='close', port='COM3'))
        assert reply['ok'] and not reply['already_closed']
    assert not win.reconnect.active and not win.reconnect.timer.isActive()
    qtbot.waitUntil(lambda: lane.session is None)
    assert not win._serial_owners()
    assert len(opened) == 1


def test_pending_release_is_never_bypassed(rig, qtbot):
    win, _, opened, _ = rig
    arm(qtbot, win)
    release = threading.Event()
    opened[0][3].close = lambda: release.wait(4)
    try:
        opened[0][3].fail_on_read = True
        qtbot.waitUntil(lambda: win._serial_closing is not None)
        assert not win.reconnect.timer.isActive()
        assert win._serial_owners()[0]['state'] == 'closing'
        assert len(opened) == 1
    finally:
        release.set()
    qtbot.waitUntil(lambda: win.reconnect.timer.isActive())
    win.handle_close()
    assert not win.reconnect.timer.isActive()


@pytest.mark.parametrize('action', ['cancel', 'quit', 'swap'])
def test_stale_or_changed_background_open_is_closed_before_reuse(rig, qtbot, action):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    original = win._open_port_fn
    started, release = threading.Event(), threading.Event()

    def stalled(*args, **kwargs):
        started.set()
        release.wait(5)
        return original(*args, **kwargs)

    win._open_port_fn = stalled
    disconnect(qtbot, win, opened)
    win.reconnect.timer.start(1)
    qtbot.waitUntil(started.is_set)
    try:
        if action == 'quit':
            win.shutdown()
        elif action == 'cancel':
            win.open_btn.click()
            assert win._workspace_busy() and not win.open_btn.isEnabled()
        else:
            devices[:] = [device(serial='replacement')]
    finally:
        release.set()
    qtbot.waitUntil(lambda: len(opened) == 2 and not opened[1][3].is_open)
    assert win._reader is None and not opened[1][3].written
    if action == 'cancel':
        qtbot.waitUntil(lambda: not win.reconnect.active and win.open_btn.isEnabled())


def test_project_keeps_only_the_preference_and_does_not_open_on_load(rig, tmp_path):
    win, devices, opened, scans = rig
    win.chk_auto_reconnect.setChecked(True)
    settings = win._collect_settings()
    project = Project.create(tmp_path / 'board.json', 'board', settings)
    assert project.settings()['ui']['auto_reconnect'] is True
    assert 'private-serial' not in project.path.read_text('utf-8')
    win.chk_auto_reconnect.setChecked(False)
    assert win.open_project(project.path)
    assert win.chk_auto_reconnect.isChecked() and not opened and not scans


def test_recovery_blocks_new_timer_and_other_views_offer_cancellation(rig, qtbot):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    devices.clear()
    disconnect(qtbot, win, opened)
    win.send_input.setText('do not queue')
    win.handle_timer_toggle()
    assert not win._timer.isActive()
    win.forward_page.refresh()
    win.terminal_page.controls()
    assert win.forward_page.toggle.text() == win.terminal_page.connect_button.text() == '取消重连'
    assert not win.port_box.isEnabled()
    win.forward_page.toggle.click()
    assert not win.reconnect.active and win.port_box.isEnabled()


def test_late_network_callback_cannot_write_to_recovered_device(rig, qtbot, monkeypatch):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    monkeypatch.setattr('aibox.ui.main_window.NetworkForwarder.start', lambda self: None)
    win.forward_mode_box.setCurrentText('TCP服务器')
    win.forward_addr_edit.setText('127.0.0.1:10001')
    win.handle_forward_toggle()
    deliver = win._fwd._on_to_serial
    disconnect(qtbot, win, opened)
    win.reconnect.timer.start(1)
    qtbot.waitUntil(lambda: win._sender is not None)
    deliver(b'old')
    win.send_input.setText('fresh')
    win.handle_send()
    qtbot.waitUntil(lambda: b'fresh' in opened[1][3].written)
    assert opened[1][3].written == [b'fresh']


def test_empty_driver_close_error_never_allows_recovery(rig, qtbot):
    win, _, opened, _ = rig
    arm(qtbot, win)

    def fail_close():
        raise OSError()

    opened[0][3].close = fail_close
    opened[0][3].fail_on_read = True
    qtbot.waitUntil(lambda: win._reader is None and win.reconnect.state != 'releasing')
    assert not win._serial_released.is_set() and not win.reconnect.timer.isActive()
    assert win._serial_owners()[0]['state'] == 'close_failed'
    assert '驱动未确认释放' in win.statusBar().currentMessage()


def test_candidate_port_can_be_queried_but_not_opened_while_verifying(rig, qtbot):
    win, devices, opened, _ = rig
    arm(qtbot, win)
    devices[:] = [device('COM10')]
    entered, release = threading.Event(), threading.Event()
    opener = win._open_port_fn

    def stalled(*args, **kwargs):
        entered.set()
        release.wait(5)
        return opener(*args, **kwargs)

    win._open_port_fn = stalled
    disconnect(qtbot, win, opened)
    win.reconnect.timer.start(1)
    qtbot.waitUntil(entered.is_set)
    try:
        status = win._bridge_handle(dict(cmd='status', port='COM10'))
        assert status['ok'] and status['port'] == 'COM10' and not status['connected']
        assert status['state'] == 'reconnecting'
        assert not win._bridge_handle(dict(cmd='send', port='COM10', text='unsafe'))['ok']
        lane = win.dual_serial_page.lanes['b']
        lane.port.setEditText('COM10')
        lane.toggle()
        assert lane.session is None and '重连' in lane.status.text()
    finally:
        release.set()
    qtbot.waitUntil(lambda: win._connected_port == 'COM10')


def test_cancel_by_checkbox_replaces_stale_retry_message(rig, qtbot):
    win, _, opened, _ = rig
    arm(qtbot, win)
    disconnect(qtbot, win, opened)
    win.chk_auto_reconnect.setChecked(False)
    assert '取消重连' in win.statusBar().currentMessage()
    assert not runtime_info.read_runtime()['serial_reconnect']['active']
