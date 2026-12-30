"""UI-only changes must not alter serial data, alerts, capture or task results."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.core.serial_simulator import make_task
from aibox.core.workspace import MemoryStore
from aibox.ui.main_window import MainWindow
from aibox.ui.presentation import AT_ERR_COLOR, TX_COLOR, _luminance, log_foreground
from aibox.ui.table_visuals import TIMING_ROLE, TONE_ROLE
from aibox.ui.theme import DARK, LIGHT


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr('serial.tools.list_ports.comports', lambda: [])
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(writer=writer, cfg=MemoryStore({'toolbox': {'theme': 'light'}}),
                     alert=AlertEngine([dict(pattern='ALERT', color='#461380')]))
    qtbot.addWidget(win)
    win.resize(1024, 720)
    win.show()
    yield win
    win.close()
    writer.close()


def _ranges(block):
    return [(f.start, f.length, f.format.foreground().color().name()) for f in block.layout().formats()]


def _receive(win, raw):
    win._on_data(raw)
    while win._pending:
        win._flush_to_view()


def test_preferences_survive_project_and_new_window(qtbot, tmp_path):
    cfg = ConfigStore(tmp_path / 'settings.json')
    cfg.save({'toolbox': {'theme': 'unknown'}, 'custom': 12})
    first = MainWindow(cfg=cfg)
    qtbot.addWidget(first)
    shell = first.toolbox
    assert shell.theme_mode == 'system'
    shell.theme_box.setCurrentIndex(shell.theme_box.findData('dark'))
    shell.toggle_sidebar.click()
    first.chk_color_data.setChecked(False)
    assert first.create_project(tmp_path / 'local.json')
    assert 'toolbox' not in first._project.settings()
    assert first._close_project_action()
    first.close()
    second = MainWindow(cfg=cfg)
    qtbot.addWidget(second)
    assert cfg.load()['custom'] == 12
    assert second.toolbox.collapsed
    assert second.toolbox.theme_mode == 'dark'
    assert second.log_view.highlighter.dark
    assert not second.chk_color_data.isChecked()
    assert not second.log_view.highlighter.enabled
    assert second._sender is None
    second.close()


def test_theme_is_per_window_and_system_updates_are_conditional(window, qtbot, monkeypatch):
    from aibox.ui import theme
    peer = MainWindow(cfg=MemoryStore({'toolbox': {'theme': 'light'}}))
    qtbot.addWidget(peer)
    peer.show()
    shell = window.toolbox
    shell.open_tool('serial')
    monkeypatch.setattr(theme, 'is_dark', lambda mode: mode in ('system', 'dark'))
    shell.theme_box.setCurrentIndex(shell.theme_box.findData('system'))
    assert window.log_view.palette().color(QPalette.Base).name() == DARK['field'].lower()
    assert peer.log_view.palette().color(QPalette.Base).name() == LIGHT['field'].lower()
    monkeypatch.setattr(theme, 'is_dark', lambda mode: mode == 'dark')
    shell._system_changed(Qt.ColorScheme.Light)
    assert not window.log_view.highlighter.dark
    shell.theme_box.setCurrentIndex(shell.theme_box.findData('dark'))
    shell._system_changed(Qt.ColorScheme.Light)
    assert window.log_view.highlighter.dark
    peer.close()


def test_compact_navigation_keeps_shortcuts_and_accessible_names(window, qtbot):
    shell = window.toolbox
    initial_width = shell.sidebar.width()
    shell.toggle_sidebar.click()
    qtbot.waitUntil(lambda: shell.navigation.columnWidth(0) == shell.navigation.viewport().width())
    assert shell.collapsed and shell.sidebar.width() < initial_width
    for item in shell._items.values():
        assert item.toolTip(0) and item.data(0, Qt.AccessibleTextRole)
        assert not item.icon(0).isNull()
    for route in ('ai', 'linux', 'stm32', 'network', 'serial'):
        shell.navigation.setCurrentItem(shell._items[route])
        assert shell.current_route == route
    shell.search_edit.setText('模拟器')
    shell._activate_first()
    assert shell.current_tool == 'simulator'
    shell.rail_buttons['settings'].click()
    assert shell.current_tool == 'settings'
    shell.toggle_sidebar.click()
    assert shell.sidebar.width() == initial_width and shell._items['serial'].text(0)
    assert window._sender is None and not window.simulator_page.active


def test_direction_and_formatting_do_not_change_selection_or_counters(window):
    win = window
    win.toolbox.open_tool('serial')
    win.chk_timestamp.setChecked(True)
    win.chk_at.setChecked(True)
    _receive(win, '📡 温度=24.75 Vin=3.30V\nALERT temp=98\n'.encode())
    win._ingest('tx', b'AT+VER?\r\n')
    doc = win.log_view.document()
    before = win.log_view.toPlainText()
    assert before.endswith('[TX] AT+VER?')
    pos = len(before.split('24.75')[0].encode('utf-16-le')) // 2
    assert (pos, 5, LIGHT['violet'].lower()) in _ranges(doc.firstBlock())
    assert win._alert.count == 1
    win.chk_pause_scroll.setChecked(True)
    cursor = doc.find('24.75')
    win.log_view.setTextCursor(cursor)
    events = list(win._events)
    received = win._rx_bytes
    win.toolbox.theme_box.setCurrentIndex(2)
    assert (pos, 5, DARK['violet'].lower()) in _ranges(doc.firstBlock())
    assert _ranges(doc.findBlockByNumber(1))[0][2] == log_foreground('#461380', True).name()
    assert _ranges(doc.lastBlock())[0][2] == log_foreground(TX_COLOR, True).name()
    win.chk_color_data.setChecked(False)
    assert not _ranges(doc.firstBlock())
    assert _ranges(doc.findBlockByNumber(1))
    assert win.log_view.textCursor().selectedText() == '24.75'
    assert list(win._events) == events and win._rx_bytes == received
    assert win._alert.count == 1 and win.log_view.toPlainText() == before


def test_hex_groups_preserve_exact_display_and_real_rx_named_tx(window):
    win = window
    raw = b'[TX] 12345678'
    _receive(win, raw)
    assert win.log_view.toPlainText() == raw.decode()
    win.set_display_mode('hex')
    assert win.log_view.toPlainText() == raw.hex(' ')
    colors = [r[2] for r in _ranges(win.log_view.document().firstBlock())]
    assert colors[:2] == [LIGHT['rx'].lower(), LIGHT['violet'].lower()]
    win.chk_color_data.setChecked(False)
    assert win.log_view.toPlainText() == raw.hex(' ')
    win.set_display_mode('text')
    assert win.log_view.toPlainText() == raw.decode()


def test_split_at_response_retains_priority(window):
    window.chk_at.setChecked(True)
    _receive(window, b'ERR')
    _receive(window, b'OR 100\r\n')
    assert _ranges(window.log_view.document().firstBlock())[0][2] == log_foreground(AT_ERR_COLOR).name()


def test_long_log_recolors_when_reopened_and_scrolled(window, qtbot):
    view = window.log_view
    raw = b''.join(b'TEMP=%d Vin=3.2V\n' % i for i in range(1000))
    _receive(window, raw)
    assert window.toolbox.current_tool == 'home'
    window.toolbox.theme_box.setCurrentIndex(2)
    window.toolbox.open_tool('serial')
    scroll = view.verticalScrollBar()
    for y in (scroll.maximum(), 0, 730, 291):
        scroll.setValue(y)
        qtbot.waitUntil(lambda: any(r[2] == DARK['violet'].lower() for r in _ranges(view.firstVisibleBlock())))
    window.chk_color_data.setChecked(False)
    scroll.setValue(0)
    qtbot.waitUntil(lambda: not _ranges(view.firstVisibleBlock()))
    assert view.toPlainText() == raw.decode().rstrip()


@pytest.mark.parametrize('dark', [False, True])
def test_text_contrast(dark):
    palette = DARK if dark else LIGHT
    bg = _luminance(QColor(palette['field']).getRgbF()[:3])
    for source in ('#FFFFFF', '#000000', '#E67E22', '#C0392B', '#461380', '#27AE60', '#FFFF00'):
        fg = _luminance(log_foreground(source, dark).getRgbF()[:3])
        assert (max(bg, fg) + .05) / (min(bg, fg) + .05) >= 4.5


def test_dashboard_rate_history_is_bounded_and_reset_is_immediate(window):
    win = window
    panel = win.toolbox.traffic
    win._rate_timer.stop()
    for n in range(1, 91):
        win._rx_bytes += n
        win._tx_bytes += n // 2
        win._tick_rate()
    assert len(panel.chart.samples) == len(win.serial_chart.samples) == 60
    assert panel.chart.samples[0] == (31, 15)
    assert panel.chart.samples[-1] == (90, 45)
    assert panel.rates[0].text() == '90 B/s'
    assert panel.totals[0].text().endswith('KB')
    win.handle_clear_view()
    assert not panel.chart.samples and not win.serial_chart.samples
    assert panel.totals[0].text() == '共 0 B'
    win._tick_rate()
    assert panel.chart.samples[-1] == (0, 0)
    assert '-' not in win.rate_label.text()


def test_offline_preview_never_enters_live_plot_or_serial_capture(window):
    win = window
    win.toolbox.open_tool('plot')
    win.plot_pattern_edit.setText(r'T=(\d+)')
    win.btn_plot_toggle.click()
    _receive(win, b'T=42\n')
    assert not win.btn_plot_example.isEnabled()
    win.btn_plot_toggle.click()
    win.btn_plot_example.click()
    assert len(win.plot_view.preview) == 3 and not win.btn_plot_clear.isEnabled()
    assert not win.plot_view.grab().isNull()
    assert list(win._plot_model.channels['ch1']) == [42]
    assert win.log_view.toPlainText() == 'T=42' and win._rx_bytes == 5
    assert win._sender is None and win._tx_bytes == 0
    win.btn_plot_toggle.click()
    assert win.plot_view.preview is None and win.btn_plot_clear.isEnabled()
    assert win._plot_running
    assert list(win._plot_model.channels['ch1']) == [42]


def test_simulation_has_distinct_behavior_and_assertion_results(window, qtbot):
    win = window
    win.toolbox.open_tool('simulator')
    page = win.simulator_page
    assert page.table.item(0, 2).data(TIMING_ROLE) == (50, 80, [20, 50])
    assert page.table.item(0, 0).data(TONE_ROLE) == 'tx'
    assert page.table.item(0, 1).data(TONE_ROLE) == 'rx'
    assert [page.table.item(i, 3).text() for i in range(2, 5)] == ['错误回包', '超时', '断线']
    page.run_button.click()
    qtbot.waitUntil(lambda: not page.active, timeout=8000)
    assert page.result_badge.text() == '通过' and '5/5' in page.result_info.text()
    assert all(page.table.item(i, 4).data(TONE_ROLE) == 'ok' for i in range(5))
    assert page.table.item(4, 3).data(TONE_ROLE) == 'error'
    assert page.report_button.isVisible()
    assert win._sender is None and not win._rx_bytes and not win._tx_bytes
    task = make_task(page.scene())
    task['steps'][1]['params']['expect_hex'] = '00'
    page._run(task)
    qtbot.waitUntil(lambda: not page.active, timeout=8000)
    assert page.result_badge.text() == '失败'
    assert page.table.item(1, 4).text() == '失败'
    assert page.table.item(2, 4).text() == '待验证'
    page.reset()
    assert not page.report_button.isVisible()
    assert all(page.table.item(i, 4).text() == '待验证' for i in range(5))


def test_status_strip_escapes_untrusted_names(window):
    strip = window.toolbox.connection_status
    strip.set_entries([('<b>device</b>', 'ok'), ('SSH ' + 'x' * 250, 'error')])
    assert '<b>device</b>' in strip.text()
    assert '&lt;b&gt;' in strip.toolTip() and '<b>' not in strip.toolTip()
    assert not strip.grab().isNull()


def test_resource_swatch_tracks_valid_hex_without_writing_files(window):
    page = window.resources_page
    window.toolbox.open_tool('resources')
    page.tabs.setCurrentIndex(2)
    page.color.setText('#00ABCD')
    assert not page.output_options.isVisible()
    assert page.swatch.pixmap().toImage().pixelColor(1, 1).name() == '#00abcd'
    assert 'RGB565' in page.color_values.text()
    page.color.setText('invalid')
    assert page.swatch.pixmap().isNull()
    assert not page.active
