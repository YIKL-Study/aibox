"""Native workbench regression tests. No external network, devices or user configuration."""
import json
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from aibox.core.alert import AlertEngine
from aibox.core.log_writer import LogWriter
from aibox.core.workspace import MemoryStore
from aibox.ui.main_window import MainWindow
from aibox.ui.panels import Badge, OutputPanel, highlight
from aibox.ui.table_visuals import TONE_ROLE
from aibox.ui.theme import DARK, LIGHT


@pytest.fixture
def win(tmp_path, monkeypatch, qtbot):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr('serial.tools.list_ports.comports', lambda: [])
    writer = LogWriter(tmp_path / 'logs')
    window = MainWindow(cfg=MemoryStore({'toolbox': {'theme': 'light'}}), writer=writer,
                        alert=AlertEngine([{'pattern': 'WARN', 'color': '#E67E22'}]))
    qtbot.addWidget(window)
    window.resize(1024, 720)
    window.show()
    yield window
    window.close()
    writer.close()


def test_coloring_handles_utf16_hex_and_preserves_edit_history(qtbot):
    editor = highlight(QPlainTextEdit())
    qtbot.addWidget(editor)
    changes = []
    editor.textChanged.connect(lambda: changes.append(editor.toPlainText()))
    original = '🧪 {"data":"AA BB CC DD 22 33 44 55","error":false}'
    editor.setPlainText(original)
    editor.appendPlainText('READY')
    cursor = editor.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    cursor.select(cursor.SelectionType.LineUnderCursor)
    editor.setTextCursor(cursor)
    assert editor.textCursor().selectedText() == 'READY'
    count = len(changes)
    for palette in (DARK, LIGHT):
        editor.highlighter.update_colors(palette)
        block = editor.document().begin()
        runs = {f.start: f.format.foreground().color().name() for f in block.layout().formats()}
        for token, tone in [('AA BB', 'rx'), ('22 33', 'violet'), ('"error"', 'rx'), ('false', 'accent')]:
            position = len(original[:original.index(token)].encode('utf-16-le')) // 2
            assert runs[position] == palette[tone].lower()
        assert len(changes) == count
        assert editor.textCursor().selectedText() == 'READY'
    editor.undo()
    assert editor.toPlainText() == original


def test_output_panel_wrap_and_copy_only_the_visible_text(qtbot, monkeypatch):
    editor = QPlainTextEdit()
    panel = OutputPanel('响应', editor, '等待')
    qtbot.addWidget(panel)
    clipboard = Mock()
    monkeypatch.setattr(QApplication, 'clipboard', lambda: clipboard)
    original = '❄️  RX  0A 0B 0C 0D\n  <b>原文</b> \n'
    editor.setPlainText(original)
    assert editor.isReadOnly()
    panel.wrap.click()
    assert editor.lineWrapMode() == QPlainTextEdit.NoWrap
    panel.copy.click()
    clipboard.setText.assert_called_once_with(original)
    panel.wrap.click()
    assert editor.lineWrapMode() == QPlainTextEdit.WidgetWidth
    assert highlight(editor).highlighter is panel.editor.highlighter


def test_status_badges_require_explicit_evidence(qtbot):
    badge = Badge('等待')
    qtbot.addWidget(badge)
    for data, error, tone in [
        ({'stdout': 'passed'}, '', 'accent'), ({'status': 'running'}, '', 'accent'),
        ({'status': 'failed'}, '', 'error'), ({'exit_code': 3}, '', 'error'),
        ({'available': False}, '', 'warn'), ({'connected': False}, '', 'muted'),
        ({'status': 'passed'}, '失败', 'error'), ({'status': 'passed'}, '取消', 'warn'),
        ({'status': 'passed'}, '', 'ok'),
    ]:
        badge.show_result(data, error)
        assert badge.property('tone') == tone
        assert badge.textFormat() == Qt.PlainText


