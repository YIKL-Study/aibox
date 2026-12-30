"""Passive board observation. Only new complete log records enter a live run."""
from collections import deque
from datetime import datetime
import os
from pathlib import Path
import re
import threading
import time
from uuid import uuid4

from aibox.core.log_files import daily_files
from aibox.core.regression import save_report

LINE = re.compile(r'^\[(\d\d):(\d\d):(\d\d)\.(\d{3})\] \[([A-Z_]+)\] ?(.*)$')
DAY_MS = 86400000
MAX_LINE = 256 * 1024
DEFAULT_FAULTS = ('error', 'fault', 'panic', 'exception', 'assert failed', '异常', '错误')
_ZERO_FIELD = re.compile(r'(?:s|数|次数|[_ -]?(?:count|counter|cnt|code))?\s*[:=：]\s*'
                         r'(?:0x0+|0+(?:\.0+)?|false|none|off)(?![\w.])')
_FIELD_NAMES = ('', 's', '数', '次数', 'count', 'counter', 'cnt', 'code')
_NEGATION = re.compile(r'(?:\bno(?:\s+known)?\s+|没有|无|未发现)$')
_START = re.compile(r'\s+(?:start(?:ed|ing)?|begin)\b')
_COMPLETE = re.compile(r'\s+(?:complete[d]?|done|finished|ok)\b')


def _partial_zero_field(suffix):
    """A packet may end in the middle of a status such as error_cou | nt=0."""
    if len(suffix) > 64 or '\n' in suffix or '\r' in suffix:
        return False
    parts = re.split(r'[:=：]', suffix, maxsplit=1)
    field = parts[0].strip().removeprefix('_').removeprefix('-')
    if len(parts) == 1:
        return any(name.startswith(field) for name in _FIELD_NAMES)
    value = parts[1].strip()
    return field in _FIELD_NAMES and any(s.startswith(value) for s in ('0x0', '0.0', 'false', 'none', 'off'))


def _seconds(value, name):
    if type(value) not in (int, float) or not .05 <= value <= 604800:
        raise ValueError(f'{name} 须为 0.05–604800 秒')
    return value


def _marker(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 128
            or '\n' in value or '\r' in value):
        raise ValueError('日志标志须为 1–128 字符的单行文本')
    return value.casefold()


