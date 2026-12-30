"""Regression results and passive serial stability evidence."""
import json
import threading
from pathlib import Path

import pytest

from aibox.cli.__main__ import main
from aibox.core.log_writer import append_line, LogWriter
from aibox.core.workspace import MemoryStore


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))


def call(*args):
    try:
        return main(list(map(str, args)))
    except SystemExit as exc:
        return exc.code


def step(key, kind='serial', state='passed', elapsed=100, **result):
    return dict(id=key, type=kind, status=state, elapsed_ms=elapsed, result=result)


def report(path, steps, status='passed'):
    doc = dict(version=1, name='fixture', task_id=path.stem, status=status, steps=steps,
               elapsed_ms=sum(s.get('elapsed_ms', 0) for s in steps))
    path.write_text(json.dumps(doc), encoding='utf8')
    return path


def test_cli_aligns_steps_marks_regressions_and_never_dumps_payloads(tmp_path, capsys):
    before = report(tmp_path / 'before.json', [
        step('test', values={'voltage': 3.3}, reply_text='private'), step('missing'),
        step('changed'), step('fixed', state='failed'), step('broken')], 'failed')
    after = report(tmp_path / 'after.json', [
        step('test', elapsed=150, values={'voltage': 3.1}, reply_text='hidden'),
        step('fixed'), step('broken', state='failed'), step('changed', 'build'), step('new')], 'failed')
    out = tmp_path / 'diff.json'
    assert call('task', 'compare', before, after, '--out', out) == 1
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == 'regression' and data == json.loads(out.read_text(encoding='utf8'))
    assert 'hidden' not in str(data) and 'private' not in str(data)
    rows = {s['id']: s for s in data['steps']}
    assert rows['test']['elapsed_delta_ms'] == 50
    assert rows['test']['metrics']['values.voltage']['delta'] == pytest.approx(-.2)
    assert rows['missing']['change'] == 'missing'
    assert rows['broken']['change'] == 'regressed'
    assert rows['fixed']['change'] == 'recovered'
    assert rows['changed']['change'] == 'type_changed'
    assert rows['new']['change'] == 'added'
    original = out.read_bytes()
    assert call('task', 'compare', before, before, '--out', out) == 1
    assert out.read_bytes() == original


def test_missing_data_duplicate_steps_changed_types_and_no_comparison(tmp_path):
    from aibox.core.regression import compare
    base = report(tmp_path / 'a.json', [step('a')])
    path = tmp_path / 'b.json'
    assert compare(base, report(path, [step('a')]))['status'] == 'passed'
    for rows in ([], [step('b')], [step('a', 'other')]):
        assert compare(base, report(path, rows))['status'] == 'inconclusive'
    for rows in ([step('x'), step('x')], [step('a', elapsed=float('nan'))],
                 [step('a', state='unknown')]):
        with pytest.raises(ValueError):
            compare(base, report(path, rows))


def log_file(tmp_path):
    p = tmp_path / 'serial_20261231.log'
    p.write_text('\n'.join([
        '[23:59:59.750] [SESSION] START port=SIM baud=115200',
        '[23:59:59.760] [RX] BOOT',
        '[23:59:59.900] [TX] ping',
        '[00:00:00.050] [RX] pong',
        '[00:00:00.100] [TX] ping',
        '[00:00:00.350] [RX] pong',
        '[00:00:04.500] [RX] HardFa',
        '[00:00:04.510] [RX] ult password=PRIVATE',
        '[00:00:04.520] [RX] BOOT',
        '[00:00:04.600] [SESSION] DISCONNECTED',
        '[00:00:04.601] [SESSION] END',
    ]) + '\n', encoding='utf8')
    return p


def test_replay_timing_rollover_silence_and_faults_are_independent(tmp_path, capsys):
    path = log_file(tmp_path)
    out = tmp_path / 'stats.json'
    rc = call('diagnose', 'replay', '--input', path, '--silence', 2, '--request', 'ping',
              '--reply', 'pong', '--out', out)
    assert rc == 1
    data = json.loads(capsys.readouterr().out)
    assert data == json.loads(out.read_text(encoding='utf8'))
    assert data['status'] == 'failed' and 'PRIVATE' not in str(data)
    assert data['boots'] == 2 and data['reboots'] == 1
    assert data['disconnects'] == data['silences'] == data['faults'] == 1
    assert data['response_ms'] == dict(count=2, min=150, max=250, mean=200)


def test_bounded_events_and_absence_of_data_are_not_success(tmp_path):
    from aibox.core.stability import replay
    path = tmp_path / 'offline.log'
    path.write_text('[08:00:00.000] [TX] BOOT\n', encoding='utf8')
    result = replay(path)
    assert result['status'] == 'inconclusive' and result['response_ms'] is None
    path.write_text('[08:00:00.000] [RX] error\n' * 1000, encoding='utf8')
    result = replay(path)
    assert result['faults'] == 1000 and len(result['events']) <= 100 and result['events_dropped'] >= 900
    with pytest.raises(ValueError):
        replay(path, request='ping')
    with pytest.raises(ValueError):
        replay(path, silence=float('nan'))


