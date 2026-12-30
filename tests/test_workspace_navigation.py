"""Workspace navigation must preserve live sessions and never replay operations."""
import socket
import threading

import pytest

from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from aibox.ui.workspace_views import report_files
from tests.test_main_window import FastFakeSerial
from tests.ssh_fixture import SSHBoard


def test_ai_and_single_tools_share_state_without_running_actions(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        def unexpected(*args, **kwargs):
            pytest.fail('Navigation invoked a device operation')
        monkeypatch.setattr(win, '_open_port_fn', unexpected)
        monkeypatch.setattr(win.linux_page, 'connect_ssh', unexpected)
        monkeypatch.setattr(win.stm32_page.build, 'run', unexpected)
        win.stm32_page.build.values['project_dir'].setText('my-project')
        for route in ('stm32_build', 'build', 'stm32_gdb', 'gdb', 'netdiag', 'stm32_fault'):
            win.toolbox.open_tool(route)
            assert win.tabs.currentWidget() is win.stm32_page
        assert win.stm32_page.build.values['project_dir'].text() == 'my-project'
        for route in ('linux_files', 'linux_command', 'linux_logs', 'linux_terminal'):
            win.toolbox.open_tool(route)
            assert win.tabs.currentWidget() is win.linux_page
        win.toolbox.open_tool('stm32_serial')
        assert win.toolbox.current_tool == 'serial'
        assert win.tabs.currentWidget() is win.tabs.widget(0)
        win.toolbox.open_tool('stm32_terminal')
        assert win.tabs.currentWidget() is win.terminal_page
        assert win.toolbox.current_tool == 'terminal'
        win.toolbox.open_tool('http')
        http = win.network_tools_page.tabs.currentWidget()
        win.toolbox.open_tool('mqtt')
        assert http is not win.network_tools_page.tabs.currentWidget()
    finally:
        win.close()


def test_navigation_preserves_bidirectional_tcp_bridge_and_terminal_guard(qtbot, tmp_path):
    port = FastFakeSerial()
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(open_port_fn=lambda *a, **k: port, writer=writer)
    qtbot.addWidget(win)
    peer = None
    try:
        win.handle_open()
        win.forward_mode_box.setCurrentText('TCP服务器')
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            number = reserve.getsockname()[1]
        win.forward_addr_edit.setText('127.0.0.1:%d' % number)
        win.handle_forward_toggle()
        forward, reader = win._fwd, win._reader
        peer = socket.create_connection(('127.0.0.1', number), timeout=3)
        qtbot.waitUntil(lambda: forward.status()['clients'] == 1)
        for route in ('forward', 'stm32_serial', 'linux_files', 'serial', 'home'):
            win.toolbox.open_tool(route)
            assert win._fwd is forward and win._reader is reader and port.is_open
        peer.sendall(b'AI-TX')
        qtbot.waitUntil(lambda: b'AI-TX' in port.written)
        port._chunks.append(b'BOARD-RX')
        qtbot.waitUntil(lambda: 'BOARD-RX' in win.log_view.toPlainText())
        assert peer.recv(100) == b'BOARD-RX'
        query = b'\x1b[6n'
        before = list(port.written)
        win.toolbox.open_tool('stm32_serial')
        win._on_serial_data(win._sender, 'serial', query)
        qtbot.waitUntil(lambda: win.terminal_page.inbox.size == 0)
        assert port.written == before
        win.toolbox.open_tool('stm32_terminal')
        win._on_serial_data(win._sender, 'serial', query)
        qtbot.waitUntil(lambda: win.terminal_page.inbox.size == 0)
        assert port.written == before  # A live raw bridge also excludes terminal replies.
        win.handle_forward_toggle()
        win._on_serial_data(win._sender, 'serial', query)
        qtbot.waitUntil(lambda: len(port.written) > len(before))
        assert port.written[-1].endswith(b'R')
    finally:
        if peer: peer.close()
        win.close()
        writer.close()


def test_ssh_navigation_keeps_shell_and_does_not_execute_commands(qtbot, tmp_path):
    board = SSHBoard(tmp_path / 'board')
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        page = win.linux_page
        win.toolbox.open_tool('linux_connection')
        for key, value in board.connection.items():
            widget = page.values[key]
            widget.setValue(value) if key in ('port', 'timeout') else widget.setText(str(value))
        page.connect_ssh()
        qtbot.waitUntil(lambda: page.session is not None, timeout=10000)
        session = page.session
        assert not page.details_button.isChecked()
        page.terminal.open_terminal()
        qtbot.waitUntil(lambda: 'BOARD$' in page.terminal.widget.model.text())
        for route in ('linux_files', 'linux_logs', 'linux_command', 'linux_diagnostics', 'home', 'stm32', 'linux_terminal'):
            win.toolbox.open_tool(route)
            assert page.session is session and session.status()['connected']
        assert not board.commands and not board.keystrokes
        page.terminal.send(b'hello\r')
        qtbot.waitUntil(lambda: b'hello\r' in board.keystrokes)
        win.toolbox.open_tool('linux_connection')
        assert page.details_button.isChecked()
    finally:
        win.close()
        board.close()


def test_global_preferences_restore_view_only_and_survive_project_switch(qtbot, tmp_path):
    cfg = ConfigStore(tmp_path / 'global.json')
    cfg.save({'toolbox': {'favorites': ['crc-invalid', 'linux_files'], 'last_route': 'linux_files'}})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    try:
        assert win.toolbox.current_route == 'linux_files'
        assert win.toolbox.favorites == ['linux_files']
        assert win.linux_page.session is None and win._sender is None
        win.toolbox.open_tool('stm32_gdb')
        win.toolbox.toggle_favorite()
        assert win.create_project(tmp_path / 'board.json')
        assert win.toolbox.favorites == ['linux_files', 'stm32_gdb']
        assert 'toolbox' not in win._project.settings()
        assert win._close_project_action()
        win.toolbox.open_tool('forward')
    finally:
        win.close()
    restored = MainWindow(cfg=cfg)
    qtbot.addWidget(restored)
    try:
        assert restored.toolbox.current_route == 'forward'
        assert restored.toolbox.favorites == ['linux_files', 'stm32_gdb']
        assert restored._fwd is None and restored._sender is None
    finally:
        restored.close()


def test_search_and_build_handoff_preserve_ai_workflow(qtbot, tmp_path):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        shell = win.toolbox
        shell.search_edit.setText('SSH SFTP')
        assert shell.search_results.count() > 0
        assert win.linux_page.session is None
        shell._activate_first()
        assert shell.current_tool == 'linux' and not shell.search_edit.text()
        shell.open_tool('stm32_build')
        build = win.stm32_page.build
        firmware = tmp_path / 'app.hex'
        firmware.write_text(':00000001FF\n')
        build.on_result({'status': 'passed', 'artifacts': [{'path': str(firmware)}]}, '')
        build.stage_firmware()
        assert win.flash_input.text() == str(firmware)
        assert shell.current_route == 'stm32_flash'
        assert not win._flash_busy
        shell.open_tool('linux_files')
        win.linux_page.values['host'].setText('127.0.0.1')
        win.linux_page.files.local.setText(str(firmware))
        win.linux_page.files.remote.setText('/tmp/app.hex')
        win.linux_page.files.deployment_task()
        assert shell.current_route == 'linux_task'
        assert not win.automation_page.active
    finally:
        win.close()


def test_report_scan_is_bounded_and_does_not_follow_symlinks(tmp_path):
    reports = tmp_path / 'logs' / 'reports'
    reports.mkdir(parents=True)
    for i in range(105): (reports / ('%03d.json' % i)).write_text('{}')
    result = report_files(reports.parent)
    assert len(result['files']) == 100 and result['truncated']
    outside = tmp_path / 'other-project'
    outside.mkdir()
    (outside / 'private.json').write_text('other project')
    try:
        (reports / 'link').symlink_to(outside, target_is_directory=True)
        (reports.parent / 'jobs').symlink_to(outside, target_is_directory=True)
    except OSError:
        pass  # Windows may require developer mode for symlinks.
    assert all('private.json' not in v['path'] for v in report_files(reports.parent)['files'])
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(ValueError, match='取消'): report_files(reports.parent, cancel=cancelled)


def test_history_is_readonly_and_cleared_on_project_switch(qtbot, tmp_path):
    writer = LogWriter(tmp_path / 'logs')
    folder = tmp_path / 'logs' / 'reports'
    folder.mkdir(parents=True)
    report = folder / 'done.html'
    report.write_text('<script>not executed</script>previous report')
    win = MainWindow(writer=writer)
    qtbot.addWidget(win)
    try:
        win.toolbox.open_tool('linux_reports')
        page = win.reports_page
        qtbot.waitUntil(lambda: not page.active)
        assert page.tree.topLevelItemCount() == 1
        page.preview(page.tree.topLevelItem(0))
        qtbot.waitUntil(lambda: not page.active)
        assert '<script>' in page.output.toPlainText()
        assert not win.automation_page.active and win.linux_page.session is None
        assert win.create_project(tmp_path / 'new.json')
        assert page.tree.topLevelItemCount() == 0 and not page.output.toPlainText()
        win.toolbox.open_tool('reports')
        qtbot.waitUntil(lambda: not page.active)
        assert page.tree.topLevelItemCount() == 0
    finally:
        win.close()
        writer.close()


def test_active_debug_capture_cannot_be_relabelled_as_scpi(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.toolbox.open_tool('stm32_rtt')
        win.debug_page._busy = True
        win.toolbox.open_tool('scpi')
        assert win.toolbox.current_route == 'stm32_rtt'
        assert win.debug_page.mode.currentText() == 'rtt'
        assert '请先取消' in win.statusBar().currentMessage()
        win.toolbox.open_tool('network')
        scpi = next(i for i, route in enumerate(win.toolbox._sub_routes) if route.key == 'scpi')
        win.toolbox.subnav.setCurrentIndex(scpi)
        assert win.toolbox.current_route == 'network'
        assert win.toolbox.subnav.currentIndex() == 0
        win.debug_page._busy = False
        win.toolbox.open_tool('scpi')
        assert win.toolbox.current_route == 'scpi' and win.debug_page.mode.currentText() == 'scpi'
    finally:
        win.debug_page._busy = False
        win.close()


def test_serial_advanced_route_shows_shared_controls(qtbot):
    port = FastFakeSerial()
    win = MainWindow(open_port_fn=lambda *args, **kwargs: port)
    qtbot.addWidget(win)
    try:
        win.resize(1024, 768)
        win.show()
        shell = win.toolbox
        shell.open_tool('serial')
        assert not win.stopbits_box.isVisible()
        assert not win.spin_interval.isVisible()
        win.open_btn.click()
        sender = win._sender
        assert sender is not None
        options_index = next(i for i in range(shell.subnav.count())
                             if shell.subnav.tabText(i) == '高级选项')
        shell.subnav.setCurrentIndex(options_index)

        assert shell.current_route == 'serial_options'
        assert win.tabs.currentWidget() is win.serial_options_page
        viewport = shell.tool_scroll.viewport()
        controls = (win.databits_box, win.stopbits_box, win.parity_box, win.chk_dtr, win.chk_rts,
                    win.checksum_box, win.history_box, win.spin_interval, win.spin_font,
                    win.chk_hide_tx, win.btn_timer_send)
        assert all(win.serial_options_page.isAncestorOf(widget) for widget in controls)
        qtbot.waitUntil(lambda: all(widget.isVisible() and viewport.rect().contains(
            widget.mapTo(viewport, widget.rect().center())) for widget in controls))
        assert win._sender is sender
        win.spin_interval.setValue(2400)

        shell.open_tool('serial')
        assert win._sender is sender
        assert not win.spin_interval.isVisible()
        win.serial_send_options_button.click()
        assert win.spin_interval.isVisible()
        assert win.spin_interval.value() == 2400
    finally:
        win.close()


def test_large_hidden_pages_do_not_push_serial_send_offscreen(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.resize(1024, 768)
        win.show()
        for route in ('stm32_build', 'settings', 'linux_files', 'serial'):
            win.toolbox.open_tool(route)
        qtbot.waitUntil(lambda: win.tabs.height() <= win.toolbox.tool_scroll.viewport().height())
        point = win.send_btn.mapTo(win.toolbox.tool_scroll.viewport(), win.send_btn.rect().bottomRight())
        assert win.toolbox.tool_scroll.viewport().rect().contains(point)
    finally:
        win.close()


def test_restore_and_recent_project_activation_keep_routes_consistent(qtbot, tmp_path, monkeypatch):
    cfg = ConfigStore(tmp_path / 'global.json')
    project_path = str(tmp_path / 'recent.json')
    cfg.save({'toolbox': {'last_route': 'stm32_rtt'}, 'debug': {'selected': 'scpi'}, 'recent_projects': [project_path]})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    try:
        assert win.toolbox.current_route == 'stm32_rtt' and win.debug_page.mode.currentText() == 'rtt'
        win.toolbox.open_tool('home')
        opened = []
        monkeypatch.setattr(win, 'open_project', opened.append)
        win.toolbox.project_list.itemActivated.emit(win.toolbox.project_list.item(0))
        assert opened == [project_path]
        win.toolbox.navigation.setCurrentItem(win.toolbox._items['network'])
        assert win.toolbox.section == 'network'
    finally:
        win.close()


def test_serial_console_belongs_to_linux_and_legacy_links_migrate(qtbot, tmp_path):
    from aibox.ui.tool_catalog import section_routes, search
    assert all(r.root != 'terminal' for r in section_routes('serial'))
    assert all(r.root != 'terminal' for r in section_routes('ai', 'STM32'))
    assert [r.title for r in section_routes('ai', 'Linux') if r.root == 'terminal'] == ['串口终端']
    assert all(r.group == 'Linux' for r in search('串口终端'))
    cfg = ConfigStore(tmp_path / 'global.json')
    cfg.save({'toolbox': {'last_route': 'stm32_terminal', 'favorites': ['stm32_terminal'], 'recent': ['stm32_terminal']}})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    try:
        assert win.toolbox.target == 'Linux' and win.toolbox.current_route == 'terminal'
        assert win.tabs.currentWidget() is win.terminal_page
        assert win.toolbox.favorites == ['terminal'] and win.toolbox.recent == ['terminal']
        assert win._sender is None and win.linux_page.session is None
        win.toolbox.open_tool('linux_terminal')
        assert win.tabs.currentWidget() is win.linux_page and win.toolbox.current_tool == 'linux'
        win.toolbox.open_tool('stm32_terminal')
        assert win.toolbox.target == 'Linux' and win.toolbox.current_tool == 'terminal'
    finally:
        win.close()