def test_http_response_truncation_original_copy_and_mqtt_error_are_separate(win, monkeypatch):
    page = win.network_tools_page
    clipboard = Mock()
    monkeypatch.setattr(QApplication, 'clipboard', lambda: clipboard)
    data = dict(status=503, elapsed_ms=15.8, bytes=200001, truncated=False,
                body='x' * 200001, body_hex='78' * 200001)
    page.on_result({'kind': 'http', 'result': data}, '')
    shown = json.loads(page.http_output.toPlainText())
    assert len(shown['body']) == 200000 and 'body_hex' not in shown
    assert page.http_status.property('tone') == 'error'
    assert page.http_time.text() == '15.8 ms' and '截断' in page.http_size.text()
    page.copy_http_button.click()
    assert json.loads(clipboard.setText.call_args.args[0]) == data
    page.on_result(None, 'MQTT error')
    assert page.mqtt_state.text() == 'MQTT error'
    assert page._last_http == data
    page._http_pending = True
    page.on_result(None, 'HTTP error')
    assert page.http_output.toPlainText() == 'HTTP error' and page._last_http is None
    assert not page.copy_http_button.isEnabled()
    assert page.mqtt_state.text() == 'MQTT error'


def test_mqtt_filter_ages_out_hidden_and_displayed_items(win):
    page = win.network_tools_page
    page.filter.setText('target')
    for i in range(501):
        page._message(dict(topic='TARGET' if i in (0, 2, 4) else 'other', payload=str(i)))
    assert page.message_count.text() == '2 / 500 条'
    assert [json.loads(line)['payload'] for line in page.mqtt_output.toPlainText().splitlines()] == ['2', '4']
    for _ in range(4):
        page._message(dict(topic='other', payload='plain'))
    assert page.message_count.text() == '0 / 500 条' and not page.mqtt_output.toPlainText()
    page.filter.clear()
    assert page.mqtt_output.blockCount() == 500
    page.restore_settings({})
    assert not page.messages and page.message_count.text() == '0 条'


def test_http_views_keep_exact_received_data_and_bound_large_previews(win):
    page = win.network_tools_page
    body = '{"a":2, "sensor":"温度", "n":2.00}'
    raw = body.encode('utf8')
    data = dict(status=200, elapsed_ms=8, bytes=len(raw), truncated=False,
                headers={'Content-Type': 'application/json'}, body=body, body_hex=raw.hex(' '))
    page.on_result(dict(kind='http', result=data), '')
    page.http_view.setCurrentText('正文原文')
    assert page.http_output.toPlainText() == body
    page.http_view.setCurrentText('JSON 预览')
    assert json.loads(page.http_output.toPlainText()) == json.loads(body)
    page.http_view.setCurrentText('响应头')
    assert json.loads(page.http_output.toPlainText()) == data['headers']
    page.http_view.setCurrentText('HEX 预览')
    assert page.http_output.toPlainText().startswith('00000000  7B 22 61')
    assert '00000010  ' in page.http_output.toPlainText()
    assert page._last_http['body'] == body
    oversized = dict(data, bytes=5000, body='x' * 5000, body_hex=('78 ' * 5000).strip())
    page.on_result(dict(kind='http', result=oversized), '')
    assert page.http_output.blockCount() == 256 and '显示截断' in page.http_size.text()
    page.http_view.setCurrentText('JSON 预览')
    assert '无法预览' in page.http_output.toPlainText()
    page.on_result(dict(kind='http', result=dict(data, truncated=True)), '')
    assert '读取截断' in page.http_size.text() and '无法预览' in page.http_output.toPlainText()
    page.restore_settings({})
    assert not page._last_http and not page.http_view.isEnabled()


def test_network_view_counts_raw_bytes_not_characters_or_formatted_hex(win):
    win._append_assist('TX', '测试'.encode())
    win.assist_hex_box.setChecked(True)
    win._append_assist('RX', b'\x00\xff')
    win._append_assist('RX', b'\x10')
    assert win._assist_totals == {'TX': (6, 1), 'RX': (3, 2)}
    assert '00 ff' in win.assist_view.toPlainText()
    assert win._rx_bytes == win._tx_bytes == 0
    win._reset_workspace_views()
    assert not win.assist_view.toPlainText()
    assert win.assist_counts['RX'].text() == 'RX 0 B · 0 次'


