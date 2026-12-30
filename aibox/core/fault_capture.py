"""Bounded, passive fault recorder. Time is monotonic seconds relative to start."""
from collections import Counter, deque
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import threading
import time
from uuid import uuid4

from aibox.core.resources import write_outputs
from aibox.core.stability import DAY_MS, LINE, LogCursor, MAX_LINE


def _duration(value, name, maximum=600):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= maximum:
        raise ValueError(f'{name} 须为 0–{maximum} 秒')
    return value


class FaultCapture:
    """Keep pre-trigger records in memory. Persist only triggered windows."""
    MAX_RECORDS = 4096
    MAX_REPORTS = 32
    MAX_EVENTS = 256

    def __init__(self, directory, *, before=30, after=10, trigger='HardFault', boot='BOOT',
                 heartbeat='', silence=30, source='serial', on_save=None):
        self.directory = Path(directory).resolve()
        self.before = _duration(before, '触发前')
        self.after = _duration(after, '触发后')
        self.silence = _duration(silence, '心跳超时', 86400)
        if self.silence <= 0:
            raise ValueError('心跳超时须大于 0')
        if not trigger.strip() or any(len(v) > 128 for v in (trigger, boot, heartbeat)):
            raise ValueError('主触发词不能为空，标志最多 128 个字符')
        self.trigger, self.boot, self.heartbeat = (v.strip().casefold() for v in (trigger, boot, heartbeat))
        self.source, self.on_save = source, on_save
        self.paths = []
        self.suppressed = self.dropped_bytes = 0
        self.pending = None
        self._history = deque()
        self._boots = deque(maxlen=3)
        self._reset(0)

    def _reset(self, stamp):
        self._history.clear()
        self._boots.clear()
        self._tail = ''
        self._heartbeat_at = stamp
        self._started = stamp
        self._quiet = False
        self._evicted = deque(maxlen=self.MAX_RECORDS)

    def _trim(self, now):
        cutoff = now - self.before
        while self._history and self._history[0]['time_s'] < cutoff:
            self._history.popleft()
        while self._evicted and self._evicted[0] < cutoff:
            self._evicted.popleft()

    def _event(self, kind, stamp, detail):
        if len(self.paths) >= self.MAX_REPORTS:
            self.suppressed += 1
            return
        if self.pending is None:
            self._trim(stamp)
            self._context_count = max(0, len(self._history) - 1)
            since = self._started if self._started is not None else stamp
            self.pending = dict(format='aibox-fault-v1', source=self.source, trigger_s=stamp,
                                before_s=self.before, after_s=self.after, records=list(self._history),
                                observed_before_s=min(self.before, max(0, stamp - since)),
                                events=[], dropped_records=len(self._evicted), omitted_events=0)
            self._deadline = stamp + self.after
        report = self.pending
        if kind == 'fault' and not any(e['kind'] == kind for e in report['events']):
            self._deadline = stamp + self.after
        if len(report['events']) < self.MAX_EVENTS:
            report['events'].append(dict(kind=kind, time_s=stamp, marker=detail))
        else:
            report['omitted_events'] += 1

    def _save(self, now, reason='window_complete'):
        if not self.pending:
            return
        report = self.pending
        report.update(complete=reason == 'window_complete', reason=reason, end_s=now,
                      dropped_bytes=self.dropped_bytes,
                      saved_at=datetime.now(timezone.utc).isoformat())
        report['truncated'] = bool(report['dropped_records'] or self.dropped_bytes or report['omitted_events']
                                   or report['observed_before_s'] < self.before)
        path = self.directory / ('fault-' + datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid4().hex[:10] + '.json')
        write_outputs({path: json.dumps(report, ensure_ascii=False, allow_nan=False).encode('utf8')})
        self.paths.append(str(path))
        self.pending = None
        if self.on_save:
            self.on_save(str(path), report['events'][0]['kind'])

    def _advance(self, now):
        if self.heartbeat and not self._quiet and self._heartbeat_at is not None:
            due = self._heartbeat_at + self.silence
            if now >= due:
                if self.pending and due > self._deadline:
                    self._save(self._deadline)
                self._quiet = True
                self._event('heartbeat_missing', due, self.heartbeat)
        if self.pending and now > self._deadline:
            self._save(self._deadline)
        self._trim(now)

    def tick(self, now):
        self._advance(now)
        if self.pending and now >= self._deadline:
            self._save(self._deadline)

    def finish(self, now, reason='stopped'):
        self.tick(now)
        self._save(now, reason)

    def gap(self, dropped_bytes):
        """A lost chunk must never join two unrelated fragments into a keyword."""
        self.dropped_bytes = dropped_bytes
        self._tail = ''

    def feed(self, now, direction, text):
        self._advance(now)
        if direction == 'SESSION':
            self.finish(now, 'session_boundary')
            self._reset(now if text.upper().startswith('START') else None)
            return
        if direction not in ('RX', 'TX'):
            return
        if self._started is None:
            self._started = self._heartbeat_at = now
        # Split long records instead of silently omitting their trigger text.
        for start in range(0, len(text), 1024):
            self._record(now, direction, text[start:start + 1024])
        if self.pending and now >= self._deadline:
            self._save(self._deadline)

    def _record(self, now, direction, text):
        item = dict(time_s=now, direction=direction, text=text)
        if len(self._history) == self.MAX_RECORDS:
            self._evicted.append(self._history.popleft()['time_s'])
        self._history.append(item)
        if self.pending:
            records = self.pending['records']
            if len(records) >= self.MAX_RECORDS and self._context_count > self.MAX_RECORDS // 2:
                # Retain the trigger and reserve space for subsequent evidence.
                remove = self._context_count - self.MAX_RECORDS // 2
                del records[:remove]
                self.pending['dropped_records'] += remove
                self._context_count -= remove
            if len(records) >= self.MAX_RECORDS:
                self.pending['dropped_records'] += 1
            else:
                records.append(item)
        if direction != 'RX':
            return
        combined = self._tail + text.casefold()
        def occurrences(word):
            return combined.count(word, max(0, len(self._tail) - len(word) + 1)) if word else 0
        if occurrences(self.trigger):
            self._event('fault', now, self.trigger)
        if self.trigger != 'error' and occurrences('error'):
            self._event('error', now, 'ERROR')
        if occurrences(self.heartbeat):
            self._heartbeat_at, self._quiet = now, False
        for _ in range(occurrences(self.boot)):
            self._boots.append(now)
            if len(self._boots) == 3 and now - self._boots[0] <= 60:
                self._event('reboot_loop', now, self.boot)
                self._boots.clear()
        self._tail = combined[-256:]