class Observation:
    def __init__(self, *, boot='BOOT', faults=None, silence=30, request=None, reply=None, ignore_faults=None):
        self.boot = _marker(boot)
        self.boot_started = False
        self.default_faults = faults is None
        if faults is None:
            faults = DEFAULT_FAULTS
        if not isinstance(faults, (list, tuple)) or not 1 <= len(faults) <= 16:
            raise ValueError('需要 1–16 个异常标志')
        self.faults = tuple(_marker(v) for v in faults)
        if ignore_faults is None:
            ignore_faults = []
        if not isinstance(ignore_faults, (list, tuple)) or len(ignore_faults) > 16:
            raise ValueError('最多可排除 16 个异常短语')
        self.ignore_faults = tuple(_marker(v) for v in ignore_faults)
        self.quiet_ms = _seconds(silence, '静默时间') * 1000
        if (request is None) != (reply is None):
            raise ValueError('请求和响应标志须成对设置')
        self.request = _marker(request) if request is not None else None
        self.reply = _marker(reply) if reply is not None else None
        self.counters = dict(rx_records=0, tx_records=0, boots=0, reboots=0, faults=0,
                             silences=0, disconnects=0, closes=0, unmatched=0,
                             clock_changes=0, skipped_lines=0)
        self.events = deque(maxlen=100)
        self.dropped = 0
        self.truncated = False
        self.log_error = self.log_rejected = None
        self.samples = self.total = 0
        self.minimum = self.maximum = None
        self.origin = self.last_stamp = self.pending = self.last_rx = None
        self.shift = self.elapsed = 0
        self.quiet = self.lost = self.ambiguous = False
        self.tail = ''
        self.direction = None
        self._partial_fault = None

    def event(self, key, ms, count=1, **detail):
        self.counters[key] += count
        self.dropped += max(0, len(self.events) + count - self.events.maxlen)
        for _ in range(min(count, self.events.maxlen)):
            self.events.append(dict(kind=key, at_ms=round(ms), **detail))

    def tick(self, ms):
        self.elapsed = max(self.elapsed, ms)
        if self.last_rx is not None and not self.quiet and self.elapsed - self.last_rx >= self.quiet_ms:
            self._finish_fault()
            self.event('silences', self.last_rx + self.quiet_ms)
            self.quiet = True
            self.tail = ''

    def _clear_pending(self):
        if self.pending is not None:
            self.counters['unmatched'] += 1
            self.pending = None

    def _response(self, stamp):
        duration = stamp - self.pending
        self.pending = None
        self.samples += 1
        self.total += duration
        self.minimum = duration if self.minimum is None else min(self.minimum, duration)
        self.maximum = duration if self.maximum is None else max(self.maximum, duration)

    def _finish_fault(self, continuation=None):
        if self._partial_fault is None:
            return
        suffix, stamp, detail = self._partial_fault
        self._partial_fault = None
        if continuation is not None:
            suffix += continuation[:128]
            if _ZERO_FIELD.match(suffix):
                return
            if _partial_zero_field(suffix):
                self._partial_fault = suffix, stamp, detail
                return
        self.event('faults', stamp, **detail)

    def _check_faults(self, combined, now, location):
        # Suppress only a benign match, not other faults on the same line.
        candidate = None
        for rule, marker in enumerate(self.faults, 1):
            offset = max(0, len(self.tail) - len(marker) + 1)
            while (index := combined.find(marker, offset)) >= 0:
                end = index + len(marker)
                offset = end
                if any(combined.find(phrase, max(0, end - len(phrase)), index + len(phrase)) >= 0
                       for phrase in self.ignore_faults):
                    continue
                # Include a locator and rule number, never the original log contents.
                detail = dict(location, rule=rule)
                if self.default_faults:
                    prefix = combined[max(0, index - 32):index]
                    local = combined[max(len(self.tail), index - 32):index]
                    if marker == 'fault' and (re.search(r'\bde$', prefix) or re.search(r'\bde$', local)):
                        continue  # default
                    if combined.startswith('s', end) and re.search(r'(?<![=:\w])0\s+$', local):
                        continue
                    if _NEGATION.search(local) or _NEGATION.search(prefix) or _ZERO_FIELD.match(combined, end):
                        continue
                    if len(combined) - end <= 64 and _partial_zero_field(combined[end:]):
                        candidate = combined[end:], now, detail
                        continue
                self.event('faults', now, **detail)
                return
        if candidate is not None:
            self._finish_fault()
            self._partial_fault = candidate

    def _starts(self, combined):
        offset = max(0, len(self.tail) - len(self.boot) + 1)
        if self.boot != 'boot':
            return combined.count(self.boot, offset)
        starts = 0
        while (index := combined.find(self.boot, offset)) >= 0:
            offset = index + len(self.boot)
            if self.boot_started and _COMPLETE.match(combined, offset):
                self.boot_started = False
                continue
            self.boot_started = bool(_START.match(combined, offset))
            starts += 1
        return starts

    def consume(self, line, live_ms=None, *, line_number=None):
        match = LINE.match(line)
        if match:
            h, m, s, fraction = (int(match[i]) for i in range(1, 5))
            if h > 23 or m > 59 or s > 59:
                self.counters['skipped_lines'] += 1
                return
            stamp = ((h * 60 + m) * 60 + s) * 1000 + fraction + self.shift
            if self.last_stamp is not None and stamp < self.last_stamp:
                if self.last_stamp - stamp > DAY_MS // 2:
                    stamp += DAY_MS
                    self.shift += DAY_MS
                else:
                    self.counters['clock_changes'] += 1
                    self._clear_pending()
                    self.shift += self.last_stamp - stamp
                    stamp = self.last_stamp
            self.last_stamp = stamp
            if self.origin is None:
                self.origin = stamp
            self.direction, text = match[5], match[6].casefold()
        elif self.direction == 'RX' and line:
            # A multi-line serial frame is written under a single timestamp.
            stamp, text = self.last_stamp, '\n' + line.casefold()
        else:
            return
        now = stamp - self.origin if live_ms is None else live_ms
        self.tick(now)
        self._finish_fault(text if self.direction == 'RX' else None)
        if self.direction == 'SESSION':
            self.tail = ''
            self.boot_started = False
            self._clear_pending()
            self.ambiguous = False
            marker = text.split(' ', 1)[0]
            if marker == 'start':
                self.lost, self.quiet, self.last_rx = False, False, now
            elif marker in ('disconnected', 'end'):
                if not self.lost:
                    self.event('disconnects' if marker == 'disconnected' else 'closes', now)
                self.lost = True
                self.last_rx = None
        elif self.direction == 'TX':
            self.counters['tx_records'] += 1
            self.tail = ''
            if self.request and self.request in text:
                if self.pending is not None or self.ambiguous:
                    self._clear_pending()
                    self.counters['unmatched'] += 1
                    self.ambiguous = True
                else:
                    self.pending = stamp
        elif self.direction == 'RX':
            self.counters['rx_records'] += 1
            self.lost, self.quiet, self.last_rx = False, False, now
            combined = self.tail + text
            location = dict(rx_record=self.counters['rx_records'])
            if line_number is not None:
                location['line'] = line_number

            def hit(marker):
                offset = max(0, len(self.tail) - len(marker) + 1)
                return combined.find(marker, offset) >= 0

            starts = self._starts(combined)
            if starts:
                extra = starts if self.counters['boots'] else starts - 1
                self.counters['boots'] += starts
                if extra:
                    self.event('reboots', now, extra, **location)
                self._clear_pending()
            self._check_faults(combined, now, location)
            if self.reply and hit(self.reply):
                if self.pending is not None:
                    self._response(stamp)
                self.ambiguous = False
            self.tail = combined[-127:]

    def summary(self, state=None):
        counts = dict(self.counters)
        events = list(self.events)
        dropped = self.dropped
        if self._partial_fault is not None:
            # Do not consume a possible prefix in a live progress snapshot.
            _, at_ms, detail = self._partial_fault
            counts['faults'] += 1
            events.append(dict(kind='faults', at_ms=round(at_ms), **detail))
            if len(events) > self.events.maxlen:
                events.pop(0)
                dropped += 1
        counts['unmatched'] += int(self.pending is not None)
        if state is None:
            if any(counts[key] for key in ('reboots', 'faults', 'disconnects', 'silences')):
                state = 'failed'
            elif (not counts['rx_records'] or self.truncated or self.log_error or self.log_rejected
                  or counts['clock_changes'] or counts['skipped_lines']
                  or self.request and (not self.samples or counts['unmatched'])):
                state = 'inconclusive'
            else:
                state = 'passed'
        timing = (dict(count=self.samples, min=self.minimum, max=self.maximum,
                       mean=round(self.total / self.samples, 3)) if self.samples else None)
        return dict(format='aibox-stability', version=1, status=state, elapsed_ms=round(self.elapsed),
                    **counts, response_ms=timing, events=events, events_dropped=dropped,
                    truncated=self.truncated, log_error=self.log_error, log_rejected=self.log_rejected)


