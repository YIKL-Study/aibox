"""Exercise the live plot, trigger acquisition, fault windows and CLI using synthetic UART data."""
import csv
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QPoint, QPointF
from PySide6.QtGui import QWheelEvent

from aibox.cli.__main__ import main
from aibox.core.plot_model import PlotModel


def test_acquisition_timestamps_cursors_and_csv(tmp_path):
    model = PlotModel()
    model.set_pattern(r'v=(?P<voltage>\S+) t=(\S+)')
    assert model.feed_line('v=NaN t=2', 1) == []
    assert model.feed_line('v=1.5 t=2', 10)
    assert model.feed_line('v=3.5 t=1', 10.25)
    assert model.feed_line('v=4 t=1.5', 10.25)
    assert model.measure(0, 1) == dict(delta_s=.25, delta={'voltage': 2., 'ch2': -1.})
    assert model.measure(1, 2)['delta_s'] == 0
    path = tmp_path / 'capture.csv'
    model.export_csv(path)
    rows = list(csv.reader(path.read_text('utf-8-sig').splitlines()))
    assert rows[0] == ['sample', 'elapsed_s', 'voltage', 'ch2']
    assert [float(value) for value in rows[2]] == [2, .25, 3.5, 1]
    with pytest.raises(ValueError):
        model.export_csv(path)
    model.clear()
    assert not model.times and not model.channels['voltage']
    with pytest.raises(ValueError):
        model.export_csv(tmp_path / 'empty.csv')


def test_threshold_freezes_after_post_trigger_points():
    model = PlotModel()
    model.set_pattern(r'x=(\d+) y=(\d+)')
    model.arm('ch2', 'rising', 4, 2)
    for index, value in enumerate([10, 2, 4, 8, 1, 99]):
        model.feed_line(f'x=2 y={value}', 3 + index * .5)
    assert model.frozen and model.trigger_sample == 3
    assert list(model.channels['ch2']) == [10, 2, 4, 8, 1]
    assert list(model.times) == [0, .5, 1., 1.5, 2.]
    model.clear()
    assert not model.frozen
    model.arm('ch2', 'falling', 3, 0)
    model.feed_line('x=2 y=10', 100)
    model.feed_line('x=2 y=2', 101)
    assert model.frozen and model.trigger_sample == 2


def test_timestamp_eviction_and_pattern_consistency():
    model = PlotModel()
    model.set_pattern(r'value=(\d+)')
    for i in range(506):
        model.feed_line(f'value={i}', i * .25)
    assert model.times[0] == 1.5 and len(model.times) == 500
    with pytest.raises(ValueError):
        model.measure(-1, 1)
    with pytest.raises(ValueError):
        model.arm('unknown', 'falling', 3, 0)
    with pytest.raises(ValueError):
        model.set_pattern(r'(?P<ch2>\d+)-(\d+)')
    assert len(model.times) == 500
    model.set_pattern(r'other=(\d+)')
    assert not model.times


def test_fault_pre_and_post_window_crosses_chunks_and_ignores_tx(tmp_path):
    from aibox.core.fault_capture import FaultCapture
    capture = FaultCapture(tmp_path)
    capture.feed(0, 'RX', 'old')
    capture.feed(10, 'RX', 'context')
    capture.feed(30, 'TX', 'HardFault')
    assert not capture.pending
    capture.feed(39, 'RX', 'Hard')
    capture.feed(40, 'RX', 'Fault in loop')
    assert capture.pending and not capture.paths
    capture.feed(42, 'RX', 'ERROR overrun')
    capture.feed(49.9, 'RX', 'after')
    capture.tick(50)
    capture.feed(51, 'RX', 'too late')
    report = json.loads(Path(capture.paths[0]).read_text('utf8'))
    assert report['format'] == 'aibox-fault-v1'
    assert report['complete'] and report['trigger_s'] == 40
    assert [item['text'] for item in report['records']] == [
        'context', 'HardFault', 'Hard', 'Fault in loop', 'ERROR overrun', 'after']
    assert [e['kind'] for e in report['events']] == ['fault', 'error']
    assert len(capture.paths) == 1