def test_tcp_listener_waits_for_a_peer_and_udp_shows_local_port(win):
    server = SimpleNamespace(mode='tcp_server', status=lambda: {'running': True, 'clients': 0},
                             send_to_net=Mock(), stop=Mock())
    win._assist = server
    win.assist_input.setText('test')
    win.handle_assist_send()
    server.send_to_net.assert_not_called()
    assert win.assist_status_label.text() == '监听中 · 0 个客户端'
    assert win._assist_totals['TX'] == (0, 0)
    server.mode, server.local_port = 'udp', 4321
    win._update_assist_status()
    assert '4321' in win.assist_status_label.text()
    win._stop_assist()
    assert win.assist_status_label.text() == '未连接'


def test_tcp_client_reports_eof_without_automatic_reconnect(win, qtbot):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(3)
        win.assist_mode_box.setCurrentText('TCP客户端')
        win.assist_addr_edit.setText('127.0.0.1:%s' % listener.getsockname()[1])
        win.handle_assist_toggle()
        try:
            with listener.accept()[0]:
                assert win.assist_status_label.text() == 'TCP 已连接'
            qtbot.waitUntil(lambda: win._assist.tcp_peer_closed)
            win._update_assist_status()
            assert win.assist_status_label.text() == '对端已断开'
            assert win.assist_status_label.property('tone') == 'error'
        finally:
            win._stop_assist()


def test_modbus_mode_specific_parameters_and_readout(win):
    page = win.modbus_page
    win.toolbox.open_tool('modbus')
    fields = page.fields
    fields['mode'].setCurrentText('rtu')
    fields['tcp_port'].setText('invalid')
    assert fields['tcp_port'].isHidden() and not fields['baud'].isHidden()
    assert page._connection_parameters()['tcp_port'] == 502
    fields['function'].setCurrentIndex(fields['function'].findText('01', Qt.MatchStartsWith))
    assert page.interpretation.isHidden()
    assert page._request_parameters()[1]['scale'] == 1.0
    fields['scale'].setText('invalid')
    assert page._request_parameters()[0]['function'] == 1
    fields['function'].setCurrentIndex(fields['function'].findText('03', Qt.MatchStartsWith))
    assert not page.interpretation.isHidden()
    with pytest.raises(ValueError):
        page._request_parameters()
    fields['scale'].setText('0.1')
    response = dict(unit=4, function=3, address=10, wire_address=10, register_width=1,
                    values=[261, 505], decoded_values=[26.1, 50.5], elapsed_ms=2.5)
    page._finish(dict(kind='request', result=response), '')
    assert page.table.item(1, 2).text() == '0x01F9'
    assert page.table.item(0, 3).text() == '26.1'
    assert page.duration.text() == '2.50 ms' and '站号 4' in page.count_status.text()
    page.restore_settings({})
    assert page.table.rowCount() == 0 and page._last_result is None


def test_ble_services_and_notifications_reset_with_the_device(win):
    page = win.ble_page
    item = dict(uuid='2A19', description='电量', properties=['read', 'notify'])
    page._show_services([dict(uuid='180F', characteristics=[item])])
    root = page.tree.topLevelItem(0)
    assert root.data(0, TONE_ROLE) == 'violet' and root.child(0).data(0, TONE_ROLE) == 'rx'
    page._show_events(dict(next_cursor=2, events=[{'hex': '4A'}, {'hex': '4B'}], lost=0))
    assert page.event_count.text() == '2 条通知'
    page.on_result(dict(kind='disconnect'), '')
    assert page.event_count.text() == '0 条通知' and page.service_count.text() == '0 个服务'


def test_timeline_labels_preserve_original_data_and_selection(win):
    page = win.timeline_page
    events = [dict(ts='2026-02-01T12:00:00.000', seq=i, source='task', direction=d,
                   data={'message': '测试'}, step_id='s1', session_id='session-A')
              for i, d in enumerate(('step_start', 'passed', 'failed', 'BLE_RX'))]
    page.on_result(events, '')
    assert [page.tree.topLevelItem(i).text(2) for i in range(4)] == ['步骤', '通过', '失败', 'RX']
    assert page.tree.topLevelItem(1).data(2, TONE_ROLE) == 'ok'
    assert page.tree.topLevelItem(2).data(2, TONE_ROLE) == 'error'
    assert page.tree.topLevelItem(0).toolTip(2) == 'step_start'
    assert json.loads(page.output.toPlainText()) == events[-1]
    page.tree.setCurrentItem(page.tree.topLevelItem(1))
    page.on_result(events[1:], '')
    assert json.loads(page.output.toPlainText()) == events[1] == page.events[0]
    page.on_result([], '')
    assert page.tree.topLevelItemCount() == 0 and not page.output.toPlainText()