def test_monitor_starts_at_eof_follows_rotation_and_handles_cancellation(tmp_path):
    from aibox.core.stability import monitor
    append_line(tmp_path, 'RX', 'ERROR old')
    cancel = threading.Event()
    seen = []

    def progress(result):
        if not seen:
            append_line(tmp_path, 'RX', 'BOOT')
            original = next(tmp_path.glob('serial_*.log'))
            part = original.with_name(original.stem + '_002.log')
            part.write_bytes(original.read_bytes().splitlines(keepends=True)[-1])
        elif result['rx_records'] >= 2:
            cancel.set()
        seen.append(result['rx_records'])

    result = monitor(tmp_path, seconds=3, cancel=cancel, progress=progress)
    assert result['status'] == 'cancelled' and result['faults'] == 0
    assert result['rx_records'] == 2 and result['reboots'] == 1
    assert len(seen) >= 2


def test_gui_history_compare_monitor_progress_and_stop(qtbot, tmp_path):
    from aibox.ui.main_window import MainWindow
    writer = LogWriter(tmp_path / 'logs')
    win = MainWindow(cfg=MemoryStore(), writer=writer)
    qtbot.addWidget(win)
    try:
        reports = win.reports_page
        reports.baseline.setText(str(report(tmp_path / 'a.json', [step('s')])))
        reports.current.setText(str(report(tmp_path / 'b.json', [step('s', elapsed=200)])))
        reports.compare_button.click()
        qtbot.waitUntil(lambda: not reports.active)
        assert reports.comparison['steps'][0]['elapsed_delta_ms'] == 100
        diag = win.diagnostics_page
        diag.duration.setValue(30)
        diag.monitor_button.click()
        qtbot.waitUntil(lambda: diag.live_stats is not None)
        writer.push('RX', 'READY')
        writer.flush()
        qtbot.waitUntil(lambda: diag.live_stats.get('rx_records') == 1, timeout=6000)
        diag.stop_button.click()
        qtbot.waitUntil(lambda: not diag.active)
        assert diag.last_result['status'] == 'cancelled' and win._sender is None
        assert Path(diag.last_result['report']).is_file()
        assert not any('[TX]' in p.read_text(encoding='utf8') for p in Path(win._log_dir).glob('*.log'))
    finally:
        win.close()
        writer.close()


def test_final_poll_keeps_new_data_and_explicit_end_is_not_a_disconnect(tmp_path):
    from aibox.core.stability import monitor
    def first(info):
        if info['elapsed_ms'] < 50 and not list(tmp_path.glob('*.log')):
            append_line(tmp_path, 'RX', 'ready')
            append_line(tmp_path, 'SESSION', 'END')
    result = monitor(tmp_path, seconds=.15, progress=first)
    assert result['status'] == 'passed' and result['rx_records'] == 1
    assert result['closes'] == 1 and result['disconnects'] == 0


def test_one_frame_with_multiple_boot_markers_and_unmatched_requests(tmp_path):
    from aibox.core.stability import replay
    path = tmp_path / 'serial.log'
    path.write_text('[00:00:00.000] [RX] BOOT tick BOOT\n'
                    '[00:00:01.000] [TX] ping\n'
                    '[00:00:01.010] [TX] ping\n'
                    '[00:00:01.020] [RX] pong\n')
    result = replay(path, request='ping', reply='pong')
    assert result['boots'] == 2 and result['reboots'] == 1
    assert result['unmatched'] >= 1


def test_task_replays_without_transmitting_and_retains_failed_evidence(tmp_path):
    from aibox.core.automation import TaskRunner
    path = log_file(tmp_path)
    task = dict(version=1, name='monitor', steps=[
        dict(id='stability', type='monitor', params=dict(input=path.name, silence=2)),
        dict(id='never', type='mark', params=dict(text='unexpected'))])
    result = TaskRunner(tmp_path, tmp_path).run(task)
    assert result['status'] == 'failed' and len(result['steps']) == 1
    assert result['steps'][0]['result']['faults'] == 1