def test_silence_rearms_only_on_heartbeat_and_boot_storm_has_own_event(tmp_path):
    from aibox.core.fault_capture import FaultCapture
    capture = FaultCapture(tmp_path, heartbeat='ALIVE', silence=3, after=0)
    capture.feed(0, 'RX', 'ALIVE')
    capture.feed(1, 'RX', 'unrelated')
    capture.tick(3)
    capture.tick(10)
    assert len(capture.paths) == 1
    capture.feed(11, 'RX', 'AL')
    capture.feed(12, 'RX', 'IVE')
    capture.tick(15)
    capture.feed(16, 'RX', 'BOOT')
    capture.feed(17, 'RX', 'BOOT')
    capture.feed(18, 'RX', 'BOOT')
    events = [json.loads(Path(p).read_text('utf8'))['events'][0]['kind'] for p in capture.paths]
    assert events == ['heartbeat_missing', 'heartbeat_missing', 'reboot_loop']


def test_capture_limited_and_interrupted_is_explicit(tmp_path):
    from aibox.core.fault_capture import FaultCapture
    capture = FaultCapture(tmp_path)
    for i in range(6000):
        capture.feed(i / 1000, 'RX', f'message {i}')
    capture.feed(6, 'RX', 'HardFault')
    capture.finish(7, reason='disconnected')
    result = json.loads(Path(capture.paths[0]).read_text('utf8'))
    assert not result['complete'] and result['reason'] == 'disconnected'
    assert result['dropped_records'] > 0 and len(result['records']) <= 4096
    assert 'HardFault' in result['records'][-1]['text']


def test_capture_session_boundaries_do_not_join_markers(tmp_path):
    from aibox.core.fault_capture import FaultCapture
    capture = FaultCapture(tmp_path, after=0)
    capture.feed(0, 'RX', 'Hard')
    capture.feed(.1, 'SESSION', 'END')
    capture.feed(.2, 'SESSION', 'START port=COM3')
    capture.feed(.3, 'RX', 'Fault')
    assert not capture.pending and not capture.paths


def test_trigger_records_survive_saturated_history_and_warn_about_short_windows(tmp_path):
    from aibox.core.fault_capture import FaultCapture
    capture = FaultCapture(tmp_path)
    for i in range(5100):
        capture.feed(i / 1000, 'RX', 'pre')
    capture.feed(6, 'RX', 'HardFault')
    capture.feed(7, 'RX', 'important followup')
    capture.tick(16)
    data = json.loads(Path(capture.paths[0]).read_text('utf8'))
    assert data['records'][-1]['text'] == 'important followup'
    assert data['observed_before_s'] == 6 and data['truncated']
    assert len(data['records']) <= 4096


def test_plot_splits_rx_and_cannot_use_old_bytes_after_restart(qtbot):
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win.set_display_mode('hex')
    win.plot_pattern_edit.setText(r't=(\d+)')
    win.btn_plot_toggle.click()
    win._on_data(b't=42')
    win._flush_to_view()
    win.btn_plot_toggle.click()
    win._on_data(b't=7\n')
    win.btn_plot_toggle.click()
    win._on_data(b'0\nt=')
    win._on_data(b'3\n')
    win._flush_to_view()
    win.set_display_mode('text')
    assert list(win._plot_model.channels['ch1']) == [3]


def test_fault_log_never_silently_replays_incomplete_json(tmp_path):
    from aibox.core.fault_capture import read_report
    path = tmp_path / 'incomplete.json'
    path.write_text('{"format":"aibox-fault-v1"}')
    with pytest.raises(ValueError):
        read_report(path)