class LogRecords:
    """Map dated aibox text records to elapsed time, preserving multiline RX."""
    def __init__(self, accept):
        self.accept = accept
        self.origin = self.last = self.direction = None
        self.now = 0
        self.offset = 0
        self.counters = Counter()

    def consume(self, line, live_ms=None):
        match = LINE.match(line)
        if match:
            h, m, s, ms = (int(match[i]) for i in range(1, 5))
            if h > 23 or m > 59 or s > 59:
                self.counters['skipped_lines'] += 1
                self.direction = None
                return
            stamp = ((h * 60 + m) * 60 + s) * 1000 + ms + self.offset
            if self.last is not None and stamp < self.last:
                shift = DAY_MS if self.last - stamp > DAY_MS // 2 else self.last - stamp
                self.offset += shift
                stamp += shift
                self.counters['clock_changes'] += 1
            if self.origin is None:
                self.origin = stamp
            self.last, self.direction, text = stamp, match[5], match[6]
        elif self.direction == 'RX' and line:
            text = '\n' + line
        else:
            self.counters['skipped_lines'] += 1
            return
        self.now = (self.last - self.origin if live_ms is None else live_ms) / 1000
        self.counters[self.direction] += 1
        self.accept(self.now, self.direction, text)

    def replay(self, path):
        with Path(path).open('rb') as stream:
            while raw := stream.readline(MAX_LINE + 1):
                if len(raw) > MAX_LINE:
                    raise ValueError('日志单行过长')
                self.consume(raw.decode('utf-8-sig', errors='replace').rstrip('\r\n'))
        if self.origin is None:
            raise ValueError('没有带时间戳的 aibox 串口日志')
        return self.now


def capture_logs(root, *, path=None, seconds=30, **settings):
    root = Path(root).resolve()
    capture = FaultCapture(root / 'captures', source='replay' if path else 'monitor', **settings)
    records = LogRecords(capture.feed)
    if path:
        now = records.replay(path)
        capture.finish(now, reason='end_of_log')
    else:
        if not root.is_dir() or not _duration(seconds, '监测时长', 604800):
            raise ValueError('请选择已有日志目录及正数监测时长')
        cursor = LogCursor(root)
        start = time.monotonic()
        stop = threading.Event()
        try:
            while (elapsed := time.monotonic() - start) < seconds:
                cursor.drain(records, int(elapsed * 1000), stop, start + seconds)
                capture.tick(int(elapsed * 1000) / 1000)
                time.sleep(min(.1, max(0, seconds - elapsed)))
        finally:
            capture.finish(time.monotonic() - start, reason='monitor_stopped')
    return dict(reports=capture.paths, suppressed=capture.suppressed, counts=dict(records.counters))


def read_report(path):
    with Path(path).open('rb') as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError('报告超过 32 MiB')
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get('format') != 'aibox-fault-v1'
            or not isinstance(data.get('events'), list) or not data['events']
            or not isinstance(data.get('records'), list)
            or not all(key in data for key in ('trigger_s', 'complete', 'truncated', 'reason'))):
        raise ValueError('请选择 aibox 故障报告')
    return data
