"""Bounded UART sampling with host arrival times and single-shot triggering."""
from collections import OrderedDict, deque
import csv
import io
import math
import re
import time


class PlotModel:
    MAX_POINTS = 500

    def __init__(self):
        self._pattern_text = ''
        self._regex = None
        self.channels = OrderedDict()
        self.times = deque(maxlen=self.MAX_POINTS)
        self._trigger = None
        self.clear()

    @property
    def pattern_text(self):
        return self._pattern_text

    def set_pattern(self, pattern):
        if pattern == self._pattern_text:
            return
        try:
            regex = re.compile(pattern) if pattern else None
        except re.error as exc:
            raise ValueError('非法正则规则: %s' % exc) from None
        if regex and not 1 <= regex.groups <= 64:
            raise ValueError('提取规则需要 1–64 个数值捕获组')
        names = []
        if regex:
            groups = {i: key for key, i in regex.groupindex.items()}
            names = [groups.get(i, f'ch{i}') for i in range(1, regex.groups + 1)]
            if len(set(names + ['sample', 'elapsed_s'])) != len(names) + 2:
                raise ValueError('通道名称重复或与 CSV 标题冲突')
        self._pattern_text, self._regex = pattern, regex
        self.channels = OrderedDict((name, deque(maxlen=self.MAX_POINTS)) for name in names)
        self._trigger = None
        self.clear()

    def arm(self, channel=None, edge=None, level=0, post=0):
        if edge:
            channel = channel or next(iter(self.channels), '')
            if channel not in self.channels or edge not in ('rising', 'falling'):
                raise ValueError('请检查触发通道和方向')
            if not math.isfinite(level) or type(post) is not int or not 0 <= post < self.MAX_POINTS:
                raise ValueError('触发阈值必须有限，触发后采样数须为 0–499')
            self._trigger = channel, edge, level, post
        else:
            self._trigger = None
        self._previous = self.trigger_sample = None
        self.frozen = False

    def feed_line(self, text, timestamp=None):
        if not self._regex or self.frozen:
            return []
        match = self._regex.search(text)
        if not match:
            return []
        try:
            values = [float(item) for item in match.groups()]
        except (TypeError, ValueError):
            return []
        if not all(map(math.isfinite, values)):
            return []
        stamp = time.monotonic() if timestamp is None else timestamp
        if not math.isfinite(stamp):
            raise ValueError('无效采样时间')
        if self._origin is None:
            self._origin = stamp
        elapsed = stamp - self._origin
        if self.times and elapsed < self.times[-1]:
            raise ValueError('采样时间倒退')
        self.times.append(elapsed)
        self.total += 1
        for data, value in zip(self.channels.values(), values):
            data.append(value)
        if self._trigger:
            channel, edge, level, post = self._trigger
            current = self.channels[channel][-1]
            if self._previous is not None and self.trigger_sample is None:
                if ((edge == 'rising' and self._previous < level <= current)
                        or (edge == 'falling' and self._previous > level >= current)):
                    self.trigger_sample = self.total
            self._previous = current
            if self.trigger_sample is not None and self.total - self.trigger_sample >= post:
                self.frozen = True
        return values

    def measure(self, a, b):
        if not all(type(i) is int and 0 <= i < len(self.times) for i in (a, b)):
            raise ValueError('游标超出采样窗口')
        delta = {name: values[b] - values[a] for name, values in self.channels.items()}
        return dict(delta_s=self.times[b] - self.times[a],
                    delta={k: v if math.isfinite(v) else None for k, v in delta.items()})

    def export_csv(self, path):
        from aibox.core.resources import write_outputs
        if not self.times:
            raise ValueError('没有可导出的真实采样数据')
        stream = io.StringIO(newline='')
        writer = csv.writer(stream)
        writer.writerow(['sample', 'elapsed_s', *self.channels])
        for i, row in enumerate(zip(self.times, *self.channels.values()), self.total - len(self.times) + 1):
            writer.writerow([i, f'{row[0]:.9f}', *row[1:]])
        return write_outputs({path: stream.getvalue().encode('utf-8-sig')})[0]

    def clear(self):
        for data in self.channels.values():
            data.clear()
        self.times.clear()
        self._origin = self._previous = self.trigger_sample = None
        self.frozen = False
        self.total = 0