def test_cli_plot_and_report_replay_midnight(capsys, tmp_path):
    source = tmp_path / 'serial.log'
    source.write_text('[23:59:59.500] [RX] temp=14\n[23:59:59.700] [TX] temp=99\n'
                      '[00:00:00.000] [RX] temp=15\n[00:00:01.000] [RX] HardFault\n'
                      '[00:00:11.500] [RX] next\n', encoding='utf8')
    path = tmp_path / 'samples.csv'
    assert main(['plot', '--input', str(source), '--pattern', r'temp=(\d+)',
                 '--csv', str(path), '--cursors', '1', '2']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['samples'] == 2 and result['measurement']['delta_s'] == .5
    assert path.is_file()
    args = ['--log-dir', str(tmp_path)]
    assert main(['capture', 'replay', '--input', str(source), *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result['reports']) == 1
    path = Path(result['reports'][0])
    assert path.parent == tmp_path / 'captures'
    assert main(['capture', 'list', *args]) == 0
    assert path.name in capsys.readouterr().out
    assert main(['capture', 'show', '--input', str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['trigger_s'] == 1.5 and report['complete']
    assert main(['capture', 'show', '--input', str(source)]) != 0


def test_plot_gui_zoom_cursors_and_trigger(qtbot, tmp_path, monkeypatch):
    from aibox.ui.main_window import MainWindow
    from PySide6.QtWidgets import QFileDialog
    win = MainWindow()
    qtbot.addWidget(win)
    win.toolbox.open_tool('plot')
    win.show()
    win.plot_pattern_edit.setText(r'v=(\d+)')
    win.plot_edge.setCurrentText('上升沿')
    win.plot_level.setText('3')
    win.plot_post.setValue(1)
    win.btn_plot_toggle.click()
    win._on_data(b'v=1\nv=2\nv=3\nv=4\nv=5\n')
    win._flush_to_view()
    assert not win._plot_running
    assert list(win._plot_model.channels['ch1']) == [1, 2, 3, 4]
    file = tmp_path / 'plot.csv'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *a: (str(file), ''))
    win.btn_plot_export.click()
    assert file.is_file()
    win.btn_plot_example.click()
    assert not win.btn_plot_export.isEnabled()
    view = win.plot_view
    qtbot.waitUntil(view.isVisible)
    view.repaint()
    mid = view.rect().center()
    view.wheelEvent(QWheelEvent(QPointF(mid), QPointF(mid), QPoint(), QPoint(0, 120),
                               Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False))
    assert view.zoom > 1
    qtbot.mouseClick(view, Qt.LeftButton, pos=mid - QPoint(70, 0))
    qtbot.mouseClick(view, Qt.RightButton, pos=mid + QPoint(70, 0))
    assert 'Δt' in win.plot_measurement.text()
    win.btn_plot_reset.click()
    assert view.zoom == 1 and 'Δt' not in win.plot_measurement.text()


def test_background_capture_uses_shared_feed_and_stops_on_disconnect(qtbot, tmp_path):
    from aibox.core.serial_monitor import SerialFeed
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win._log_dir = str(tmp_path)
    feed = win._serial_feed = SerialFeed()
    win._connected_port = 'TEST'
    pane = win.fault_panel
    pane.after.setValue(0)
    pane.toggle.click()
    assert pane.active
    feed.publish('RX', b'Hard')
    feed.publish('RX', b'Fault\r\n')
    qtbot.waitUntil(lambda: len(list((tmp_path / 'captures').glob('*.json'))) == 1)
    win._close_serial()
    qtbot.waitUntil(lambda: not pane.active)
    assert not feed._buffers


def test_close_finishes_incomplete_window(qtbot, tmp_path):
    from aibox.core.serial_monitor import SerialFeed
    from aibox.ui.main_window import MainWindow
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    win._log_dir = str(tmp_path)
    feed = win._serial_feed = SerialFeed()
    win.fault_panel.toggle.click()
    feed.publish('RX', b'HardFault')
    win.close()
    qtbot.waitUntil(lambda: not win.isVisible())
    report, = list((tmp_path / 'captures').glob('*.json'))
    data = json.loads(report.read_text('utf8'))
    assert not data['complete'] and data['reason'] == 'window_closed'
    assert not feed._buffers
