"""Display-only serial filters must handle streamed lines and retain raw evidence."""
import pytest
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QPlainTextEdit

from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def feed(win, data):
    win._on_data(data)
    win._flush_to_view()


def test_multiple_rules_and_empty_groups_rebuild_same_cached_data(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win._set_serial_filters(['TEMP', 'ERR'], ['DEBUG', 'heartbeat'])
        rows = b'TEMP 23\nERR timeout\nTEMP DEBUG\nERR heartbeat\nOTHER\ntemp 24\n'
        feed(win, rows)
        assert win.log_view.toPlainText() == 'TEMP 23\nERR timeout'
        events = list(win._events)

        win._set_serial_filters([], ['DEBUG', 'heartbeat'])
        assert win.log_view.toPlainText() == 'TEMP 23\nERR timeout\nOTHER\ntemp 24'

        win._set_serial_filters(['TEMP', 'ERR'], [])
        assert win.log_view.toPlainText() == 'TEMP 23\nERR timeout\nTEMP DEBUG\nERR heartbeat'

        win._set_serial_filters([], [])
        assert win.log_view.toPlainText() == rows.decode().rstrip('\n')
        assert list(win._events) == events
    finally:
        win.close()


@pytest.mark.parametrize('prefix', [b'', b'previous\n'])
def test_late_keyword_retracts_whole_open_line_without_erasing_previous(qtbot, prefix):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.chk_lineno.setChecked(True)
        win._set_serial_filters(['noise', 'previous', 'next'], ['DEBUG', 'heartbeat'])
        feed(win, prefix + b'noise DE')
        assert 'noise DE' in win.log_view.toPlainText()  # Live output is not delayed until newline.
        feed(win, b'BUG tail')
        assert 'noise' not in win.log_view.toPlainText()
        assert ('previous' in win.log_view.toPlainText()) == bool(prefix)
        feed(win, b' more\nnext\n')
        expected = '1. previous\n2. next' if prefix else '1. next'
        assert win.log_view.toPlainText() == expected
        win._set_serial_filters([], [])
        assert 'noise DEBUG tail more' in win.log_view.toPlainText()
        assert 'next' in win.log_view.toPlainText()
    finally:
        win.close()


def test_utf8_keyword_split_across_reads_is_still_excluded(qtbot):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win._set_serial_filters([], ['屏蔽', '忽略'])
        raw = '正常\n调试：屏蔽此行\n完成\n'.encode()
        split = raw.index('蔽'.encode()) + 1
        feed(win, raw[:split])
        feed(win, raw[split:])
        assert win.log_view.toPlainText() == '正常\n完成'
        win._set_serial_filters([], [])
        assert win.log_view.toPlainText() == '正常\n调试：屏蔽此行\n完成'
    finally:
        win.close()


@pytest.mark.parametrize('source,keyword', [('原文', 'noise'), ('HEX', '6e 6f')])
def test_hex_exclusion_obeys_selected_match_source(qtbot, source, keyword):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        win.set_display_mode('hex')
        win.filter_mode_box.setCurrentText(source)
        win._set_serial_filters([], [keyword, 'unmatched'])
        feed(win, b'noise')
        feed(win, b'keep')
        assert win.log_view.toPlainText() == b'keep'.hex(' ')
        win._set_serial_filters([keyword, 'unmatched'], [])
        assert win.log_view.toPlainText() == b'noise'.hex(' ')
    finally:
        win.close()


def test_excluded_rx_still_reaches_logger_and_raw_cache(qtbot, tmp_path):
    port = FastFakeSerial()
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(open_port_fn=lambda *a, **k: port, writer=writer)
    qtbot.addWidget(win)
    try:
        win._set_serial_filters(['status', 'heartbeat'], ['noise', 'DEBUG'])
        win.handle_open()
        raw = b'noise heartbeat\nkeep status\n'
        port._chunks.append(raw)
        qtbot.waitUntil(lambda: win._rx_bytes == len(raw))
        assert win.log_view.toPlainText() == 'keep status'
        assert b''.join(win._rx_chunks) == raw
        assert not port.written
    finally:
        win.close()
        writer.close()
    text = ''.join(p.read_text(encoding='utf-8') for p in (tmp_path / 'logs').glob('*.log'))
    assert 'noise heartbeat' in text and 'keep status' in text


def test_rules_dialog_apply_and_cancel(qtbot, monkeypatch):
    win = MainWindow()
    qtbot.addWidget(win)
    try:
        feed(win, b'TEMP| 23\nERR timeout\nTEMP| DEBUG\nOTHER\n')

        def apply(dialog):
            dialog.findChild(QPlainTextEdit, 'serialFilterInclude').setPlainText('TEMP|\nERR\n\nTEMP|\n   ')
            dialog.findChild(QPlainTextEdit, 'serialFilterExclude').setPlainText('DEBUG\nheartbeat')
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
            return dialog.result()

        monkeypatch.setattr(QDialog, 'exec', apply)
        win.btn_serial_filters.click()
        assert win.log_view.toPlainText() == 'TEMP| 23\nERR timeout'
        assert win.btn_serial_filters.text() == '筛选规则（显示 2 / 屏蔽 2）'

        def cancel(dialog):
            include = dialog.findChild(QPlainTextEdit, 'serialFilterInclude')
            assert include.toPlainText() == 'TEMP|\nERR'
            include.clear()
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
            return dialog.result()

        monkeypatch.setattr(QDialog, 'exec', cancel)
        win.btn_serial_filters.click()
        assert win.log_view.toPlainText() == 'TEMP| 23\nERR timeout'
    finally:
        win.close()


def test_old_config_and_rule_roundtrip(qtbot, tmp_path):
    cfg = ConfigStore(tmp_path / 'global.json')
    cfg.save({'ui': {'filter_action': '筛选屏蔽', 'filter_mode': 'HEX'}})
    win = MainWindow(cfg=cfg)
    qtbot.addWidget(win)
    try:
        assert win.btn_serial_filters.text() == '筛选规则（显示 0 / 屏蔽 0）'
        assert win.filter_mode_box.currentText() == 'HEX'
        feed(win, b'no keyword means all\n')
        assert win.log_view.toPlainText() == 'no keyword means all'
        win._set_serial_filters(['TEMP', 'ERR'], ['DEBUG', 'heartbeat'])
    finally:
        win.close()

    ui = cfg.load()['ui']
    assert ui['filter_include'] == ['TEMP', 'ERR']
    assert ui['filter_exclude'] == ['DEBUG', 'heartbeat']
    restored = MainWindow(cfg=cfg)
    qtbot.addWidget(restored)
    try:
        assert restored.btn_serial_filters.text() == '筛选规则（显示 2 / 屏蔽 2）'
        feed(restored, b'TEMP 23\nERR timeout\nTEMP DEBUG\nERR heartbeat\nOTHER\n')
        assert restored.log_view.toPlainText() == 'TEMP 23\nERR timeout'
    finally:
        restored.close()