def _target(output):
    if output:
        path = Path(output)
        if path.exists() or path.suffix.lower() != '.json':
            raise ValueError('请指定新的 JSON 报告文件')


def _finish(obs, mode, output, cancelled):
    result = obs.summary('cancelled' if cancelled else None)
    result.update(mode=mode, finished_at=datetime.now().astimezone().isoformat())
    if output:
        result['report'] = str(Path(output).resolve())
        save_report(output, result)
    return result


def replay(path, *, output=None, cancel=None, **options):
    _target(output)
    obs = Observation(**options)
    cancel = cancel or threading.Event()
    if not Path(path).is_file():
        raise ValueError('请选择串口日志文件')
    with Path(path).open('rb') as stream:
        line_number = 0
        while not cancel.is_set():
            raw = stream.readline(MAX_LINE + 1)
            if not raw:
                break
            line_number += 1
            if len(raw) > MAX_LINE:
                obs.counters['skipped_lines'] += 1
                while raw and not raw.endswith(b'\n') and not cancel.is_set():
                    raw = stream.readline(MAX_LINE)
                continue
            obs.consume(raw.decode('utf-8-sig', errors='replace').rstrip('\r\n'), line_number=line_number)
    return _finish(obs, 'replay', output, cancel.is_set())


class LogCursor:
    """Follow ordered day parts from EOF, preserving incomplete lines across polls."""
    def __init__(self, root):
        self.root = root
        self.day = datetime.now().strftime('%Y%m%d')
        self.key = self.identity = None
        self.offset = 0
        self.suffix = b''
        self.partial = False
        files = daily_files(root, self.day)
        if files:
            seq, path = files[-1]
            with path.open('rb') as stream:
                self.key = seq, path.name
                stat = os.fstat(stream.fileno())
                self.identity = stat.st_dev, stat.st_ino
                self.offset = stat.st_size
                stream.seek(max(0, self.offset - 64))
                self.suffix = stream.read(min(self.offset, 64))
                self.partial = bool(self.suffix and not self.suffix.endswith(b'\n'))

    def drain(self, obs, now, cancel, deadline):
        today = datetime.now().strftime('%Y%m%d')
        for day in dict.fromkeys((self.day, today)):
            if day != self.day:
                self.day, self.key = day, None
            for seq, path in daily_files(self.root, day):
                if cancel.is_set() or time.monotonic() >= deadline:
                    return False
                key = seq, path.name
                if (self.key is not None and key < self.key) or path.is_symlink():
                    continue
                try:
                    stream = path.open('rb')
                except FileNotFoundError:
                    continue
                with stream:
                    stat = os.fstat(stream.fileno())
                    identity = stat.st_dev, stat.st_ino
                    if key != self.key or identity != self.identity or stat.st_size < self.offset:
                        self.key, self.identity, self.offset, self.partial, self.suffix = key, identity, 0, False, b''
                    stream.seek(self.offset - len(self.suffix))
                    if stream.read(len(self.suffix)) != self.suffix:
                        self.offset, self.partial, self.suffix = 0, False, b''
                        stream.seek(0)
                    # Snapshot the size so a continuously writing port cannot starve cancellation.
                    while self.offset < stat.st_size:
                        if cancel.is_set() or time.monotonic() >= deadline:
                            return False
                        raw = stream.readline(min(MAX_LINE + 1, stat.st_size - self.offset))
                        if not raw:
                            break
                        if len(raw) > MAX_LINE and not self.partial:
                            obs.counters['skipped_lines'] += 1
                            self.partial = True
                        if not self.partial and not raw.endswith(b'\n'):
                            break
                        self.offset += len(raw)
                        self.suffix = raw[-64:]
                        if self.partial:
                            self.partial = not raw.endswith(b'\n')
                            continue
                        obs.consume(raw.decode('utf-8', errors='replace').rstrip('\r\n'), now)
        return True