def test_resource_formats_restore_hidden_edits_and_use_only_applicable_values(win):
    page = win.resources_page
    win.toolbox.open_tool('resources')
    fields = page.fields['image']
    fields['mode'].setCurrentText('raw')
    fields['endian'].setCurrentText('big')
    fields['threshold'].setText('invalid')
    fields['align'].setText('8')
    page.invert.setChecked(True)
    assert page.invert.isHidden() and fields['threshold'].isHidden()
    assert page._image_values()['threshold'] == 128
    assert page._image_values()['endian'] == 'big'
    fields['pixel_format'].setCurrentText('MONO')
    assert not page.invert.isHidden() and fields['align'].isHidden()
    with pytest.raises(ValueError):
        page._image_values()
    fields['threshold'].setText('145')
    assert page._image_values()['align'] == 1 and page._image_values()['invert']
    fields['pixel_format'].setCurrentText('RGB565')
    fields['mode'].setCurrentText('lvgl8')
    assert page._image_values()['align'] == 1 and page._image_values()['endian'] == 'little'
    assert page.settings()['image']['align'] == '8' and page.settings()['image']['endian'] == 'big'
    page.tabs.setCurrentIndex(2)
    page.color.setText('#00FFFF')
    assert '0x07FF' in page.color_values.text() and page.output_options.isHidden()
    page.run()
    assert json.loads(page.result.toPlainText())['rgb'] == [0, 255, 255]


def test_theme_switch_keeps_decoded_nodes_and_calculator_measurements(win, qtbot):
    codec = win.codec_page
    win.toolbox.open_tool('codec')
    codec.sample()
    qtbot.waitUntil(lambda: not codec.active)
    decoded = codec.last_result
    assert decoded and codec.tree.topLevelItemCount()
    calc = win.calculators_page
    win.toolbox.open_tool('calc')
    calc.calculate()
    qtbot.waitUntil(calc.calculate_button.isEnabled)
    before = calc.output.toPlainText()
    assert before and calc.copy_button.isEnabled() and not calc.metrics[0].isHidden()
    win.toolbox.theme_box.setCurrentIndex(2)
    qtbot.wait(15)
    assert calc.output.toPlainText() == before
    assert codec.last_result is decoded and codec.tree.topLevelItemCount()
    assert codec.document.highlighter.dark
    codec.packet.insertPlainText('00')
    assert not codec.last_result and not codec.tree.topLevelItemCount()
    calc.selector.setCurrentIndex(1)
    assert not calc.output.toPlainText() and calc.metrics[0].isHidden()


def test_linux_data_and_build_artifact_status_are_not_inferred_from_text(win):
    linux = win.linux_page
    linux.diagnostics.on_result(dict(cpu_percent=31.2, memory_bytes={'MemAvailable': 256 * 1048576},
                                     interfaces={'eth0': {}}, errors={'board': 'n/a'}), '')
    assert linux.diagnostics.cpu.text() == 'CPU 31.2%'
    assert '256.0 MiB' in linux.diagnostics.memory.text()
    assert linux.diagnostics.issues.property('tone') == 'warn'
    linux.diagnostics.reset()
    assert linux.diagnostics.cpu.text() == 'CPU —'
    build = win.stm32_page.build
    result = dict(status='passed', artifacts=[{'path': 'main.elf'}, {'path': 'app.bin'}], elapsed_ms=172)
    build.on_result(result, '')
    assert build.stage_button.isEnabled() and build.elf_button.isEnabled()
    assert build.elapsed.text() == '172.0 ms'
    build.on_result(dict(result, status='failed'), '')
    assert not build.stage_button.isEnabled() and not build.elf_button.isEnabled()
    assert build.state.property('tone') == 'error'