def test_response_latency_excludes_writer_queue_backlog(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from aibox.core.stability import replay
    started = datetime(2026, 12, 29, 14, 10)
    clock = [started]
    blocked, release = threading.Event(), threading.Event()
    writer = LogWriter(tmp_path, now_fn=lambda: clock[0])
    original = writer._write_line

    def delay(*args):
        blocked.set()
        assert release.wait(4)
        original(*args)

    monkeypatch.setattr(writer, '_write_line', delay)
    try:
        writer.push('RX', 'begin')
        assert blocked.wait(2)
        clock[0] += timedelta(milliseconds=10)
        writer.push('TX', 'ping')
        clock[0] += timedelta(milliseconds=125)
        writer.push('RX', 'pong')
        clock[0] += timedelta(seconds=5)
    finally:
        release.set()
        writer.close()
    result = replay(next(tmp_path.glob('*.log')), request='ping', reply='pong')
    assert result['response_ms']['mean'] == 125


def test_unpaired_interleaved_responses_are_not_timed(tmp_path):
    from aibox.core.stability import replay
    path = tmp_path / 'serial.log'
    path.write_text('[00:00:00.000] [TX] query\n'
                    '[00:00:00.050] [TX] query\n'
                    '[00:00:00.055] [RX] result\n')
    data = replay(path, request='query', reply='result')
    assert data['response_ms'] is None
    assert data['status'] == 'inconclusive'


def test_stop_keeps_fault_flushed_after_last_poll(tmp_path):
    from aibox.core.stability import monitor
    cancel = threading.Event()

    def stop(data):
        append_line(tmp_path, 'RX', 'HardFault')
        cancel.set()

    observed = monitor(tmp_path, seconds=60, cancel=cancel, progress=stop)
    assert observed['status'] == 'cancelled'
    assert observed['faults'] == observed['rx_records'] == 1


def test_monitor_does_not_use_pre_start_queue_as_fresh_evidence(tmp_path):
    from aibox.core.automation import TaskRunner

    class BufferedWriter:
        queued = True

        def flush(self):
            if self.queued:
                append_line(tmp_path, 'RX', 'READY')
                self.queued = False

    writer = BufferedWriter()
    def release(event):
        if event['state'] == 'monitoring':
            writer.flush()

    task = dict(version=1, name='no fresh input', steps=[
        dict(id='watch', type='monitor', params=dict(seconds=.15))])
    data = TaskRunner(tmp_path, tmp_path, writer=writer, on_step=release).run(task)
    assert data['steps'][0]['result']['status'] == 'inconclusive'
    assert data['steps'][0]['result']['rx_records'] == 0


def test_task_timeout_is_a_regression_and_keeps_partial_monitor_evidence(tmp_path):
    from aibox.core.automation import TaskRunner
    from aibox.core.regression import compare

    task = dict(version=1, name='overdue', timeout_s=1, steps=[
        dict(id='watch', type='monitor', params=dict(seconds=30))])
    data = TaskRunner(tmp_path, tmp_path).run(task)
    assert data['status'] == data['steps'][0]['status'] == 'failed'
    assert data['steps'][0]['result']['status'] == 'cancelled'
    baseline = report(tmp_path / 'passed.json', [step('watch', 'monitor')])
    assert compare(baseline, data['report'])['status'] == 'regression'


def test_monitor_does_not_publish_stale_progress_for_an_expired_poll(tmp_path, monkeypatch):
    from aibox.core.stability import LogCursor, monitor
    original = LogCursor.drain
    seen = []
    interrupted = False

    def expire_first(self, *args):
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            append_line(tmp_path, 'RX', 'READY')
            return False  # Deadline expired before reading the new record.
        return original(self, *args)

    monkeypatch.setattr(LogCursor, 'drain', expire_first)
    result = monitor(tmp_path, seconds=.15, progress=lambda data: seen.append(data['rx_records']))
    assert not seen
    assert result['rx_records'] == 1 and result['status'] == 'passed'


@pytest.mark.parametrize('failure', ['rejected', 'error'])
def test_live_writer_fault_invalidates_otherwise_healthy_run(tmp_path, failure):
    from aibox.core.stability import monitor
    writer = LogWriter(tmp_path)

    def progress(data):
        if not data['rx_records']:
            writer.push('RX', 'READY')
            writer.flush()
            if failure == 'rejected':
                writer.rejected += 1
            else:
                writer.error = 'private path'

    try:
        result = monitor(tmp_path, seconds=.15, writer=writer, progress=progress)
        assert result['status'] == 'inconclusive' and result['rx_records'] == 1
        assert result['log_error'] == (failure == 'error')
        assert result['log_rejected'] == int(failure == 'rejected')
        assert 'private path' not in str(result)
    finally:
        writer.close()


def test_comparing_board_workflow_records_size_and_firmware_without_paths(tmp_path):
    from aibox.core.regression import compare

    def capture(label, size):
        artifact = dict(path='private path', sha256=label * 64, size=size)
        return report(tmp_path / (label + '.json'), [
            step('build', 'build', selected_artifact=artifact),
            step('flash', 'flash', artifact=artifact, verified=True,
                 startup=dict(elapsed_ms=20, reply_text='secret payload'))])

    data = compare(capture('a', 128), capture('b', 137))
    assert data['status'] == 'passed'
    assert data['steps'][0]['metrics']['selected_artifact.size']['delta'] == 9
    assert data['baseline']['firmware'][0]['sha256'] == 'a' * 64
    assert data['current']['firmware'][1] == dict(step='flash', sha256='b' * 64, verified=True)
    assert 'secret payload' not in str(data) and 'private path' not in str(data)
