"""Per-window logs, rotation and incremental CLI reading."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import time

from aibox.cli.__main__ import main
from aibox.core.log_query import follow_new_lines, query_lines
from aibox.core.log_writer import LogWriter, append_line
from aibox.core.runtime_info import read_runtime, write_runtime
from aibox.ui.main_window import MainWindow
from tests.test_main_window import FastFakeSerial


def test_windows_with_same_log_root_isolate_serial_and_timeline(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'registry'))
    root = tmp_path / 'logs'
    write_runtime(root)
    writers = [LogWriter(root), LogWriter(root)]
    windows = []
    try:
        for writer, port, text in zip(writers, ('COM3', 'COM9'), ('FIRST', 'SECOND')):
            win = MainWindow(writer=writer, open_port_fn=lambda *a, **k: FastFakeSerial())
            windows.append(win)
            qtbot.addWidget(win)
            win.port_box.setCurrentText(port)
            win.handle_open()
            writer.push('RX', text)
            writer.flush()
            win._timeline.flush()
            win._publish_workspace_runtime()
            assert Path(read_runtime()['log_dir']) == Path(win._log_dir) == writer.log_dir.resolve()
        assert Path(windows[0]._log_dir) == root
        assert Path(windows[1]._log_dir) != root
        for win, own, other in zip(windows, ('FIRST', 'SECOND'), ('SECOND', 'FIRST')):
            lines = query_lines(win._log_dir, direction='RX')
            assert len(lines) == 1 and own in lines[0]
            events = ''.join(p.read_text(encoding='utf-8') for p in Path(win._log_dir).glob('timeline_*.jsonl'))
            assert own in events and other not in events
        writers[1].clear_logs()
        assert query_lines(root, grep='FIRST')
    finally:
        for win in windows:
            win.close()
        for writer in writers:
            writer.close()
    replacement = LogWriter(root)
    win = MainWindow(writer=replacement, open_port_fn=lambda *a, **kw: FastFakeSerial())
    qtbot.addWidget(win)
    try:
        assert Path(win._log_dir) == root
    finally:
        win.close()
        replacement.close()


def test_restart_and_cli_mark_append_after_last_rotation(tmp_path):
    writer = LogWriter(tmp_path, max_file_bytes=75)
    for i in range(7):
        writer.push('RX', f'old-{i}')
    writer.close()
    state = {}
    follow_new_lines(tmp_path, state)
    assert main(['mark', '--text', 'LATEST', '--log-dir', str(tmp_path)]) == 0
    assert 'LATEST' in query_lines(tmp_path, tail=1)[0]
    assert 'LATEST' in follow_new_lines(tmp_path, state)[0]
    writer = LogWriter(tmp_path, max_file_bytes=75)
    writer.push('RX', 'AFTER RESTART')
    writer.close()
    assert 'AFTER RESTART' in query_lines(tmp_path, tail=1)[0]
    assert len(query_lines(tmp_path)) == 9


def test_one_shot_rotation_respects_actual_utf8_size_and_live_writer(tmp_path, monkeypatch):
    import aibox.core.log_writer as logs
    monkeypatch.setattr(logs, 'DEFAULT_MAX_FILE_BYTES', 80)
    writer = LogWriter(tmp_path, max_file_bytes=80)
    try:
        writer.push('RX', 'A' * 39)
        writer.flush()
        append_line(tmp_path, 'MARK', '标记')
        writer.push('RX', 'END')
        writer.flush()
        assert len(list(tmp_path.glob('serial_*.log'))) == 2
        assert all(p.stat().st_size <= 80 for p in tmp_path.glob('serial_*.log'))
        assert [s.split('] ')[-1] for s in query_lines(tmp_path)] == ['A' * 39, '标记', 'END']
    finally:
        writer.close()


def test_follow_drains_previous_file_and_all_new_files(tmp_path):
    state = {}
    writer = LogWriter(tmp_path, max_file_bytes=65)
    try:
        writer.push('RX', 'zero')
        writer.flush()
        assert len(follow_new_lines(tmp_path, state)) == 1
        for i in range(8):
            writer.push('RX', f'next-{i}')
        writer.flush()
        assert [line.split()[-1] for line in follow_new_lines(tmp_path, state)] == [f'next-{i}' for i in range(8)]
        assert not follow_new_lines(tmp_path, state)
    finally:
        writer.close()


def test_follow_defers_incomplete_utf8_and_notices_recreated_file(tmp_path):
    state = {}
    day = datetime.now().strftime('%Y%m%d')
    path = tmp_path / ('serial_' + day + '.log')
    data = '[12:00:00.000] [RX] 中文'.encode()
    path.write_bytes(data[:-1])
    assert follow_new_lines(tmp_path, state) == []
    with path.open('ab') as stream:
        stream.write(data[-1:] + b'\n')
    assert follow_new_lines(tmp_path, state) == [data.decode()]
    replacement = tmp_path / 'recreated'
    replacement.write_bytes(data.replace(b'RX', b'TX') + b'\n')
    replacement.replace(path)
    assert '[TX]' in follow_new_lines(tmp_path, state)[0]


def test_cli_follow_starts_once_keeps_filters_and_reads_new_lines(tmp_path, monkeypatch, capsys):
    for direction, text in [('RX', 'error A'), ('TX', 'error B'), ('RX', 'error C')]:
        append_line(tmp_path, direction, text)
    calls = iter([[], [('TX', 'error D'), ('RX', 'normal'), ('RX', 'error E'), ('RX', 'error F')]])

    def poll(seconds):
        batch = next(calls, None)
        if batch is None:
            raise KeyboardInterrupt
        for direction, text in batch:
            append_line(tmp_path, direction, text)

    monkeypatch.setattr(time, 'sleep', poll)
    assert main(['read', '--log-dir', str(tmp_path), '--follow', '--tail', '1', '--dir', 'RX',
                 '--grep', 'error', '--json']) == 0
    batches = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [[row['text'] for row in batch] for batch in batches] == [['error C'], ['error E', 'error F']]


def test_follow_context_spans_batches_without_repeating_previous_hits(tmp_path, monkeypatch, capsys):
    append_line(tmp_path, 'RX', 'before')
    calls = iter([['hit 1'], ['shared'], ['hit 2'], ['after', 'omit']])

    def poll(seconds):
        batch = next(calls, None)
        if batch is None:
            raise KeyboardInterrupt
        for text in batch:
            append_line(tmp_path, 'RX', text)

    monkeypatch.setattr(time, 'sleep', poll)
    assert main(['read', '--log-dir', str(tmp_path), '--follow', '--grep', 'hit', '--context', '1']) == 0
    assert [s.split('] ')[-1] for s in capsys.readouterr().out.splitlines()] == [
        'before', 'hit 1', 'shared', 'hit 2', 'after']


def test_follow_clear_discards_pending_context(tmp_path):
    state = {}
    writer = LogWriter(tmp_path)
    try:
        writer.push('RX', 'old context')
        writer.flush()
        assert not follow_new_lines(tmp_path, state, grep='hit', context=1)
        writer.clear_logs()
        assert not follow_new_lines(tmp_path, state, grep='hit', context=1)
        writer.push('RX', 'new hit')
        writer.flush()
        hit, = follow_new_lines(tmp_path, state, grep='hit', context=1)
        assert hit.endswith('new hit')
    finally:
        writer.close()


def test_follow_detects_truncate_and_regrowth_between_polls(tmp_path):
    state = {}
    path = append_line(tmp_path, 'RX', 'old')
    assert len(follow_new_lines(tmp_path, state)) == 1
    line = '[12:00:00.000] [RX] new data longer than the old record'
    path.write_text(line + '\n', encoding='utf-8')
    assert follow_new_lines(tmp_path, state) == [line]
    assert not follow_new_lines(tmp_path, state)


def test_follow_clear_and_multiple_rotations_before_next_poll(tmp_path):
    state = {}
    writer = LogWriter(tmp_path, max_file_bytes=30)
    try:
        for i in range(3):
            writer.push('RX', f'old-{i}')
        writer.flush()
        assert len(follow_new_lines(tmp_path, state)) == 3
        writer.clear_logs()
        for i in range(5):
            writer.push('RX', f'new-{i}')
        writer.flush()
        rows = follow_new_lines(tmp_path, state)
        assert [s.split()[-1] for s in rows] == [f'new-{i}' for i in range(5)]
        assert not follow_new_lines(tmp_path, state)
    finally:
        writer.close()


def test_follow_midnight_drains_previous_day_and_keeps_time_filter(tmp_path, monkeypatch):
    class Clock(datetime):
        instant = datetime(2026, 12, 28, 23, 59, 58)

        @classmethod
        def now(cls):
            return cls.instant

    monkeypatch.setattr('aibox.core.log_query.datetime', Clock)
    state = {}
    append_line(tmp_path, 'RX', 'initial', now=Clock.now())
    assert not follow_new_lines(tmp_path, state, tail=0, since=5)
    append_line(tmp_path, 'RX', 'late', now=Clock.now() + timedelta(seconds=1))
    append_line(tmp_path, 'RX', 'too old', now=Clock.now() - timedelta(seconds=10))
    Clock.instant += timedelta(seconds=3)
    append_line(tmp_path, 'RX', 'first today', now=Clock.now())
    rows = follow_new_lines(tmp_path, state, tail=0, since=5)
    assert [s.split('] ')[-1] for s in rows] == ['late', 'first today']
    assert not follow_new_lines(tmp_path, state, tail=0, since=5)


def test_retention_keeps_newest_log_after_part_999(tmp_path):
    day = datetime.now().strftime('%Y%m%d')
    for sequence in (990, 999, 1000):
        path = tmp_path / f'serial_{day}_{sequence}.log'
        path.write_bytes(f'{sequence:04d}\n'.encode('ascii'))
    writer = LogWriter(tmp_path, max_total_bytes=10)
    writer.close()
    assert query_lines(tmp_path) == ['0999', '1000']