def monitor(log_dir, *, seconds=30, output=None, cancel=None, progress=None, writer=None, **options):
    seconds = _seconds(seconds, '监测时长')
    _target(output)
    obs = Observation(**options)
    cancel = cancel or threading.Event()
    # Ensure that RX buffered before this observation is part of the skipped history.
    if writer is not None:
        writer.flush()
    health = getattr(writer, 'health', None)
    rejected = health()['rejected'] if health else 0
    cursor = LogCursor(Path(log_dir))
    start = time.monotonic()
    deadline = start + seconds
    interval = min(.25, obs.quiet_ms / 2000)
    try:
        while not cancel.is_set():
            now = time.monotonic()
            if now >= deadline:
                break
            elapsed = (now - start) * 1000
            # Never publish stale counts after a deadline interrupts a poll.
            # The final bounded drain below still consumes the pending rows.
            if not cursor.drain(obs, elapsed, cancel, deadline):
                break
            obs.tick(elapsed)
            if progress and not cancel.is_set():
                progress(obs.summary('running'))
            if cancel.wait(max(0, min(interval, deadline - time.monotonic()))):
                break
    except KeyboardInterrupt:
        cancel.set()

    # Include complete rows committed between the last poll and Stop. Limit this
    # last snapshot so a busy producer cannot keep the user waiting indefinitely.
    elapsed = min(seconds, time.monotonic() - start) * 1000
    try:
        obs.truncated = not cursor.drain(obs, elapsed, threading.Event(), time.monotonic() + .5)
    except KeyboardInterrupt:
        cancel.set()
        obs.truncated = True
    if health:
        state = health()
        obs.log_error = bool(state.get('error') or state.get('closed') or not state.get('alive', True))
        obs.log_rejected = max(0, state['rejected'] - rejected)
    obs.tick(elapsed)
    return _finish(obs, 'monitor', output, cancel.is_set())


def report_path(directory):
    return Path(directory) / 'reports' / ('stability_' + uuid4().hex + '.json')