def test_settings_colors_and_frame_feedback(win):
    assert win.rule_count.text() == '1 条'
    assert not win.alert_rule_list.item(0).icon().isNull()
    win.frame_header_edit.setText('not-hex')
    win.chk_frame.setChecked(True)
    assert not win._frame_enabled and win.frame_state.property('tone') == 'error'
    win.frame_header_edit.setText('AA 55')
    win.spin_frame_len_off.setValue(2)
    win.chk_frame.setChecked(True)
    assert win._frame_enabled and win.frame_state.property('tone') == 'ok'
    win.chk_frame.setChecked(False)
    assert win.frame_state.text() == '已关闭'


def test_route_tabs_keep_labels_and_keyboard_navigation_when_narrow(win, qtbot):
    nav = win.toolbox
    nav.open_tool('stm32_build')
    qtbot.wait(10)
    labels = [nav.subnav.tabText(i) for i in range(nav.subnav.count())]
    assert '历史报告' in labels
    nav.subnav.setCurrentIndex(labels.index('历史报告'))
    assert nav.current_route == 'stm32_reports'
    win.resize(1520, 900)
    qtbot.wait(10)
    assert [nav.subnav.tabText(i) for i in range(nav.subnav.count())] == labels
    assert nav.current_route == 'stm32_reports'
    assert not win._sender and not win._tx_pending


def test_can_table_selects_exact_frame_even_at_identical_timestamps(win):
    page = win.can_page
    win.toolbox.open_tool('can')
    frame = dict(channel='can0', timestamp=100.0, extended=False, fd=False, remote=False, data='01')
    frames = [dict(frame, id=291), dict(frame, id=292), dict(frame, id=293, timestamp=102.0)]
    page.on_result(dict(kind='log', frames=frames, signals=None), '')
    page.update_controls()
    page.toggle_play()
    assert page.playing
    for row in (0, 1, 0, 2):
        page.table.cellClicked.emit(row, 3)
        assert not page.playing
        assert json.loads(page.frame.toPlainText()) == frames[row]
        assert page.table.currentRow() == row
    assert page.slider.value() == page.slider.maximum()
    page.restore_settings({})
    assert page.last_result is None and page.slider.value() == 0


def test_ssh_target_summary_is_local_and_contains_no_credentials(win):
    page = win.linux_page
    win.toolbox.open_tool('linux_files')
    win.toolbox.open_tool('linux_connection')
    assert page.tabs.isHidden() and not page.summary.isHidden()
    page.values['host'].setText('example.invalid')
    page.password.setText('PRIVATE-TEST-INPUT')
    assert '临时密码' in page.auth_summary.text()
    assert page.trust_summary.property('tone') == 'warn'
    page.values['known_hosts'].setText('example_known_hosts')
    assert 'known_hosts' in page.trust_summary.text()
    assert all('PRIVATE-TEST-INPUT' not in badge.text() for badge in page.summary.findChildren(Badge))
    assert 'PRIVATE-TEST-INPUT' not in str(page.settings())
    win.toolbox.open_tool('linux_terminal')
    assert not page.tabs.isHidden() and page.summary.isHidden()
    assert page.session is None and not page.terminal.active


def test_project_change_removes_previous_board_status_and_pending_payload(win):
    win.handle_quick_config()
    win.quick_edits[0].setText('OLD')
    win.flash_state.show_value('烧录完成', 'ok')
    win.label_chip_info.setText('old chip')
    win.label_chip_info.show()
    win.flash_log.setPlainText('previous session')
    win.flash_progress.setValue(90)
    win.flash_progress.show()
    ble = win.ble_page
    ble.payload.setText('FF 01')
    ble._show_services([dict(uuid='180F', characteristics=[])])
    ble._show_events(dict(next_cursor=1, events=[{'hex': '01'}], lost=0))
    win._reset_workspace_views()
    win._load_settings()
    assert not win.quick_dialog.isVisible()
    assert win.flash_state.text() == '待操作'
    assert win.label_chip_info.isHidden() and not win.label_chip_info.text()
    assert not win.flash_log.toPlainText() and win.flash_progress.isHidden()
    assert not ble.payload.text() and not ble.output.toPlainText()
    assert ble.event_count.text() == '0 条通知' and not ble.tree.topLevelItemCount()
